"""Check project-wide Google Python rules that Ruff does not enforce."""

import ast
import pathlib
import unittest

import rawvault.registry

_ROOT = pathlib.Path(__file__).parents[2]
_FILESYSTEM_CALLS = frozenset(
    {
        "exists",
        "glob",
        "is_dir",
        "is_file",
        "is_symlink",
        "iterdir",
        "lstat",
        "mkdir",
        "open",
        "read_bytes",
        "read_text",
        "resolve",
        "rglob",
        "stat",
        "write_bytes",
        "write_text",
    }
)


def test_full_module_imports_and_physical_layout() -> None:
    """Check module imports, eager filesystem calls and physical layout."""
    failures: list[str] = []
    for directory in ("src", "tests", "scripts"):
        for path in sorted((_ROOT / directory).rglob("*.py")):
            tree = rawvault.registry.validate_style_imports(path)
            relative = path.relative_to(_ROOT)
            for statement in tree.body:
                if isinstance(statement, ast.Assign | ast.AnnAssign | ast.Expr):
                    failures.extend(
                        f"{relative}:{node.lineno} filesystem call on import"
                        for node in ast.walk(statement)
                        if isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr in _FILESYSTEM_CALLS
                    )
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                prefix = line[: len(line) - len(line.lstrip())]
                if len(line) > 80 or "\t" in prefix:
                    failures.append(f"{relative}:{number}")
    unittest.TestCase().assertEqual(failures, [])
