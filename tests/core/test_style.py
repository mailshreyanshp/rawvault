"""Check project-wide Google Python rules that Ruff does not enforce."""

import pathlib
import unittest

import rawvault.registry

_ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_full_module_imports_and_physical_layout() -> None:
    """Enforce module imports, tab-free indentation, and 80 columns."""
    failures: list[str] = []
    for directory in ("src", "tests", "scripts"):
        for path in sorted((_ROOT / directory).rglob("*.py")):
            rawvault.registry.validate_style_imports(path)
            for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                prefix = line[: len(line) - len(line.lstrip())]
                if len(line) > 80 or "\t" in prefix:
                    failures.append(f"{path.relative_to(_ROOT)}:{number}")
    unittest.TestCase().assertEqual(failures, [])
