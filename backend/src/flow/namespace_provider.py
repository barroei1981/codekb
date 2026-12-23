"""Which components a kind of member reference can name, and by which names."""

from collections.abc import Callable
from dataclasses import dataclass

from ..core.models import Component


@dataclass(frozen=True)
class NamespaceProvider:
    """The components carrying ``decorator``, named in ``namespace`` by every key.

    A ``scoped`` namespace also lets a reference find a component of its own member first.
    """

    namespace: str
    decorator: str
    keys: Callable[[Component], tuple[str, ...]]
    scoped: bool
