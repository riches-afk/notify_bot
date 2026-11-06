import ast
import sys
from collections.abc import Iterator
from importlib.util import resolve_name

PROJECT_LAYERS = {
    "domain": frozenset({"domain"}),
    "contracts": frozenset({"domain", "contracts"}),
    "sources": frozenset({"domain", "contracts", "sources"}),
    "processing": frozenset({"domain", "contracts", "processing"}),
    "clients": frozenset({"domain", "contracts", "clients"}),
    "infrastructure": frozenset({"domain", "contracts", "infrastructure"}),
}
STORAGE_AND_SCHEDULING = frozenset({"sqlite3", "aiosqlite", "sqlalchemy", "apscheduler"})
EXTERNAL_IO = STORAGE_AND_SCHEDULING | {
    "aiohttp", "apprise", "ftplib", "http", "httpx", "requests", "smtplib", "socket",
    "socketserver", "ssl", "urllib", "urllib3", "websocket", "websockets",
}


def imported_modules(tree: ast.AST, package: str) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        match node:
            case ast.Import(names=names):
                for name in names:
                    yield node.lineno, name.name
            case ast.ImportFrom(module=module, names=names, level=level):
                base = (
                    resolve_name("." * level + (module or ""), package)
                    if level
                    else module or ""
                )
                for name in names:
                    dependency = base if name.name == "*" else f"{base}.{name.name}"
                    yield node.lineno, dependency


def import_is_allowed(layer: str, dependency: str) -> bool:
    root, _, child = dependency.partition(".")
    if root == "relay_engine":
        return child.partition(".")[0] in PROJECT_LAYERS[layer]
    if layer in {"domain", "contracts"}:
        return (
            root in sys.stdlib_module_names and root not in EXTERNAL_IO
        ) or (layer == "domain" and root == "pydantic")
    if layer == "processing":
        return root not in EXTERNAL_IO
    if layer in {"sources", "clients"}:
        return root not in STORAGE_AND_SCHEDULING and not (
            layer == "sources" and root == "apprise"
        )
    return True


def check_imports(source: str, module: str) -> tuple[str, ...]:
    tree = ast.parse(source)
    layer = module.split(".")[1]
    if layer not in PROJECT_LAYERS:
        return ()
    package = module.rpartition(".")[0]
    return tuple(
        f"{module}:{line}: forbidden import {dependency}"
        for line, dependency in imported_modules(tree, package)
        if not import_is_allowed(layer, dependency)
    )
