"""Aggregates over the catalog for the analyst agent (SQL, no LLM)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Apartment, ApartmentStatus


@dataclass(frozen=True, slots=True)
class MarketStats:
    count: int
    min_price: int | None
    median_price: int | None
    avg_price: int | None
    max_price: int | None
    avg_price_per_sqm: int | None
    min_area: Decimal | None
    max_area: Decimal | None


async def market_stats(
    session: AsyncSession,
    *,
    complex_key: str | None = None,
    city: str | None = None,
    rooms: int | None = None,
) -> MarketStats:
    conditions = [Apartment.status == ApartmentStatus.AVAILABLE.value]
    if complex_key is not None:
        conditions.append(Apartment.complex_name_normalized == complex_key)
    if city is not None:
        conditions.append(Apartment.city == city)
    if rooms is not None:
        conditions.append(Apartment.rooms == rooms)
    row = (
        await session.execute(
            select(
                func.count(),
                func.min(Apartment.price),
                func.percentile_cont(0.5).within_group(Apartment.price),
                func.avg(Apartment.price),
                func.max(Apartment.price),
                func.avg(Apartment.price_per_square_meter),
                func.min(Apartment.area),
                func.max(Apartment.area),
            ).where(*conditions)
        )
    ).one()
    count = int(row[0])

    def _int(value: object) -> int | None:
        return None if value is None else round(float(str(value)))

    return MarketStats(
        count=count,
        min_price=_int(row[1]),
        median_price=_int(row[2]),
        avg_price=_int(row[3]),
        max_price=_int(row[4]),
        avg_price_per_sqm=_int(row[5]),
        min_area=row[6],
        max_area=row[7],
    )


async def apartments_by_ids(session: AsyncSession, ids: Sequence[int]) -> list[Apartment]:
    rows = (await session.scalars(select(Apartment).where(Apartment.id.in_(list(ids))))).all()
    order = {apartment_id: index for index, apartment_id in enumerate(ids)}
    return sorted(rows, key=lambda a: order[a.id])
