"""Shared analyzer types."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..models import SymbolNode


@dataclass(slots=True)
class ParsedFile:
    """Intermediate representation produced by a language analyzer."""

    symbols: list[SymbolNode] = field(default_factory=list)
    # Maps caller symbol ID -> list of raw callee names referenced inside it.
    raw_calls: dict[str, list[str]] = field(default_factory=dict)
    # Maps caller symbol ID -> list of (receiver_class_name, method_name) pairs from type hints/constructors.
    qualified_calls: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    # Imported module/file hints to help disambiguate cross-file calls.
    imports: list[str] = field(default_factory=list)
    # Maps local alias -> original imported symbol name (e.g. "vt" -> "verify_token").
    aliases: dict[str, str] = field(default_factory=dict)
    # When True the analyzer separates call kinds below, and `raw_calls` holds only bare
    # `name()` calls. Bare calls then never resolve to methods, member calls only to methods.
    split_calls: bool = False
    # Caller ID -> method names called on self/this.
    self_calls: dict[str, list[str]] = field(default_factory=dict)
    # Caller ID -> method names called on a receiver of unknown type (`obj.save()`).
    attr_calls: dict[str, list[str]] = field(default_factory=dict)
    # Caller ID -> method names called through an attribute chain (`self.db.save()`); these
    # usually reach project objects, so a repo-unique method name is accepted as the target.
    chain_calls: dict[str, list[str]] = field(default_factory=dict)
    # Caller ID -> (module name, symbol name) for calls through an imported module (`utils.load()`).
    module_calls: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    # Caller ID -> (submodule, name) for `pkg.sub.func()` where `pkg` is an imported package.
    submodule_calls: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    # Non-call references that keep a symbol alive: module-level calls, callbacks passed by
    # name (`Thread(target=worker)`), `self.handler` bound methods, `mod.func` references.
    refs: set[str] = field(default_factory=set)
    # pytest fixtures defined here: fixture name -> type it returns (`runner` -> "CliRunner").
    fixture_types: dict[str, str] = field(default_factory=dict)
    # Caller ID -> (parameter name, method) for calls on untyped parameters (`runner.invoke()`).
    param_calls: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    # Class symbol ID -> base class names as written (`commands.Cog` -> "Cog").
    class_bases: dict[str, list[str]] = field(default_factory=dict)
    self_refs: set[str] = field(default_factory=set)
    module_refs: set[tuple[str, str]] = field(default_factory=set)
