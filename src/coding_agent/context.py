def truncate_for_model(
    text: str, limit: int, *, head_ratio: float = 0.5
) -> tuple[str, bool]:
    if limit < 0:
        raise ValueError("limit must be nonnegative")
    if not 0 <= head_ratio <= 1:
        raise ValueError("head_ratio must be between 0 and 1")
    if len(text) <= limit:
        return text, False
    if not limit:
        return "", True

    omitted = len(text) - limit
    while True:
        marker = f"\n[… {omitted} characters omitted …]\n"
        if len(marker) > limit:
            marker = "…"
            break
        actual_omitted = len(text) - limit + len(marker)
        if actual_omitted == omitted:
            break
        omitted = actual_omitted

    retained = limit - len(marker)
    head = int(retained * head_ratio)
    tail = retained - head
    return text[:head] + marker + text[len(text) - tail :], True


def truncate_utf8_for_model(
    text: str, limit_bytes: int, *, head_ratio: float = 0.5
) -> tuple[str, bool]:
    if limit_bytes < 0:
        raise ValueError("limit_bytes must be nonnegative")
    if not 0 <= head_ratio <= 1:
        raise ValueError("head_ratio must be between 0 and 1")
    data = text.encode("utf-8")
    if len(data) <= limit_bytes:
        return text, False
    if not limit_bytes:
        return "", True

    marker = f"\n[… {len(data) - limit_bytes} bytes omitted …]\n".encode()
    if len(marker) > limit_bytes:
        marker = b"..."[:limit_bytes]
    retained = limit_bytes - len(marker)
    head = int(retained * head_ratio)
    tail = retained - head
    prefix = data[:head].decode("utf-8", "ignore")
    suffix = data[len(data) - tail :].decode("utf-8", "ignore") if tail else ""
    return prefix + marker.decode("utf-8") + suffix, True


def initial_messages(
    system_prompt: str, workspace_summary: str | None, task: str | None = None
) -> list[dict[str, str]]:
    messages = [{"role": "system", "content": system_prompt}]
    if workspace_summary is not None:
        messages.append({"role": "user", "content": workspace_summary})
    if task is not None:
        messages.append({"role": "user", "content": task})
    return messages
