from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListFilesInput(_ToolInput):
    path: str = "."
    max_depth: int = Field(default=4, ge=1)
    max_results: int = Field(default=500, ge=1, le=500)


class ReadFileInput(_ToolInput):
    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line must be at least start_line")
        return self


class SearchTextInput(_ToolInput):
    pattern: str
    path: str = "."
    glob: str | None = None
    max_results: int = Field(default=100, ge=1, le=100)


class EditFileInput(_ToolInput):
    path: str
    old_text: str
    new_text: str
    expected_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-fA-F]{64}$",
        description="Required for an existing file. Omit for creation.",
    )


class RunCommandInput(_ToolInput):
    command: str
    cwd: str = "."
    timeout_seconds: int = Field(default=120, ge=1, le=900)
    purpose: Literal["inspect", "verify"]


def tool_definitions(include_edit: bool = True) -> list[dict[str, Any]]:
    definitions = (
        ("list_files", "List files under a workspace directory.", ListFilesInput),
        ("read_file", "Read numbered text lines and the file SHA-256.", ReadFileInput),
        ("search_text", "Search workspace text for a pattern.", SearchTextInput),
        (
            "edit_file",
            (
                "Create a file with empty old_text or replace one exact match using "
                "the file's last read hash. Match the original line endings."
            ),
            EditFileInput,
        ),
        (
            "run_command",
            "Run a shell command in a workspace directory.",
            RunCommandInput,
        ),
    )
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": model.model_json_schema(),
            },
        }
        for name, description, model in definitions
        if include_edit or name != "edit_file"
    ]
