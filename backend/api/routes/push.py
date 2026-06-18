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
from infrastructure.config.settings import get_settings

router = APIRouter(prefix="/api/push", tags=["push"])


@router.post("", response_model=PushResponse)
async def send_push(payload: PushRequest) -> PushResponse:
    """Proxy a push notification request to the Braze REST API.

    Builds the Braze message payload from the simplified request body and
    forwards it to the configured Braze endpoint. The API key is loaded from
    the BRAZE_API_KEY environment variable.

    Parameters
    ----------
    payload : PushRequest
        - external_user_ids: list of Braze external user IDs (mongo_ids)
        - title: notification title
        - body: notification body text
        - target_date: optional ISO date for attribution tracking
        - target_hour: optional hour (0-23) for attribution tracking

    Returns
    -------
    PushResponse
        - sent: number of recipients
        - braze_status: HTTP status from the Braze API
        - message: Braze response message (if any)

    Raises
    ------
    HTTPException (502)
        If the Braze API returns a non-2xx status.
    HTTPException (503)
        If the Braze API is unreachable.
    """
    settings = get_settings()

    if not payload.external_user_ids:
        raise HTTPException(status_code=400, detail="external_user_ids must not be empty")

    braze_body = {
        "external_user_ids": payload.external_user_ids,
        "messages": {
            "android_push": {
                "title": payload.title,
                "alert": payload.body,
            },
            "apple_push": {
                "alert": {
                    "title": payload.title,
                    "body":  payload.body,
                },
            },
        },
    }

    headers = {
        "Content-Type":  "application/json",
        "Authorization": f"Bearer {settings.braze_api_key}",
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(settings.braze_endpoint, json=braze_body, headers=headers)
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail=f"Braze API unreachable: {exc}") from exc

    try:
        resp_json = resp.json()
        message   = resp_json.get("message", "")
    except Exception:
        message = resp.text[:200]

    if not resp.is_success:
        raise HTTPException(
            status_code=502,
            detail=f"Braze API error {resp.status_code}: {message}",
        )

    return PushResponse(
        sent=len(payload.external_user_ids),
        braze_status=resp.status_code,
        message=message,
    )
