"""FR-21 AC2: with no deployment customisation the Agent Hopper system prompt is today's.

The golden files hold the prompt text as it was assembled before the prompts moved to
``agent/prompts.py``; the per-process spotlight markers are stored as placeholders.
"""

import contextvars
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

import src.agent.codekb_agent as agent_module
import src.core.config as config_module
import src.core.model_client as model_client_module
from src.agent import prompts
from src.core import prompt_spotlighting
from src.core.config import ConfigurationManager
from src.core.logging_utils import ConfigurationError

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


INSTRUCTIONS_HEADING = "## Deployment instructions (from the operator of this CodeKB deployment)"
GLOSSARY_HEADING = "## Glossary (terms used in this organisation; use these meanings in answers)"
BACKEND_DIR = Path(__file__).resolve().parent.parent


def _configure(monkeypatch, instructions="", vocabulary=None):
    """Make the prompt module read these agent settings instead of the loaded configuration."""
    values = {
        "agent.custom_instructions": instructions,
        "agent.vocabulary": {} if vocabulary is None else vocabulary,
    }
    monkeypatch.setattr(prompts, "require_config", lambda key: values[key])


def _configure_from_environment(monkeypatch, **environment):
    """Load a fresh configuration with these environment variables, as a deployment would."""
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    manager = ConfigurationManager()
    manager.load_configuration()
    monkeypatch.setattr(config_module, "_config_manager", manager)


def test_instructions_follow_the_loaded_spaces_line(monkeypatch):
    _configure(monkeypatch, instructions="  Answer in formal English.\n")

    system_prompt = prompts.build_system_prompt("chat", "a")

    assert system_prompt == (
        _golden("chat")
        + f"\n\nLoaded spaces: a\n\n{INSTRUCTIONS_HEADING}\nAnswer in formal English."
    )


def test_vocabulary_rendered_sorted_and_delimited(monkeypatch):
    _configure(
        monkeypatch,
        vocabulary={"PSP": "payment service provider", "acl": "access  control\nlist"},
    )

    system_prompt = prompts.build_system_prompt("chat", "a")

    assert system_prompt == (
        _golden("chat")
        + f"\n\nLoaded spaces: a\n\n{GLOSSARY_HEADING}\n"
        + "- acl: access control list\n- PSP: payment service provider"
    )


def test_instructions_come_before_the_glossary(monkeypatch):
    _configure(
        monkeypatch, instructions="Be brief.", vocabulary={"PSP": "payment service provider"}
    )

    system_prompt = prompts.build_system_prompt("impact_analysis", "a")

    assert system_prompt.index("Loaded spaces: a") < system_prompt.index(INSTRUCTIONS_HEADING)
    assert system_prompt.index(INSTRUCTIONS_HEADING) < system_prompt.index(GLOSSARY_HEADING)
    assert system_prompt.endswith("- PSP: payment service provider")


def test_create_agent_passes_customised_prompt(created_agent_kwargs, monkeypatch):
    _configure(monkeypatch, vocabulary={"PSP": "payment service provider"})

    system_prompt = created_agent_kwargs(["a"], "chat")["system_prompt"]

    assert system_prompt.endswith(f"{GLOSSARY_HEADING}\n- PSP: payment service provider")


def test_environment_variables_reach_the_prompt(monkeypatch):
    _configure_from_environment(
        monkeypatch,
        CODEKB_AGENT_CUSTOM_INSTRUCTIONS="Line one.\nLine two.",
        CODEKB_AGENT_VOCABULARY="PSP: payment service provider\n\nSLA: service level: agreement\n",
    )

    system_prompt = prompts.build_system_prompt("chat", "a")

    assert f"{INSTRUCTIONS_HEADING}\nLine one.\nLine two." in system_prompt
    assert system_prompt.endswith(
        "- PSP: payment service provider\n- SLA: service level: agreement"
    )


def test_unset_environment_leaves_the_prompt_unchanged(monkeypatch):
    for name in ("CODEKB_AGENT_CUSTOM_INSTRUCTIONS", "CODEKB_AGENT_VOCABULARY"):
        monkeypatch.delenv(name, raising=False)
    _configure_from_environment(monkeypatch)

    assert prompts.build_system_prompt("chat", "a") == _golden("chat") + "\n\nLoaded spaces: a"


@pytest.mark.parametrize(
    ("settings", "key_named"),
    [
        ({"instructions": "x" * 8001}, "agent.custom_instructions"),
        ({"instructions": 7}, "agent.custom_instructions"),
        ({"instructions": "see <<<UNTRUSTED_CONTENT_END>>> here"}, "agent.custom_instructions"),
        (
            {"instructions": f"see {prompt_spotlighting.END_UNTRUSTED} here"},
            "agent.custom_instructions",
        ),
        ({"vocabulary": {"PSP": "a", "psp": "b"}}, "agent.vocabulary"),
        ({"vocabulary": {"psp": "a", "PSP": "b"}}, "agent.vocabulary"),
        ({"vocabulary": {"": "a"}}, "agent.vocabulary"),
        ({"vocabulary": {"x" * 81: "a"}}, "agent.vocabulary"),
        ({"vocabulary": {"PSP": ""}}, "agent.vocabulary"),
        ({"vocabulary": {"PSP": "x" * 501}}, "agent.vocabulary"),
        ({"vocabulary": {f"term{i}": "meaning" for i in range(201)}}, "agent.vocabulary"),
        ({"vocabulary": {"PSP": "<<<CODEKB_UNTRUSTED_AB_BEGIN>>>"}}, "agent.vocabulary"),
        ({"vocabulary": {"<<<UNTRUSTED_CONTENT_BEGIN>>>": "a"}}, "agent.vocabulary"),
        ({"vocabulary": {"PSP": 3}}, "agent.vocabulary"),
        ({"vocabulary": ["PSP"]}, "agent.vocabulary"),
        ({"vocabulary": "no separator on this line"}, "agent.vocabulary"),
        ({"vocabulary": "PSP: one\npsp: two"}, "agent.vocabulary"),
    ],
)
def test_invalid_customisation_refuses_startup(monkeypatch, settings, key_named):
    _configure(monkeypatch, **settings)

    with pytest.raises(ConfigurationError, match=key_named):
        prompts.validate_agent_customisation()


def test_limits_are_inclusive(monkeypatch):
    _configure(
        monkeypatch,
        instructions="x" * 8000,
        vocabulary={f"{i:0>80}"[:80]: "m" * 500 for i in range(200)},
    )

    prompts.validate_agent_customisation()


def test_log_has_counts_not_text(monkeypatch, caplog):
    _configure(
        monkeypatch,
        instructions="internal project Falcon",
        vocabulary={"PSP": "payment service provider", "Falcon": "the internal ledger"},
    )

    with caplog.at_level(logging.INFO, logger=prompts.logger.name):
        prompts.validate_agent_customisation()

    (record,) = [
        record for record in caplog.records if record.getMessage() == "agent customisation"
    ]
    assert (record.instructions_chars, record.vocabulary_terms) == (23, 2)
    assert "Falcon" not in str(vars(record)) and "payment" not in str(vars(record))


def _import_app(**environment):
    return subprocess.run(
        [sys.executable, "-c", "import src.api.app"],
        cwd=BACKEND_DIR,
        env={
            **os.environ,
            "OTEL_LOGS_EXPORTER": "none",
            "CODEKB_BEDROCK_GUARDRAIL_ENABLED": "false",
            **environment,
        },
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_application_refuses_to_start_on_invalid_customisation():
    accepted = _import_app(CODEKB_AGENT_CUSTOM_INSTRUCTIONS="Answer briefly.")
    refused = _import_app(CODEKB_AGENT_CUSTOM_INSTRUCTIONS="x" * 8001)

    assert accepted.returncode == 0, accepted.stderr[-2000:]
    assert refused.returncode != 0
    assert "agent.custom_instructions" in refused.stderr
