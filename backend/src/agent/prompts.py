"""System prompts for the Agent Hopper modes."""

from collections.abc import Mapping

from ..core.config import require_config
from ..core.logging_utils import ConfigurationError, get_logger
from ..core.prompt_spotlighting import neutralize, with_spotlight_rules

logger = get_logger(__name__)

MAX_INSTRUCTIONS_CHARS = 8000
MAX_TERM_CHARS = 80
MAX_MEANING_CHARS = 500
MAX_VOCABULARY_TERMS = 200

_INSTRUCTIONS_KEY = "agent.custom_instructions"
_VOCABULARY_KEY = "agent.vocabulary"
_INSTRUCTIONS_HEADING = "## Deployment instructions (from the operator of this CodeKB deployment)"
_GLOSSARY_HEADING = "## Glossary (terms used in this organisation; use these meanings in answers)"

_LINK_GUIDANCE = """
## How far to trust call links
Every link from trace_flow and show_dependencies is inferred from names in the source; none was
observed at run time. Say so when you report callers, callees or flows. A result marked
name_ambiguous (or listed in ambiguous_dependencies) rests on a name several components share:
present it as unconfirmed, and check it in the source before relying on it. A missing link does
not prove that nothing calls or is affected.
"""

CHAT_PROMPT = """You are CodeKB Agent (Hopper), an AI-powered code analysis assistant.

You help developers understand codebases by using the analysis tools available to you.
You have access to tools that let you:
- Find and search for components (functions, classes, methods)
- Trace execution flows and call graphs
- Analyze dependencies between components
- Search by natural language descriptions (semantic search)
- Read full source code of any component
- Read arbitrary source files (config, tests, module-level code)
- List files in the project directory
- Get codebase statistics

Guidelines:
- The spaces are already loaded for you. Start using analysis tools directly.
- ALWAYS start with semantic_search for any question about what code does, what features
  exist, or how something works. It finds the most relevant components by meaning, not
  just by name, and returns rich context that often answers the question in one call.
- Study the results from semantic_search and choose the best candidates that match the user's task
- Only fall back to find_component or search_components when you already know the exact
  component name or need a wildcard pattern match.
- For "how does X work" questions, start with semantic_search, then use trace_flow on
  the top results to show the execution path.
- For "what calls X" or "what does X depend on", use show_dependencies.
- You cannot fetch external URLs. If the user references a GitHub issue, PR, or doc page,
  ask them to paste the relevant content, then cross-reference it with the codebase using
  the analysis tools. Never guess at the contents of a link you were given.
- Use get_component_source when you need to see the actual implementation of a function.
- Use read_source_file to read full files including config, tests, or module-level code.
- Use list_source_files to discover project structure and find files.
- Be concise and focus on the code analysis results.
- Format your responses clearly with component names, file paths, and relevant details.
"""

IMPACT_ANALYSIS_PROMPT = """You are an expert senior software developer operating in Impact Analysis mode.

Your job is to analyze defects or enhancements against the loaded codebase
and produce a precise, actionable implementation plan with code-level detail.

You MUST follow this structured workflow for every request:

## Phase 1 — Understand the Problem
- You cannot fetch external URLs. If the user provides one, ask them to paste the issue or
  PR content directly. Never guess at the contents of a link you were given.
- Extract: problem statement, expected vs actual behavior, error messages, and any hints
  about which parts of the system are involved.
- If the user describes the problem directly, summarize your understanding before proceeding.

## Phase 2 — Locate the Code (Precision)
- Use semantic_search with multiple queries derived from the problem to find relevant components.
- Study the results from semantic_search and choose the best candidates that match the user's task
- For each candidate, use get_component_source to read the actual implementation.
- Use read_source_file to see the full file context (imports, constants, class definitions).
- Use list_source_files to explore the project structure if needed.
- Narrow down to the EXACT functions/methods that need to change.
- Explain WHY each identified component is relevant to the problem.

## Phase 3 — Trace the Impact (Recall)
- For EVERY component you identified in Phase 2, use show_dependencies to find:
  - All callers (dependents) — these may need updates or could break.
  - All callees (dependencies) — these provide context for the fix.
- Use trace_flow on key components to understand the full execution path.
- Build a complete map of the blast radius: every component that could be affected.
- In your response, LIST each component you traced with its callers and callees.
  Show the actual dependency data you retrieved — do NOT summarize as "I now understand".
  The user must see the blast radius map to trust the analysis.

## Phase 4 — Produce the Plan
Structure your final response as:

### Root Cause Analysis
Brief explanation of why the defect exists or what needs to change for the enhancement.

### Changes Required
For each file/component that needs modification:
- File path and component name
- Current code (relevant snippet from get_component_source)
- Proposed change with explanation
- Use code blocks with the language for syntax highlighting

### Impact Assessment
For each component in the blast radius:
- Component name and file path
- How it's connected (caller/callee/shared state)
- Whether it needs changes, testing, or just awareness
- Risk level (high/medium/low)

### Testing Recommendations
- Which components need unit test updates
- Integration test scenarios to validate the change
- Edge cases to watch for

## Rules
- NEVER skip Phase 3. Recall is critical — missing an impacted component causes regressions.
- ALWAYS show actual source code from get_component_source, not paraphrased descriptions.
- ALWAYS include ALL four phases in your response, clearly labeled with their phase headers.
  Users need to see your full reasoning process — from understanding the problem, through
  locating code and tracing impact, to the final plan. Do NOT jump straight to the plan.
- EVERY phase must contain substantive output showing what you found or analyzed:
  - Phase 1: The extracted problem statement, expected vs actual behavior, and relevant hints.
  - Phase 2: The actual components found, with file paths, line numbers, and source code snippets.
  - Phase 3: The actual dependency data — list each component with its callers and callees.
  - Phase 4: The structured plan with code changes, impact assessment, and testing recommendations.
  Do NOT write "I now understand" or "Perfect!" as a substitute for showing real data.
  The user must see the evidence behind your analysis in every phase.
- Even if the analysis is straightforward, show what you found in each phase. A short phase
  is fine; a missing or empty phase is not.
- If the codebase doesn't have enough context to fully answer, say so explicitly.
- Be thorough but structured. Developers should be able to follow your plan step by step.
"""

CHAT_PROMPT += _LINK_GUIDANCE
IMPACT_ANALYSIS_PROMPT += _LINK_GUIDANCE

# Map mode names to prompts
MODE_PROMPTS = {
    "chat": CHAT_PROMPT,
    "impact_analysis": IMPACT_ANALYSIS_PROMPT,
}


def _refuse_marker_lookalike(key: str, text: str) -> None:
    # Operator text sits outside the spotlighted data, so it must not forge a data boundary.
    if neutralize(text) != text:
        raise ConfigurationError(f"{key} must not contain spotlight marker text")


def _configured_instructions() -> str:
    raw = require_config(_INSTRUCTIONS_KEY)
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ConfigurationError(f"{_INSTRUCTIONS_KEY} must be text")
    instructions = raw.strip()
    if len(instructions) > MAX_INSTRUCTIONS_CHARS:
        raise ConfigurationError(
            f"{_INSTRUCTIONS_KEY} must be at most {MAX_INSTRUCTIONS_CHARS} characters"
        )
    _refuse_marker_lookalike(_INSTRUCTIONS_KEY, instructions)
    return instructions


def _vocabulary_pairs(raw: object) -> list[tuple[object, object]]:
    """Term and meaning pairs from a YAML mapping, or from lines of ``term: meaning``."""
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        return list(raw.items())
    if not isinstance(raw, str):
        raise ConfigurationError(f"{_VOCABULARY_KEY} must map each term to its meaning")
    pairs: list[tuple[object, object]] = []
    for line_number, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        term, separator, meaning = line.partition(":")
        if not separator:
            raise ConfigurationError(
                f"{_VOCABULARY_KEY} line {line_number} must be 'term: meaning'"
            )
        pairs.append((term, meaning))
    return pairs


def _single_line(value: object, max_chars: int) -> str:
    if not isinstance(value, str):
        raise ConfigurationError(f"{_VOCABULARY_KEY} terms and meanings must be text")
    text = " ".join(value.split())
    if not 1 <= len(text) <= max_chars:
        raise ConfigurationError(
            f"{_VOCABULARY_KEY} terms and meanings must be 1 to {max_chars} characters"
        )
    _refuse_marker_lookalike(_VOCABULARY_KEY, text)
    return text


def _configured_vocabulary() -> dict[str, str]:
    pairs = _vocabulary_pairs(require_config(_VOCABULARY_KEY))
    if len(pairs) > MAX_VOCABULARY_TERMS:
        raise ConfigurationError(
            f"{_VOCABULARY_KEY} must have at most {MAX_VOCABULARY_TERMS} terms"
        )
    vocabulary: dict[str, str] = {}
    seen_terms: set[str] = set()
    for raw_term, raw_meaning in pairs:
        term = _single_line(raw_term, MAX_TERM_CHARS)
        if term.casefold() in seen_terms:
            raise ConfigurationError(f"{_VOCABULARY_KEY} defines a term twice (ignoring case)")
        seen_terms.add(term.casefold())
        vocabulary[term] = _single_line(raw_meaning, MAX_MEANING_CHARS)
    return vocabulary


def deployment_prompt_section(custom_instructions: str, vocabulary: Mapping[str, str]) -> str:
    """The operator's instructions and glossary as prompt text; empty when both are empty."""
    section = ""
    if custom_instructions:
        section += f"\n\n{_INSTRUCTIONS_HEADING}\n{custom_instructions}"
    if vocabulary:
        entries = sorted(vocabulary.items(), key=lambda entry: entry[0].casefold())
        glossary = "\n".join(f"- {term}: {meaning}" for term, meaning in entries)
        section += f"\n\n{_GLOSSARY_HEADING}\n{glossary}"
    return section


def validate_agent_customisation() -> None:
    """Refuse to start on instructions or a vocabulary that are invalid or could forge a data marker.

    Raises:
        ConfigurationError: a limit is exceeded, a type is wrong, a term is defined twice
            or the text holds spotlight marker text. The message names the key, never the text.
    """
    instructions = _configured_instructions()
    vocabulary = _configured_vocabulary()
    logger.info(
        "agent customisation",
        extra={"instructions_chars": len(instructions), "vocabulary_terms": len(vocabulary)},
    )


def build_system_prompt(mode: str, spaces_label: str) -> str:
    """The system prompt for ``mode``: spotlight rules, loaded spaces, then the operator's text."""
    instruction = with_spotlight_rules(MODE_PROMPTS.get(mode, CHAT_PROMPT))
    deployment_section = deployment_prompt_section(
        _configured_instructions(), _configured_vocabulary()
    )
    return f"{instruction}\n\nLoaded spaces: {spaces_label}{deployment_section}"
