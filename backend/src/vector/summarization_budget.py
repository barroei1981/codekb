"""Conversion of the operator's token budget into the word budget the summarization packer sizes by."""

import logging

logger = logging.getLogger(__name__)

# A programming-language word costs roughly two tokens, and a safety margin keeps us clear of
# the ceiling even when that estimate is light, so a 1000-token budget yields
# floor(1000 / 2 * 0.9) = 450 words.
TOKENS_PER_WORD = 2
TOKEN_SAFETY_MARGIN = 0.10


def word_budget_from_tokens(token_budget: int, instruction_words: int, language_words: int) -> int:
    """Per-call data-block WORD budget derived from a TOKEN budget.

    Converts tokens to words, then subtracts the fixed prompt overhead (the instruction
    scaffolding and the language instruction) so the data block plus that overhead stays
    under the operator's token limit. Returns 0 (unlimited) when the token budget is
    non-positive. A budget smaller than the overhead is a misconfiguration: it is clamped
    to a minimal 1-word budget (the packer then floors every function) with a warning.
    """
    if token_budget <= 0:
        return 0
    total_words = int(token_budget / TOKENS_PER_WORD * (1 - TOKEN_SAFETY_MARGIN))
    budget = total_words - instruction_words - language_words
    if budget <= 0:
        logger.warning(
            f"summarization.input_token_budget ({token_budget}) is too small: it "
            f"leaves no room after the fixed prompt overhead (~{instruction_words} "
            f"words / ~{instruction_words * TOKENS_PER_WORD} tokens). "
            f"Every function will be floored (truncated). Raise the budget."
        )
        return 1
    return budget
