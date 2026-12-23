"""Which components a kind of member reference can name, and by which names."""

from collections.abc import Callable
from dataclasses import dataclass

from ..core.models import Component


@dataclass(frozen=True)
class NamespaceProvider:
    """The components carrying ``decorator``, named in ``namespace`` by every key.

    A ``scoped`` provider names its components only for references in their own member, and
    those are looked at first.
    """

    namespace: str
    decorator: str
    keys: Callable[[Component], tuple[str, ...]]
    scoped: bool
