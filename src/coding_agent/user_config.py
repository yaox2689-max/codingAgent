"""Explicit personal model configuration, separate from project state."""

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from coding_agent.providers import ModelConfig, ModelConfigError, resolve_model_config
from coding_agent.sessions import atomic_write

_LIMIT = 64 * 1024


class UserConfigError(ModelConfigError):
    pass


class _ProfileRecord(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    schema_version: Literal[1]
    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=256)
    base_url: str = Field(max_length=4096)
    api_key: str = Field(max_length=16384, repr=False)

    def resolve(self) -> ModelConfig:
        saved = ModelConfig(self.provider, self.model, self.base_url, self.api_key)
        return resolve_model_config(
            self.provider,
            self.model,
            self.base_url if self.provider in {"ollama", "openai-compatible"} else None,
            defaults=saved,
            environ={},
        )


def config_path() -> Path:
    override = os.environ.get("CODING_AGENT_CONFIG_HOME")
    if override:
        return Path(override).expanduser() / "config.json"
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "coding-agent" / "config.json"


def load_profile() -> ModelConfig | None:
    try:
        path = config_path()
        if not path.exists():
            return None
        with path.open("rb") as stream:
            data = stream.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ValueError("Configuration is too large")
        return _ProfileRecord.model_validate(json.loads(data)).resolve()
    except (OSError, ValueError, ValidationError, RecursionError):
        raise UserConfigError(
            "Cannot load personal model configuration. Run coding-agent configure to replace it."
        ) from None


def save_profile(config: ModelConfig) -> None:
    try:
        record = _ProfileRecord(schema_version=1, **asdict(config))
        record.resolve()
        data = record.model_dump_json(indent=2).encode("utf-8")
        if len(data) > _LIMIT:
            raise ValueError("Configuration is too large")
        path = config_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(path, data, mode=0o600)
    except (OSError, ValueError, ValidationError):
        raise UserConfigError("Cannot save personal model configuration.") from None
