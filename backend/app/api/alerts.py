"""Alertmanager webhook receiver and the alert journal shown in the UI."""

from __future__ import annotations

import hmac
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Header, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep, SettingsDep
from app.db.models import AlertEvent
from app.exceptions import UnauthorizedError

router = APIRouter(prefix="/alerts", tags=["alerts"])


class AlertmanagerAlert(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: datetime | None = None  # noqa: N815 - Alertmanager field name
    fingerprint: str = ""


class AlertmanagerPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    alerts: list[AlertmanagerAlert]


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    severity: str
    status: str
    labels: dict[str, Any]
    annotations: dict[str, Any]
    starts_at: datetime | None
    received_at: datetime


@router.post(
    "/webhook", status_code=status.HTTP_204_NO_CONTENT, summary="Приём алертов Alertmanager"
)
async def webhook(
    payload: AlertmanagerPayload,
    session: SessionDep,
    settings: SettingsDep,
    authorization: str | None = Header(default=None),
) -> None:
    expected = f"Bearer {settings.alert_webhook_token.get_secret_value()}"
    if not authorization or not hmac.compare_digest(authorization, expected):
        raise UnauthorizedError("Неверный токен вебхука")
    for alert in payload.alerts:
        session.add(
            AlertEvent(
                fingerprint=alert.fingerprint[:64],
                name=alert.labels.get("alertname", "unknown")[:200],
                severity=alert.labels.get("severity", "none")[:32],
                status=alert.status[:16],
                labels=alert.labels,
                annotations=alert.annotations,
                starts_at=alert.startsAt,
            )
        )


@router.get("", response_model=list[AlertOut], summary="Последние алерты")
async def list_alerts(user: CurrentUser, session: SessionDep) -> list[AlertOut]:
    rows = await session.scalars(
        select(AlertEvent).order_by(AlertEvent.received_at.desc()).limit(50)
    )
    return [AlertOut.model_validate(r) for r in rows]
