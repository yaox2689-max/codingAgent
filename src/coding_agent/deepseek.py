from typing import Any, ClassVar

from openai import AsyncOpenAI

from coding_agent.openai_compatible import ModelProviderError, OpenAICompatibleClient


class DeepSeekError(ModelProviderError):
    """A DeepSeek failure that can be shown to the user."""


class DeepSeekClient(OpenAICompatibleClient):
    _provider_name = "DeepSeek"
    _error_type = DeepSeekError
    _extra_body: ClassVar[dict[str, Any] | None] = {"thinking": {"type": "disabled"}}
    _preserve_empty_tool_calls = True

    def __init__(
        self,
        api_key: str,
        model: str = "deepseek-flash",
        base_url: str = "https://api.deepseek.com",
        sdk_client: AsyncOpenAI | None = None,
        *,
        max_output_tokens: int | None = None,
    ) -> None:
        super().__init__(
            api_key,
            model,
            base_url,
            sdk_client=sdk_client,
            max_output_tokens=max_output_tokens,
        )
