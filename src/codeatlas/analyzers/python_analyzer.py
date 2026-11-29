"""Python AST analyzer for extracting symbols, local type hints, and call relationships."""

from __future__ import annotations

import ast

from ..models import SymbolNode
from .base import ParsedFile


def _call_name(node: ast.expr) -> str | None:
    """Extract a readable callee name from an ast.Call func expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _annotation_type_name(ann: ast.expr | None) -> str | None:
    """Extract a simple class/type name from a Python type annotation expression."""
    if ann is None:
        return None
    if isinstance(ann, ast.Name):
        return None if ann.id == "None" else ann.id
    if isinstance(ann, ast.Attribute):
        return ann.attr
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        cleaned = ann.value.strip().split("[", 1)[0].split(".")[-1]
        return cleaned if cleaned.isidentifier() and cleaned != "None" else None
    if isinstance(ann, ast.Subscript):
        base = _annotation_type_name(ann.value)
        if base in {"Optional", "Annotated", "ClassVar", "Final"}:
            if isinstance(ann.slice, ast.Tuple) and ann.slice.elts:
                return _annotation_type_name(ann.slice.elts[0])
            return _annotation_type_name(ann.slice)
        return base
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _annotation_type_name(ann.left) or _annotation_type_name(ann.right)
    return None


_IMPLICIT_DECORATORS = frozenset({"staticmethod", "classmethod", "abstractmethod", "override", "overload"})


def _decorator_name(dec: ast.expr) -> str:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return ""


def _is_test_file(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lower()
    fname = norm.rsplit("/", 1)[-1]
    return (
        fname.startswith("test_")
        or fname.endswith("_test.py")
        or fname == "conftest.py"
        or "/tests/" in f"/{norm}"
        or "/test/" in f"/{norm}"
    )


# Module-level functions that frameworks and runtimes look up by name.
_ENTRYPOINT_NAMES = frozenset({
    "setup", "teardown", "main", "handler", "lambda_handler", "create_app", "application",
    "pytest_configure", "pytest_addoption", "pytest_collection_modifyitems",
})


def _implicit_ref(name: str, decorators: list[ast.expr], in_test_file: bool, module_level: bool = False) -> bool:
    """Symbols invoked by the runtime/framework rather than by a visible call."""
    if module_level and name in _ENTRYPOINT_NAMES:
        return True  # discord.py `setup(bot)`, Sphinx `setup(app)`, AWS Lambda handlers, ...
    if name.startswith("__") and name.endswith("__"):
        return True  # dunder protocol methods (__init__, __eq__, __enter__, ...)
    if in_test_file and (name.startswith("test") or name.startswith("Test")):
        return True  # collected by pytest/unittest
    # Registered or accessed implicitly: @app.route, @pytest.fixture, @property, @x.setter ...
    return any(_decorator_name(d) not in _IMPLICIT_DECORATORS for d in decorators)


def analyze_python(source: str, rel_path: str) -> ParsedFile:
    """Parse Python source code iteratively into symbols and call references."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return ParsedFile()

    in_test_file = _is_test_file(rel_path)
    symbols: list[SymbolNode] = []
    sym_by_id: dict[str, SymbolNode] = {}
    raw_calls: dict[str, list[str]] = {}
    self_calls: dict[str, list[str]] = {}
    attr_calls: dict[str, list[str]] = {}
    chain_calls: dict[str, list[str]] = {}
    module_calls: dict[str, list[tuple[str, str]]] = {}
    qualified_calls: dict[str, list[tuple[str, str]]] = {}
    refs: set[str] = set()
    self_refs: set[str] = set()
    module_refs: set[tuple[str, str]] = set()
    imports: list[str] = []
    aliases: dict[str, str] = {}
    # Local binding -> module name for `import x`, `import a.b as m`, `from pkg import mod`.
    module_names: dict[str, str] = {}
    class_bases: dict[str, list[str]] = {}
    call_funcs: set[int] = set()  # id() of ast nodes used as a call's callee (not references)
    class_stack: list[str] = []
    scope_names: list[str] = []
    func_stack: list[str] = []
    var_types_stack: list[dict[str, str]] = []

    def add_symbol(node: ast.AST, name: str, kind: str, parent: str | None) -> str:
        sym_id = f"{rel_path}::{'.'.join(scope_names)}"
        lineno = node.lineno  # type: ignore[attr-defined]
        end_lineno = node.end_lineno or lineno  # type: ignore[attr-defined]
        decorators = getattr(node, "decorator_list", [])
        existing = sym_by_id.get(sym_id)
        if existing is not None:
            # Same qualified name defined twice (@property + @x.setter, if/else variants):
            # keep one symbol spanning both definitions instead of emitting duplicate IDs.
            existing.start_line = min(existing.start_line, lineno)
            existing.end_line = max(existing.end_line, end_lineno)
            if kind != "class" and _implicit_ref(name, decorators, in_test_file, parent is None and len(scope_names) == 1):
                existing.ref_count = max(existing.ref_count, 1)
            return sym_id
        doc = ast.get_docstring(node) or ""  # type: ignore[arg-type]
        sym = SymbolNode(
            id=sym_id,
            name=name,
            kind=kind,
            file=rel_path,
            language="python",
            start_line=lineno,
            end_line=end_lineno,
            docstring=doc.splitlines()[0] if doc else "",
            parent=parent,
            ref_count=1
            if kind != "class" and _implicit_ref(name, decorators, in_test_file, parent is None and len(scope_names) == 1)
            else 0,
        )
        symbols.append(sym)
        sym_by_id[sym_id] = sym
        return sym_id

    # Stack items: (action, payload) where action 0 = enter node, 1 = exit class, 2 = exit func
    stack: list[tuple[int, ast.AST | None]] = [(0, tree)]
    while stack:
        action, node = stack.pop()
        if action == 1:
            class_stack.pop()
            scope_names.pop()
            continue
        if action == 2:
            func_stack.pop()
            scope_names.pop()
            var_types_stack.pop()
            continue

        assert node is not None
        t = type(node)
        if t is ast.Call:
            func_expr = node.func  # type: ignore[attr-defined]
            call_funcs.add(id(func_expr))
            caller = func_stack[-1] if func_stack else None
            if isinstance(func_expr, ast.Name):
                if caller:
                    raw_calls[caller].append(func_expr.id)
                else:
                    refs.add(func_expr.id)  # module-level call, e.g. `if __name__ == "__main__": main()`
            elif isinstance(func_expr, ast.Attribute):
                meth = func_expr.attr
                val = func_expr.value
                if isinstance(val, ast.Name):
                    obj = val.id
                    call_funcs.add(id(val))
                    owner = var_types_stack[-1].get(obj) if var_types_stack else None
                    if obj in {"self", "cls"} and class_stack:
                        if caller:
                            self_calls.setdefault(caller, []).append(meth)
                    elif owner or (obj[:1].isupper() and obj not in module_names):
                        if caller:
                            qualified_calls.setdefault(caller, []).append((owner or obj, meth))
                    elif obj in module_names:
                        if caller:
                            module_calls.setdefault(caller, []).append((module_names[obj], meth))
                        else:
                            module_refs.add((module_names[obj], meth))
                    elif caller:
                        attr_calls.setdefault(caller, []).append(meth)
                elif caller:
                    chain_calls.setdefault(caller, []).append(meth)
        elif t is ast.Constant:
            val = node.value  # type: ignore[attr-defined]
            if isinstance(val, str) and 1 < len(val) <= 60 and val.isidentifier():
                # getattr(self, "fire"), handlers["save"], dispatch tables, __all__ entries
                refs.add(val)
                self_refs.add(val)
            continue
        elif t is ast.Name:
            if id(node) not in call_funcs and isinstance(node.ctx, ast.Load):  # type: ignore[attr-defined]
                refs.add(node.id)  # type: ignore[attr-defined]
            continue
        elif t is ast.Attribute:
            val = node.value  # type: ignore[attr-defined]
            if id(node) not in call_funcs and isinstance(node.ctx, ast.Load):  # type: ignore[attr-defined]
                if isinstance(val, ast.Name) and val.id in module_names:
                    call_funcs.add(id(val))
                    module_refs.add((module_names[val.id], node.attr))  # type: ignore[attr-defined]
                    continue
                # Bound-method references: `self.handler`, `srv.ws_handler`, `app["srv"].on_msg`
                self_refs.add(node.attr)  # type: ignore[attr-defined]
        elif t is ast.Assign:
            if var_types_stack:
                val = node.value  # type: ignore[attr-defined]
                if isinstance(val, ast.Call):
                    ctor = _call_name(val.func)
                    if ctor and ctor[0].isupper():
                        for tgt in node.targets:  # type: ignore[attr-defined]
                            if isinstance(tgt, ast.Name):
                                var_types_stack[-1][tgt.id] = ctor
        elif t is ast.AnnAssign:
            if var_types_stack:
                tgt = node.target  # type: ignore[attr-defined]
                if isinstance(tgt, ast.Name):
                    tname = _annotation_type_name(node.annotation)  # type: ignore[attr-defined]
                    if tname:
                        var_types_stack[-1][tgt.id] = tname
        elif t is ast.Import:
            for alias in node.names:  # type: ignore[attr-defined]
                imports.append(alias.name)
                if alias.asname:
                    aliases[alias.asname] = alias.name.split(".")[-1]
                    module_names[alias.asname] = alias.name.split(".")[-1]
                else:
                    head = alias.name.split(".")[0]
                    module_names[head] = head
            continue
        elif t is ast.ImportFrom:
            mod = node.module  # type: ignore[attr-defined]
            if mod:
                imports.append(mod)
            for alias in node.names:  # type: ignore[attr-defined]
                if alias.name == "*":
                    continue
                # Importing a name uses it (or re-exports it from a package __init__).
                refs.add(alias.name)
                if not mod:
                    imports.append(alias.name)
                if alias.asname:
                    aliases[alias.asname] = alias.name
                # `from pkg import mod` may bind a submodule; lowercase names are treated as
                # potential modules so `mod.func()` resolves to pkg/mod.py.
                bound = alias.asname or alias.name
                if alias.name[:1].islower():
                    module_names.setdefault(bound, alias.name)
            continue
        elif t is ast.ClassDef:
            name = node.name  # type: ignore[attr-defined]
            scope_names.append(name)
            class_id = add_symbol(node, name, "class", class_stack[-1] if class_stack else None)
            bases = [_call_name(b) for b in node.bases]  # type: ignore[attr-defined]
            class_bases[class_id] = [b for b in bases if b]
            class_stack.append(name)
            stack.append((1, None))
        elif t is ast.FunctionDef or t is ast.AsyncFunctionDef:
            in_class_directly = bool(class_stack) and not func_stack
            kind = "method" if in_class_directly else "function"
            parent = class_stack[-1] if class_stack else None
            name = node.name  # type: ignore[attr-defined]
            scope_names.append(name)
            sym_id = add_symbol(node, name, kind, parent)
            raw_calls.setdefault(sym_id, [])
            func_stack.append(sym_id)
            vt: dict[str, str] = {}
            if class_stack:
                vt["self"] = class_stack[-1]
                vt["cls"] = class_stack[-1]
            args_obj = node.args  # type: ignore[attr-defined]
            for arg in (*args_obj.posonlyargs, *args_obj.args, *args_obj.kwonlyargs):
                tname = _annotation_type_name(arg.annotation)
                if tname:
                    vt[arg.arg] = tname
            var_types_stack.append(vt)
            stack.append((2, None))

        children = list(ast.iter_child_nodes(node))
        for child in reversed(children):
            stack.append((0, child))

    return ParsedFile(
        symbols=symbols,
        raw_calls=raw_calls,
        qualified_calls=qualified_calls,
        imports=imports,
        aliases=aliases,
        split_calls=True,
        self_calls=self_calls,
        attr_calls=attr_calls,
        chain_calls=chain_calls,
        module_calls=module_calls,
        refs=refs,
        self_refs=self_refs,
        module_refs=module_refs,
        class_bases=class_bases,
    )
