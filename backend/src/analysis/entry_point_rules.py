"""Which components something outside the call graph invokes, read from source text.

The knowledge base records no decorator or annotation, so these are matched on the declaration
lines. A framework with no rule here leaves its handlers looking uncalled.
"""

import re
from pathlib import PurePath

from ..core.models import Component, ComponentType, Visibility
from ..flow.flow_language import flow_language

FRAMEWORK_HANDLER = "framework_handler"
PUBLIC_EXPORT = "public_export"
MAIN = "main"
TEST = "test"
MODULE_LEVEL = "module_level"

# Languages with rules for the registrations of at least one framework.
FRAMEWORK_RULE_LANGUAGES = frozenset({"python", "java", "kotlin", "typescript", "javascript", "ruby"})

_PYTHON_ROUTE = re.compile(
    r"@\w*(app|router|blueprint|bp|api)\.(get|post|put|patch|delete|route|websocket)\b|@[\w.]+\.route\("
)
_JVM_HANDLER = re.compile(
    r"@(Get|Post|Put|Patch|Delete|Request)Mapping\b|@Scheduled\b|@EventListener\b"
)
_JVM_TEST = re.compile(r"@(Test|ParameterizedTest)\b")
_NEST_ROUTE = re.compile(r"@(Get|Post|Put|Patch|Delete)\(")
_SCRIPT_ROUTE_CALL = re.compile(r"\b(app|router)\.(get|post|put|patch|delete|use)\(")
_SCRIPT_TEST_FILE = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")
_PYTHON_DECORATOR_ROUTE = re.compile(
    r"""@(\w+)\.(get|post|put|patch|delete|route)\(\s*["']([^"']*)["']([^\n]*(?:\n[^@\n][^\n]*)*)"""
)
_PYTHON_PREFIX = re.compile(
    r"""(\w+)\s*=\s*(?:APIRouter|Blueprint)\([^)]*?\b(?:url_)?prefix\s*=\s*["']([^"']*)["']"""
)
_JVM_MAPPING = re.compile(
    r"""@(Get|Post|Put|Patch|Delete)Mapping\b(?:\(\s*(?:(?:value|path)\s*=\s*)?["']([^"']*)["'])?"""
)
_JVM_PREFIX = re.compile(r"""@RequestMapping\(\s*(?:(?:value|path)\s*=\s*)?["']([^"']*)["']""")
_NEST_MAPPING = re.compile(r"""@(Get|Post|Put|Patch|Delete)\(\s*(?:["']([^"']*)["'])?""")
_NEST_PREFIX = re.compile(r"""@Controller\(\s*["']([^"']*)["']""")
_SCRIPT_REGISTRATION = re.compile(
    r"""\b(?:app|router)\.(get|post|put|patch|delete)\(\s*["'`]([^"'`]*)["'`](.*)"""
)
_PARAMETER = re.compile(r"\{[^/]*?\}|<[^/]*?>|:\w+")
_SCRIPT_EXPORT_LIST = re.compile(r"\bexport\s*(default\b|\{)|\bmodule\.exports\b|\bexports\.\w")


def _is_test_file(language: str, path: PurePath) -> bool:
    name = path.name
    if language == "python":
        return name.startswith("test_") or name.endswith("_test.py")
    if language == "go":
        return name.endswith("_test.go")
    if language in ("typescript", "javascript"):
        return bool(_SCRIPT_TEST_FILE.search(name))
    if language == "ruby":
        return bool({"spec", "test"} & set(path.parts[:-1]))
    return False


def _declaration_block(source_lines: list[str], line_number: int) -> str:
    """The declaration line with the decorators and annotations written on it.

    Walks up only over lines that belong to them, so those of the previous declaration are not
    taken for this one.
    """
    start = line_number - 1
    open_brackets = 0
    index = start - 1
    while index >= 0:
        text = source_lines[index].strip()
        open_brackets += sum(map(text.count, ")]}")) - sum(map(text.count, "([{"))
        if text.startswith("@") and open_brackets <= 0:
            open_brackets = 0
        elif not (open_brackets > 0 or text.startswith(("#", "//", "/*", "*"))):
            break
        start = index
        index -= 1
    end = line_number - 1
    while end < len(source_lines) - 1 and source_lines[end].lstrip().startswith("@"):
        end += 1
    return "\n".join(source_lines[start : end + 1])


def _main_block_calls(source_lines: list[str]) -> set[str]:
    for index, line in enumerate(source_lines):
        if re.match(r"""if\s+__name__\s*==\s*['"]__main__['"]""", line):
            return set(re.findall(r"(\w+)\(", "\n".join(source_lines[index + 1 :])))
    return set()


def _module_level_text(source_lines: list[str], components: list[Component]) -> str:
    """The lines no function covers, without imports; a name there is used when the file loads."""
    covered: set[int] = set()
    for component in components:
        if component.type is not ComponentType.CLASS:
            first = component.line_number
            while 1 < first <= len(source_lines) + 1 and source_lines[first - 2].lstrip().startswith(
                "@"
            ):
                first -= 1
            covered.update(range(first, component.end_line_number + 1))
    return "\n".join(
        line
        for number, line in enumerate(source_lines, 1)
        if number not in covered
        and not line.lstrip().startswith(("import ", "from ", "#", "//", "class ", "__all__"))
    )


def _script_kind(name: str, block: str, source: str) -> str | None:
    word = rf"(?<![\w.]){re.escape(name)}(?![\w(])"
    if _NEST_ROUTE.search(block) or name == "constructor":
        return FRAMEWORK_HANDLER
    for line in source.split("\n"):
        route = _SCRIPT_ROUTE_CALL.search(line)
        if route and re.search(word, line[route.end() :]):
            return FRAMEWORK_HANDLER
    if re.search(r"^\s*export\b", block, re.MULTILINE):
        return PUBLIC_EXPORT
    for line in source.split("\n"):
        if _SCRIPT_EXPORT_LIST.search(line) and re.search(rf"\b{re.escape(name)}\b", line):
            return PUBLIC_EXPORT
    return None


def _kind_of(
    language: str,
    component: Component,
    block: str,
    source_lines: list[str],
    rails_controller: bool,
    jvm_controller: bool,
) -> str | None:
    name = component.get_simple_name()
    public = component.attributes.visibility is Visibility.PUBLIC
    if _is_test_file(language, component.file_path) and language != "python":
        if language != "go" or name.startswith(("Test", "Benchmark", "Example", "Fuzz")):
            return TEST
    if language == "python":
        if "@pytest.fixture" in block or (
            _is_test_file(language, component.file_path) and name.startswith(("test_", "Test"))
        ):
            return TEST
        if _PYTHON_ROUTE.search(block) or (name.startswith("__") and name.endswith("__")):
            return FRAMEWORK_HANDLER
        if component.parent_component is None and not name.startswith("_"):
            return PUBLIC_EXPORT
        return None
    if language in ("typescript", "javascript"):
        return _script_kind(name, block, "\n".join(source_lines))
    if language == "go":
        if name in ("main", "init"):
            return MAIN
        return PUBLIC_EXPORT if name[:1].isupper() else None
    if language == "ruby":
        if name == "initialize" or (rails_controller and public):
            return FRAMEWORK_HANDLER
    if language in ("java", "kotlin"):
        if _JVM_TEST.search(block):
            return TEST
        if _JVM_HANDLER.search(block) or (jvm_controller and public):
            return FRAMEWORK_HANDLER
    if name in ("main", "Main"):
        return MAIN
    return PUBLIC_EXPORT if public else None


def classify_entry_points(
    language: str, source_lines: list[str], components: list[Component]
) -> dict[str, str]:
    """Component id to the kind of entry point, for the components of one file that are one."""
    language = flow_language(language)
    source = "\n".join(source_lines)
    rails_controller = bool(re.search(r"<\s*ApplicationController\b", source)) or any(
        "controllers" in component.file_path.parts for component in components[:1]
    )
    jvm_controller = bool(re.search(r"@(Rest)?Controller\b", source))
    main_calls = _main_block_calls(source_lines) if language == "python" else set()
    module_text = _module_level_text(source_lines, components)
    kinds: dict[str, str] = {}
    for component in components:
        block = _declaration_block(source_lines, component.line_number) if source_lines else ""
        name = component.get_simple_name()
        kind = _kind_of(
            language, component, block, source_lines, rails_controller, jvm_controller
        )
        if name in main_calls:
            kind = MAIN
        elif kind is None and re.search(rf"(?<![\w.]){re.escape(name)}(?!\w)", module_text):
            kind = MODULE_LEVEL
        if kind:
            kinds[component.id] = kind
    return kinds


def is_test_component(component: Component, source_lines: list[str]) -> bool:
    kinds = classify_entry_points(component.language, source_lines, [component])
    return kinds.get(component.id) == TEST


def normalise_route(route: str) -> str:
    """A route with every parameter written as ``{}`` and no trailing slash."""
    return "/" + _PARAMETER.sub("{}", route).strip("/")


def _joined(prefix: str, path: str) -> str:
    return normalise_route(f"{prefix.rstrip('/')}/{path.lstrip('/')}")


def routes_of(
    language: str, source_lines: list[str], line_number: int, name: str
) -> list[tuple[str, str]]:
    """The HTTP method and normalised route of the handler declared at ``line_number``.

    Only a prefix written in the same file is added; one given where a router is mounted
    is not seen.
    """
    language = flow_language(language)
    source = "\n".join(source_lines)
    block = _declaration_block(source_lines, line_number)
    found: list[tuple[str, str]] = []
    if language == "python":
        prefixes = dict(_PYTHON_PREFIX.findall(source))
        for router, method, path, rest in _PYTHON_DECORATOR_ROUTE.findall(block):
            methods = [method]
            if method == "route":
                listed = re.search(r"methods\s*=\s*[\[(]([^\])]*)", rest)
                methods = re.findall(r"\w+", listed[1]) if listed else ["get"]
            route = _joined(prefixes.get(router, ""), path)
            found.extend((each.upper(), route) for each in methods)
    elif language in ("java", "kotlin"):
        prefix = _JVM_PREFIX.search(source)
        for method, path in _JVM_MAPPING.findall(block):
            found.append((method.upper(), _joined(prefix[1] if prefix else "", path)))
    elif language in ("typescript", "javascript"):
        prefix = _NEST_PREFIX.search(source)
        for method, path in _NEST_MAPPING.findall(block):
            found.append((method.upper(), _joined(prefix[1] if prefix else "", path)))
        for line in source_lines:
            registration = _SCRIPT_REGISTRATION.search(line)
            if registration and re.search(rf"(?<![\w.]){re.escape(name)}(?![\w(])", registration[3]):
                found.append((registration[1].upper(), normalise_route(registration[2])))
    return found
