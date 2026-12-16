"""Mechanical architecture, import boundary, and suppression guardrails.

Every failure prints an actionable fix instruction so agents and humans resolve drift directly.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
APP_DIR = ROOT / "backend" / "app"
FRONTEND_SRC = ROOT / "frontend" / "src"

SUPPRESSION_RE = re.compile(
    r"(#\s*(?:noqa|type:\s*ignore)\b|//\s*(?:eslint-disable|@ts-ignore|@ts-nocheck)\b|/\*\s*eslint-disable)"
)


def _iter_python_imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            mod = node.module or ""
            found.append((node.lineno, f"{prefix}{mod}"))
    return found


def test_backend_module_boundaries() -> None:
    violations: list[str] = []

    for py_file in sorted(APP_DIR.rglob("*.py")):
        rel = py_file.relative_to(APP_DIR)
        parts = rel.parts
        imports = _iter_python_imports(py_file)

        if parts[0] == "models":
            for lineno, mod in imports:
                if any(bad in mod for bad in ("services", "routers", "fastapi")):
                    violations.append(
                        f"{py_file.relative_to(ROOT)}:{lineno} imports '{mod}'. "
                        "Fix: models must stay pure ORM definitions without service/router imports."
                    )
        elif parts[0] == "services":
            for lineno, mod in imports:
                if any(bad in mod for bad in ("routers", "fastapi")):
                    violations.append(
                        f"{py_file.relative_to(ROOT)}:{lineno} imports '{mod}'. "
                        "Fix: keep FastAPI HTTP concerns in app/routers/ and raise domain errors in app/services/."
                    )
        elif parts[0] == "routers":
            for lineno, mod in imports:
                if ".models" in mod or mod.startswith("app.models"):
                    violations.append(
                        f"{py_file.relative_to(ROOT)}:{lineno} imports '{mod}'. "
                        "Fix: routers must delegate queries and mutations to app/services/ instead of importing ORM models."
                    )

    assert violations == [], "Backend module boundary violations:\n" + "\n".join(
        violations
    )


def test_no_unapproved_lint_or_type_suppressions() -> None:
    violations: list[str] = []

    scan_files = list(APP_DIR.rglob("*.py")) + [
        p
        for p in FRONTEND_SRC.rglob("*")
        if p.suffix in {".ts", ".svelte", ".js"} and p.name != "schema.ts"
    ]

    for path in sorted(scan_files):
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if SUPPRESSION_RE.search(line) and "APPROVED:" not in line:
                violations.append(
                    f"{path.relative_to(ROOT)}:{lineno}: unapproved suppression -> {line.strip()}\n"
                    "  Fix: remove the suppression and fix the underlying issue, or add an explicit 'APPROVED: <reason>' comment."
                )

    assert violations == [], "Unapproved suppressions found:\n" + "\n".join(violations)


def test_routes_do_not_use_inline_style_attributes() -> None:
    violations: list[str] = []
    routes_dir = FRONTEND_SRC / "routes"
    style_re = re.compile(r"\bstyle(?::[a-z-]+)?=")

    for path in sorted(routes_dir.rglob("*.svelte")):
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if style_re.search(line):
                violations.append(
                    f"{path.relative_to(ROOT)}:{lineno}: inline style found -> {line.strip()}\n"
                    "  Fix: move styling into src/lib/design/patterns.css or use a shared primitive from src/lib/ui/."
                )

    assert violations == [], "Inline style guardrail violations:\n" + "\n".join(
        violations
    )
