"""PEP 585 / PEP 604 unpostponed annotation detection helpers for architecture tests."""

from __future__ import annotations

import ast


BUILTIN_PEP585 = frozenset({"list", "dict", "tuple", "set", "frozenset", "type"})
STDLIB_PEP585: dict[str, frozenset[str]] = {
    "collections": frozenset({"deque", "defaultdict", "OrderedDict", "Counter", "ChainMap", "UserDict", "UserList", "UserString"}),
    "collections.abc": frozenset({
        "Awaitable", "Coroutine", "AsyncIterable", "AsyncIterator", "AsyncGenerator", "Hashable",
        "Iterable", "Iterator", "Generator", "Reversible", "Sized", "Container", "Collection",
        "Set", "MutableSet", "Mapping", "MutableMapping", "MappingView", "KeysView", "ItemsView",
        "ValuesView", "Sequence", "MutableSequence", "Callable", "ByteString", "Buffer",
    }),
    "contextlib": frozenset({"AbstractContextManager", "AbstractAsyncContextManager"}),
    "os": frozenset({"PathLike"}),
    "queue": frozenset({"Queue", "LifoQueue", "PriorityQueue", "SimpleQueue"}),
    "re": frozenset({"Pattern", "Match"}),
    "weakref": frozenset({"WeakSet", "WeakKeyDictionary", "WeakValueDictionary", "ReferenceType"}),
}


def collect_pep585_aliases(tree: ast.Module) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    mod_aliases: dict[str, str] = {mod: mod for mod in ("collections", "contextlib", "os", "queue", "re", "weakref")}
    sym_aliases: dict[str, tuple[str, str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                mod_aliases[local] = alias.name if alias.asname else alias.name.split(".", 1)[0]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                if node.module == "collections" and alias.name == "abc":
                    mod_aliases[local] = "collections.abc"
                else:
                    sym_aliases[local] = (node.module, alias.name)
    return mod_aliases, sym_aliases


def is_pep585_subscript(
    expr: ast.Subscript,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, tuple[str, str]],
) -> bool:
    val = expr.value
    if isinstance(val, ast.Name):
        if val.id in sym_aliases:
            mod, sym = sym_aliases[val.id]
            return sym in STDLIB_PEP585.get(mod, ())
        return val.id in BUILTIN_PEP585
    parts: list[str] = []
    cur: ast.AST = val
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name) or not parts:
        return False
    base = mod_aliases.get(cur.id, cur.id)
    dotted = ".".join([base, *reversed(parts)])
    mod, _, sym = dotted.rpartition(".")
    return sym in STDLIB_PEP585.get(mod, ())
