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


def _walk_own_scope(node: ast.AST):
    """Yield nodes inside a function/class body without descending into nested defs/classes/lambdas."""
    todo = list(ast.iter_child_nodes(node))
    while todo:
        cur = todo.pop()
        yield cur
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        todo.extend(ast.iter_child_nodes(cur))





def _call_return_type(func: ast.expr, return_types: dict[str, str]) -> str | None:
    """Return type of `f(...)` / `self.m(...)` when the callee is annotated in this file."""
    if isinstance(func, ast.Name):
        return return_types.get(func.id)
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in {"self", "cls"}:
        return return_types.get(func.attr)
    return None


def _inherited_attr_type(cls: str, attr: str, attr_types: dict[str, dict[str, str]], bases: dict[str, list[str]]) -> str | None:
    """Attribute type declared on the class or on a base class defined in the same file."""
    seen: set[str] = set()
    todo = [cls]
    while todo:
        c = todo.pop(0)
        if c in seen:
            continue
        seen.add(c)
        t = attr_types.get(c, {}).get(attr)
        if t:
            return t
        todo.extend(bases.get(c, []))
    return None



_DECISION_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler, ast.Assert, ast.comprehension, ast.With, ast.AsyncWith)


def cyclomatic_complexity(func: ast.AST) -> int:
    """McCabe complexity: 1 + branches (if/for/while/except/ternary/comprehension/with/assert,
    `and`/`or` operands, `match` cases). Nested functions are measured separately."""
    score = 1
    todo = list(ast.iter_child_nodes(func))
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(n, _DECISION_NODES):
            score += 1
        elif isinstance(n, ast.BoolOp):
            score += len(n.values) - 1
        elif hasattr(ast, "match_case") and isinstance(n, ast.match_case):
            score += 1
        todo.extend(ast.iter_child_nodes(n))
    return score


_SKIP_RETURN_TYPES = frozenset(
    {"Any", "object", "bool", "int", "str", "float", "bytes", "dict", "list", "tuple", "set", "Self"}
)
_FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)


class _Prepass:
    """One walk over the module collecting what the main pass needs up front:
    return types, per-function local variables, class attribute types and pytest fixtures.
    (Replaces several separate tree walks; matters on 3,000-file repos.)"""

    def __init__(self, tree: ast.Module) -> None:
        self.return_types: dict[str, str] = {}
        self.locals: dict[int, set[str]] = {}
        self.attr_types: dict[str, dict[str, str]] = {}
        self.fixtures: dict[str, str] = {}
        nested: dict[int, set[str]] = {}
        first_ctor: dict[int, str] = {}
        # stack items: (node, owning function node or None, owning class name or None,
        #               param annotations of the owning method when it is directly in a class)
        stack: list[tuple[ast.AST, ast.AST | None, str | None, dict[str, str] | None]] = [(tree, None, None, None)]
        while stack:
            node, func, cls, mparams = stack.pop()
            if isinstance(node, _FUNC_TYPES):
                if node.returns is not None:
                    t = _annotation_type_name(node.returns)
                    if t and t not in _SKIP_RETURN_TYPES:
                        self.return_types.setdefault(node.name, t)
                if func is not None:
                    nested.setdefault(id(func), set()).add(node.name)
                args = node.args
                names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
                if args.vararg:
                    names.add(args.vararg.arg)
                if args.kwarg:
                    names.add(args.kwarg.arg)
                self.locals[id(node)] = names
                params = None
                if cls is not None and func is None:
                    params = {
                        a.arg: t
                        for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)
                        if (t := _annotation_type_name(a.annotation))
                    }
                if func is None and cls is None:
                    decos = node.decorator_list
                    if any(_decorator_name(d) == "fixture" for d in decos):
                        rt = _annotation_type_name(node.returns) if node.returns is not None else None
                        if rt and rt not in {"Iterator", "Generator", "Iterable", "AsyncIterator", "AsyncGenerator"}:
                            self.fixtures[node.name] = rt
                        else:
                            self.fixtures[node.name] = ""  # filled from the first `return Ctor()` below
                for child in node.body:
                    stack.append((child, node, cls if func is None else None, params))
                continue
            if isinstance(node, ast.ClassDef):
                types = self.attr_types.setdefault(node.name, {})
                for stmt in node.body:
                    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                        t = _annotation_type_name(stmt.annotation)
                        if t:
                            types[stmt.target.id] = t
                    elif isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
                        ctor = _call_name(stmt.value.func)
                        if ctor and ctor[:1].isupper():
                            for tgt in stmt.targets:
                                if isinstance(tgt, ast.Name):
                                    types.setdefault(tgt.id, ctor)
                for child in node.body:
                    stack.append((child, None, node.name, None))
                continue
            if isinstance(node, ast.Lambda):
                continue
            if func is not None:
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    self.locals[id(func)].add(node.id)
                elif isinstance(node, (ast.Return, ast.Yield)) and isinstance(node.value, ast.Call):
                    ctor = _call_name(node.value.func)
                    if ctor and ctor[:1].isupper():
                        first_ctor.setdefault(id(func), ctor)
                        if getattr(func, "name", None) in self.fixtures and not self.fixtures[func.name]:
                            self.fixtures[func.name] = ctor  # type: ignore[attr-defined]
                elif mparams is not None and isinstance(node, (ast.Assign, ast.AnnAssign)):
                    target = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else getattr(node, "target", None)
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                        t = _annotation_type_name(node.annotation) if isinstance(node, ast.AnnAssign) else None
                        value = node.value
                        if not t and isinstance(value, ast.Call):
                            ctor = _call_name(value.func)
                            t = ctor if ctor and ctor[:1].isupper() else None
                        if not t and isinstance(value, ast.Name):
                            t = mparams.get(value.id)
                        if t and cls is not None:
                            self.attr_types.setdefault(cls, {}).setdefault(target.attr, t)
            for child in ast.iter_child_nodes(node):
                stack.append((child, func, cls, mparams))
        for fid, names in nested.items():
            if fid in self.locals:
                self.locals[fid] -= names  # nested helpers stay resolvable as functions
        self.fixtures = {k: v for k, v in self.fixtures.items() if v}


def analyze_python(source: str, rel_path: str) -> ParsedFile:
    """Parse Python source code iteratively into symbols and call references."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return ParsedFile()

    in_test_file = _is_test_file(rel_path)
    pre = _Prepass(tree)
    return_types = pre.return_types
    class_attr_types: dict[str, dict[str, str]] = pre.attr_types  # class name -> attr -> type
    class_base_names: dict[str, list[str]] = {}
    local_vars_stack: list[set[str]] = []
    params_stack: list[set[str]] = []
    fixture_types: dict[str, str] = dict(pre.fixtures)
    param_calls: dict[str, list[tuple[str, str]]] = {}
    symbols: list[SymbolNode] = []
    sym_by_id: dict[str, SymbolNode] = {}
    raw_calls: dict[str, list[str]] = {}
    self_calls: dict[str, list[str]] = {}
    attr_calls: dict[str, list[str]] = {}
    chain_calls: dict[str, list[str]] = {}
    module_calls: dict[str, list[tuple[str, str]]] = {}
    submodule_calls: dict[str, list[tuple[str, str]]] = {}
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
            local_vars_stack.pop()
            params_stack.pop()
            continue

        assert node is not None
        t = type(node)
        if t is ast.Call:
            func_expr = node.func  # type: ignore[attr-defined]
            call_funcs.add(id(func_expr))
            caller = func_stack[-1] if func_stack else None
            if isinstance(func_expr, ast.Name):
                if caller and local_vars_stack and func_expr.id in local_vars_stack[-1]:
                    pass  # calling a parameter / local variable, not a same-named function
                elif caller:
                    raw_calls[caller].append(func_expr.id)
                else:
                    refs.add(func_expr.id)  # module-level call, e.g. `if __name__ == "__main__": main()`
            elif isinstance(func_expr, ast.Attribute):
                meth = func_expr.attr
                val = func_expr.value
                if (
                    isinstance(val, ast.Call)
                    and isinstance(val.func, ast.Name)
                    and val.func.id == "super"
                    and class_stack
                ):
                    call_funcs.add(id(val.func))
                    bases = [b for b in class_base_names.get(class_stack[-1], []) if b not in {"object", "Generic", "ABC"}]
                    if caller and bases:
                        qualified_calls.setdefault(caller, []).append((bases[0], meth))
                elif (
                    isinstance(val, ast.Attribute)
                    and isinstance(val.value, ast.Name)
                    and val.value.id in module_names
                    and val.value.id not in {"self", "cls"}
                    and not (var_types_stack and val.value.id in var_types_stack[-1])
                ):
                    # `flask.json.dumps(...)`: a function in submodule `json` of package `flask`.
                    call_funcs.add(id(val.value))
                    if caller:
                        submodule_calls.setdefault(caller, []).append((val.attr, meth))
                elif (
                    isinstance(val, ast.Call)
                    and (ret_t := _call_return_type(val.func, return_types))
                ):
                    # `self.get_signing_serializer(app).dumps(...)` with `-> URLSafeTimedSerializer`
                    if caller:
                        qualified_calls.setdefault(caller, []).append((ret_t, meth))
                elif (
                    isinstance(val, ast.Attribute)
                    and isinstance(val.value, ast.Name)
                    and val.value.id in {"self", "cls"}
                    and class_stack
                    and (attr_t := _inherited_attr_type(class_stack[-1], val.attr, class_attr_types, class_base_names))
                ):
                    call_funcs.add(id(val.value))
                    if caller:
                        qualified_calls.setdefault(caller, []).append((attr_t, meth))
                elif isinstance(val, ast.Name):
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
                        if params_stack and obj in params_stack[-1]:
                            param_calls.setdefault(caller, []).append((obj, meth))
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
                    inferred = ctor if ctor and ctor[0].isupper() else return_types.get(ctor or "")
                    if inferred:
                        for tgt in node.targets:  # type: ignore[attr-defined]
                            if isinstance(tgt, ast.Name):
                                var_types_stack[-1][tgt.id] = inferred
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
            class_base_names[name] = class_bases[class_id]
            class_stack.append(name)
            stack.append((1, None))
        elif t is ast.FunctionDef or t is ast.AsyncFunctionDef:
            # Decorators and default values run in the enclosing scope when the `def` executes:
            # `@click.option(...)` above a nested test function is a call made by the test.
            # They are pushed below the exit marker so they are visited after this scope closes.
            args_obj = node.args  # type: ignore[attr-defined]
            outer_exprs = [*node.decorator_list, *args_obj.defaults, *[d for d in args_obj.kw_defaults if d]]  # type: ignore[attr-defined]
            for expr in reversed(outer_exprs):
                stack.append((0, expr))
            in_class_directly = bool(class_stack) and not func_stack
            kind = "method" if in_class_directly else "function"
            parent = class_stack[-1] if class_stack else None
            name = node.name  # type: ignore[attr-defined]
            scope_names.append(name)
            sym_id = add_symbol(node, name, kind, parent)
            sym_by_id[sym_id].complexity = max(sym_by_id[sym_id].complexity, cyclomatic_complexity(node))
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
            local_vars_stack.append(pre.locals.get(id(node), set()))
            params_stack.append({
                a.arg for a in (*args_obj.posonlyargs, *args_obj.args, *args_obj.kwonlyargs)
                if a.annotation is None and a.arg not in {"self", "cls"}
            })
            stack.append((2, None))
            for child in reversed(node.body):  # type: ignore[attr-defined]
                stack.append((0, child))
            continue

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
        submodule_calls=submodule_calls,
        fixture_types=fixture_types,
        param_calls=param_calls,
        refs=refs,
        self_refs=self_refs,
        module_refs=module_refs,
        class_bases=class_bases,
    )
