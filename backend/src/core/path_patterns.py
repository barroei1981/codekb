"""Exclusion-pattern compiler: a practical gitignore subset translated to anchored regexes."""

import re
from dataclasses import dataclass, field
from typing import List, NamedTuple, Optional, Pattern, Tuple

MAX_LINE_LENGTH = 512

DEPLOYMENT_ORIGIN = "deployment"


class _ExcludeRule(NamedTuple):
    """A compiled exclusion pattern.

    Attributes:
        regex: Anchored regex the target string must fully match.
        match_basename: When True the regex is tested against a path's basename
            (a pattern with no ``/``, matching at any depth). When False it is
            tested against the path relative to the scan root (a path pattern).
        dir_only: When True the rule only excludes directories (pattern ended
            with ``/``).
        source: The pattern text as compiled (without a negation marker or an
            escape backslash), for logging and for segment-wise comparison.
        negate: True for a ``!`` rule, which re-includes what it matches.
        origin: Where the pattern came from: ``deployment``, ``repository`` or
            ``space``.
    """

    regex: Pattern[str]
    match_basename: bool
    dir_only: bool
    source: str
    negate: bool = False
    origin: str = DEPLOYMENT_ORIGIN


class PatternError(NamedTuple):
    """A rejected line of an ignore file, numbered from 1."""

    line: int
    reason: str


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


def compile_pattern(pattern: str, *, origin: str) -> Optional[_ExcludeRule]:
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
      * Only for a repository or space pattern: a leading ``!`` makes a
        negation rule, and a backslash before a leading ``#`` or ``!`` makes
        it a literal character. A deployment pattern keeps ``!`` literal.

    Returns None for an empty/whitespace pattern.
    """
    pattern = pattern.strip()
    negate = False
    if origin != DEPLOYMENT_ORIGIN:
        if pattern.startswith("!"):
            negate = True
            pattern = pattern[1:]
        elif pattern.startswith(("\\#", "\\!")):
            pattern = pattern[1:]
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
        regex=regex,
        match_basename=match_basename,
        dir_only=dir_only,
        source=pattern,
        negate=negate,
        origin=origin,
    )


_CHARACTER_CLASS = re.compile(r"\[[^\]]+\]")


def _line_rejection(line: str, origin: str) -> Optional[str]:
    if len(line) > MAX_LINE_LENGTH:
        return f"line longer than {MAX_LINE_LENGTH} characters"
    if _CHARACTER_CLASS.search(line):
        return "character classes are not supported"
    if ".." in line.removeprefix("!").split("/"):
        return "'..' segments are not supported"
    if compile_pattern(line, origin=origin) is None:
        return "empty pattern"
    return None


def parse_ignore_lines(text: str, *, origin: str) -> Tuple[List[str], List[PatternError]]:
    """Split ignore-file text into its valid pattern lines and its rejected lines.

    Blank lines and ``#`` comments are skipped. A valid line is returned as
    written (``!`` and escapes intact) so that ``compile_pattern`` can read it.
    """
    valid_lines: List[str] = []
    errors: List[PatternError] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        reason = _line_rejection(line, origin)
        if reason is None:
            valid_lines.append(line)
        else:
            errors.append(PatternError(line=line_number, reason=reason))
    return valid_lines, errors


def _rule_could_match_below(rule: _ExcludeRule, directory_segments: List[str]) -> bool:
    """Whether a negation rule may match a path somewhere under the directory.

    Compares the rule's leading segments with the directory's, segment by
    segment as globs, up to the rule's first ``**`` or its end.
    """
    if rule.match_basename:
        return True
    rule_segments = rule.source.strip("/").split("/")
    for index, directory_segment in enumerate(directory_segments):
        if index >= len(rule_segments):
            return False
        rule_segment = rule_segments[index]
        if "**" in rule_segment:
            return True
        if not re.fullmatch(_glob_to_regex(rule_segment), directory_segment):
            return False
    return len(rule_segments) > len(directory_segments)


@dataclass(frozen=True)
class IgnorePatternSet:
    """The effective exclusion rules of one run, in the order they are evaluated.

    Deployment patterns come first, then the repository's ``.codekbignore``,
    then the space's own patterns; the last rule that matches a path decides.
    """

    deployment: List[str]
    repository: List[str] = field(default_factory=list)
    space: List[str] = field(default_factory=list)
    rules: Tuple[_ExcludeRule, ...] = field(init=False)

    def __post_init__(self) -> None:
        compiled = (
            compile_pattern(pattern, origin=origin)
            for origin, patterns in (
                (DEPLOYMENT_ORIGIN, self.deployment),
                ("repository", self.repository),
                ("space", self.space),
            )
            for pattern in patterns
        )
        object.__setattr__(self, "rules", tuple(rule for rule in compiled if rule is not None))

    def _decision(self, rel_posix: str, is_dir: bool) -> Tuple[bool, int]:
        """Return (excluded, index of the deciding rule); the index is -1 when none matched."""
        segments = rel_posix.split("/")
        ancestors = [
            (segments[depth], "/".join(segments[: depth + 1])) for depth in range(len(segments) - 1)
        ]
        excluded, deciding_index = False, -1
        for index, rule in enumerate(self.rules):
            matches_path = not (rule.dir_only and not is_dir) and rule.regex.match(
                segments[-1] if rule.match_basename else rel_posix
            )
            matches_ancestor = not rule.negate and any(
                rule.regex.match(name if rule.match_basename else path) for name, path in ancestors
            )
            if matches_path or matches_ancestor:
                excluded, deciding_index = not rule.negate, index
        return excluded, deciding_index

    def decide(self, rel_posix: str, *, is_dir: bool) -> bool:
        """True when the repo-relative POSIX path is excluded."""
        return self._decision(rel_posix, is_dir)[0]

    def prune_directory(self, rel_posix: str) -> bool:
        """True when an excluded directory can be skipped with its whole subtree.

        A directory stays open when a negation rule listed after the deciding
        rule could re-include something below it.
        """
        excluded, deciding_index = self._decision(rel_posix, True)
        if not excluded:
            return False
        segments = rel_posix.split("/")
        return not any(
            rule.negate and _rule_could_match_below(rule, segments)
            for rule in self.rules[deciding_index + 1 :]
        )
