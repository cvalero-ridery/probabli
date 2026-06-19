"""
push.py — Braze push notification proxy endpoint.

Forwards push notification requests to the Braze REST API.
The BRAZE_API_KEY is always loaded from environment — never hardcoded.

Replaces the original push_server.py (which used stdlib HTTPServer) with
a proper async FastAPI route that shares the same process as the prediction API.
"""

from __future__ import annotations

import httpx
from fastapi import APIRouter, HTTPException

from api.schemas.prediction import PushRequest, PushResponse
from domain.push_limits import (
    BRAZE_RECIPIENTS_PER_BATCH,
    chunk_recipients,
    validate_push_message,
)
from infrastructure.config.settings import get_settings

router = APIRouter(prefix="/api/push", tags=["push"])


def _build_braze_body(external_user_ids: list[str], title: str, body: str) -> dict:
    return {
        "external_user_ids": external_user_ids,
        "messages": {
            "android_push": {
                "title": title,
                "alert": body,
            },
            "apple_push": {
                "alert": {
                    "title": title,
                    "body": body,
                },
            },
        },
    }


@router.post("", response_model=PushResponse)
async def send_push(payload: PushRequest) -> PushResponse:
    """Proxy a push notification request to the Braze REST API.

    Recipients are sent in batches of 50 (Braze limit per /messages/send call).
    Title and body are capped at 50 and 240 characters respectively.
    """
    settings = get_settings()

    if not payload.external_user_ids:
        raise HTTPException(status_code=400, detail="external_user_ids must not be empty")

    try:
        title, body = validate_push_message(payload.title, payload.body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.braze_api_key}",
    }

    batches = list(chunk_recipients(payload.external_user_ids))
    total_sent = 0
    last_status = 200
    last_message = ""

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for index, batch in enumerate(batches, start=1):
                braze_body = _build_braze_body(batch, title, body)
                resp = await client.post(
                    settings.braze_endpoint,
                    json=braze_body,
                    headers=headers,
                )

                try:
                    resp_json = resp.json()
                    message = resp_json.get("message", "")
                except Exception:
                    message = resp.text[:200]

                if not resp.is_success:
                    detail = (
                        f"Braze API error {resp.status_code} on batch {index}/{len(batches)} "
                        f"after {total_sent} recipients: {message}"
                    )
                    raise HTTPException(status_code=502, detail=detail)

                total_sent += len(batch)
                last_status = resp.status_code
                last_message = message
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail=f"Braze API unreachable: {exc}") from exc

    if len(batches) > 1:
        summary = f"Sent {total_sent} recipients in {len(batches)} batches"
        if last_message:
            summary = f"{summary} — {last_message}"
        last_message = summary

    return PushResponse(
        sent=total_sent,
        braze_status=last_status,
        message=last_message,
    )
