"""Which methods each declared type has, so a call on the own instance stays in that type."""

import re
from collections import defaultdict
from typing import Callable, Dict, List, Optional

from ..core.models import Component, ComponentType

_CALLABLE_KINDS = frozenset(
    {ComponentType.FUNCTION, ComponentType.METHOD, ComponentType.CONSTRUCTOR}
)
_METHOD_KINDS = frozenset({ComponentType.FUNCTION, ComponentType.METHOD})
_HERITAGE_START = re.compile(r"^\s*(?:extends|implements|with|on\b|:|<)")
_NESTED_GROUPS = (re.compile(r"<[^<>]*>"), re.compile(r"\([^()]*\)"), re.compile(r"\[[^\[\]]*\]"))
_IDENTIFIER = re.compile(r"[A-Za-z_][\w.:]*")

HeaderReader = Callable[[Component], str]


class TypeMembers:
    """The methods and declared bases of every type among one language family's components.

    A type is keyed by the id its members name as parent. Members written apart from the
    declaration (an extension, an `impl` block, an out-of-line definition, a partial class)
    join it only when exactly one declared type has that name.
    """

    def __init__(self, read_header: HeaderReader):
        self._read_header = read_header
        self._by_id: Dict[str, Component] = {}
        self._method_components: List[Component] = []
        self._declarations: Dict[str, List[Component]] = defaultdict(list)
        self._keys_by_name: Dict[str, List[str]] = defaultdict(list)
        self._methods: Dict[str, Dict[str, str]] = defaultdict(dict)
        self._members: Dict[str, List[str]] = defaultdict(list)
        self._key_of_parent: Dict[str, str] = {}
        self._functions: Dict[str, List[Component]] = defaultdict(list)
        self._bases: Dict[str, List[str]] = {}
        self._methods_by_name: Dict[str, List[Component]] = defaultdict(list)

    def add(self, component: Component) -> None:
        self._by_id[component.id] = component
        if component.type not in _CALLABLE_KINDS:
            self._declare(component)
        elif component.type in _METHOD_KINDS:
            self._method_components.append(component)

    def index_methods(self) -> None:
        """Give each method to its type, once every component has been added."""
        for component in self._method_components:
            name = component.get_simple_name()
            if self._is_written_in_a_type(component):
                key = self._key(component.parent_component)
                self._methods[key].setdefault(name, component.id)
                self._members[key].append(component.id)
                self._methods_by_name[name].append(component)
            elif not component.parent_component:
                self._functions[name].append(component)

    def _is_written_in_a_type(self, component: Component) -> bool:
        parent = self._by_id.get(component.parent_component or "")
        return bool(component.parent_component) and (
            parent is None or parent.type not in _CALLABLE_KINDS
        )

    def _declare(self, component: Component) -> None:
        name = component.get_simple_name()
        keys = self._keys_by_name[name]
        key = component.id
        if keys and component.language == "csharp" and self._is_partial(component, name):
            key = keys[0]
        if key not in keys:
            keys.append(key)
        self._key_of_parent[component.id] = key
        self._declarations[key].append(component)

    def _is_partial(self, component: Component, name: str) -> bool:
        before_name = self._read_header(component).partition(name)[0]
        return before_name.split()[-2:-1] == ["partial"]

    def _key(self, parent_id: str) -> str:
        key = self._key_of_parent.get(parent_id)
        if key is None:
            declared = self._keys_by_name.get(_type_name(parent_id), [])
            key = declared[0] if len(declared) == 1 else parent_id
            self._key_of_parent[parent_id] = key
        return key

    def type_of(self, component_id: str) -> Optional[str]:
        """The type whose code this is, looking out of any nested function."""
        component = self._by_id.get(component_id)
        while component is not None and component.parent_component:
            parent = self._by_id.get(component.parent_component)
            if parent is None or parent.type not in _CALLABLE_KINDS:
                return self._key(component.parent_component)
            component = parent
        return None

    def enclosing_types(self, type_key: str) -> List[str]:
        """The type itself and then each type it is declared inside."""
        keys = [type_key]
        while declarations := self._declarations.get(keys[-1]):
            outer = declarations[0].parent_component
            if not outer or self._key(outer) in keys:
                break
            keys.append(self._key(outer))
        return keys

    def methods_of(self, type_key: str) -> List[str]:
        return self._members.get(type_key, [])

    def is_method_of_a_type(self, component_id: str) -> bool:
        component = self._by_id.get(component_id)
        return (
            component is not None
            and component.type == ComponentType.METHOD
            and self._is_written_in_a_type(component)
        )

    def only_static_method(self, name: str) -> Optional[str]:
        methods = self._methods_by_name.get(name, ())
        if len(methods) == 1 and methods[0].attributes.is_static:
            return methods[0].id
        return None

    def type_name(self, type_key: str) -> str:
        return _type_name(type_key)

    def free_function(self, name: str, caller_id: str) -> Optional[str]:
        """The function outside every type that a bare call reaches, the caller's file first."""
        candidates = [c for c in self._functions.get(name, ()) if c.id != caller_id]
        caller = self._by_id.get(caller_id)
        for component in candidates:
            if caller is not None and component.file_path == caller.file_path:
                return component.id
        return candidates[0].id if candidates else None

    def find_method(self, type_key: str, name: str) -> Optional[str]:
        """The method of this name in the type, else in its nearest declared base.

        None when no declared type on the way has it, or two at the same distance do.
        """
        level, seen = [type_key], {type_key}
        while level:
            found = {
                self._methods[key][name] for key in level if name in self._methods.get(key, {})
            }
            if found:
                return found.pop() if len(found) == 1 else None
            level = [base for key in level for base in self._bases_of(key) if base not in seen]
            seen.update(level)
        return None

    def _bases_of(self, type_key: str) -> List[str]:
        if type_key not in self._bases:
            bases: List[str] = []
            for declaration in self._declarations.get(type_key, ()):
                for name in _base_names(declaration, self._read_header(declaration)):
                    base = self._resolve_base(name, declaration)
                    if base and base != type_key and base not in bases:
                        bases.append(base)
            self._bases[type_key] = bases
        return self._bases[type_key]

    def _resolve_base(self, name: str, declaration: Component) -> Optional[str]:
        keys = self._keys_by_name.get(name, [])
        in_file = [
            key for key in keys if self._by_id[key].file_path == declaration.file_path
        ]
        chosen = in_file or keys
        return chosen[0] if len(chosen) == 1 else None


def _type_name(type_id: str) -> str:
    return type_id.rsplit(".", 1)[-1].split("#")[0]


def _base_names(declaration: Component, header: str) -> List[str]:
    """The names a type's declaration lists as its bases, read from its opening lines."""
    if declaration.language == "ruby":
        return [
            decorator.split()[-1].split("::")[-1]
            for decorator in declaration.attributes.decorators or ()
            if decorator.startswith(("inherits ", "include "))
        ]
    name = declaration.get_simple_name()
    _, found, after_name = header.partition(name) if name else ("", "", "")
    if not found:
        return []
    if declaration.language == "python":
        listed = re.match(r"\s*\(([^)]*)\)", _without_groups(after_name, _NESTED_GROUPS[2:]))
        heritage = ",".join(
            part for part in listed.group(1).split(",") if "=" not in part
        ) if listed else ""
    else:
        heritage = _without_groups(after_name, _NESTED_GROUPS).split("{")[0].split(";")[0]
        if not _HERITAGE_START.match(heritage):
            return []
    return [re.split(r"\.|::", name)[-1] for name in _IDENTIFIER.findall(heritage)]


def _without_groups(text: str, patterns: tuple) -> str:
    """The text with every bracketed group removed, innermost first."""
    removed = 1
    while removed:
        removed = 0
        for pattern in patterns:
            text, count = pattern.subn("", text)
            removed += count
    return text
