"""Regression tests for v0.4.2 security hardening and call-resolution accuracy fixes."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from codeatlas.analysis import compute_impact, git_changed_files, scan_git_ref, validate_git_ref
from codeatlas.cli import main
from codeatlas.mcp_server import CodeAtlasMCPServer
from codeatlas.scanner import scan_directory


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
        cwd=repo,
        check=True,
    )
    return repo


@pytest.mark.parametrize("ref", ["--output=/tmp/x", "-p", "", "   ", "HEAD\n--output=x", "a\0b"])
def test_validate_git_ref_rejects_option_like_and_malformed(ref: str) -> None:
    with pytest.raises(ValueError):
        validate_git_ref(ref)


@pytest.mark.parametrize("ref", ["HEAD~1", "main...HEAD", "origin/main", "v0.4.1", "abc123"])
def test_validate_git_ref_accepts_normal_refs(ref: str) -> None:
    assert validate_git_ref(ref) == ref


def test_git_option_injection_cannot_overwrite_files(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    evil = f"--output={victim}"

    files, label = git_changed_files(repo, git_ref=evil)
    assert files == [] and label == "invalid-git-ref"

    server = CodeAtlasMCPServer(repo)
    resp = server.handle_message({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "blast_radius", "arguments": {"git_ref": evil}},
    })
    assert resp is not None and resp["result"]["isError"] is True

    with pytest.raises(ValueError):
        scan_git_ref(repo, evil)

    assert main(["impact", str(repo), f"--diff={evil}", "--format", "json"]) == 1
    assert main(["diff", str(repo), f"--base={evil}"]) == 1
    assert victim.read_text(encoding="utf-8") == "keep"


def test_mcp_unknown_tool_vs_internal_key_error(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    server = CodeAtlasMCPServer(repo)
    resp = server.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope", "arguments": {}},
    })
    assert resp is not None and resp["error"]["code"] == -32601


def test_impact_matches_dot_directories(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".storybook").mkdir(parents=True)
    (repo / ".storybook" / "main.py").write_text("def cfg():\n    pass\n", encoding="utf-8")
    (repo / "app.py").write_text(
        "from storybook.main import cfg\n\ndef use():\n    cfg()\n", encoding="utf-8"
    )
    graph = scan_directory(repo)
    for spec in (".storybook/main.py", "./.storybook/main.py"):
        impact = compute_impact(graph, changed_files=[spec], use_git=False)
        assert impact["changed_files"] == [".storybook/main.py"]
        assert [s["name"] for s in impact["impacted_symbols"]] == ["use"]


def test_scanner_skips_custom_named_virtualenvs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    site = repo / ".venv311" / "lib" / "site-packages" / "pkg"
    site.mkdir(parents=True)
    (repo / ".venv311" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (site / "mod.py").write_text("def vendored():\n    pass\n", encoding="utf-8")
    (repo / "app.py").write_text("def main():\n    pass\n", encoding="utf-8")
    graph = scan_directory(repo)
    assert [f.path for f in graph.files] == ["app.py"]
