"""FR-21 AC2: with no deployment customisation the Agent Hopper system prompt is today's.

The golden files hold the prompt text as it was assembled before the prompts moved to
``agent/prompts.py``; the per-process spotlight markers are stored as placeholders.
"""

import contextvars
from pathlib import Path

import pytest

import src.agent.codekb_agent as agent_module
import src.core.model_client as model_client_module
from src.agent import prompts
from src.core import prompt_spotlighting

GOLDEN_DIR = Path(__file__).parent / "fixtures" / "characterization" / "agent_prompts"


def _golden(name: str) -> str:
    text = (GOLDEN_DIR / f"{name}.txt").read_text(encoding="utf-8")
    return text.replace("@@BEGIN_UNTRUSTED@@", prompt_spotlighting.BEGIN_UNTRUSTED).replace(
        "@@END_UNTRUSTED@@", prompt_spotlighting.END_UNTRUSTED
    )


@pytest.fixture
def created_agent_kwargs(monkeypatch):
    """Call ``create_agent`` with the Strands model and agent replaced by fakes."""

    class _FakeModel:
        def __init__(self, **kwargs):
            pass

    monkeypatch.setattr(model_client_module, "BedrockModel", _FakeModel)
    monkeypatch.setattr(agent_module, "Agent", lambda **kwargs: kwargs)
    return lambda space_ids, mode: contextvars.copy_context().run(
        agent_module.create_agent, space_ids, mode=mode
    )


@pytest.mark.parametrize(
    ("mode", "golden_name"),
    [("chat", "chat"), ("impact_analysis", "impact_analysis"), ("unknown_mode", "chat")],
)
@pytest.mark.parametrize(
    ("space_ids", "spaces_label"),
    [(None, "all spaces"), (["a", "b"], "a, b"), ([f"s{i}" for i in range(21)], "21 spaces")],
)
def test_prompts_byte_identical_when_unset(
    created_agent_kwargs, mode, golden_name, space_ids, spaces_label
):
    system_prompt = created_agent_kwargs(space_ids, mode)["system_prompt"]

    assert system_prompt == _golden(golden_name) + f"\n\nLoaded spaces: {spaces_label}"


@pytest.mark.parametrize(
    ("mode", "golden_name"),
    [("chat", "chat"), ("impact_analysis", "impact_analysis"), ("unknown_mode", "chat")],
)
def test_build_system_prompt_is_the_golden_text_plus_loaded_spaces(mode, golden_name):
    assert (
        prompts.build_system_prompt(mode, "a, b")
        == _golden(golden_name) + "\n\nLoaded spaces: a, b"
    )


def test_create_agent_uses_the_prompt_builder(created_agent_kwargs, monkeypatch):
    monkeypatch.setattr(agent_module, "build_system_prompt", lambda mode, label: f"{mode}|{label}")

    assert created_agent_kwargs(["a"], "impact_analysis")["system_prompt"] == "impact_analysis|a"
