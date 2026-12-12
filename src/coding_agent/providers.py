import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

_PROVIDER_DEFAULTS = {
    "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "GEMINI_API_KEY",
    ),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "ollama": ("http://localhost:11434/v1", "OLLAMA_API_KEY"),
    "openai-compatible": ("", "CODING_AGENT_API_KEY"),
}
PROVIDER_NAMES = tuple(_PROVIDER_DEFAULTS)
PROVIDER_KEY_VARIABLES = {
    name: values[1] for name, values in _PROVIDER_DEFAULTS.items()
}
_CUSTOM_ENDPOINTS = {"openai-compatible", "ollama"}


class ModelConfigError(ValueError):
    """An invalid model configuration that can be shown to the user."""


@dataclass(frozen=True)
class ModelConfig:
    provider: str
    model: str
    base_url: str
    api_key: str = field(repr=False)


def resolve_model_config(
    provider: str | None,
    model: str | None,
    base_url: str | None,
    *,
    defaults: ModelConfig | None = None,
    environ: Mapping[str, str] | None = None,
) -> ModelConfig:
    environment = os.environ if environ is None else environ
    selected = (
        (
            provider
            or environment.get("CODING_AGENT_PROVIDER")
            or (defaults.provider if defaults else "deepseek")
        )
        .strip()
        .casefold()
    )
    if selected not in _PROVIDER_DEFAULTS:
        raise ModelConfigError(
            "Choose a supported model provider: " + ", ".join(PROVIDER_NAMES) + "."
        )

    saved = defaults if defaults and defaults.provider == selected else None
    default_model = (
        saved.model if saved else "deepseek-flash" if selected == "deepseek" else ""
    )
    model_id = (
        model
        if model is not None
        else environment.get("CODING_AGENT_MODEL") or default_model
    ).strip()
    if not model_id:
        raise ModelConfigError("Set the model ID with --model or CODING_AGENT_MODEL.")

    endpoint, key_variable = _PROVIDER_DEFAULTS[selected]
    if selected in _CUSTOM_ENDPOINTS:
        endpoint = (
            base_url
            if base_url is not None
            else environment.get("CODING_AGENT_BASE_URL")
            or (saved.base_url if saved else endpoint)
        ).strip()
        if not endpoint:
            raise ModelConfigError(
                "Set the API base URL with --base-url or CODING_AGENT_BASE_URL."
            )
        _validate_base_url(endpoint)
    elif base_url is not None:
        raise ModelConfigError(
            "--base-url is available for the openai-compatible and ollama providers."
        )

    saved_key = ""
    if saved and (
        selected not in _CUSTOM_ENDPOINTS
        or endpoint.rstrip("/") == saved.base_url.rstrip("/")
    ):
        saved_key = saved.api_key
    api_key = (environment.get(key_variable) or saved_key).strip()
    if not api_key and selected not in _CUSTOM_ENDPOINTS:
        raise ModelConfigError(
            f"{key_variable} is required. Run coding-agent configure or set {key_variable}."
        )
    # The SDK requires a nonempty value even for compatible servers without authentication.
    return ModelConfig(selected, model_id, endpoint, api_key or "coding-agent-local")


def _validate_base_url(value: str) -> None:
    error = "The API base URL must be an HTTP(S) URL without credentials, query, or fragment."
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        raise ModelConfigError(error) from None
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or any(character.isspace() for character in value)
        or port == 0
    ):
        raise ModelConfigError(error)
    if url.path.rstrip("/").endswith("/chat/completions"):
        raise ModelConfigError("Use the API base URL before /chat/completions.")
