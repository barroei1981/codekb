"""Component lookup tables and call-name resolution for the flow analyzer."""

from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from ..core.logging_utils import get_logger
from ..core.models import Component, ComponentType
from ..core.tree_sitter_wrapper import tree_cache_key
from ..parsers.base_parser import parsed_source
from .call_extraction import extract_calls_from_ast
from .cloudformation_flow_support import add_template_name
from .cobol_flow_support import add_cobol_paragraph
from .csharp_flow_support import (
    CSharpTypeDeclarations,
    ExtensionMethodIndex,
    extract_csharp_extension_receiver_type,
)
from .dart_type_flow_support import extract_dart_field_assignments
from .flow_language import flow_language
from .java_flow_support import extract_java_field_assignments
from .python_flow_support import extract_instance_assignments
from .ruby_flow_support import extract_ruby_instance_assignments
from .sql_flow_support import add_sql_object_name
from .type_members import TypeMembers
from .typescript_flow_support import extract_typescript_field_assignments

if TYPE_CHECKING:
    from .flow_analyzer import FlowAnalyzer

logger = get_logger(__name__)

# Languages where an unqualified call inside a class can name another member of it.
_BARE_CALLS_REACH_MEMBERS = frozenset(
    "java csharp cpp kotlin dart c scala groovy swift objective-c ruby".split()
)

# What a language calls the caller's own instance in front of a method name.
_OWN_INSTANCE = {language: "self" for language in ("python", "ruby", "php", "rust", "swift")}

_CALLABLE_KINDS = frozenset(
    {ComponentType.FUNCTION, ComponentType.METHOD, ComponentType.CONSTRUCTOR}
)
_VALUE_KINDS = frozenset({ComponentType.VARIABLE, ComponentType.CONSTANT})


def build_component_lookup(analyzer: "FlowAnalyzer", components: List[Component]) -> Dict[str, str]:
    """Build call-name indexes for all components in linear passes.

    Call sites use several aliases (simple names, ``self.method``, static
    class calls, and instance-variable calls).  Build the supporting
    indexes once instead of scanning every component for every method.
    """
    component_lookup: Dict[str, str] = {}
    methods_by_class_suffix: Dict[str, List[Component]] = defaultdict(list)
    analyzer._typed_method_lookup = {}
    analyzer._file_and_parent_by_id = {}
    analyzer._ids_by_file_and_name = defaultdict(list)
    csharp_types = CSharpTypeDeclarations(components)
    analyzer._ambiguous_csharp_types = csharp_types.ambiguous
    # C# extension methods by bare name, matched to a call by receiver type.
    analyzer._extension_methods = ExtensionMethodIndex(csharp_types)
    # Bare-name keys won by a variable/constant, so a same-scope function can take them over.
    value_held_names: Dict[str, Component] = {}

    type_members = TypeMembers(lambda component: declaration_header(analyzer, component))
    analyzer._type_members = type_members

    # Create the base lookup and collect the secondary indexes in one pass.
    for comp in components:
        simple_name = comp.get_simple_name()
        component_lookup[comp.id] = comp.id
        type_members.add(comp)
        add_sql_object_name(component_lookup, comp)
        add_cobol_paragraph(component_lookup, comp)
        add_template_name(
            component_lookup, comp, analyzer._tree_sitter_wrapper.language_parsers
        )
        analyzer._file_and_parent_by_id[comp.id] = (
            comp.file_path,
            comp.parent_component,
            comp.language,
        )
        component_lookup[f"{comp.type.value}:{simple_name}"] = comp.id
        if comp.type in (ComponentType.FUNCTION, ComponentType.METHOD):
            analyzer._ids_by_file_and_name[(comp.file_path, simple_name)].append(
                (comp.id, comp.parent_component)
            )
            if comp.attributes.is_extension:
                analyzer._extension_methods.add(
                    simple_name, extension_receiver_type(analyzer, comp), comp.id
                )

        # Preserve the existing first-component-wins behavior for an
        # ambiguous unqualified simple name.
        if simple_name not in component_lookup:
            component_lookup[simple_name] = comp.id
            if comp.type in _VALUE_KINDS:
                value_held_names[simple_name] = comp
        elif comp.type in _CALLABLE_KINDS:
            holder = value_held_names.get(simple_name)
            # A field and a method sharing a name in one scope: a call means the method.
            if (
                holder is not None
                and component_lookup[simple_name] == holder.id
                and holder.file_path == comp.file_path
                and holder.parent_component == comp.parent_component
            ):
                component_lookup[simple_name] = comp.id
                del value_held_names[simple_name]

        if (
            comp.type == ComponentType.CONSTRUCTOR
            and comp.language == "dart"
            and comp.parent_component
        ):
            # Dart alone calls a constructor by a name other than its class's:
            # `Store.named(1)`, and `Store()` whose member name is `new`.
            # Without both keys the resolver matches nothing and the edge is lost.
            class_name = comp.parent_component.split(".")[-1]
            component_lookup[f"{class_name}.{simple_name}"] = comp.id
            if simple_name == "new":
                component_lookup[class_name] = comp.id

        if comp.type == ComponentType.METHOD and comp.parent_component:
            class_name = comp.parent_component.split(".")[-1]

            # NB: no `{class_name.lower()}.{method}` key. Lowercasing the
            # class name is another coincidental receiver-name guess — it
            # binds a receiver that merely spells the class name in lower
            # case (a `CheckoutItem` lambda parameter named `item`) to that
            # class (`Item.getTotalCost`), a false edge. An all-lowercase
            # receiver that is genuinely an instance is resolved by its
            # tracked type or a scoped field key, not by this. The exact-case
            # `Class.m` (explicit class-qualified call) stays; a call on the own
            # instance is resolved per caller, never by a key all classes share.
            component_lookup[f"{class_name}.{simple_name}"] = comp.id

            # extract_instance_assignments previously matched methods with
            # parent_component.endswith(f".{class_name}").  Index every
            # suffix that begins after a dot to preserve that behavior for
            # both simple (Class) and qualified (module.Class) call names.
            parent = comp.parent_component
            for dot_index, char in enumerate(parent):
                if char == "." and dot_index + 1 < len(parent):
                    class_suffix = parent[dot_index + 1 :]
                    methods_by_class_suffix[class_suffix].append(comp)
                    analyzer._typed_method_lookup.setdefault(
                        f"{class_suffix}.{simple_name}", comp.id
                    )

    # Note: a `receiver.method` call whose receiver TYPE is unknown is left
    # unresolved on purpose. We used to alias `<var>.<method>` to a class
    # whose name merely matched the variable's name case-insensitively (a
    # global, unscoped guess), which bound e.g. a `CheckoutItem` lambda
    # parameter named `item` to an unrelated `Item` client model. A
    # coincidental same-name edge is worse than a missing one, so type-based
    # resolution (_resolve_call_with_types) and the scoped field/instance
    # mechanisms below are the only ways a qualified call resolves.
    type_members.index_methods()
    add_instance_attribute_mappings(analyzer, component_lookup, components, methods_by_class_suffix)
    build_scoped_lookup(analyzer, component_lookup, components)

    return component_lookup


def process_file_components(
    analyzer: "FlowAnalyzer",
    file_components: List[Component],
    component_lookup: Dict[str, str],
    all_components: List[Component],
) -> None:
    """Process all components in a single file with shared AST."""
    if not file_components:
        return

    file_path = file_components[0].file_path
    language = file_components[0].language

    # Get or parse AST for this file
    cache_key = tree_cache_key(file_path, language)
    if cache_key not in analyzer._file_cache:
        try:
            parse_result = analyzer._tree_sitter_wrapper.parse_file(file_path, language)
            analyzer._file_cache[cache_key] = parsed_source(parse_result)
        except Exception as e:
            logger.warning(f"Failed to parse {file_path}: {e}")
            return

    syntax_tree = analyzer._file_cache[cache_key]

    # Process each component in this file
    for component in file_components:
        calls_with_lines = extract_calls_from_ast(
            analyzer,
            syntax_tree,
            component.line_number - 1,  # Convert to 0-based
            component.end_line_number - 1,
            component_lookup,
            component.id,
            language,
            all_components,
        )

        # Remove duplicates while preserving order
        seen = set()
        unique_calls = []
        for call, line in calls_with_lines:
            if (call, line) not in seen:
                seen.add((call, line))
                unique_calls.append((call, line))

        analyzer._call_graph[component.id] = unique_calls


def reprocess_with_inferred_types(
    analyzer: "FlowAnalyzer",
    file_components: List[Component],
    component_lookup: Dict[str, str],
    all_components: List[Component],
) -> None:
    """Re-process components that have inferred parameter types."""
    if not file_components:
        return

    file_path = file_components[0].file_path
    language = file_components[0].language
    cache_key = f"{file_path}:{language}"
    syntax_tree = analyzer._file_cache.get(cache_key)

    if not syntax_tree:
        return

    # Only re-process components with inferred types. The Dart named-argument
    # map is checked too: a function inferred only from a named argument has
    # no positional entry, and would otherwise never be re-processed.
    for component in file_components:
        if (
            component.id in analyzer._inferred_param_types
            or component.id in analyzer._dart_inferred_named_param_types
        ):
            logger.debug(f"Re-processing {component.id} with inferred types")
            calls_with_lines = extract_calls_from_ast(
                analyzer,
                syntax_tree,
                component.line_number - 1,
                component.end_line_number - 1,
                component_lookup,
                component.id,
                language,
                all_components,
            )

            # Remove duplicates
            seen = set()
            unique_calls = []
            for call, line in calls_with_lines:
                if (call, line) not in seen:
                    seen.add((call, line))
                    unique_calls.append((call, line))

            analyzer._call_graph[component.id] = unique_calls


def build_scoped_lookup(
    analyzer: "FlowAnalyzer", component_lookup: Dict[str, str], components: List[Component]
) -> None:
    """Build nested-function aliases without parent-by-child cross scans."""
    component_ids = {comp.id for comp in components}
    for nested in components:
        parent_id = nested.parent_component
        if not parent_id or parent_id not in component_ids:
            continue
        simple_name = nested.get_simple_name()
        component_lookup[f"{parent_id}::{simple_name}"] = nested.id


def resolve_extension_call(
    analyzer: "FlowAnalyzer", call_name: str, local_var_types: Dict[str, str]
) -> Optional[str]:
    """Resolve a C# instance-style extension-method call by the receiver's type.

    `value.Slugify()` is defined as a static method on an unrelated class, so
    neither type-based nor dotted-name resolution binds it. Only verified
    extension methods are indexed, so this does not reintroduce the general
    strip-the-receiver guess that produces false edges for ordinary calls.
    See ExtensionMethodIndex.resolve for how one candidate is chosen.
    """
    receiver = call_name.rsplit(".", 1)[0] if "." in call_name else ""
    receiver_type = local_var_types.get(receiver)
    if (
        receiver_type is None
        and receiver not in analyzer._ambiguous_csharp_types
        and analyzer._extension_methods.is_type_name(receiver)
    ):
        # A static extension member (`Order.Create()`) names the type itself.
        receiver_type = receiver
    return analyzer._extension_methods.resolve(call_name, receiver_type)


def extension_receiver_type(analyzer: "FlowAnalyzer", component: Component) -> Optional[str]:
    """Type of an extension method's `this` parameter, read from its file's AST."""
    try:
        syntax_tree = get_cached_syntax_tree(analyzer, component)
        return extract_csharp_extension_receiver_type(
            syntax_tree, component.line_number - 1, analyzer._get_node_text_simple
        )
    except Exception as e:
        logger.debug(f"No receiver type for extension method {component.id}: {e}")
        return None


def resolve_call_with_scope(
    analyzer: "FlowAnalyzer",
    call_name: str,
    caller_component: str,
    component_lookup: Dict[str, str],
) -> Optional[str]:
    """Resolve call name considering scope hierarchy."""
    # First try scoped resolution
    scoped_key = f"{caller_component}::{call_name}"
    if scoped_key in component_lookup:
        return component_lookup[scoped_key]

    caller = analyzer._file_and_parent_by_id.get(caller_component)
    if caller is not None:
        members = analyzer._type_members
        receiver, _, method_name = call_name.rpartition(".")
        own_type = members.type_of(caller_component)
        language = caller[2]
        if receiver == _OWN_INSTANCE.get(language, "this"):
            return members.find_method(own_type, method_name) if own_type else None
        if own_type and receiver == members.type_name(own_type):
            own_method = members.find_method(own_type, method_name)
            if own_method:
                return own_method
        if not receiver:
            return resolve_bare_call(analyzer, call_name, caller_component, component_lookup)

    return resolve_by_name(analyzer, call_name, caller_component, component_lookup)


def resolve_bare_call(
    analyzer: "FlowAnalyzer",
    call_name: str,
    caller_component: str,
    component_lookup: Dict[str, str],
) -> Optional[str]:
    """Resolve a call with no receiver, which never means a method of an unrelated type."""
    members = analyzer._type_members
    language = analyzer._file_and_parent_by_id[caller_component][2]
    own_type = members.type_of(caller_component)
    if own_type and language in _BARE_CALLS_REACH_MEMBERS:
        for type_key in members.enclosing_types(own_type):
            own_method = members.find_method(type_key, call_name)
            if own_method:
                return own_method
    target = resolve_by_name(analyzer, call_name, caller_component, component_lookup)
    if not target or not members.is_method_of_a_type(target):
        return target
    function = members.free_function(call_name, caller_component)
    if function or language not in _BARE_CALLS_REACH_MEMBERS:
        return function
    # What an import can name without its type: a static method no other type also has.
    return members.only_static_method(call_name)


def resolve_by_name(
    analyzer: "FlowAnalyzer",
    call_name: str,
    caller_component: str,
    component_lookup: Dict[str, str],
) -> Optional[str]:
    """The component indexed under the call's name, the caller's own file first."""
    target = component_lookup.get(call_name)
    caller = analyzer._file_and_parent_by_id.get(caller_component)
    resolved = analyzer._file_and_parent_by_id.get(target) if target else None
    if caller is None or resolved is None or resolved[0] == caller[0]:
        return target
    # A same-named function in the caller's own file shadows the one elsewhere.
    return same_file_function(analyzer, call_name, caller_component, caller) or target


def same_file_function(
    analyzer: "FlowAnalyzer",
    call_name: str,
    caller_component: str,
    caller: Tuple[Path, Optional[str], str],
) -> Optional[str]:
    """The function or method named call_name that a bare call in the caller's file reaches."""
    caller_file, caller_parent, language = caller
    # Only these languages let a bare call inside a class reach its own members.
    scopes = (caller_parent, None) if language in _BARE_CALLS_REACH_MEMBERS else (None,)
    candidates = analyzer._ids_by_file_and_name.get((caller_file, call_name), ())
    for scope in scopes:
        for cid, parent in candidates:
            if parent == scope and cid != caller_component:
                return cid
    return None


def add_instance_attribute_mappings(
    analyzer: "FlowAnalyzer",
    component_lookup: Dict[str, str],
    all_components: List[Component],
    methods_by_class_suffix: Dict[str, List[Component]],
) -> None:
    """Add mappings for instance attribute method calls like self._attr.method.

    Ruby is handled once per file rather than once per constructor: its
    instance variables are frequently established outside ``initialize`` (a
    memoized ``@client ||= Client.new`` in any method), so keying off the
    constructor alone would miss them.

    Dart likewise once per file, for a different reason: its fields are typed
    at class level with no constructor involvement in the commonest form.
    """
    ruby_files_seen: Set[Tuple[Any, str]] = set()
    dart_files_seen: Set[Tuple[Any, str]] = set()
    ts_files_seen: Set[Tuple[Any, str]] = set()
    java_files_seen: Set[Tuple[Any, str]] = set()
    attribute_targets: Dict[str, Set[str]] = defaultdict(set)

    for comp in all_components:
        if comp.language == "ruby":
            if comp.type in _CALLABLE_KINDS:
                add_own_ruby_attributes(
                    analyzer, component_lookup, comp, methods_by_class_suffix, attribute_targets
                )
            file_key = (comp.file_path, comp.language)
            if file_key in ruby_files_seen:
                continue
            ruby_files_seen.add(file_key)
            try:
                syntax_tree = get_cached_syntax_tree(analyzer, comp)
                extract_ruby_instance_assignments(
                    syntax_tree,
                    component_lookup,
                    methods_by_class_suffix,
                    analyzer._get_node_text_simple,
                )
            except Exception as e:
                logger.debug(f"Failed to map Ruby instance attributes in {comp.file_path}: {e}")
            continue

        if comp.language == "dart":
            file_key = (comp.file_path, comp.language)
            if file_key in dart_files_seen:
                continue
            dart_files_seen.add(file_key)
            try:
                syntax_tree = get_cached_syntax_tree(analyzer, comp)
                extract_dart_field_assignments(
                    syntax_tree,
                    comp,
                    component_lookup,
                    methods_by_class_suffix,
                    analyzer._get_node_text_simple,
                )
            except Exception as e:
                logger.debug(f"Failed to map Dart field types in {comp.file_path}: {e}")
            continue

        if flow_language(comp.language) in ("typescript", "javascript"):
            # Once per file: a TS field is typed at class level (a field
            # definition or a constructor parameter property), with no
            # per-method involvement — the same shape as Dart.
            file_key = (comp.file_path, comp.language)
            if file_key in ts_files_seen:
                continue
            ts_files_seen.add(file_key)
            try:
                syntax_tree = get_cached_syntax_tree(analyzer, comp)
                extract_typescript_field_assignments(
                    syntax_tree,
                    comp,
                    component_lookup,
                    methods_by_class_suffix,
                    analyzer._get_node_text_simple,
                )
            except Exception as e:
                logger.debug(f"Failed to map TypeScript field types in {comp.file_path}: {e}")
            continue

        if comp.language == "java":
            # Once per file: a Java field is typed at class level (a field
            # declaration), with no per-method involvement — the same shape
            # as Dart.
            file_key = (comp.file_path, comp.language)
            if file_key in java_files_seen:
                continue
            java_files_seen.add(file_key)
            try:
                syntax_tree = get_cached_syntax_tree(analyzer, comp)
                extract_java_field_assignments(
                    syntax_tree,
                    comp,
                    component_lookup,
                    methods_by_class_suffix,
                    analyzer._get_node_text_simple,
                )
            except Exception as e:
                logger.debug(f"Failed to map Java field types in {comp.file_path}: {e}")
            continue

        if comp.type == ComponentType.METHOD and comp.get_simple_name() == "__init__":
            try:
                # Reuse the shared per-file AST cache instead of re-parsing the
                # file once per __init__ method. This also pre-populates the
                # cache so the later call-extraction pass reuses the same tree.
                # The AST is identical to a fresh parse, so the instance-attribute
                # mappings (and thus the call graph) are unchanged.
                syntax_tree = get_cached_syntax_tree(analyzer, comp)
                assigned: Dict[str, str] = {}
                extract_instance_assignments(
                    syntax_tree,
                    assigned,
                    methods_by_class_suffix,
                    analyzer._get_node_text_simple,
                    range(comp.line_number - 1, comp.end_line_number),
                )
                add_scoped_attributes(
                    analyzer, component_lookup, comp, assigned, attribute_targets
                )
            except Exception as e:
                logger.debug(f"Failed to parse __init__ method {comp.id}: {e}")

    # A key two classes type differently names neither: only each class's scoped key remains.
    for key, targets in attribute_targets.items():
        if len(targets) == 1:
            component_lookup[key] = next(iter(targets))
        else:
            component_lookup.pop(key, None)


def add_own_ruby_attributes(
    analyzer: "FlowAnalyzer",
    component_lookup: Dict[str, str],
    method: Component,
    methods_by_class_suffix: Dict[str, List[Component]],
    attribute_targets: Dict[str, Set[str]],
) -> None:
    """Key the ``@ivar`` calls of a class by what its own methods assign to them."""
    try:
        assigned: Dict[str, str] = {}
        extract_ruby_instance_assignments(
            get_cached_syntax_tree(analyzer, method),
            assigned,
            methods_by_class_suffix,
            analyzer._get_node_text_simple,
            range(method.line_number - 1, method.end_line_number),
        )
        add_scoped_attributes(analyzer, component_lookup, method, assigned, attribute_targets)
    except Exception as e:
        logger.debug(f"Failed to map Ruby instance attributes of {method.id}: {e}")


def add_scoped_attributes(
    analyzer: "FlowAnalyzer",
    component_lookup: Dict[str, str],
    method: Component,
    assigned: Dict[str, str],
    attribute_targets: Dict[str, Set[str]],
) -> None:
    """Key what one method assigns for every method of the same type."""
    own_type = analyzer._type_members.type_of(method.id)
    for key, target in assigned.items():
        attribute_targets[key].add(target)
        for member in analyzer._type_members.methods_of(own_type) if own_type else ():
            component_lookup[f"{member}::{key}"] = target


def declaration_header(analyzer: "FlowAnalyzer", component: Component) -> str:
    """The opening lines of a type declaration, as far as its body is likely to start."""
    try:
        root = get_cached_syntax_tree(analyzer, component)
        lines = root.text.decode("utf-8", errors="replace").split("\n")
        first = component.line_number - 1 - root.start_point[0]
        last = min(component.end_line_number - root.start_point[0], first + 10)
        return "\n".join(lines[first:last])
    except Exception as e:
        logger.debug(f"No declaration header for {component.id}: {e}")
        return ""


def get_cached_syntax_tree(analyzer: "FlowAnalyzer", component: Component) -> Any:
    """Return the parsed tree for a component's file, populating the cache.

    Shares the per-file AST cache with the later call-extraction pass so a
    file is parsed at most once per run.
    """
    cache_key = tree_cache_key(component.file_path, component.language)
    syntax_tree = analyzer._file_cache.get(cache_key)
    if syntax_tree is None:
        parse_result = analyzer._tree_sitter_wrapper.parse_file(
            component.file_path, component.language
        )
        syntax_tree = parsed_source(parse_result)
        analyzer._file_cache[cache_key] = syntax_tree
    return syntax_tree
