"""Catalog tools: search, complex directory, market statistics, comparison, mortgage."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.db.models import Apartment
from app.db.repository import ApartmentRepository, SyncRunRepository
from app.exceptions import FilterValueNotResolvedError
from app.schemas.apartment import ApartmentOut
from app.services.analytics import apartments_by_ids, market_stats
from app.services.complexes import resolve_city, resolve_complex
from app.services.mortgage import MortgageInputError, annuity
from app.services.search import SearchResult, SearchService
from app.tools.base import Fact, ToolContext, ToolResult, dumps, number_fact, text_fact
from app.tools.search_args import (
    REPLY_TOOL,
    SEARCH_TOOL,
    ReplyToolArguments,
    SearchToolArguments,
)

FILTER_LABELS: dict[str, tuple[str, str | None]] = {
    "min_price": ("минимальная цена из запроса", "RUB"),
    "max_price": ("бюджет из запроса", "RUB"),
    "min_area": ("минимальная площадь из запроса", "m2"),
    "max_area": ("максимальная площадь из запроса", "m2"),
    "min_price_per_sqm": ("мин. цена м² из запроса", "RUB/m2"),
    "max_price_per_sqm": ("макс. цена м² из запроса", "RUB/m2"),
    "min_floor": ("минимальный этаж из запроса", None),
    "max_floor": ("максимальный этаж из запроса", None),
}
ROOM_LABELS = {0: "студия", 1: "1-комн.", 2: "2-комн.", 3: "3-комн.", 4: "4-комн."}


def room_label(rooms: int) -> str:
    return ROOM_LABELS.get(rooms, f"{rooms}-комн.")


def apartment_facts(apartment: ApartmentOut | Apartment, source: str) -> list[Fact]:
    prefix = f"apartment:{apartment.id}"
    facts = [
        number_fact(f"{prefix}.price", f"цена #{apartment.id}", apartment.price, "RUB", source),
        number_fact(f"{prefix}.area", f"площадь #{apartment.id}", apartment.area, "m2", source),
        number_fact(f"{prefix}.rooms", f"комнат #{apartment.id}", apartment.rooms, "pcs", source),
        number_fact(f"{prefix}.floor", f"этаж #{apartment.id}", apartment.floor, "pcs", source),
        number_fact(
            f"{prefix}.price_per_sqm",
            f"цена м² #{apartment.id}",
            apartment.price_per_square_meter,
            "RUB/m2",
            source,
        ),
        text_fact(f"{prefix}.complex", f"ЖК #{apartment.id}", apartment.complex_name, source),
        text_fact(f"{prefix}.city", f"город #{apartment.id}", apartment.city, source),
        text_fact(f"{prefix}.url", f"ссылка #{apartment.id}", apartment.url, source),
    ]
    if apartment.old_price:
        facts.append(
            number_fact(
                f"{prefix}.old_price",
                f"цена до скидки #{apartment.id}",
                apartment.old_price,
                "RUB",
                source,
            )
        )
    if apartment.completion_date:
        facts.append(
            text_fact(
                f"{prefix}.completion",
                f"срок сдачи #{apartment.id}",
                apartment.completion_date.isoformat(),
                source,
            )
        )
        facts.append(
            number_fact(
                f"{prefix}.completion_year",
                f"год сдачи #{apartment.id}",
                apartment.completion_date.year,
                None,
                source,
            )
        )
    return facts


def apartment_brief(apartment: ApartmentOut | Apartment) -> dict[str, Any]:
    return {
        "id": apartment.id,
        "complex": apartment.complex_name,
        "city": apartment.city,
        "rooms": apartment.rooms,
        "type": room_label(apartment.rooms),
        "area_m2": float(apartment.area),
        "floor": apartment.floor,
        "price_rub": apartment.price,
        "price_per_sqm_rub": apartment.price_per_square_meter,
        "completion": apartment.completion_date.isoformat() if apartment.completion_date else None,
        "url": apartment.url,
    }


def _search_service(session: Any, ctx: ToolContext) -> SearchService:
    return SearchService(
        ApartmentRepository(session),
        SyncRunRepository(session),
        default_limit=ctx.settings.default_search_limit,
        max_limit=ctx.settings.max_search_limit,
    )


def search_payload(result: SearchResult) -> dict[str, Any]:
    return {
        "total_found": result.total,
        "applied_filters": result.filters.model_dump(mode="json", exclude_none=True),
        "notes": result.notes,
        "message": result.message,
        "items": [
            {**apartment_brief(item), "rank": item.rank, "explanation": item.explanation}
            for item in result.items
        ],
        "data_freshness": result.freshness.model_dump(mode="json"),
    }


class SearchApartmentsTool:
    name = SEARCH_TOOL
    description = (
        "Найти квартиры DOGMA в базе по параметрам из запроса пользователя. "
        "Передавай только условия, которые пользователь явно назвал."
    )
    args_model: type[BaseModel] = SearchToolArguments
    cacheable = True

    async def run(self, args: SearchToolArguments, ctx: ToolContext) -> ToolResult:
        try:
            filters = args.to_filters()
        except (ValidationError, ValueError) as exc:
            return ToolResult(ok=False, content=f"Некорректные фильтры: {exc}")
        async with ctx.session_factory() as session:
            try:
                result = await _search_service(session, ctx).search(filters)
            except FilterValueNotResolvedError as exc:
                return ToolResult(
                    ok=False,
                    content=exc.message,
                    data={"clarification": exc.message, "candidates": exc.candidates},
                )
        payload = search_payload(result)
        facts = [
            number_fact("search.total_found", "найдено квартир", result.total, "pcs", self.name),
            number_fact("search.shown", "показано квартир", len(result.items), "pcs", self.name),
        ]
        applied = result.filters.model_dump(exclude_none=True)
        for name, (label, unit) in FILTER_LABELS.items():
            if name in applied:
                facts.append(number_fact(f"filter.{name}", label, applied[name], unit, self.name))
        for item in result.items:
            facts.extend(apartment_facts(item, self.name))
        return ToolResult(ok=True, content=dumps(payload), data=payload, facts=facts)


class ReplyWithoutSearchTool:
    """Pseudo-tool: the model's way to ask a question instead of searching."""

    name = REPLY_TOOL
    description = (
        "Ответить без поиска: запрос не о квартирах, нужно уточнение или условия "
        "противоречат друг другу."
    )
    args_model: type[BaseModel] = ReplyToolArguments
    cacheable = False

    async def run(self, args: ReplyToolArguments, ctx: ToolContext) -> ToolResult:
        payload = {"reason": args.reason, "message": args.message}
        return ToolResult(ok=True, content=dumps(payload), data=payload)


class ListComplexesArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    city: str | None = Field(default=None, description="Город, если нужен только он")


class ListComplexesTool:
    name = "list_complexes"
    description = (
        "Список ЖК в каталоге: город, число квартир в продаже, минимальная и максимальная цена."
    )
    args_model: type[BaseModel] = ListComplexesArgs
    cacheable = True

    async def run(self, args: ListComplexesArgs, ctx: ToolContext) -> ToolResult:
        async with ctx.session_factory() as session:
            repository = ApartmentRepository(session)
            complexes = await repository.list_complexes()
            if args.city:
                try:
                    city = resolve_city(args.city, await repository.list_cities()).value
                except FilterValueNotResolvedError as exc:
                    return ToolResult(ok=False, content=exc.message)
                complexes = [c for c in complexes if c.city == city]
        items = [
            {
                "complex": c.name,
                "city": c.city,
                "available": c.available_count,
                "min_price_rub": c.min_price,
                "max_price_rub": c.max_price,
            }
            for c in complexes
        ]
        facts: list[Fact] = []
        for c in complexes:
            key = f"complex:{c.normalized_name}"
            facts += [
                text_fact(f"{key}.name", f"ЖК {c.name}", c.name, self.name),
                number_fact(
                    f"{key}.count", f"квартир в {c.name}", c.available_count, "pcs", self.name
                ),
                number_fact(
                    f"{key}.min_price", f"мин. цена в {c.name}", c.min_price, "RUB", self.name
                ),
                number_fact(
                    f"{key}.max_price", f"макс. цена в {c.name}", c.max_price, "RUB", self.name
                ),
            ]
        return ToolResult(
            ok=True, content=dumps({"complexes": items}), data={"complexes": items}, facts=facts
        )


class MarketStatsArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    complex_name: str | None = Field(default=None, description="ЖК, как назвал пользователь")
    city: str | None = Field(default=None, description="Город")
    rooms: int | None = Field(default=None, ge=0, le=10, description="Комнат: студия = 0")


class MarketStatsTool:
    name = "market_stats"
    description = (
        "Статистика цен по срезу каталога (ЖК / город / число комнат): число квартир, "
        "минимальная, медианная, средняя и максимальная цена, средняя цена м², диапазон площадей."
    )
    args_model: type[BaseModel] = MarketStatsArgs
    cacheable = True

    async def run(self, args: MarketStatsArgs, ctx: ToolContext) -> ToolResult:
        async with ctx.session_factory() as session:
            repository = ApartmentRepository(session)
            complex_key: str | None = None
            complex_name: str | None = None
            city: str | None = None
            try:
                if args.complex_name:
                    names = [c.name for c in await repository.list_complexes()]
                    resolution = resolve_complex(args.complex_name, names)
                    complex_key, complex_name = resolution.key, resolution.value
                if args.city:
                    city = resolve_city(args.city, await repository.list_cities()).value
            except FilterValueNotResolvedError as exc:
                return ToolResult(
                    ok=False, content=exc.message, data={"candidates": exc.candidates}
                )
            stats = await market_stats(
                session, complex_key=complex_key, city=city, rooms=args.rooms
            )
        scope_parts = [
            p
            for p in (
                complex_name,
                city,
                room_label(args.rooms) if args.rooms is not None else None,
            )
            if p
        ]
        scope = ", ".join(scope_parts) or "весь каталог"
        slug = "|".join(
            [complex_key or "*", city or "*", str(args.rooms) if args.rooms is not None else "*"]
        )
        payload = {
            "scope": scope,
            "count": stats.count,
            "min_price_rub": stats.min_price,
            "median_price_rub": stats.median_price,
            "avg_price_rub": stats.avg_price,
            "max_price_rub": stats.max_price,
            "avg_price_per_sqm_rub": stats.avg_price_per_sqm,
            "min_area_m2": float(stats.min_area) if stats.min_area is not None else None,
            "max_area_m2": float(stats.max_area) if stats.max_area is not None else None,
        }
        key = f"market:{slug}"
        facts = [
            text_fact(f"{key}.scope", "срез статистики", scope, self.name),
            number_fact(f"{key}.count", f"квартир ({scope})", stats.count, "pcs", self.name),
        ]
        labelled = (
            ("min_price", "мин. цена", stats.min_price, "RUB"),
            ("median_price", "медианная цена", stats.median_price, "RUB"),
            ("avg_price", "средняя цена", stats.avg_price, "RUB"),
            ("max_price", "макс. цена", stats.max_price, "RUB"),
            ("avg_price_per_sqm", "средняя цена м²", stats.avg_price_per_sqm, "RUB/m2"),
            ("min_area", "мин. площадь", stats.min_area, "m2"),
            ("max_area", "макс. площадь", stats.max_area, "m2"),
        )
        for field_name, label, value, unit in labelled:
            if value is not None:
                facts.append(
                    number_fact(f"{key}.{field_name}", f"{label} ({scope})", value, unit, self.name)
                )
        return ToolResult(ok=True, content=dumps(payload), data=payload, facts=facts)


class CompareArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    apartment_ids: list[int] = Field(
        min_length=2, max_length=5, description="Внутренние номера квартир [#id] из выдачи"
    )


class CompareApartmentsTool:
    name = "compare_apartments"
    description = "Сравнить 2–5 квартир по номерам [#id]: цена, площадь, цена м², этаж, срок сдачи."
    args_model: type[BaseModel] = CompareArgs
    cacheable = False

    async def run(self, args: CompareArgs, ctx: ToolContext) -> ToolResult:
        ids = list(dict.fromkeys(args.apartment_ids))
        async with ctx.session_factory() as session:
            rows = await apartments_by_ids(session, ids)
        missing = sorted(set(ids) - {a.id for a in rows})
        if missing:
            return ToolResult(ok=False, content=f"Квартир с номерами {missing} нет в каталоге.")
        if len(rows) < 2:
            return ToolResult(ok=False, content="Для сравнения нужны минимум две разные квартиры.")
        cheapest = min(rows, key=lambda a: a.price)
        roomiest = max(rows, key=lambda a: a.area)
        best_sqm = min(rows, key=lambda a: a.price_per_square_meter)
        spread = max(a.price for a in rows) - cheapest.price
        payload = {
            "apartments": [apartment_brief(a) for a in rows],
            "cheapest_id": cheapest.id,
            "largest_id": roomiest.id,
            "lowest_price_per_sqm_id": best_sqm.id,
            "price_spread_rub": spread,
        }
        facts: list[Fact] = []
        for apartment in rows:
            facts.extend(apartment_facts(apartment, self.name))
        facts += [
            number_fact("compare.price_spread", "разница в цене", spread, "RUB", self.name),
            number_fact(
                "compare.area_spread",
                "разница в площади",
                max(a.area for a in rows) - min(a.area for a in rows),
                "m2",
                self.name,
            ),
            number_fact(
                "compare.sqm_spread",
                "разница в цене м²",
                max(a.price_per_square_meter for a in rows) - best_sqm.price_per_square_meter,
                "RUB/m2",
                self.name,
            ),
        ]
        return ToolResult(ok=True, content=dumps(payload), data=payload, facts=facts)


class MortgageArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    apartment_id: int | None = Field(
        default=None, description="Номер квартиры [#id], если считаем её"
    )
    price: int | None = Field(
        default=None, gt=0, description="Сумма покупки в рублях, если квартиры нет"
    )
    down_payment_percent: float | None = Field(
        default=None, ge=0, lt=100, description="Первый взнос, %"
    )
    down_payment_rub: int | None = Field(default=None, ge=0, description="Первый взнос, ₽")
    rate_percent: float | None = Field(default=None, ge=0, le=100, description="Ставка, % годовых")
    years: int | None = Field(default=None, ge=1, le=40, description="Срок, лет")

    @model_validator(mode="after")
    def _price_source(self) -> MortgageArgs:
        if self.apartment_id is None and self.price is None:
            raise ValueError("нужен apartment_id или price")
        return self


class MortgageTool:
    name = "mortgage_calc"
    description = (
        "Аннуитетный ипотечный расчёт: сумма кредита, ежемесячный платёж, переплата. "
        "Цена — по apartment_id или price. Не переданные ставка, срок и взнос берутся "
        "по умолчанию, и это отражается в ответе."
    )
    args_model: type[BaseModel] = MortgageArgs
    cacheable = False

    async def run(self, args: MortgageArgs, ctx: ToolContext) -> ToolResult:
        price = args.price
        if args.apartment_id is not None:
            async with ctx.session_factory() as session:
                rows = await apartments_by_ids(session, [args.apartment_id])
            if not rows:
                return ToolResult(
                    ok=False, content=f"Квартиры #{args.apartment_id} нет в каталоге."
                )
            price = rows[0].price
        assert price is not None  # guaranteed by the model validator
        settings = ctx.settings
        defaults: list[str] = []
        if args.down_payment_rub is not None:
            down = args.down_payment_rub
        else:
            percent = args.down_payment_percent
            if percent is None:
                percent = settings.mortgage_default_down_payment_percent
                defaults.append(f"первый взнос {percent:g}%")
            down = int((Decimal(price) * Decimal(str(percent)) / 100).to_integral_value())
        rate = args.rate_percent
        if rate is None:
            rate = settings.mortgage_default_rate_percent
            defaults.append(f"ставка {rate:g}%")
        years = args.years
        if years is None:
            years = settings.mortgage_default_years
            defaults.append(f"срок {years} лет")
        try:
            result = annuity(
                price=price, down_payment=down, rate_percent=Decimal(str(rate)), years=years
            )
        except MortgageInputError as exc:
            return ToolResult(ok=False, content=f"Расчёт невозможен: {exc}")
        subject = f"#{args.apartment_id}" if args.apartment_id is not None else "покупки"
        key = f"mortgage:{args.apartment_id if args.apartment_id is not None else price}"
        payload = {
            "subject": subject,
            "price_rub": result.price,
            "down_payment_rub": result.down_payment,
            "loan_amount_rub": result.loan_amount,
            "rate_percent": float(result.rate_percent),
            "years": result.years,
            "monthly_payment_rub": result.monthly_payment,
            "total_paid_rub": result.total_paid,
            "overpayment_rub": result.overpayment,
            "defaults_used": defaults,
            "note": "аннуитет, без страховок и комиссий; условия определяет банк",
        }
        facts = [
            number_fact(f"{key}.price", f"цена ({subject})", result.price, "RUB", self.name),
            number_fact(
                f"{key}.down_payment",
                f"первый взнос ({subject})",
                result.down_payment,
                "RUB",
                self.name,
            ),
            number_fact(
                f"{key}.loan", f"сумма кредита ({subject})", result.loan_amount, "RUB", self.name
            ),
            number_fact(f"{key}.rate", f"ставка ({subject})", result.rate_percent, "%", self.name),
            number_fact(f"{key}.years", f"срок ({subject})", result.years, "years", self.name),
            number_fact(
                f"{key}.monthly_payment",
                f"платёж в месяц ({subject})",
                result.monthly_payment,
                "RUB",
                self.name,
            ),
            number_fact(
                f"{key}.total_paid",
                f"всего выплат ({subject})",
                result.total_paid,
                "RUB",
                self.name,
            ),
            number_fact(
                f"{key}.overpayment", f"переплата ({subject})", result.overpayment, "RUB", self.name
            ),
        ]
        if args.down_payment_rub is None:
            pct = (
                args.down_payment_percent
                if args.down_payment_percent is not None
                else settings.mortgage_default_down_payment_percent
            )
            facts.append(
                number_fact(
                    f"{key}.down_payment_percent",
                    f"первый взнос, % ({subject})",
                    pct,
                    "%",
                    self.name,
                )
            )
        return ToolResult(ok=True, content=dumps(payload), data=payload, facts=facts)
