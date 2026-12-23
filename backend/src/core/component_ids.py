"""The overload discriminator of a component id, which depends on the language's names."""

# Separates an overload discriminator from the bare name in an id's trailing
# segment (`Repo.Save#a1b2`), so the bare name is recoverable from the id alone.
DISAMBIG_SEP = "#"
# "#" is a national character of a JCL name; "~" can never be part of one.
_JCL_DISAMBIG_SEP = "~"


def discriminator_sep(language: str) -> str:
    return _JCL_DISAMBIG_SEP if language == "jcl" else DISAMBIG_SEP


def strip_discriminator(segment: str, language: str) -> str:
    """The bare name of an id's trailing segment."""
    return segment.split(discriminator_sep(language), 1)[0]
