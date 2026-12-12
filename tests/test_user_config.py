import json

import pytest

from coding_agent import cli
from coding_agent.providers import ModelConfig, ModelConfigError, resolve_model_config
from coding_agent.user_config import (
    UserConfigError,
    config_path,
    load_profile,
    save_profile,
)


def profile():
    return ModelConfig(
        "deepseek", "saved-model", "https://api.deepseek.com", "saved-private-key"
    )


def test_personal_profile_round_trip_is_independent_of_working_directory(
    tmp_path, monkeypatch
):
    assert load_profile() is None
    save_profile(profile())
    project = tmp_path / "target-project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert load_profile() == profile()
    assert not (project / ".coding-agent/config.json").exists()
    assert "saved-private-key" not in repr(load_profile())


def test_profile_is_fallback_and_environment_values_take_precedence():
    assert (
        resolve_model_config(None, None, None, defaults=profile(), environ={})
        == profile()
    )
    selected = resolve_model_config(
        None,
        None,
        None,
        defaults=profile(),
        environ={
            "CODING_AGENT_MODEL": "environment-model",
            "DEEPSEEK_API_KEY": "environment-key",
        },
    )
    assert selected.model == "environment-model"
    assert selected.api_key == "environment-key"
    assert (
        resolve_model_config(
            None, "explicit-model", None, defaults=profile(), environ={}
        ).model
        == "explicit-model"
    )


def test_switching_provider_does_not_reuse_saved_model_or_credentials():
    with pytest.raises(ModelConfigError, match="model ID"):
        resolve_model_config(
            "openai",
            None,
            None,
            defaults=profile(),
            environ={"OPENAI_API_KEY": "other"},
        )
    with pytest.raises(ModelConfigError, match="OPENAI_API_KEY"):
        resolve_model_config(
            "openai", "other-model", None, defaults=profile(), environ={}
        )
    other = resolve_model_config(
        "openai",
        "other-model",
        None,
        defaults=profile(),
        environ={"OPENAI_API_KEY": "other"},
    )
    assert other.api_key == "other" and other.base_url == "https://api.openai.com/v1"


def test_changing_custom_endpoint_does_not_reuse_saved_credentials():
    saved = ModelConfig(
        "openai-compatible",
        "saved-model",
        "https://original.test/v1",
        "original-private-key",
    )
    changed = resolve_model_config(
        None, None, "https://other.test/v1", defaults=saved, environ={}
    )
    assert changed.api_key == "coding-agent-local"
    overridden = resolve_model_config(
        None,
        None,
        "https://other.test/v1",
        defaults=saved,
        environ={"CODING_AGENT_API_KEY": "explicit-key"},
    )
    assert overridden.api_key == "explicit-key"


@pytest.mark.parametrize(
    "contents",
    [
        '{"api_key":"never-print-this",',
        json.dumps({"schema_version": 99, "api_key": "never-print-this"}),
        "x" * (64 * 1024 + 1),
    ],
)
def test_invalid_profile_is_bounded_and_error_does_not_echo_values(contents):
    path = config_path()
    path.parent.mkdir(parents=True)
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(UserConfigError) as error:
        load_profile()
    assert "never-print-this" not in str(error.value)
    assert "configure" in str(error.value)


def test_oversized_encoded_profile_does_not_replace_working_configuration():
    save_profile(profile())
    oversized = ModelConfig(
        "deepseek", "saved-model", "https://api.deepseek.com", "\U0001f600" * 16384
    )
    with pytest.raises(UserConfigError):
        save_profile(oversized)
    assert load_profile() == profile()


def test_deeply_nested_invalid_json_produces_concise_setup_error():
    path = config_path()
    path.parent.mkdir(parents=True)
    path.write_text("[" * 1500 + "0" + "]" * 1500, encoding="utf-8")
    with pytest.raises(UserConfigError, match="configure"):
        load_profile()


@pytest.mark.asyncio
async def test_configure_from_environment_stores_profile_without_printing_key(
    monkeypatch, capsys
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "imported-private-key")
    assert (
        await cli.async_main(["configure", "--from-env", "--provider", "deepseek"]) == 0
    )
    saved = load_profile()
    assert saved and saved.api_key == "imported-private-key"
    output = capsys.readouterr()
    assert "imported-private-key" not in output.out + output.err
    assert str(config_path()) in output.out


@pytest.mark.asyncio
async def test_configure_can_replace_invalid_profile_from_environment(monkeypatch):
    path = config_path()
    path.parent.mkdir(parents=True)
    path.write_text("invalid", encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "new-key")
    assert (
        await cli.async_main(["configure", "--from-env", "--provider", "deepseek"]) == 0
    )
    saved = load_profile()
    assert saved and saved.api_key == "new-key"


@pytest.mark.asyncio
async def test_configure_interactive_key_is_hidden_and_not_a_shell_argument(
    monkeypatch, capsys
):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    prompts = []

    def hidden(prompt):
        prompts.append(prompt)
        return "interactive-private-key"

    monkeypatch.setattr(cli, "getpass", hidden)
    assert await cli.async_main(["configure", "--provider", "deepseek"]) == 0
    saved = load_profile()
    assert prompts and saved and saved.api_key == "interactive-private-key"
    assert "interactive-private-key" not in capsys.readouterr().out
