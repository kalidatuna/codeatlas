"""Regression tests for scan exclusions from the CLI and project configuration."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from codeatlas import analysis, server
from codeatlas.cli import main


IGNORE_FLAGS = ["--ignore", "././*_pb2.py", "--ignore", "./local_only.py"]


@pytest.fixture
def ignore_repo(tmp_path: Path) -> Path:
    for name in (
        "keep.py", "examples/sample.py", ".github/helper.py",
        "generated_pb2.py", "local_only.py", "ignored_by_git.py",
    ):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("def entry():\n    return 1\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("ignored_by_git.py\n", encoding="utf-8")
    (tmp_path / ".codeatlas.toml").write_text(
        '[scan]\nignore = ["././examples/*", "./.github/*"]\n', encoding="utf-8",
    )
    return tmp_path


def test_export_combines_ignore_flags_config_and_gitignore(ignore_repo: Path, capsys) -> None:
    assert main(["export", str(ignore_repo), *IGNORE_FLAGS]) == 0
    graph = json.loads(capsys.readouterr().out)
    assert {file["path"] for file in graph["files"]} == {"keep.py"}


def test_default_scan_uses_ignore_config(ignore_repo: Path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(ignore_repo)
    assert main([]) == 0
    assert "Files: 3 " in capsys.readouterr().out


def test_init_preview_uses_scan_ignores_without_writing(ignore_repo: Path, capsys) -> None:
    (ignore_repo / "examples" / "sample.py").write_text(
        "def left():\n    right()\n\ndef right():\n    left()\n", encoding="utf-8",
    )
    config = ignore_repo / ".codeatlas.toml"
    original = config.read_bytes()

    assert main(["init", str(ignore_repo), "--print"]) == 0
    preview = capsys.readouterr().out
    assert "3 files" in preview
    assert "max_cycles = 0" in preview
    assert 'ignore = ["examples/*", ".github/*"]' in preview
    assert config.read_bytes() == original


def test_init_force_keeps_and_combines_scan_ignores(ignore_repo: Path, capsys) -> None:
    config = ignore_repo / ".codeatlas.toml"
    config.write_text(
        config.read_text(encoding="utf-8") + '\n[check]\nmax_cycles = "regenerate me"\n',
        encoding="utf-8",
    )
    (ignore_repo / "generated_pb2.py").write_text(
        "def left():\n    right()\n\ndef right():\n    left()\n", encoding="utf-8",
    )
    args = ["init", str(ignore_repo), "--force", *IGNORE_FLAGS]

    assert main(args) == 0
    settings = analysis.load_config(ignore_repo)
    assert settings.scan_ignores == ["examples/*", ".github/*", "*_pb2.py", "local_only.py"]
    assert settings.max_cycles == 0
    original = config.read_bytes()
    assert main(args) == 0
    assert config.read_bytes() == original

    capsys.readouterr()
    assert main(["check", str(ignore_repo), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["stats"]["total_files"] == 1


def test_init_writes_cli_patterns_as_toml_strings(tmp_path: Path) -> None:
    pattern = 'café 🐍/quote"#back\\slash\u2028\x7f'

    assert main(["init", str(tmp_path), "--ignore", pattern]) == 0
    assert analysis.load_config(tmp_path).scan_ignores == [pattern]


def test_init_force_can_replace_invalid_scan_config(tmp_path: Path) -> None:
    (tmp_path / ".codeatlas.toml").write_text("[scan]\nignore = 42\n", encoding="utf-8")

    assert main(["init", str(tmp_path), "--force", "--ignore", "generated.py"]) == 0
    assert analysis.load_config(tmp_path).scan_ignores == ["generated.py"]


def test_export_can_ignore_an_explicit_file(ignore_repo: Path, capsys) -> None:
    assert main(["export", str(ignore_repo / "generated_pb2.py"), *IGNORE_FLAGS]) == 0
    assert json.loads(capsys.readouterr().out)["files"] == []


def test_impact_respects_scan_ignores(ignore_repo: Path, capsys) -> None:
    assert main([
        "impact", str(ignore_repo), *IGNORE_FLAGS,
        "--file", "keep.py", "--file", "examples/sample.py", "--file", "generated_pb2.py",
        "--format", "json",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["changed_files"] == ["keep.py"]


@pytest.mark.parametrize(("command", "base_flag"), [("diff", "--base"), ("check", "--baseline")])
def test_git_baseline_uses_same_scan_ignores(ignore_repo: Path, capsys, command: str, base_flag: str) -> None:
    subprocess.run(["git", "init", "-q", str(ignore_repo)], check=True)
    subprocess.run(["git", "add", "."], cwd=ignore_repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "baseline"],
        cwd=ignore_repo,
        check=True,
    )
    assert main([command, str(ignore_repo), *IGNORE_FLAGS, base_flag, "HEAD", "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    diff = result["diff"] if command == "check" else result
    assert diff["base_stats"]["total_files"] == diff["head_stats"]["total_files"] == 1
    assert diff["removed_symbols_count"] == 0


@pytest.mark.parametrize("fallback", [False, True])
def test_scan_ignore_array_parses_with_both_toml_readers(tmp_path: Path, monkeypatch, fallback: bool) -> None:
    if fallback:
        monkeypatch.setattr(analysis, "_tomllib", None)
    (tmp_path / ".codeatlas.toml").write_text(
        r'''
[scan]
ignore = [
  "./examples/*",  # generated examples
  "comma,#tag/*",
  'literal\path/*.py',
  "quote\"#tag.py",
  "caf\u00E9\U0001F40D/*",
  "path\\file.py",
  "controls\b\t\n\f\r",
  'octal\056literal',
]

[check]
min_health = 85
''',
        encoding="utf-8",
    )
    cfg = analysis.load_config(tmp_path)
    assert cfg.scan_ignores == [
        "./examples/*", "comma,#tag/*", r"literal\path/*.py", 'quote"#tag.py',
        "café🐍/*", r"path\file.py", "controls\b\t\n\f\r", r"octal\056literal",
    ]
    assert cfg.min_health == 85


@pytest.mark.parametrize(
    "invalid",
    [r"\056", r"\x2e", r"\q", r"\/", r"\u123", r"\uD800", r"\U00110000", "\x7f"],
)
def test_toml_fallback_rejects_invalid_scan_ignore_strings(tmp_path: Path, monkeypatch, invalid: str) -> None:
    monkeypatch.setattr(analysis, "_tomllib", None)
    (tmp_path / ".codeatlas.toml").write_text(
        f'[scan]\nignore = ["prefix{invalid}suffix"]\n', encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Invalid TOML config"):
        analysis.load_config(tmp_path)


def test_non_array_scan_ignores_report_a_config_error(tmp_path: Path, capsys) -> None:
    (tmp_path / ".codeatlas.toml").write_text('[scan]\nignore = "*.py"\n', encoding="utf-8")
    assert main(["scan", str(tmp_path)]) == 1
    assert "[scan].ignore" in capsys.readouterr().err


def test_serve_rescan_keeps_ignore_patterns(ignore_repo: Path, monkeypatch) -> None:
    serve_forever = server._AtlasHTTPServer.serve_forever

    def check_rescan(httpd) -> None:
        worker = threading.Thread(target=serve_forever, args=(httpd,), daemon=True)
        worker.start()
        base_url = f"http://127.0.0.1:{httpd.server_address[1]}/api/graph"
        try:
            with urllib.request.urlopen(base_url, timeout=5) as response:
                assert {file["path"] for file in json.load(response)["files"]} == {"keep.py"}

            for name in ("added.py", "examples/added.py", "added_pb2.py"):
                (ignore_repo / name).write_text("def added():\n    return 2\n", encoding="utf-8")

            with urllib.request.urlopen(f"{base_url}?rescan=1", timeout=5) as response:
                assert {file["path"] for file in json.load(response)["files"]} == {"keep.py", "added.py"}
        finally:
            httpd.shutdown()
            worker.join(timeout=5)

    monkeypatch.setattr(server._AtlasHTTPServer, "serve_forever", check_rescan)
    assert main(["serve", str(ignore_repo), *IGNORE_FLAGS, "--port", "0", "--no-open"]) == 0


def test_mcp_rescan_keeps_ignore_patterns(ignore_repo: Path, monkeypatch, capsys) -> None:
    calls = [
        ("get_overview", {}),
        ("rescan", {}),
        ("get_file_outline", {"file": "keep.py"}),
        ("get_file_outline", {"file": "examples/sample.py"}),
        ("get_file_outline", {"file": "generated_pb2.py"}),
    ]
    requests = [
        {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}
        for i, (name, args) in enumerate(calls, start=1)
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(map(json.dumps, requests)) + "\n"))
    assert main(["mcp", str(ignore_repo), *IGNORE_FLAGS]) == 0
    replies = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    overview, rescan, kept, ignored_config, ignored_flag = [
        json.loads(reply["result"]["content"][0]["text"]) for reply in replies
    ]
    assert overview["stats"]["total_files"] == rescan["stats"]["total_files"] == 1
    assert rescan["rescanned"] and kept["found"]
    assert not ignored_config["found"] and not ignored_flag["found"]
