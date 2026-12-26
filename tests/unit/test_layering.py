"""Mechanical architecture, import boundary, and suppression guardrails.

Every failure prints an actionable fix instruction so agents and humans resolve drift directly.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
APP_DIR = ROOT / "backend" / "app"
FRONTEND_SRC = ROOT / "frontend" / "src"

PYTHON_SUPPRESSION_DIRS = (
    ROOT / "backend" / "app",
    ROOT / "backend" / "migrations",
    ROOT / "dev",
    ROOT / "scripts",
    ROOT / "tests" / "unit",
    ROOT / "tests" / "acceptance",
)
PYTHON_TEST_DIRS = (ROOT / "tests" / "unit", ROOT / "tests" / "acceptance")
GENERATED_FRONTEND_FILES = frozenset({FRONTEND_SRC / "lib" / "api" / "schema.ts"})
APPROVED_MARKER = "APPROVED:"

# Matches the lint-ignore and type-ignore comment forms, including the file-level ruff/flake8 ones.
PYTHON_SUPPRESSION_RE = re.compile(
    r"#\s*(?:(?:ruff|flake8)\s*:\s*)?noqa\b|#\s*type:\s*ignore\b", re.IGNORECASE
)
# eslint/TS directives behind any JS, TS, or HTML comment opener.
FRONTEND_SUPPRESSION_RE = re.compile(
    r"(?://|/\*+|<!--)\s*(?:eslint-disable(?:-next-line|-line)?|@ts-ignore|@ts-nocheck)\b"
)
FRONTEND_SKIP_RE = re.compile(r"\b(?:describe|it|test|suite)\.(?:skip|only)\b")
FRONTEND_TEST_SUFFIXES = (".test.ts", ".spec.ts", ".test.js", ".spec.js")
FRONTEND_SOURCE_SUFFIXES = (".ts", ".js", ".svelte")

BANNED_PYTHON_TEST_REFERENCES = frozenset(
    {
        "pytest.mark.skip",
        "pytest.mark.skipif",
        "pytest.mark.xfail",
        "pytest.skip",
        "pytest.xfail",
        "unittest.skip",
        "unittest.skipIf",
        "unittest.skipUnless",
    }
)

SUPPRESSION_FIX = (
    "Fix: remove the suppression and fix the underlying issue, "
    "or add an explicit 'APPROVED: <reason>' comment on the same line."
)
SKIP_FIX = (
    "Fix: delete the skip/xfail/only marker and make the test pass, "
    "or add an explicit 'APPROVED: <reason>' comment on the same line."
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


def find_books_import_violations(rel: str, package: str, source: str) -> list[str]:
    """Imports in app.books that tie the engine to the web framework or the database."""
    violations: list[str] = []
    for node in ast.walk(ast.parse(source, filename=rel)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            source_module = importlib.util.resolve_name(
                "." * node.level + (node.module or ""), package
            )
            names = [f"{source_module}.{alias.name}" for alias in node.names]
        else:
            continue
        violations += [
            f"{rel}:{node.lineno} imports '{name}'. "
            "Fix: app.books works on files, hledger and git only. "
            "Keep HTTP in app/routers/ and the database in app/models/ and app/services/."
            for name in names
            if f"{name}.".startswith(("fastapi.", "sqlalchemy.", "app.models."))
        ]
    return violations


def test_books_engine_stays_free_of_web_and_database() -> None:
    files = [*APP_DIR.glob("books.py"), *sorted(APP_DIR.glob("books/**/*.py"))]
    assert files, "app.books is missing, so this checks nothing. Fix: update the path."

    violations: list[str] = []
    for path in files:
        package = ".".join(path.parent.relative_to(APP_DIR.parent).parts)
        violations += find_books_import_violations(
            str(path.relative_to(ROOT)), package, path.read_text(encoding="utf-8")
        )

    assert violations == [], "app.books import violations:\n" + "\n".join(violations)


@pytest.mark.parametrize(
    "source",
    [
        "import fastapi\n",
        "from fastapi.responses import Response\n",
        "import sqlalchemy.orm as orm\n",
        "from sqlalchemy import select\n",
        "from app.models import Account\n",
        "from app import models\n",
        "from .. import models\n",
        "from ..models.account import Account\n",
        "def f():\n    from fastapi import Request\n",
    ],
)
def test_books_import_detector_flags_each_form(source: str) -> None:
    found = find_books_import_violations("books/x.py", "app.books", source)
    assert len(found) == 1
    assert "Fix:" in found[0]


def test_books_import_detector_allows_the_rest() -> None:
    source = (
        "import json\nfrom app.services.errors import ConflictError\n"
        "from ..services import errors\nfrom .models import Entry\nfrom . import git\n"
    )
    assert find_books_import_violations("books/x.py", "app.books", source) == []


def _violation(rel: str, lineno: int, problem: str, fix: str) -> str:
    return f"{rel}:{lineno}: {problem}\n  {fix}"


def find_python_suppressions(rel: str, source: str) -> list[str]:
    """Unapproved `# noqa` / `# type: ignore` comments; string literals never count."""
    violations: list[str] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError) as exc:
        return [
            _violation(
                rel, 1, f"cannot tokenize file ({exc})", "Fix: repair the syntax error."
            )
        ]
    for tok in tokens:
        if tok.type != tokenize.COMMENT or APPROVED_MARKER in tok.string:
            continue
        if PYTHON_SUPPRESSION_RE.search(tok.string):
            violations.append(
                _violation(
                    rel,
                    tok.start[0],
                    f"unapproved suppression -> {tok.string}",
                    SUPPRESSION_FIX,
                )
            )
    return violations


def find_frontend_suppressions(rel: str, source: str) -> list[str]:
    violations: list[str] = []
    for lineno, line in enumerate(source.splitlines(), start=1):
        if FRONTEND_SUPPRESSION_RE.search(line) and APPROVED_MARKER not in line:
            violations.append(
                _violation(
                    rel,
                    lineno,
                    f"unapproved suppression -> {line.strip()}",
                    SUPPRESSION_FIX,
                )
            )
    return violations


def _dotted_name(node: ast.AST) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def find_python_test_skips(rel: str, source: str) -> list[str]:
    """Unapproved skip/xfail references. Any reference counts, names are matched as written."""
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        return [
            _violation(
                rel,
                exc.lineno or 1,
                f"cannot parse file ({exc.msg})",
                "Fix: repair the syntax error.",
            )
        ]
    lines = source.splitlines()
    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        name = _dotted_name(node)
        if name not in BANNED_PYTHON_TEST_REFERENCES:
            continue
        if APPROVED_MARKER in lines[node.lineno - 1]:
            continue
        violations.append(
            _violation(
                rel, node.lineno, f"unapproved skipped test marker -> {name}", SKIP_FIX
            )
        )
    return sorted(violations)


def find_frontend_test_skips(rel: str, source: str) -> list[str]:
    violations: list[str] = []
    for lineno, line in enumerate(source.splitlines(), start=1):
        match = FRONTEND_SKIP_RE.search(line)
        if match and APPROVED_MARKER not in line:
            violations.append(
                _violation(
                    rel,
                    lineno,
                    f"unapproved skipped or focused test -> {match.group(0)}",
                    SKIP_FIX,
                )
            )
    return violations


def _is_python_script(path: Path) -> bool:
    if path.suffix == ".py":
        return True
    if path.suffix:
        return False
    with path.open("rb") as handle:
        first = handle.readline(200)
    return first.startswith(b"#!") and b"python" in first


def _python_files(directories: tuple[Path, ...]) -> Iterator[Path]:
    for directory in directories:
        for path in sorted(directory.rglob("*")):
            if "__pycache__" in path.parts or not path.is_file():
                continue
            if _is_python_script(path):
                yield path


def _frontend_files(suffixes: tuple[str, ...]) -> Iterator[Path]:
    for path in sorted(FRONTEND_SRC.rglob("*")):
        if (
            path.is_file()
            and path.name.endswith(suffixes)
            and path not in GENERATED_FRONTEND_FILES
        ):
            yield path


def _rel(path: Path) -> str:
    return str(path.relative_to(ROOT))


def test_no_unapproved_lint_or_type_suppressions() -> None:
    violations: list[str] = []
    for path in _python_files(PYTHON_SUPPRESSION_DIRS):
        violations += find_python_suppressions(
            _rel(path), path.read_text(encoding="utf-8")
        )
    for path in _frontend_files(FRONTEND_SOURCE_SUFFIXES):
        violations += find_frontend_suppressions(
            _rel(path), path.read_text(encoding="utf-8")
        )

    assert violations == [], "Unapproved suppressions found:\n" + "\n".join(violations)


def test_no_unapproved_skipped_or_focused_tests() -> None:
    violations: list[str] = []
    for path in _python_files(PYTHON_TEST_DIRS):
        if path.suffix == ".py":
            violations += find_python_test_skips(
                _rel(path), path.read_text(encoding="utf-8")
            )
    for path in _frontend_files(FRONTEND_TEST_SUFFIXES):
        violations += find_frontend_test_skips(
            _rel(path), path.read_text(encoding="utf-8")
        )

    assert violations == [], "Unapproved skipped or focused tests found:\n" + "\n".join(
        violations
    )


def test_guardrail_scans_cover_expected_files() -> None:
    scanned = {_rel(p) for p in _python_files(PYTHON_SUPPRESSION_DIRS)}
    assert {
        "backend/app/ledger.py",
        "backend/migrations/versions/0001_initial_schema.py",
        "dev/stack",
        "dev/fakes/plaid.py",
        "scripts/gen-api-client",
        "tests/unit/test_layering.py",
        "tests/acceptance/conftest.py",
    } <= scanned
    assert "scripts/check" not in scanned  # bash, not Python


@pytest.mark.parametrize(
    "source",
    [
        "x = 1  # noqa\n",
        "x = 1  # noqa: E501\n",
        "x = 1  #noqa\n",
        "# ruff: noqa\n",
        "# flake8: noqa: F401\n",
        "x = f()  # type: ignore\n",
        "x = f()  # type: ignore[no-any-return]\n",
        "x = f()  # explanation # noqa: E501\n",
    ],
)
def test_python_suppression_detector_flags_each_form(source: str) -> None:
    found = find_python_suppressions("pkg/mod.py", source)
    assert len(found) == 1
    assert found[0].startswith("pkg/mod.py:1: unapproved suppression")
    assert "Fix:" in found[0] and "APPROVED: <reason>" in found[0]


@pytest.mark.parametrize(
    "source",
    [
        "x = 1  # noqa  # APPROVED: legacy import order\n",
        "x = f()  # type: ignore[arg-type]  # APPROVED: stub is wrong\n",
        "# ruff: noqa: F401  APPROVED: re-export module\n",
    ],
)
def test_python_suppression_detector_allows_approved(source: str) -> None:
    assert find_python_suppressions("pkg/mod.py", source) == []


def test_python_suppression_detector_ignores_string_literals() -> None:
    source = (
        'PATTERN = "# noqa"\n'
        'DOC = """\n# type: ignore\n# ruff: noqa\n"""\n'
        "def f() -> str:\n"
        '    """Mentions # noqa and # type: ignore in a docstring."""\n'
        "    return r'#\\s*noqa'\n"
    )
    assert find_python_suppressions("pkg/mod.py", source) == []


def test_python_suppression_detector_reports_line_of_comment() -> None:
    found = find_python_suppressions("pkg/mod.py", "a = 1\nb = 2\nc = 3  # noqa\n")
    assert [v.split(":")[1] for v in found] == ["3"]


@pytest.mark.parametrize(
    "source",
    [
        "// eslint-disable-next-line no-console\n",
        "const x = 1; // eslint-disable-line\n",
        "/* eslint-disable */\n",
        "/* eslint-disable no-console */\n",
        "// @ts-ignore\n",
        "// @ts-nocheck\n",
        "/* @ts-ignore */\n",
        "/** @ts-nocheck */\n",
        "<!-- eslint-disable -->\n",
        "<!-- @ts-ignore -->\n",
    ],
)
def test_frontend_suppression_detector_flags_each_form(source: str) -> None:
    found = find_frontend_suppressions("frontend/src/a.ts", source)
    assert len(found) == 1
    assert found[0].startswith("frontend/src/a.ts:1: unapproved suppression")


@pytest.mark.parametrize(
    "source",
    [
        "// eslint-disable-next-line no-console -- APPROVED: debug hook\n",
        "// @ts-ignore APPROVED: upstream typing bug\n",
        "/* eslint-disable */ // APPROVED: generated file\n",
        "<!-- eslint-disable --> <!-- APPROVED: legacy -->\n",
        "const eslintDisabled = true;\n",
    ],
)
def test_frontend_suppression_detector_allows_approved_or_unrelated(
    source: str,
) -> None:
    assert find_frontend_suppressions("frontend/src/a.ts", source) == []


@pytest.mark.parametrize(
    "source",
    [
        "import pytest\n@pytest.mark.skip(reason='x')\ndef test_a(): ...\n",
        "import pytest\n@pytest.mark.skip\ndef test_a(): ...\n",
        "import pytest\n@pytest.mark.skipif(True, reason='x')\ndef test_a(): ...\n",
        "import pytest\n@pytest.mark.xfail\ndef test_a(): ...\n",
        "import pytest\ndef test_a():\n    pytest.skip('x')\n",
        "import pytest\ndef test_a():\n    pytest.xfail('x')\n",
        "import unittest\n@unittest.skip('x')\ndef test_a(): ...\n",
        "import unittest\n@unittest.skipIf(True, 'x')\ndef test_a(): ...\n",
        "import unittest\n@unittest.skipUnless(False, 'x')\ndef test_a(): ...\n",
        "import pytest\npytestmark = pytest.mark.skip(reason='x')\n",
        "import pytest\nP = pytest.param(1, marks=pytest.mark.xfail)\n",
    ],
)
def test_python_skip_detector_flags_each_form(source: str) -> None:
    found = find_python_test_skips("tests/unit/test_x.py", source)
    assert len(found) == 1
    assert found[0].startswith("tests/unit/test_x.py:")
    assert "Fix:" in found[0] and "APPROVED: <reason>" in found[0]


@pytest.mark.parametrize(
    "source",
    [
        "import pytest\n@pytest.mark.skip(reason='x')  # APPROVED: flaky upstream\ndef test_a(): ...\n",
        "import pytest\ndef test_a():\n    pytest.skip('x')  # APPROVED: needs docker\n",
        "import pytest\npytestmark = pytest.mark.skip(reason='x')  # APPROVED: wip\n",
        "import pytest\n@pytest.mark.parametrize('a', [1])\ndef test_a(a): ...\n",
    ],
)
def test_python_skip_detector_allows_approved_or_unrelated(source: str) -> None:
    assert find_python_test_skips("tests/unit/test_x.py", source) == []


def test_python_skip_detector_ignores_strings_and_reports_start_line() -> None:
    quiet = (
        'NOTE = "pytest.mark.skip"\n'
        'def test_a():\n    """Mentions @pytest.mark.xfail and pytest.skip()."""\n'
    )
    assert find_python_test_skips("tests/unit/test_x.py", quiet) == []

    multiline = "import pytest\n@pytest.mark.skipif(\n    True,\n    reason='x',\n)  # APPROVED: not the start line\ndef test_a(): ...\n"
    found = find_python_test_skips("tests/unit/test_x.py", multiline)
    assert [v.split(":")[1] for v in found] == ["2"]


@pytest.mark.parametrize(
    "line",
    [
        "describe.skip('x', () => {});",
        "describe.only('x', () => {});",
        "it.skip('x', () => {});",
        "it.only('x', () => {});",
        "test.skip('x', () => {});",
        "test.only('x', () => {});",
        "suite.skip('x', () => {});",
        "suite.only('x', () => {});",
    ],
)
def test_frontend_skip_detector_flags_each_form(line: str) -> None:
    found = find_frontend_test_skips("frontend/src/a.test.ts", line + "\n")
    assert len(found) == 1
    assert found[0].startswith("frontend/src/a.test.ts:1:")
    assert "Fix:" in found[0]


@pytest.mark.parametrize(
    "line",
    [
        "it.skip('x', () => {}); // APPROVED: waits on backend fix",
        "it('x', () => {});",
        "it.todo('later');",
        "const skipped = items.skip(1);",
    ],
)
def test_frontend_skip_detector_allows_approved_or_unrelated(line: str) -> None:
    assert find_frontend_test_skips("frontend/src/a.test.ts", line + "\n") == []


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
