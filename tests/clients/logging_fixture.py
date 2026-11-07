import ast
import logging
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from functools import cache
from importlib.util import find_spec
from io import StringIO
from pathlib import Path


@cache
def transport_loggers() -> tuple[str, ...]:
    names: set[str] = set()
    for package in ("requests", "urllib3", "requests_oauthlib", "oauthlib"):
        spec = find_spec(package)
        assert spec is not None and spec.origin is not None
        root = Path(spec.origin).parent
        for path in root.rglob("*.py"):
            module = ".".join((package, *path.relative_to(root).with_suffix("").parts))
            module = module.removesuffix(".__init__")
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not (
                    isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "getLogger" and node.args
                ):
                    continue
                argument = node.args[0]
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    names.add(argument.value)
                elif isinstance(argument, ast.Name) and argument.id == "__name__":
                    names.add(module)
                else:
                    raise AssertionError("unexpected transport logger declaration")
    return tuple(sorted(names))


@contextmanager
def capture_debug() -> Iterator[StringIO]:
    stream = StringIO()
    with ExitStack() as cleanup:
        for name in ("", "apprise", "relay_sdk_test", *transport_loggers()):
            logger = logging.getLogger(name)
            cleanup.callback(logger.setLevel, logger.level)
            logger.setLevel(logging.DEBUG)
            handler = logging.StreamHandler(stream)
            handler.setLevel(logging.DEBUG)
            logger.addHandler(handler)
            cleanup.callback(logger.removeHandler, handler)
        yield stream
