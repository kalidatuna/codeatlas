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


def _edges(graph) -> set[tuple[str, str]]:
    return {(e.source, e.target) for e in graph.edges}


def test_bare_and_member_calls_resolve_to_the_right_kind(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "store.py").write_text(
        "class Store:\n"
        "    def list(self):\n"
        "        return []\n"
        "    def save(self):\n"
        "        return self.list()\n"
        "\n"
        "def pick(items):\n"
        "    return list(items)\n",
        encoding="utf-8",
    )
    (repo / "web.py").write_text(
        "import random\n"
        "\n"
        "def index(request):\n"
        "    return 1\n"
        "\n"
        "def other(session):\n"
        "    xs = [1, 2]\n"
        "    session.post('/x')\n"
        "    random.random()\n"
        "    return xs.index(2)\n",
        encoding="utf-8",
    )
    (repo / "fake.py").write_text(
        "class FakeSession:\n    def post(self, url):\n        pass\n", encoding="utf-8"
    )
    graph = scan_directory(repo)
    edges = _edges(graph)
    # builtin list() is not the Store.list method; self.list() is
    assert ("store.py::pick", "store.py::Store.list") not in edges
    assert ("store.py::Store.save", "store.py::Store.list") in edges
    # obj.index() / session.post() on untyped receivers are not project functions
    assert ("web.py::other", "web.py::index") not in edges
    assert ("web.py::other", "fake.py::FakeSession.post") not in edges
    assert not graph.cycles


def test_module_qualified_calls_resolve_to_that_module(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "utils.py").write_text("def load():\n    return 1\n", encoding="utf-8")
    (repo / "pkg" / "other.py").write_text("def load():\n    return 2\n", encoding="utf-8")
    (repo / "app.py").write_text(
        "from pkg import utils\nimport pkg.other as o\n\ndef run():\n    utils.load()\n    o.load()\n",
        encoding="utf-8",
    )
    edges = _edges(scan_directory(repo))
    assert ("app.py::run", "pkg/utils.py::load") in edges
    assert ("app.py::run", "pkg/other.py::load") in edges


def test_duplicate_python_definitions_share_one_symbol(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "class Box:\n"
        "    @property\n"
        "    def size(self):\n"
        "        return 1\n"
        "    @size.setter\n"
        "    def size(self, v):\n"
        "        pass\n",
        encoding="utf-8",
    )
    graph = scan_directory(repo)
    ids = [n.id for n in graph.nodes]
    assert len(ids) == len(set(ids))
    size = next(n for n in graph.nodes if n.name == "size")
    assert size.end_line == 7


def test_dead_code_ignores_referenced_and_implicit_symbols(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "app.py").write_text(
        "import threading\n"
        "\n"
        "def worker():\n    pass\n"
        "\n"
        "def main():\n    threading.Thread(target=worker).start()\n"
        "\n"
        "def unused():\n    pass\n"
        "\n"
        "class Base:\n"
        "    def __init__(self):\n        self.hook()\n"
        "    def hook(self):\n        pass\n"
        "    def handler(self):\n        pass\n"
        "    def wire(self, bus):\n        bus.on('x', self.handler)\n"
        "\n"
        "class Child(Base):\n"
        "    def hook(self):\n        pass\n"
        "\n"
        "if __name__ == '__main__':\n    main()\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_app.py").write_text("def test_it():\n    assert True\n", encoding="utf-8")
    graph = scan_directory(repo)
    dead = {n.name for n in graph.nodes if n.is_unreferenced}
    assert "unused" in dead
    for alive in ("worker", "main", "__init__", "hook", "handler", "test_it"):
        assert alive not in dead, alive
    assert graph.to_dict()["nodes"][0].get("ref_count") is not None


def test_nested_helpers_with_same_name_resolve_to_own_parent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(
        "def a():\n    def go():\n        pass\n    go()\n\n"
        "def b():\n    def go():\n        pass\n    go()\n",
        encoding="utf-8",
    )
    edges = _edges(scan_directory(repo))
    assert ("m.py::a", "m.py::a.go") in edges
    assert ("m.py::b", "m.py::b.go") in edges


def test_js_regex_literal_with_brace_does_not_swallow_functions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.js").write_text(
        "function a() {\n"
        "  const re = /\\{/;\n"
        "  const half = total / 2 / 3;\n"
        "  return re;\n"
        "}\n"
        "function b() { return a(); }\n",
        encoding="utf-8",
    )
    graph = scan_directory(repo)
    by_id = {n.id: n for n in graph.nodes}
    assert set(by_id) == {"a.js::a", "a.js::b"}
    assert by_id["a.js::a"].end_line == 5
    assert _edges(graph) == {("a.js::b", "a.js::a")}
    assert not graph.cycles


def test_js_nested_function_calls_belong_to_the_nested_function(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.js").write_text(
        "function outer() {\n"
        "  function inner() { return helper(); }\n"
        "  return inner;\n"
        "}\n"
        "function helper() { return 1; }\n"
        "document.addEventListener('click', outer);\n",
        encoding="utf-8",
    )
    graph = scan_directory(repo)
    edges = _edges(graph)
    assert ("a.js::outer.inner", "a.js::helper") in edges
    assert ("a.js::outer", "a.js::helper") not in edges
    dead = {n.name for n in graph.nodes if n.is_unreferenced}
    assert "outer" not in dead and "inner" not in dead


def test_cycle_count_is_not_capped(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    body = "".join(f"def a{i}():\n    b{i}()\n\ndef b{i}():\n    a{i}()\n\n" for i in range(30))
    (repo / "m.py").write_text(body, encoding="utf-8")
    assert scan_directory(repo).stats()["cycle_count"] == 30


def test_toml_fallback_keeps_hash_inside_strings() -> None:
    from codeatlas.analysis import _parse_toml_fallback

    data = _parse_toml_fallback('[[rules]]\nfrom = "src/#gen/*"  # generated\nforbid = "db/*"\n')
    assert data["rules"][0] == {"from": "src/#gen/*", "forbid": "db/*"}


# --- v0.5.0 features -------------------------------------------------------------------


def test_export_site_is_static_and_hides_local_path(tmp_path: Path) -> None:
    import json as _json

    repo = _git_repo(tmp_path)
    out = tmp_path / "site"
    assert main(["export", str(repo), "--format", "site", "-o", str(out), "--title", "demo",
                 "--source-url", "https://github.com/o/r/blob/main"]) == 0
    html = (out / "index.html").read_text(encoding="utf-8")
    assert 'name="codeatlas-static"' in html and './assets/' in html
    data = _json.loads((out / "graph.json").read_text(encoding="utf-8"))
    assert data["root"] == "demo" and str(tmp_path) not in (out / "graph.json").read_text(encoding="utf-8")
    assert data["format"] == "compact"
    assert all(isinstance(e, list) and len(e) == 3 for e in data["edges"])
    assert data["site"]["source_url"] == "https://github.com/o/r/blob/main"
    assert not (out / "sources.json").exists()

    assert main(["export", str(repo), "--format", "site", "-o", str(out), "--embed-source"]) == 0
    sources = _json.loads((out / "sources.json").read_text(encoding="utf-8"))
    assert "m.py" in sources and "def a" in sources["m.py"]
    assert main(["export", str(repo), "--format", "site", "-o", str(out), "--source-url", "javascript:x"]) == 1
    assert main(["export", str(repo), "--format", "site"]) == 1


def test_html_report_does_not_leak_absolute_path(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    html = scan_directory(repo).to_html()
    assert str(tmp_path) not in html


def test_badge_export(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    out = tmp_path / "badge.svg"
    assert main(["export", str(repo), "--format", "badge", "-o", str(out)]) == 0
    svg = out.read_text(encoding="utf-8")
    assert svg.startswith("<svg") and "architecture" in svg and "/100" in svg


def test_mcp_symbol_outline_check_changes_and_auto_refresh(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    (repo / "m.py").write_text("def a():\n    return b()\n\ndef b():\n    return a()\n", encoding="utf-8")
    (repo / "generated.py").write_text("def generated():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c2"], cwd=repo, check=True)
    server = CodeAtlasMCPServer(repo, extra_ignores=["generated.py"])

    sym = server.call_tool("get_symbol", {"symbol": "a"})
    assert sym["found"] and "return b()" in sym["source"]
    assert [c["name"] for c in sym["callers"]] == ["b"]

    outline = server.call_tool("get_file_outline", {"file": "./m.py"})
    assert [s["name"] for s in outline["symbols"]] == ["a", "b"]
    assert not server.call_tool("get_file_outline", {"file": "generated.py"})["found"]

    # Agent edits code: introduce c() and a new cycle b <-> c; next call sees it without rescan
    import os as _os
    import time as _time

    (repo / "m.py").write_text(
        "def a():\n    return 1\n\ndef b():\n    return c()\n\ndef c():\n    return b()\n", encoding="utf-8"
    )
    future = _time.time() + 5
    _os.utime(repo / "m.py", (future, future))
    res = server.call_tool("check_changes", {"base": "HEAD"})
    assert any(set(c) == {"m.py::b", "m.py::c"} for c in res["new_cycles"])
    assert res["ok"] is False
    assert "m.py::c" in res["added_symbols"]
    assert "generated.py::generated" not in res["removed_symbols"]
    assert {file.path for file in server.graph.files} == {"m.py"}
    assert "m.py" in res["blast_radius"]["changed_files"]

    tools = server.handle_message({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
    names = {t["name"] for t in tools["result"]["tools"]}
    assert {"check_changes", "get_symbol", "get_file_outline"} <= names


def test_untyped_member_calls_ignore_package_wide_and_generic_matches(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "flask").mkdir(parents=True)
    (repo / "flask" / "__init__.py").write_text("from .helpers import make_response as make_response\n", encoding="utf-8")
    (repo / "flask" / "helpers.py").write_text("def make_response():\n    return 1\n", encoding="utf-8")
    (repo / "flask" / "ctx.py").write_text("class G:\n    def get(self, k):\n        return k\n", encoding="utf-8")
    (repo / "test_app.py").write_text(
        "import flask\n\ndef test_it(client):\n    client.get('/')\n    flask.make_response()\n",
        encoding="utf-8",
    )
    edges = _edges(scan_directory(repo))
    assert ("test_app.py::test_it", "flask/ctx.py::G.get") not in edges
    assert ("test_app.py::test_it", "flask/helpers.py::make_response") in edges


@pytest.mark.parametrize(
    ("fname", "code", "expected"),
    [
        ("A.java", "public class A {\n  public static void main(String[] args) { go(); }\n  static void go() {}\n}\n",
         {"A.java::A.main", "A.java::A.go"}),
        ("x.c", "int helper() { return 1; }\nint main() { return helper(); }\n", {"x.c::helper", "x.c::main"}),
    ],
)
def test_c_family_keeps_main_and_other_languages_keywords(tmp_path: Path, fname: str, code: str, expected: set) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / fname).write_text(code, encoding="utf-8")
    graph = scan_directory(repo)
    assert expected <= {n.id for n in graph.nodes}
    caller = next(i for i in expected if i.endswith("main"))
    assert any(e.source == caller for e in graph.edges)


def test_framework_hooks_and_name_references_are_not_dead(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "cogs").mkdir(parents=True)
    (repo / "cogs" / "music.py").write_text(
        "from discord.ext import commands\n\n"
        "class Music(commands.Cog):\n"
        "    async def cog_load(self):\n        pass\n"
        "    def _helper_never_used(self):\n        pass\n\n"
        "class Game:\n"
        "    def fire(self):\n        pass\n"
        "    def act(self, name):\n        return getattr(self, name)()\n"
        "    def run(self):\n        return self.act('fire')\n\n"
        "async def setup(bot):\n    await bot.add_cog(Music(bot))\n",
        encoding="utf-8",
    )
    (repo / "router.rs").write_text(
        "struct Ctx;\n"
        "impl FromRequest for Ctx {\n    fn from_request() -> Self { Ctx }\n}\n"
        "#[tokio::main]\nasync fn start() {}\n"
        "fn register() {}\n"
        "fn app() { route(\"/r\", post(auth::register)); }\n",
        encoding="utf-8",
    )
    (repo / "tpl.js").write_text(
        "window.T = (function () {\n  return function render(ctx) { return ctx; };\n})();\n", encoding="utf-8"
    )
    (repo / "pb2.py").write_text("# Generated by the protocol buffer compiler.  DO NOT EDIT!\ndef x():\n    pass\n",
                                 encoding="utf-8")
    graph = scan_directory(repo)
    dead = {n.name for n in graph.nodes if n.is_unreferenced}
    for alive in ("cog_load", "setup", "fire", "from_request", "start", "register", "render"):
        assert alive not in dead, alive
    assert "_helper_never_used" in dead
    assert "pb2.py" not in {f.path for f in graph.files}


def test_risk_score_levels_and_reasons(tmp_path: Path) -> None:
    from codeatlas.analysis import assess_risk

    assert assess_risk(1, 0, 1, 0, 3, 0)["level"] == "LOW"
    high = assess_risk(1, 60, 20, 6, 0, 30)
    assert high["level"] == "CRITICAL" and any("no test" in r for r in high["reasons"])
    assert assess_risk(0, 0, 0, 0, 0, 0)["level"] == "NONE"

    repo = _git_repo(tmp_path)
    impact = compute_impact(scan_directory(repo), symbol_queries=["a"], use_git=False)
    assert impact["risk"]["level"] in {"LOW", "MEDIUM"}


def test_init_writes_baseline_config_with_layer_rules(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "ui").mkdir(parents=True)
    (repo / "src" / "db").mkdir(parents=True)
    (repo / "src" / "ui" / "page.py").write_text("def show():\n    pass\n", encoding="utf-8")
    (repo / "src" / "db" / "store.py").write_text("def load():\n    pass\n", encoding="utf-8")
    assert main(["init", str(repo)]) == 0
    cfg = (repo / ".codeatlas.toml").read_text(encoding="utf-8")
    assert 'from = "src/ui/*"' in cfg and 'forbid = "src/db/*"' in cfg and "max_cycles = 0" in cfg
    assert main(["init", str(repo)]) == 1  # no silent overwrite
    assert main(["check", str(repo)]) == 0  # generated config passes on the repo it was made from


def test_card_and_story_exports(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    for fmt, size in (("card", 'width="1200" height="630"'), ("story", 'width="1080" height="1920"')):
        out = tmp_path / f"{fmt}.svg"
        assert main(["export", str(repo), "--format", fmt, "--title", "demo<&>", "-o", str(out)]) == 0
        svg = out.read_text(encoding="utf-8")
        assert svg.startswith("<svg") and size in svg and "demo&lt;&amp;&gt;" in svg


def test_js_calls_inside_template_literals_are_edges(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "page.js").write_text(
        "function badge(x) { return x; }\n"
        "function card(s) {\n  return `<div class=\"{\">${badge(s.name)} and ${s.ok ? `${badge(1)}` : ''}</div>`;\n}\n"
        "card({});\n",
        encoding="utf-8",
    )
    graph = scan_directory(repo)
    assert ("page.js::card", "page.js::badge") in _edges(graph)
    assert graph.nodes[0].end_line == 1 and next(n for n in graph.nodes if n.name == "card").end_line == 4


def test_site_export_refuses_foreign_non_empty_folder(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path)
    precious = tmp_path / "project"
    (precious / "assets").mkdir(parents=True)
    (precious / "assets" / "logo.png").write_bytes(b"png")
    assert main(["export", str(repo), "--format", "site", "-o", str(precious)]) == 1
    assert (precious / "assets" / "logo.png").read_bytes() == b"png"
    out = tmp_path / "site"
    assert main(["export", str(repo), "--format", "site", "-o", str(out)]) == 0
    assert main(["export", str(repo), "--format", "site", "-o", str(out)]) == 0  # re-export is fine


def test_mcp_initialize_does_not_scan(tmp_path: Path, monkeypatch) -> None:
    import codeatlas.mcp_server as mcp

    repo = _git_repo(tmp_path)
    calls = []
    real = mcp.scan_directory
    monkeypatch.setattr(mcp, "scan_directory", lambda root, **kwargs: calls.append(root) or real(root, **kwargs))
    server = mcp.CodeAtlasMCPServer(repo)
    server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert calls == []
    server.call_tool("get_overview", {})
    assert len(calls) == 1


# --- cross-platform -----------------------------------------------------------------


def test_crlf_sources_parse_like_lf(tmp_path: Path) -> None:
    lf = tmp_path / "lf"
    crlf = tmp_path / "crlf"
    files = {
        "a.py": "def helper():\n    return 1\n\ndef main():\n    return helper()\n",
        "b.js": "function x() {\n  return y();\n}\nfunction y() {\n  return `${1}`;\n}\n",
        "c.go": "package main\nfunc A() { B() }\nfunc B() {}\n",
    }
    for root, nl in ((lf, "\n"), (crlf, "\r\n")):
        root.mkdir()
        for name, code in files.items():
            (root / name).write_bytes(code.replace("\n", nl).encode("utf-8"))
    g1, g2 = scan_directory(lf), scan_directory(crlf)
    assert _edges(g1) == _edges(g2) and len(_edges(g1)) == 3
    assert [(n.id, n.start_line, n.end_line) for n in g1.nodes] == [(n.id, n.start_line, n.end_line) for n in g2.nodes]


def test_symlinked_repo_root_and_windows_style_paths(tmp_path: Path) -> None:
    import os

    real = tmp_path / "real"
    (real / "pkg").mkdir(parents=True)
    (real / "pkg" / "mod.py").write_text("def f():\n    pass\n\ndef g():\n    f()\n", encoding="utf-8")
    link = tmp_path / "link"
    try:
        os.symlink(real, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    graph = scan_directory(link)
    assert [f.path for f in graph.files] == ["pkg/mod.py"]
    for spec in ("pkg\\mod.py", str(link / "pkg" / "mod.py"), str(real / "pkg" / "mod.py")):
        impact = compute_impact(graph, changed_files=[spec], use_git=False)
        assert impact["changed_files"] == ["pkg/mod.py"], spec


def test_cli_markdown_survives_legacy_console_encoding(tmp_path: Path) -> None:
    import os
    import subprocess as sp
    import sys

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text("def a():\n    b()\n\ndef b():\n    a()\n", encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = sp.run(
        [sys.executable, "-m", "codeatlas", "export", str(repo), "--format", "markdown"],
        env=env, capture_output=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    assert "↔" in proc.stdout.decode("utf-8")
