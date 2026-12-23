"""Which components something outside the call graph invokes."""

from pathlib import Path

import pytest

from src.analysis.entry_point_rules import classify_entry_points, is_test_component
from src.core.models import Component, ComponentAttributes, ComponentType, Visibility


def _component(name, line, language, path, **options) -> Component:
    return Component(
        id=f"s::f.{name}",
        type=options.get("type", ComponentType.FUNCTION),
        file_path=Path(path),
        line_number=line,
        end_line_number=options.get("end", line + 1),
        language=language,
        attributes=ComponentAttributes(visibility=options.get("visibility", Visibility.PRIVATE)),
        parent_component=options.get("parent"),
    )


@pytest.mark.parametrize(
    "language, path, source, name, expected",
    [
        ("python", "api.py", '@app.get("/o")\ndef _list():\n    pass', "_list", "framework_handler"),
        (
            "python",
            "web.py",
            '@orders_bp.route(\n    "/o",\n    methods=["GET"],\n)\n@login_required\ndef _list():\n    pass',
            "_list",
            "framework_handler",
        ),
        ("python", "c.py", "@pytest.fixture\ndef _db():\n    pass", "_db", "test"),
        ("python", "test_x.py", "def test_total():\n    pass", "test_total", "test"),
        ("python", "a.py", "class A:\n    def __str__(self):\n        pass", "__str__", "framework_handler"),
        (
            "python",
            "cli.py",
            'def _run():\n    pass\n\nif __name__ == "__main__":\n    _run()',
            "_run",
            "main",
        ),
        ("python", "a.py", "def total():\n    pass", "total", "public_export"),
        ("python", "a.py", "def _setup():\n    pass\n\n\nREGISTRY = [_setup]", "_setup", "module_level"),
        ("python", "a.py", "def _helper():\n    pass", "_helper", None),
        ("java", "C.java", '  @GetMapping("/o")\n  String list() {', "list", "framework_handler"),
        ("java", "T.java", "  @Test\n  void totals() {", "totals", "test"),
        ("java", "M.java", "  public static void main(String[] a) {", "main", "main"),
        ("typescript", "c.ts", "  @Get()\n  list() {", "list", "framework_handler"),
        (
            "javascript",
            "r.js",
            "function list(q, s) {\n}\napp.get('/o', list)",
            "list",
            "framework_handler",
        ),
        ("typescript", "a.ts", "export function total() {\n}", "total", "public_export"),
        ("javascript", "a.js", "function total() {\n}\nmodule.exports = { total }", "total", "public_export"),
        ("typescript", "a.test.ts", "function setup() {\n}", "setup", "test"),
        ("go", "a_test.go", "func TestTotal(t *testing.T) {\n}", "TestTotal", "test"),
        ("go", "a.go", "func main() {\n}", "main", "main"),
        ("go", "a.go", "func Total() {\n}", "Total", "public_export"),
        ("go", "a.go", "func total() {\n}", "total", None),
    ],
)
def test_rule(language, path, source, name, expected):
    lines = source.split("\n")
    line = next(i for i, text in enumerate(lines, 1) if f"{name}(" in text)
    component = _component(name, line, language, path)

    assert classify_entry_points(language, lines, [component]).get(component.id) == expected


def test_a_decorator_of_the_function_above_is_not_taken():
    lines = ['@app.get("/o")', "def _list():", "    pass", "def _other():", "    pass"]
    other = _component("_other", 4, "python", "api.py")

    assert classify_entry_points("python", lines, [other]) == {}


def test_is_test_component():
    lines = ["def test_total():", "    pass"]

    assert is_test_component(_component("test_total", 1, "python", "checks/test_a.py"), lines)
    assert not is_test_component(_component("test_total", 1, "python", "shop/a.py"), lines)
