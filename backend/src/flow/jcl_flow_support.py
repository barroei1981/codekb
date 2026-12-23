"""Which JCL procedures and include members a member reference can name."""

from ..core.models import Component
from .namespace_provider import NamespaceProvider


def _label_and_member(procedure: Component) -> tuple[str, ...]:
    """A cataloged procedure answers to its PROC label and to the member that holds it."""
    if procedure.parent_component:
        return ()
    return (procedure.id.rsplit(".", 1)[-1].upper(), procedure.file_path.stem.upper())


def _instream_label(procedure: Component) -> tuple[str, ...]:
    """A procedure written inside a job is known only within that job's member."""
    return (procedure.id.rsplit(".", 1)[-1].upper(),) if procedure.parent_component else ()


def _member_name(component: Component) -> tuple[str, ...]:
    return (component.file_path.stem.upper(),)


INSTREAM_PROCEDURE_PROVIDER = NamespaceProvider(
    "procedure", "jcl_proc", _instream_label, scoped=True
)
CATALOGED_PROCEDURE_PROVIDER = NamespaceProvider(
    "procedure", "jcl_proc", _label_and_member, scoped=False
)
INCLUDE_PROVIDER = NamespaceProvider("include", "jcl_include", _member_name, scoped=False)
