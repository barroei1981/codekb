"""A call binds by name only to a symbol of a language it can actually reach."""

from pathlib import Path

import pytest

from src.analysis.orchestrator import AnalysisOrchestrator
from src.persistence.knowledge_base_manager import KnowledgeBaseManager


def _called_names(root: Path, files: dict[str, str], caller: str, space_id: str) -> list[str]:
    for relative, text in files.items():
        (root / relative).write_text(text)
    context = AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(root, space_id)
    components = {c.id: c for c in context.knowledge_base.components}
    (caller_id,) = [
        component_id
        for component_id, component in components.items()
        if component.get_simple_name() == caller
    ]
    return [
        components[edge[0]].file_path.name
        for edge in context.knowledge_base.call_graph.get(caller_id, [])
    ]


_PYTHON_CALLER = "def start():\n    load_orders()\n"
_GO_CALLER = "package main\n\nfunc start() {\n\tload_orders()\n}\n"
_TS_CALLER = "export function start() {\n  load_orders();\n}\n"
_C_CALLER = "void start(void) {\n    load_orders();\n}\n"

_PYTHON_TARGET = "def load_orders():\n    pass\n"
_GO_TARGET = "package main\n\nfunc load_orders() {\n}\n"
_JAVA_TARGET = "public class Orders {\n    public static void load_orders() {}\n}\n"
# A Terraform component is named by its whole address, such as `module.load_orders`.
_TERRAFORM_TARGET = 'module "load_orders" {\n  source = "./orders"\n}\n'


@pytest.mark.parametrize(
    "caller_file, caller_text, target_file, target_text",
    [
        ("main.py", _PYTHON_CALLER, "orders.go", _GO_TARGET),
        ("main.py", _PYTHON_CALLER, "Orders.java", _JAVA_TARGET),
        ("main.go", _GO_CALLER, "orders.py", _PYTHON_TARGET),
        ("main.ts", _TS_CALLER, "Orders.java", _JAVA_TARGET),
        ("main.c", _C_CALLER, "orders.py", _PYTHON_TARGET),
        ("main.py", "def start():\n    module.load_orders()\n", "stack.tf", _TERRAFORM_TARGET),
    ],
    ids=["python-go", "python-java", "go-python", "typescript-java", "c-python", "python-terraform"],
)
def test_no_edge_between_unrelated_languages(
    tmp_path, caller_file, caller_text, target_file, target_text
):
    files = {caller_file: caller_text, target_file: target_text}

    assert _called_names(tmp_path, files, "start", f"apart-{caller_file}-{target_file}") == []


@pytest.mark.parametrize(
    "caller_file, caller_text, target_file, target_text",
    [
        ("main.ts", _TS_CALLER, "orders.js", "export function load_orders() {}\n"),
        (
            "Main.kt",
            "fun start() {\n    load_orders()\n}\n",
            "Orders.java",
            _JAVA_TARGET,
        ),
        ("main.cpp", _C_CALLER, "orders.c", "void load_orders(void) {\n}\n"),
        (
            "main.swift",
            "func start() {\n    load_orders()\n}\n",
            "orders.c",
            "void load_orders(void) {\n}\n",
        ),
    ],
    ids=["typescript-javascript", "kotlin-java", "cpp-c", "swift-c"],
)
def test_interoperating_languages_still_bind(
    tmp_path, caller_file, caller_text, target_file, target_text
):
    files = {caller_file: caller_text, target_file: target_text}

    assert _called_names(tmp_path, files, "start", f"interop-{caller_file}") == [target_file]


def test_a_same_named_symbol_of_another_language_does_not_hide_the_real_one(tmp_path):
    files = {"main.py": _PYTHON_CALLER, "a_orders.go": _GO_TARGET, "orders.py": _PYTHON_TARGET}

    assert _called_names(tmp_path, files, "start", "hidden-space") == ["orders.py"]
