"""The enumerations of the core models."""

from enum import Enum


class ComponentType(Enum):
    """Enumeration of supported component types."""

    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"
    MODULE = "module"
    INTERFACE = "interface"
    VARIABLE = "variable"
    CONSTANT = "constant"
    ENUM = "enum"
    CONSTRUCTOR = "constructor"
    DOCUMENT = "document"
    API_SPEC = "api_spec"


class Visibility(Enum):
    """Enumeration of component visibility levels."""

    PUBLIC = "public"
    PRIVATE = "private"
    PROTECTED = "protected"
    INTERNAL = "internal"
    PACKAGE = "package"


class CallType(Enum):
    """Enumeration of call relationship types."""

    DIRECT = "direct"
    CONDITIONAL = "conditional"
    LOOP = "loop"
    RECURSIVE = "recursive"


class CouplingStrength(Enum):
    """Enumeration of dependency coupling strength levels."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
