"""Braze push notification limits for /messages/send."""

from __future__ import annotations

PUSH_TITLE_MAX_LEN = 50
PUSH_BODY_MAX_LEN = 240
BRAZE_RECIPIENTS_PER_BATCH = 50


def validate_push_message(title: str, body: str) -> tuple[str, str]:
    """Return stripped title/body or raise ValueError with a user-facing message."""
    title = title.strip()
    body = body.strip()
    if not title:
        raise ValueError("title must not be empty")
    if not body:
        raise ValueError("body must not be empty")
    if len(title) > PUSH_TITLE_MAX_LEN:
        raise ValueError(f"title exceeds {PUSH_TITLE_MAX_LEN} characters")
    if len(body) > PUSH_BODY_MAX_LEN:
        raise ValueError(f"body exceeds {PUSH_BODY_MAX_LEN} characters")
    return title, body


def chunk_recipients(external_user_ids: list[str], batch_size: int = BRAZE_RECIPIENTS_PER_BATCH):
    for i in range(0, len(external_user_ids), batch_size):
        yield external_user_ids[i : i + batch_size]
