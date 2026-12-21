"""Pair declarative feeds with local adapters and validate their ASTs."""

import ast
import importlib
import pathlib
import sys
from typing import cast

import rawvault.config
import rawvault.contracts

_FEED_PACKAGE = "rawvault.feeds"
_FROM_MODULES = frozenset({"typing", "typing_extensions", "collections.abc"})
_ADAPTER_MODULES = _FROM_MODULES | frozenset(
    {
        "collections",
        "csv",
        "dataclasses",
        "datetime",
        "decimal",
        "functools",
        "html",
        "html.parser",
        "io",
        "itertools",
        "json",
        "math",
        "pathlib",
        "rawvault.config",
        "rawvault.contracts",
        "rawvault.discovery",
        "re",
        "string",
        "zipfile",
    }
)
_FORBIDDEN_NAMES = frozenset(
    {
        "breakpoint",
        "compile",
        "delattr",
        "eval",
        "exec",
        "getattr",
        "globals",
        "input",
        "locals",
        "open",
        "setattr",
        "vars",
    }
)
_FORBIDDEN_ATTRIBUTES = frozenset(
    {
        "chmod",
        "extract",
        "extractall",
        "home",
        "mkdir",
        "remove",
        "rename",
        "read_bytes",
        "read_text",
        "rmdir",
        "system",
        "touch",
        "unlink",
        "write",
        "write_bytes",
        "write_text",
        "writestr",
    }
)


class RegistryError(ValueError):
    """Describe an adapter policy violation or broken feed pairing."""


def validate_style_imports(path: pathlib.Path) -> ast.Module:
    """Parse a Python file and enforce full-module imports."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
    except (OSError, SyntaxError, UnicodeError):
        raise RegistryError(f"Could not parse {path.name}") from None
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (
            node.level
            or node.module not in _FROM_MODULES
            or any(item.name == "*" for item in node.names)
        ):
            raise _violation(path, node, "use a full-module import")
    return tree


def validate_adapter(path: pathlib.Path) -> None:
    """Reject unsupported modules and direct unsafe operations before import."""
    tree = validate_style_imports(path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in _ADAPTER_MODULES:
                    raise _violation(
                        path, node, "adapter import outside policy"
                    )
        if isinstance(node, ast.Name) and (
            node.id in _FORBIDDEN_NAMES or node.id.startswith("__")
        ):
            raise _violation(path, node, "adapter name outside policy")
        if isinstance(node, ast.Attribute) and (
            node.attr in _FORBIDDEN_ATTRIBUTES or node.attr.startswith("__")
        ):
            raise _violation(path, node, "adapter attribute outside policy")


def discover(root: pathlib.Path) -> dict[str, rawvault.config.FeedConfig]:
    """Return feed declarations after checking every adapter pairing."""
    feeds = rawvault.config.load_feeds(root)
    paths = {
        path.stem: path
        for path in (root / "src/rawvault/feeds").glob("*.py")
        if not path.name.startswith("_")
    }
    unmatched = feeds.keys() ^ paths.keys()
    if unmatched:
        raise RegistryError(
            f"Unpaired feed IDs: {', '.join(sorted(unmatched))}"
        )
    for path in paths.values():
        if path.is_symlink() or not path.is_file():
            raise RegistryError(
                f"Feed adapter must be a regular file: {path.name}"
            )
        validate_adapter(path)
    return feeds


def load(
    root: pathlib.Path, feed_id: str
) -> tuple[rawvault.config.FeedConfig, rawvault.contracts.FeedAdapter]:
    """Import the single vetted adapter for a feed."""
    feeds = discover(root)
    if feed_id not in feeds:
        raise RegistryError("Unknown feed ID")
    path = (root / "src/rawvault/feeds" / f"{feed_id}.py").resolve()
    module_name = f"{_FEED_PACKAGE}.{feed_id}"
    package = importlib.import_module(_FEED_PACKAGE)
    package_paths = cast(list[str], package.__path__)
    package_paths.insert(0, str(path.parent))
    try:
        cached = sys.modules.get(module_name)
        if cached is not None:
            _verify_import_path(cached.__file__, path)
        module = importlib.import_module(module_name)
        _verify_import_path(module.__file__, path)
    finally:
        package_paths.pop(0)
    adapter = getattr(module, "ADAPTER", None)
    for name in ("discover", "resolve", "post_check"):
        if not callable(getattr(adapter, name, None)):
            raise RegistryError(f"Missing ADAPTER.{name} in {path.name}")
    return feeds[feed_id], cast(rawvault.contracts.FeedAdapter, adapter)


def _verify_import_path(actual: str | None, expected: pathlib.Path) -> None:
    if actual is None or pathlib.Path(actual).resolve() != expected:
        raise RegistryError(f"Adapter import path mismatch: {expected.name}")


def _violation(
    path: pathlib.Path, node: ast.stmt | ast.expr, message: str
) -> RegistryError:
    return RegistryError(f"{path.name}:{node.lineno}: {message}")
