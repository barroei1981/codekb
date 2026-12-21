"""Exclusion-pattern compiler: a practical gitignore subset translated to anchored regexes."""

import re
from typing import List, NamedTuple, Optional, Pattern


class _ExcludeRule(NamedTuple):
    """A compiled exclusion pattern.

    Attributes:
        regex: Anchored regex the target string must fully match.
        match_basename: When True the regex is tested against a path's basename
            (a pattern with no ``/``, matching at any depth). When False it is
            tested against the path relative to the scan root (a path pattern).
        dir_only: When True the rule only excludes directories (pattern ended
            with ``/``).
        source: The original pattern text, for logging/debugging.
    """

    regex: Pattern[str]
    match_basename: bool
    dir_only: bool
    source: str


def _glob_to_regex(glob: str) -> str:
    """Translate a glob (with gitignore-style ``**``) into a regex body.

    Segment-aware: ``*`` and ``?`` never cross ``/``; ``**`` does. Specifically:
      ``**/`` -> zero or more leading path segments
      ``/**`` (trailing) or bare ``**`` -> anything, including ``/``
      ``*`` -> any run of non-separator characters
      ``?`` -> a single non-separator character
    All other characters are matched literally.
    """
    out: List[str] = []
    i, n = 0, len(glob)
    while i < n:
        c = glob[i]
        if c == "*":
            if i + 1 < n and glob[i + 1] == "*":
                # '**' — spans directories
                if i + 2 < n and glob[i + 2] == "/":
                    out.append("(?:.*/)?")  # '**/' -> optional leading segments
                    i += 3
                else:
                    out.append(".*")  # bare or trailing '**'
                    i += 2
            else:
                out.append("[^/]*")  # single-segment wildcard
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def compile_pattern(pattern: str) -> Optional[_ExcludeRule]:
    """Compile one exclusion pattern into an anchored regex rule.

    Semantics (a practical gitignore subset):
      * A pattern with no ``/`` matches a path's BASENAME at any depth
        (e.g. ``node_modules``, ``*.min.js``) — this is the historical
        behavior and covers every built-in default.
      * A pattern containing ``/`` matches the path RELATIVE TO THE SCAN
        ROOT (e.g. ``static/js/*.min.js``, ``src/generated``). A leading
        ``/`` is an explicit root anchor; otherwise it is anchored to the
        root too, matching gitignore.
      * ``**`` spans directories; ``*``/``?`` stay within one segment.
      * A trailing ``/`` restricts the rule to directories.

    Returns None for an empty/whitespace pattern.
    """
    pattern = pattern.strip()
    if not pattern:
        return None

    dir_only = pattern.endswith("/")
    core = pattern.rstrip("/")
    # Anchoring must be decided BEFORE stripping the leading slash: a slash
    # anywhere (leading or interior) makes the pattern relative to the scan
    # root (gitignore rule). Only a pattern with no slash at all is a
    # basename rule that matches at any depth. Deciding after the strip
    # would misread "/foo" as the basename "foo".
    anchored = "/" in core
    core = core.lstrip("/")  # the leading slash was only an anchor marker
    if not core:
        return None

    match_basename = not anchored
    regex = re.compile(f"^{_glob_to_regex(core)}$")
    return _ExcludeRule(
        regex=regex, match_basename=match_basename, dir_only=dir_only, source=pattern
    )
