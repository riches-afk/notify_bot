import ast
import sys
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

PROJECT_LAYERS = {
    "domain": frozenset({"domain"}),
    "contracts": frozenset({"domain", "contracts"}),
    "sources": frozenset({"domain", "contracts", "sources"}),
    "processing": frozenset({"domain", "contracts", "processing"}),
    "clients": frozenset({"domain", "contracts", "clients"}),
    "infrastructure": frozenset({"domain", "contracts", "infrastructure"}),
    "application": frozenset(
        {
            "application",
            "domain",
            "contracts",
            "sources",
            "processing",
            "clients",
            "infrastructure",
        }
    ),
    "bootstrap": frozenset({"application"}),
    "cli": frozenset({"cli", "application", "bootstrap", "domain"}),
}
CLI_MODULE_LAYERS = {
    "cli": "cli", "cli_arguments": "cli", "cli_operations": "cli", "cli_matrix": "cli",
    "cli_matrix_identity": "cli",
    "cli_ctrl": "cli", "cli_ctrl_child": "cli",
}
STORAGE_AND_SCHEDULING = frozenset({"sqlite3", "aiosqlite", "sqlalchemy", "apscheduler", "peewee"})
EXTERNAL_IO = STORAGE_AND_SCHEDULING | {
    "aiohttp",
    "aiohttp_socks",
    "apprise",
    "ftplib",
    "http",
    "httpcore",
    "httpx",
    "python_socks",
    "requests",
    "smtplib",
    "socket",
    "socketserver",
    "ssl",
    "urllib",
    "urllib3",
    "websocket",
    "websockets",
}


def imported_modules(tree: ast.AST, package: str) -> Iterator[tuple[int, str]]:
    for node in ast.walk(tree):
        match node:
            case ast.Import(names=names):
                for name in names:
                    yield node.lineno, name.name
            case ast.ImportFrom(module=module, names=names, level=level):
                base = (
                    resolve_name("." * level + (module or ""), package) if level else module or ""
                )
                for name in names:
                    dependency = base if name.name == "*" else f"{base}.{name.name}"
                    yield node.lineno, dependency


def import_is_allowed(layer: str, dependency: str) -> bool:
    root, _, child = dependency.partition(".")
    if root in {"nio", "vodozemac", "prompt_toolkit", "openai"}:
        return layer == "infrastructure"
    if root == "relay_engine":
        dependency_layer = child.partition(".")[0]
        return CLI_MODULE_LAYERS.get(dependency_layer, dependency_layer) in PROJECT_LAYERS[layer]
    if layer in {"application", "bootstrap", "cli"}:
        return root in sys.stdlib_module_names and root not in EXTERNAL_IO
    if layer in {"domain", "contracts"}:
        return (root in sys.stdlib_module_names and root not in EXTERNAL_IO) or (
            layer == "domain" and root == "pydantic"
        )
    if layer == "processing":
        return root not in EXTERNAL_IO
    if layer in {"sources", "clients"}:
        return root not in STORAGE_AND_SCHEDULING and not (layer == "sources" and root == "apprise")
    return True


def check_imports(source: str, module: str) -> tuple[str, ...]:
    tree = ast.parse(source)
    parts = module.split(".")
    if len(parts) < 2 or parts[0] != "relay_engine":
        return ()
    layer = CLI_MODULE_LAYERS.get(parts[1], parts[1])
    if layer not in PROJECT_LAYERS:
        return ()
    package = module.rpartition(".")[0]
    violations = tuple(
        f"{module}:{line}: forbidden import {dependency}"
        for line, dependency in imported_modules(tree, package)
        if not import_is_allowed(layer, dependency)
    )
    if layer not in {"bootstrap", "cli"}:
        return violations
    business_loops = tuple(
        f"{module}:{node.lineno}: loop in composition module"
        for node in ast.walk(tree)
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While))
    )
    return violations + business_loops


def scan_tree(root: Path) -> tuple[str, ...]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        relative_path = path.relative_to(root).with_suffix("")
        if relative_path.parts[0] != "relay_engine":
            continue
        module = ".".join(relative_path.parts)
        violations.extend(check_imports(path.read_text(encoding="utf-8"), module))
    return tuple(violations)
