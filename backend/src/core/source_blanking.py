"""Length-preserving removal of source text a grammar cannot read."""


def blank(span: bytes) -> bytes:
    """Overwrite a byte span with spaces, preserving newlines (and length)."""
    return bytes(b if b in (0x0A, 0x0D) else 0x20 for b in span)
