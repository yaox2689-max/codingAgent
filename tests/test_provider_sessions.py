import io
import json
import sys

import pytest
from fakes import FakeModel, assistant_turn

from coding_agent import cli
from coding_agent.agent import AgentState
from coding_agent.openai_compatible import ModelProviderError
from coding_agent.sessions import SessionStore
from coding_agent.workspace import Workspace

pytestmark = pytest.mark.asyncio


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for key in ("CODING_AGENT_PROVIDER", "CODING_AGENT_MODEL", "CODING_AGENT_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    return Workspace(tmp_path)


async def test_custom_provider_chat_resumes_endpoint_and_uses_current_credentials(
    monkeypatch, workspace
):
    requests = []
    models = iter(
        [
            FakeModel([assistant_turn("First response.")]),
            FakeModel([assistant_turn("Resumed response.")]),
        ]
    )

    def connect(api_key, model, base_url):
        requests.append((api_key, model, base_url))
        return next(models)

    monkeypatch.setattr(cli, "OpenAICompatibleClient", connect)
    monkeypatch.setenv("CODING_AGENT_API_KEY", "first-synthetic-key")
    monkeypatch.setattr(sys, "stdin", io.StringIO("/exit\n"))
    assert (
        await cli.async_main(
            [
                "chat",
                "Remember this",
                "--provider",
                "openai-compatible",
                "--model",
                "team/model",
                "--base-url",
                "http://localhost:8000/v1",
            ]
        )
        == 0
    )
    store = SessionStore(workspace)
    identifier = store.latest()
    row = store.read_record(identifier, ".json")
    assert row["provider"] == "openai-compatible"
    assert row["base_url"] == "http://localhost:8000/v1"
    assert "first-synthetic-key" not in json.dumps(row)

    monkeypatch.setenv("CODING_AGENT_API_KEY", "rotated-synthetic-key")
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "openai")
    monkeypatch.setenv("CODING_AGENT_MODEL", "unrelated-model")
    monkeypatch.setenv("CODING_AGENT_BASE_URL", "http://unused.invalid")
    monkeypatch.setattr(sys, "stdin", io.StringIO("Continue\n/exit\n"))
    assert await cli.async_main(["chat", "--resume", identifier]) == 0
    assert requests == [
        ("first-synthetic-key", "team/model", "http://localhost:8000/v1"),
        ("rotated-synthetic-key", "team/model", "http://localhost:8000/v1"),
    ]


async def test_legacy_session_retains_deepseek_when_environment_selects_another_provider(
    monkeypatch, workspace
):
    store = SessionStore(workspace)
    identifier = store.create("legacy-model")
    store.save(
        identifier,
        AgentState(
            [
                {"role": "system", "content": "original"},
                {"role": "user", "content": "Old task"},
            ]
        ),
        "legacy-model",
    )
    row = store.read_record(identifier, ".json")
    row.pop("provider", None)
    row.pop("base_url", None)
    store.write_record(identifier, ".json", row)
    received = []

    def connect(api_key, model):
        received.append((api_key, model))
        return FakeModel([assistant_turn("Recovered.")])

    monkeypatch.setattr(cli, "DeepSeekClient", connect)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-legacy-key")
    monkeypatch.setenv("CODING_AGENT_PROVIDER", "openai")
    monkeypatch.setattr(sys, "stdin", io.StringIO("Continue\n/exit\n"))
    assert await cli.async_main(["chat", "--resume", identifier]) == 0
    assert received == [("synthetic-legacy-key", "legacy-model")]


async def test_resume_can_explicitly_switch_to_a_local_provider(monkeypatch, workspace):
    store = SessionStore(workspace)
    identifier = store.create("old-deepseek-model")
    received = []

    def connect(api_key, model, base_url):
        received.append((model, base_url))
        return FakeModel([assistant_turn("Local model response.")])

    monkeypatch.setattr(cli, "OpenAICompatibleClient", connect)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Continue\n/exit\n"))
    assert (
        await cli.async_main(
            [
                "chat",
                "--resume",
                identifier,
                "--provider",
                "ollama",
                "--model",
                "local-model",
                "--base-url",
                "http://localhost:11434/v1",
            ]
        )
        == 0
    )
    row = store.read_record(identifier, ".json")
    assert row["provider"] == "ollama"
    assert row["model"] == "local-model"
    assert received == [("local-model", "http://localhost:11434/v1")]


async def test_chat_recovers_from_a_non_deepseek_provider_error(
    monkeypatch, workspace, capsys
):
    class InterruptedProvider(FakeModel):
        failed = False

        async def complete(self, messages, tools, on_text=None):
            if not self.failed:
                self.failed = True
                raise ModelProviderError(
                    "Model provider request failed (connection error)."
                )
            return await super().complete(messages, tools, on_text)

    model = InterruptedProvider([assistant_turn("Recovered.")])
    monkeypatch.setattr(cli, "OpenAICompatibleClient", lambda **kwargs: model)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Try again\n/exit\n"))
    assert (
        await cli.async_main(
            ["chat", "First task", "--provider", "ollama", "--model", "local-model"]
        )
        == 0
    )
    output = capsys.readouterr()
    assert "connection error" in output.err
    assert "Recovered." in output.out


@pytest.mark.parametrize("switch_provider", [False, True])
async def test_resuming_provider_controls_vendor_signature_preservation(
    monkeypatch, workspace, switch_provider
):
    store = SessionStore(workspace)
    endpoint = "https://generativelanguage.googleapis.com/v1beta/openai"
    identifier = store.create("signed-model", provider="gemini", base_url=endpoint)
    state = AgentState(
        [
            {"role": "system", "content": "Original instructions"},
            {"role": "user", "content": "Read a file"},
            {
                "role": "assistant",
                "content": None,
                "reasoning_details": [
                    {"type": "reasoning.encrypted", "data": "old-signature"}
                ],
                "reasoning_content": "old reasoning",
                "extra_content": {"vendor": "opaque"},
                "tool_calls": [
                    {
                        "id": "read-1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path":"app.py"}',
                        },
                        "extra_content": {
                            "google": {"thought_signature": "old-thought-signature"}
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "read-1", "content": "Source evidence"},
            {"role": "assistant", "content": "Read the source."},
        ]
    )
    store.save(identifier, state, "signed-model", provider="gemini", base_url=endpoint)
    model = FakeModel([assistant_turn("Continued with a new provider.")])
    monkeypatch.setattr(cli, "OpenAICompatibleClient", lambda **kwargs: model)
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-key")
    monkeypatch.setattr(sys, "stdin", io.StringIO("Continue\n/exit\n"))
    arguments = ["chat", "--resume", identifier]
    if switch_provider:
        arguments.extend(["--provider", "ollama", "--model", "local-model"])
    assert await cli.async_main(arguments) == 0
    assistant = next(
        message for message in model.messages[0] if message.get("tool_calls")
    )
    if switch_provider:
        assert assistant == {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "read-1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path":"app.py"}'},
                }
            ],
        }
    else:
        assert assistant["reasoning_details"] == [
            {"type": "reasoning.encrypted", "data": "old-signature"}
        ]
        assert assistant["tool_calls"][0]["extra_content"] == {
            "google": {"thought_signature": "old-thought-signature"}
        }
    assert {
        "role": "tool",
        "tool_call_id": "read-1",
        "content": "Source evidence",
    } in model.messages[0]
