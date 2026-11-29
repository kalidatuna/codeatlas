"""Call-resolution rules added in 0.8.0, each tied to a pattern measured on Flask/Click."""

from __future__ import annotations

from pathlib import Path

from codeatlas.scanner import scan_directory


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, code in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
    return root


def _edges(root: Path) -> set[tuple[str, str]]:
    return {(e.source, e.target) for e in scan_directory(root).edges}


def test_super_call_resolves_to_base_method(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {"m.py": (
        "class Base:\n    def __init__(self):\n        pass\n\n"
        "class Child(Base):\n    def __init__(self):\n        super().__init__()\n"
    )}))
    assert ("m.py::Child.__init__", "m.py::Base.__init__") in edges


def test_self_attribute_type_from_constructor_annotation_and_param(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {"m.py": (
        "class Serializer:\n    def tag(self, v):\n        return v\n\n"
        "class Other:\n    def tag(self, v):\n        return v\n\n"
        "class Base:\n    def __init__(self, serializer: Serializer):\n        self.serializer = serializer\n\n"
        "class Child(Base):\n    def to_json(self, v):\n        return self.serializer.tag(v)\n\n"
        "class Holder:\n    other: Other\n    def run(self):\n        return self.other.tag(1)\n"
    )}))
    assert ("m.py::Child.to_json", "m.py::Serializer.tag") in edges  # inherited attribute type
    assert ("m.py::Child.to_json", "m.py::Other.tag") not in edges
    assert ("m.py::Holder.run", "m.py::Other.tag") in edges  # class-level annotation


def test_return_annotation_types_a_local_and_external_types_add_no_edge(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {"m.py": (
        "from itsdangerous import URLSafeSerializer\n\n"
        "class Mine:\n    def dumps(self, v):\n        return v\n\n"
        "class Session:\n"
        "    def get_serializer(self) -> URLSafeSerializer:\n        return URLSafeSerializer('k')\n"
        "    def make(self) -> Mine:\n        return Mine()\n"
        "    def save(self, v):\n        s = self.get_serializer()\n        return s.dumps(v)\n"
        "    def save2(self, v):\n        return self.make().dumps(v)\n"
    )}))
    assert ("m.py::Session.save", "m.py::Mine.dumps") not in edges  # library serializer
    assert ("m.py::Session.save2", "m.py::Mine.dumps") in edges


def test_calling_a_parameter_is_not_a_call_to_a_same_named_function(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {"m.py": (
        "def load(f):\n    return f\n\n"
        "def from_file(path, load):\n    return load(path)\n\n"
        "def use():\n    return load(1)\n"
    )}))
    assert ("m.py::from_file", "m.py::load") not in edges
    assert ("m.py::use", "m.py::load") in edges


def test_self_call_reaches_subclass_overrides_without_fake_cycles(tmp_path: Path) -> None:
    root = _write(tmp_path, {"m.py": (
        "class App:\n"
        "    def run(self):\n        return self.create_env()\n"
        "    def create_env(self):\n        return 1\n\n"
        "class Flask(App):\n"
        "    def create_env(self):\n        return super().create_env()\n"
    )})
    graph = scan_directory(root)
    edges = {(e.source, e.target) for e in graph.edges}
    assert ("m.py::App.run", "m.py::App.create_env") in edges
    assert ("m.py::App.run", "m.py::Flask.create_env") in edges  # virtual dispatch
    assert not graph.cycles


def test_untyped_receiver_resolves_to_class_family_with_overrides(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {"tag.py": (
        "class JSONTag:\n    def check(self, v):\n        return False\n\n"
        "class TagDict(JSONTag):\n    def check(self, v):\n        return True\n\n"
        "class TagTuple(JSONTag):\n    def check(self, v):\n        return True\n\n"
        "def pick(tags, v):\n    for tag in tags:\n        if tag.check(v):\n            return tag\n"
    )}))
    for cls in ("JSONTag", "TagDict", "TagTuple"):
        assert ("tag.py::pick", f"tag.py::{cls}.check") in edges


def test_pytest_fixture_types_and_decorators_run_in_enclosing_scope(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {
        "pkg/__init__.py": "from .decorators import option\nfrom .testing import CliRunner\n",
        "pkg/decorators.py": "def option(name):\n    def deco(f):\n        return f\n    return deco\n",
        "pkg/testing.py": "class CliRunner:\n    def invoke(self, cli, args):\n        return cli\n",
        "tests/conftest.py": "import pytest\nfrom pkg import CliRunner\n\n@pytest.fixture\ndef runner():\n    return CliRunner()\n",
        "tests/test_cli.py": (
            "import pkg\n\n"
            "def test_it(runner):\n"
            "    @pkg.option('--name')\n"
            "    def cli(name):\n        pass\n"
            "    runner.invoke(cli, [])\n"
        ),
    }))
    assert ("tests/test_cli.py::test_it", "pkg/testing.py::CliRunner.invoke") in edges
    assert ("tests/test_cli.py::test_it", "pkg/decorators.py::option") in edges
    assert ("tests/test_cli.py::test_it.cli", "pkg/decorators.py::option") not in edges


def test_submodule_function_and_imported_object_calls(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {
        "flask/__init__.py": "",
        "flask/json/__init__.py": "def dumps(v):\n    return v\n",
        "flask/provider.py": "class JSONProvider:\n    def dumps(self, v):\n        return v\n",
        "flask/app.py": "class Flask:\n    def url_for(self, e):\n        return e\n",
        "flask/globals.py": "current_app = None\n",
        "flask/helpers.py": (
            "from .globals import current_app\n\n"
            "def url_for(endpoint):\n    return current_app.url_for(endpoint)\n"
        ),
        "tests/test_json.py": "import flask\n\ndef test_dumps():\n    return flask.json.dumps(1)\n",
    }))
    assert ("tests/test_json.py::test_dumps", "flask/json/__init__.py::dumps") in edges
    assert ("tests/test_json.py::test_dumps", "flask/provider.py::JSONProvider.dumps") not in edges
    assert ("flask/helpers.py::url_for", "flask/app.py::Flask.url_for") in edges


def test_untyped_receiver_unique_method_ignores_test_fakes(tmp_path: Path) -> None:
    edges = _edges(_write(tmp_path, {
        "app.py": "class Flask:\n    def app_context(self):\n        return 1\n",
        "client.py": "def call(session, app):\n    session.post('/x')\n    return app.app_context()\n",
        "tests/fakes.py": "class FakeSession:\n    def post(self, url):\n        return url\n",
    }))
    assert ("client.py::call", "app.py::Flask.app_context") in edges
    assert ("client.py::call", "tests/fakes.py::FakeSession.post") not in edges


def test_setup_writes_and_merges_agent_configs(tmp_path: Path) -> None:
    import json

    from codeatlas.cli import main

    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    assert main(["setup", "--path", str(tmp_path)]) == 0
    claude = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    assert set(claude["mcpServers"]) == {"other", "codeatlas"}
    assert "mcp" in claude["mcpServers"]["codeatlas"]["args"]
    vscode = json.loads((tmp_path / ".vscode/mcp.json").read_text(encoding="utf-8"))
    assert vscode["servers"]["codeatlas"]["type"] == "stdio"
    assert (tmp_path / ".cursor/mcp.json").is_file()
    assert main(["setup", "claude", "--path", str(tmp_path)]) == 0  # idempotent
    (tmp_path / ".cursor/mcp.json").write_text("{broken", encoding="utf-8")
    assert main(["setup", "cursor", "--path", str(tmp_path)]) == 1
    assert main(["setup", "emacs", "--path", str(tmp_path)]) == 2


def test_complexity_bridges_test_gaps_and_pytest_ids(tmp_path: Path) -> None:
    from codeatlas.analysis import bridge_symbols, compute_impact, pytest_node_ids, untested_hotspots

    root = _write(tmp_path, {
        "app.py": (
            "def branchy(x):\n"
            "    if x and x > 1 or x < -1:\n        return 1\n"
            "    for i in range(x):\n        if i:\n            pass\n"
            "    return 0\n\n"
            "def a():\n    return hub()\n\ndef b():\n    return hub()\n\n"
            "def hub():\n    return leaf()\n\ndef leaf():\n    return 1\n\n"
            "def used():\n    return 1\n\n"
            + "".join(f"def u{i}():\n    return used()\n\n" for i in range(6))
        ),
        "tests/test_app.py": "from app import a, branchy\n\nclass TestA:\n    def test_a(self):\n        a()\n\ndef test_b():\n    branchy(2)\n",
    })
    graph = scan_directory(root)
    nodes = {n.name: n for n in graph.nodes}
    assert nodes["branchy"].complexity == 6 and nodes["leaf"].complexity == 1
    assert bridge_symbols(graph)[0]["name"] == "hub"
    assert [g["name"] for g in untested_hotspots(graph)] == ["used"]
    impact = compute_impact(graph, symbol_queries=["leaf"], use_git=False)
    assert pytest_node_ids(impact, graph) == ["tests/test_app.py::TestA::test_a"]


def test_dot_and_graphml_exports_are_well_formed(tmp_path: Path) -> None:
    import xml.dom.minidom

    root = _write(tmp_path, {"m.py": 'def a():\n    return b()\n\ndef b():\n    return "<&>"\n'})
    graph = scan_directory(root)
    dot = graph.to_dot()
    assert dot.startswith("digraph") and '"m.py::a" -> "m.py::b"' in dot
    doc = xml.dom.minidom.parseString(graph.to_graphml())
    assert len(doc.getElementsByTagName("node")) == 2 and len(doc.getElementsByTagName("edge")) == 1


def test_parse_cache_returns_fresh_symbols(tmp_path: Path) -> None:
    root = _write(tmp_path, {"m.py": "def a():\n    return b()\n\ndef b():\n    return 1\n"})
    g1 = scan_directory(root)
    g2 = scan_directory(root)
    assert [(n.id, n.fan_in, n.ref_count) for n in g1.nodes] == [(n.id, n.fan_in, n.ref_count) for n in g2.nodes]
    (root / "m.py").write_text("def a():\n    return 1\n\ndef b():\n    return a()\n", encoding="utf-8")
    import os
    import time as _t

    os.utime(root / "m.py", (_t.time() + 10, _t.time() + 10))
    g3 = scan_directory(root)
    assert {(e.source, e.target) for e in g3.edges} == {("m.py::b", "m.py::a")}
