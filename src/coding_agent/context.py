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


def initial_messages(
    system_prompt: str, workspace_summary: str, task: str
) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": workspace_summary},
        {"role": "user", "content": task},
    ]
