"""Architecture check: a file-size ratchet and a run-time layer-direction rule.

Stdlib only. The size limit, the allow-list and the layer order live in fixtures/*.json, so a PR
that shrinks a file or removes an upward import edits data, not this module.
"""

import ast
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
SKIPPED_DIRECTORIES = {"node_modules", "__pycache__", "dist", "build"}
IMPORT_ROOT_NAMES = {"src", "codekb"}


@dataclass(frozen=True)
class SizeViolation:
    path: str
    lines: int
    listed: int | None
    reason: Literal["over_limit_unlisted", "grew", "now_within_limit"]


@dataclass(frozen=True)
class ImportEdge:
    source_file: str
    source_package: str
    target_package: str
    line: int


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def count_lines(path: Path) -> int:
    """Newline-terminated lines plus a final unterminated one (`wc -l`, plus one without EOL)."""
    return len(path.read_bytes().decode("utf-8", errors="replace").splitlines())


def source_files(repo_root: Path, allowlist: dict[str, Any]) -> list[Path]:
    extensions = tuple(allowlist["extensions"])
    found: list[Path] = []
    for root in allowlist["roots"]:
        root_path = repo_root / root
        for path in sorted(root_path.rglob("*")):
            if SKIPPED_DIRECTORIES.intersection(path.relative_to(root_path).parts):
                continue
            if path.is_file() and path.suffix in extensions:
                found.append(path)
    return found


def oversized_files(repo_root: Path, allowlist: dict[str, Any]) -> list[SizeViolation]:
    limit = allowlist["limit"]
    listed_files: dict[str, int] = allowlist["files"]
    violations: list[SizeViolation] = []
    seen: set[str] = set()
    for path in source_files(repo_root, allowlist):
        relative = path.relative_to(repo_root).as_posix()
        seen.add(relative)
        lines = count_lines(path)
        listed = listed_files.get(relative)
        if listed is None:
            if lines > limit:
                violations.append(SizeViolation(relative, lines, None, "over_limit_unlisted"))
        elif lines <= limit:
            violations.append(SizeViolation(relative, lines, listed, "now_within_limit"))
        elif lines > listed:
            violations.append(SizeViolation(relative, lines, listed, "grew"))
    for relative, listed in listed_files.items():
        if relative not in seen:
            violations.append(SizeViolation(relative, 0, listed, "now_within_limit"))
    return violations


def is_type_checking_guard(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def runtime_import_nodes(
    nodes: Iterable[ast.AST],
) -> Iterator[ast.Import | ast.ImportFrom]:
    """Import nodes outside the body of an `if TYPE_CHECKING:` block, function bodies included."""
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        elif isinstance(node, ast.If) and is_type_checking_guard(node):
            yield from runtime_import_nodes(node.orelse)
        else:
            yield from runtime_import_nodes(ast.iter_child_nodes(node))


def imported_package_names(
    node: ast.Import | ast.ImportFrom, source_dir_parts: tuple[str, ...]
) -> list[str]:
    """First path segment below src that each imported module (or name) points at."""
    if isinstance(node, ast.Import):
        dotted = [alias.name.split(".") for alias in node.names]
        return [parts[1] for parts in dotted if parts[0] in IMPORT_ROOT_NAMES and len(parts) > 1]
    if node.level == 0:
        parts = (node.module or "").split(".")
        if parts[0] not in IMPORT_ROOT_NAMES:
            return []
        return [parts[1]] if len(parts) > 1 else [alias.name for alias in node.names]
    base = source_dir_parts[: len(source_dir_parts) - (node.level - 1)]
    resolved = base + tuple(node.module.split(".") if node.module else ())
    return [resolved[0]] if resolved else [alias.name for alias in node.names]


def edges_from_tree(
    tree: ast.AST,
    source_file: str,
    source_dir_parts: tuple[str, ...],
    known_packages: set[str],
) -> list[ImportEdge]:
    source_package = source_dir_parts[0]
    edges: list[ImportEdge] = []
    for node in runtime_import_nodes([tree]):
        for target in imported_package_names(node, source_dir_parts):
            if target in known_packages and target != source_package:
                edges.append(ImportEdge(source_file, source_package, target, node.lineno))
    return edges


def package_names(package_root: Path) -> set[str]:
    return {
        child.name
        for child in package_root.iterdir()
        if child.is_dir() and (child / "__init__.py").exists()
    }


def runtime_imports(path: Path, package_root: Path) -> list[ImportEdge]:
    """Run-time imports of one file that point at another top-level package of src."""
    relative = path.relative_to(package_root)
    if not relative.parent.parts:
        return []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return edges_from_tree(
        tree, relative.as_posix(), relative.parent.parts, package_names(package_root)
    )


def layer_rank(layers: dict[str, Any]) -> dict[str, int]:
    return {package: rank for rank, group in enumerate(layers["layers"]) for package in group}


def layer_violations(edges: list[ImportEdge], layers: dict[str, Any]) -> list[ImportEdge]:
    """Edges whose target sits in a higher layer (lower rank) than their source."""
    rank = layer_rank(layers)
    return [
        edge
        for edge in edges
        if edge.source_package in rank
        and edge.target_package in rank
        and rank[edge.target_package] < rank[edge.source_package]
    ]


def all_edges(layers: dict[str, Any]) -> list[ImportEdge]:
    package_root = REPO_ROOT / layers["package_root"]
    edges: list[ImportEdge] = []
    for path in sorted(package_root.rglob("*.py")):
        if not SKIPPED_DIRECTORIES.intersection(path.relative_to(package_root).parts):
            edges.extend(runtime_imports(path, package_root))
    return edges


def edge_key(edge: ImportEdge) -> str:
    return f"{edge.source_file}:{edge.target_package}"


def describe_size_violation(violation: SizeViolation, limit: int) -> str:
    if violation.reason == "over_limit_unlisted":
        return f"{violation.path}: {violation.lines} lines exceeds {limit} and is not allow-listed"
    if violation.reason == "grew":
        return (
            f"{violation.path}: grew to {violation.lines} lines, allow-list has {violation.listed}"
        )
    return (
        f"{violation.path}: now {violation.lines} lines (limit {limit}), "
        "remove it from size_allowlist.json"
    )


@pytest.fixture(scope="module")
def size_allowlist() -> dict[str, Any]:
    return load_fixture("size_allowlist.json")


@pytest.fixture(scope="module")
def layers() -> dict[str, Any]:
    return load_fixture("layers.json")


def size_violations_with_reasons(
    allowlist: dict[str, Any], reasons: tuple[str, ...]
) -> list[SizeViolation]:
    if not (REPO_ROOT / "frontend" / "src").is_dir():
        pytest.skip("frontend/src is absent in this checkout")
    return [
        violation
        for violation in oversized_files(REPO_ROOT, allowlist)
        if violation.reason in reasons
    ]


def test_no_source_file_over_limit_unless_allowlisted(size_allowlist):
    unlisted = size_violations_with_reasons(size_allowlist, ("over_limit_unlisted",))
    assert not unlisted, "\n".join(
        describe_size_violation(violation, size_allowlist["limit"]) for violation in unlisted
    )


def test_allowlisted_files_do_not_grow_and_leave_when_small(size_allowlist):
    listed_problems = size_violations_with_reasons(size_allowlist, ("grew", "now_within_limit"))
    assert not listed_problems, "\n".join(
        describe_size_violation(violation, size_allowlist["limit"]) for violation in listed_problems
    )


def test_imports_follow_layer_order(layers):
    baseline = set(layers["baseline_upward_imports"])
    new_violations = [
        edge
        for edge in layer_violations(all_edges(layers), layers)
        if edge_key(edge) not in baseline
    ]
    assert not new_violations, "\n".join(
        f"{edge.source_file}:{edge.line} imports {edge.target_package} "
        f"(from {edge.source_package}, a higher layer)"
        for edge in new_violations
    )


def test_baseline_upward_imports_still_exist(layers):
    current = {edge_key(edge) for edge in layer_violations(all_edges(layers), layers)}
    stale = sorted(set(layers["baseline_upward_imports"]) - current)
    assert not stale, "stale baseline entries, remove them from layers.json: " + ", ".join(stale)


def test_every_package_is_layered(layers):
    packages = package_names(REPO_ROOT / layers["package_root"])
    layered = set(layer_rank(layers))
    assert not packages - layered, (
        f"packages missing from layers.json: {sorted(packages - layered)}"
    )
    assert not layered - packages, (
        f"layers.json lists unknown packages: {sorted(layered - packages)}"
    )


def parse_edges(source: str) -> list[ImportEdge]:
    known = {"api", "service", "analysis", "core"}
    return edges_from_tree(ast.parse(source), "analysis/probe.py", ("analysis",), known)


def test_count_lines_counts_unterminated_last_line(tmp_path):
    terminated = tmp_path / "terminated.py"
    terminated.write_text("first\nsecond\n")
    unterminated = tmp_path / "unterminated.py"
    unterminated.write_text("first\nsecond")
    assert count_lines(terminated) == 2
    assert count_lines(unterminated) == 2


def test_relative_import_resolution_inside_src():
    edges = parse_edges(
        "from ..service import first\n"
        "from ..core.models import second\n"
        "from . import sibling\n"
        "from .helper import third\n"
        "import codekb.api.app\n"
    )
    assert [(edge.target_package, edge.line) for edge in edges] == [
        ("service", 1),
        ("core", 2),
        ("api", 5),
    ]


def test_type_checking_imports_ignored():
    source = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from ..service import only_for_types\n"
        "def run():\n"
        "    from ..api import used_at_runtime\n"
    )
    assert [edge.target_package for edge in parse_edges(source)] == ["api"]
