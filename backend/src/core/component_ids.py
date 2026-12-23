"""Reading names out of component ids; what separates them depends on the language's names."""

NAME_SEP = "."  # separates dotted segments within a local id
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


def terraform_address(local_id: str) -> str:
    """Return the Terraform reference address held at the end of a local id.

    Works for V1 ids (`aws_s3_bucket.logs`) and V2 ids
    (`main_<hash>.aws_s3_bucket.logs`). Taken from the END of the id because a
    V2 file prefix can itself contain dots (`network.prod_<hash>`).
    `data.TYPE.NAME` is three segments; every other address (TYPE.NAME, var.X,
    local.X, module.X, output.X, provider.X) is two.
    """
    parts = local_id.split(NAME_SEP)
    if len(parts) >= 3 and parts[-3] == "data":
        return NAME_SEP.join(parts[-3:])
    return NAME_SEP.join(parts[-2:])
