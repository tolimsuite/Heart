from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def _files(package: str) -> list[Path]:
    return [
        path
        for path in (APP / package).rglob("*.py")
        if "__pycache__" not in path.parts
    ]


def _assert_no_forbidden_imports(paths: list[Path], forbidden: tuple[str, ...]) -> None:
    violations: list[str] = []
    for path in paths:
        for module in _imports(path):
            if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden):
                violations.append(f"{path.relative_to(APP)} -> {module}")
    assert not violations, "architecture violations:\n" + "\n".join(violations)


def test_domain_has_no_framework_or_outer_layer_imports():
    _assert_no_forbidden_imports(
        _files("domain"),
        (
            "fastapi",
            "sqlalchemy",
            "httpx",
            "mem0",
            "pyav",
            "app.capabilities",
            "app.infrastructure",
            "app.api",
        ),
    )


def test_capabilities_depend_only_on_domain_and_application():
    _assert_no_forbidden_imports(
        _files("capabilities"),
        ("app.infrastructure", "app.api"),
    )


def test_infrastructure_does_not_import_application_or_api():
    _assert_no_forbidden_imports(
        _files("infrastructure"),
        ("app.capabilities", "app.api"),
    )


def test_api_does_not_import_infrastructure():
    _assert_no_forbidden_imports(
        _files("api"),
        ("app.infrastructure",),
    )
