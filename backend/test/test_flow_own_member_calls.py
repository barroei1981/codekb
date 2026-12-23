"""A call on the caller's own instance never reaches another class's same-named method."""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow.flow_analyzer import FlowAnalyzer

# extension: (class template, method template, call on the own instance, empty body)
LANGUAGES = {
    "py": ("class {name}:\n{body}\n", "    def {method}(self):\n        {call}\n",
           "self.save()", "pass"),
    "js": ("class {name} {{\n{body}}}\n", "  {method}() {{ {call} }}\n", "this.save();", ""),
    "ts": ("class {name} {{\n{body}}}\n", "  {method}(): void {{ {call} }}\n", "this.save();", ""),
    "java": ("class {name} {{\n{body}}}\n", "  void {method}() {{ {call} }}\n", "this.save();", ""),
    "cs": ("class {name} {{\n{body}}}\n", "  void {method}() {{ {call} }}\n", "this.save();", ""),
    "kt": ("class {name} {{\n{body}}}\n", "  fun {method}() {{ {call} }}\n", "this.save()", ""),
    "scala": ("class {name} {{\n{body}}}\n", "  def {method}(): Unit = {{ {call} }}\n",
              "this.save()", ""),
    "groovy": ("class {name} {{\n{body}}}\n", "  void {method}() {{ {call} }}\n",
               "this.save()", ""),
    "cpp": ("class {name} {{\n{body}}};\n", "  void {method}() {{ {call} }}\n", "this->save();", ""),
    "swift": ("class {name} {{\n{body}}}\n", "  func {method}() {{ {call} }}\n", "self.save()", ""),
    "dart": ("class {name} {{\n{body}}}\n", "  void {method}() {{ {call} }}\n", "this.save();", ""),
    "php": ("class {name} {{\n{body}}}\n", "  function {method}() {{ {call} }}\n",
            "$this->save();", ""),
    "rb": ("class {name}\n{body}end\n", "  def {method}\n    {call}\n  end\n",
           "self.save()", "nil"),
    "rs": ("struct {name};\nimpl {name} {{\n{body}}}\n", "  fn {method}(&self) {{ {call} }}\n",
           "self.save();", ""),
    "m": ("@implementation {name}\n{body}@end\n", "- (void){method} {{ {call} }}\n",
          "[self save];", ""),
}
# Languages where a bare `save()` inside a method means the caller's own `save`.
BARE_CALL_LANGUAGES = ["java", "cs", "kt", "scala", "groovy", "cpp", "swift", "dart", "rb"]
EXPECTED = {"Alpha.alphaRun": ["Alpha.save"], "Beta.betaRun": ["Beta.save"]}


def _call_graph(root: Path, files: dict[str, str]) -> dict[str, list[str]]:
    for rel, body in files.items():
        (root / rel).write_text(body)
    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space")
    graph = FlowAnalyzer(catalog).build_call_graph(kb.components)

    def short(component_id: str) -> str:
        return component_id.split("::", 1)[-1].split(".", 1)[-1].split("#")[0]

    return {
        short(caller): sorted(short(callee) for callee in callees)
        for caller, callees in graph.items()
        if callees
    }


def _two_classes_and_a_stranger(extension: str, call: str, one_file: bool) -> dict[str, str]:
    """Alpha and Beta each call their own `save`; Gamma calls one it does not have."""
    class_template, method_template, _, empty = LANGUAGES[extension]
    head = "<?php\n" if extension == "php" else ""
    classes = {
        "Alpha": [("save", empty), ("alphaRun", call)],
        "Beta": [("save", empty), ("betaRun", call)],
        "Gamma": [("gammaRun", call)],
    }
    texts = {
        name: class_template.format(
            name=name,
            body="".join(method_template.format(method=m, call=c) for m, c in methods),
        )
        for name, methods in classes.items()
    }
    if one_file:
        return {f"All.{extension}": head + "".join(texts.values())}
    return {f"{name}.{extension}": head + text for name, text in texts.items()}


@pytest.mark.parametrize("one_file", [False, True], ids=["files", "one_file"])
@pytest.mark.parametrize("extension", LANGUAGES)
def test_a_call_on_the_own_instance_stays_in_the_class(tmp_path, extension, one_file):
    files = _two_classes_and_a_stranger(extension, LANGUAGES[extension][2], one_file)

    assert _call_graph(tmp_path, files) == EXPECTED


@pytest.mark.parametrize("one_file", [False, True], ids=["files", "one_file"])
@pytest.mark.parametrize("extension", BARE_CALL_LANGUAGES)
def test_a_bare_call_that_means_the_own_instance_stays_in_the_class(tmp_path, extension, one_file):
    call = "save();" if extension in ("java", "cs", "cpp", "dart") else "save()"

    assert _call_graph(tmp_path, _two_classes_and_a_stranger(extension, call, one_file)) == EXPECTED


@pytest.mark.parametrize("extension", ["py", "js", "ts"])
def test_a_bare_call_never_reaches_a_method_where_it_cannot(tmp_path, extension):
    call = "save()" if extension == "py" else "save();"

    assert _call_graph(tmp_path, _two_classes_and_a_stranger(extension, call, False)) == {}


INHERITANCE = {
    "py": {
        "base.py": "class Base:\n    def save(self):\n        pass\n",
        "child.py": (
            "from base import Base\n\n\nclass Child(Base):\n"
            "    def run(self):\n        self.save()\n"
        ),
        "other.py": "class Other:\n    def save(self):\n        pass\n",
    },
    "java": {
        "Base.java": "class Base {\n  void save() {}\n}\n",
        "Child.java": "class Child extends Base {\n  void run() { this.save(); }\n}\n",
        "Other.java": "class Other {\n  void save() {}\n}\n",
    },
    "ts": {
        "base.ts": "export class Base {\n  save(): void {}\n}\n",
        "child.ts": "export class Child extends Base {\n  run(): void { this.save(); }\n}\n",
        "other.ts": "export class Other {\n  save(): void {}\n}\n",
    },
    "rb": {
        "base.rb": "class Base\n  def save\n  end\nend\n",
        "child.rb": "class Child < Base\n  def run\n    save()\n  end\nend\n",
        "other.rb": "class Other\n  def save\n  end\nend\n",
    },
    "kt": {
        "Base.kt": "open class Base {\n  fun save() {}\n}\n",
        "Child.kt": "class Child(val other: Other) : Base() {\n  fun run() { save() }\n}\n",
        "Other.kt": "class Other {\n  fun save() {}\n}\n",
    },
}


@pytest.mark.parametrize("language", INHERITANCE)
def test_an_inherited_method_is_found_through_the_declared_base(tmp_path, language):
    graph = _call_graph(tmp_path, INHERITANCE[language])

    assert graph == {"Child.run": ["Base.save"]}


def test_two_bases_of_the_same_name_leave_the_call_unresolved(tmp_path):
    base = "class Base:\n    def save(self):\n        pass\n"
    files = {
        "first.py": base,
        "second.py": base,
        "child.py": "class Child(Base):\n    def run(self):\n        self.save()\n",
    }

    assert _call_graph(tmp_path, files) == {}


def test_a_nested_function_calls_the_method_of_the_class_around_it(tmp_path):
    files = {
        "a.py": "class Alpha:\n    def save(self):\n        pass\n",
        "b.py": (
            "class Beta:\n    def save(self):\n        pass\n\n"
            "    def run(self):\n        def inner():\n            self.save()\n"
        ),
    }

    assert list(_call_graph(tmp_path, files).values()) == [["Beta.save"]]


@pytest.mark.parametrize("extension", ["py", "rb"])
def test_an_attribute_two_classes_type_differently_stays_with_its_class(tmp_path, extension):
    python = {
        "stores.py": (
            "class Disk:\n    def put(self):\n        pass\n\n\n"
            "class Cloud:\n    def put(self):\n        pass\n"
        ),
        "alpha.py": (
            "class Alpha:\n    def __init__(self):\n        self.store = Disk()\n\n"
            "    def run_alpha(self):\n        self.store.put()\n"
        ),
        "beta.py": (
            "class Beta:\n    def __init__(self):\n        self.store = Cloud()\n\n"
            "    def run_beta(self):\n        self.store.put()\n"
        ),
    }
    ruby = {
        "stores.rb": (
            "class Disk\n  def put\n  end\nend\n\nclass Cloud\n  def put\n  end\nend\n"
        ),
        "alpha.rb": (
            "class Alpha\n  def initialize\n    @store = Disk.new\n  end\n\n"
            "  def run_alpha\n    @store.put\n  end\nend\n"
        ),
        "beta.rb": (
            "class Beta\n  def initialize\n    @store = Cloud.new\n  end\n\n"
            "  def run_beta\n    @store.put\n  end\nend\n"
        ),
    }

    graph = _call_graph(tmp_path, python if extension == "py" else ruby)

    assert graph["Alpha.run_alpha"] == ["Disk.put"]
    assert graph["Beta.run_beta"] == ["Cloud.put"]
