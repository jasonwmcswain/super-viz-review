#!/usr/bin/env python3
"""AST import gate verifying zero non-stdlib imports in src/vizreview."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ALLOWED_LOCAL_ROOTS = frozenset({"vizreview"})


def check_directory(root: Path) -> list[str]:
    """Return a list of violation descriptions for non-stdlib imports under root."""
    stdlib = sys.stdlib_module_names
    violations: list[str] = []

    if not root.exists():
        return [f"Path does not exist: {root}"]

    for py_file in sorted(root.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top not in stdlib and top not in ALLOWED_LOCAL_ROOTS:
                        violations.append(
                            f"{py_file}:{node.lineno}: disallowed import '{alias.name}'"
                        )
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0 or node.module is None:
                    continue
                top = node.module.split(".", 1)[0]
                if top not in stdlib and top not in ALLOWED_LOCAL_ROOTS:
                    violations.append(
                        f"{py_file}:{node.lineno}: disallowed import from '{node.module}'"
                    )

    return violations


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    target = Path(args[0]) if args else Path("src/vizreview")
    violations = check_directory(target)
    if violations:
        for item in violations:
            print(item, file=sys.stderr)
        return 1
    print(f"stdlib-only check passed: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
