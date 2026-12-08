from decimal import Decimal

import pytest

from app.agents.grounding import check_grounding, extract_mentions, referenced_ids
from app.tools.base import Fact, number_fact, text_fact

FACTS: list[Fact] = [
    number_fact("apartment:12.price", "цена #12", 6_450_000, "RUB", "t"),
    number_fact("apartment:12.area", "площадь #12", Decimal("30.10"), "m2", "t"),
    number_fact("apartment:12.price_per_sqm", "м² #12", 214_286, "RUB/m2", "t"),
    text_fact("apartment:12.complex", "ЖК", "МКР Самолёт", "t"),
    number_fact("apartment:40.price", "цена #40", 7_449_999, "RUB", "t"),
    number_fact("mortgage:12.rate", "ставка", 18, "%", "t"),
    number_fact("mortgage:12.monthly_payment", "платёж", 79_612, "RUB", "t"),
    number_fact("mortgage:12.years", "срок", 20, "years", "t"),
]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("6 450 000 ₽", Decimal(6_450_000)),
        ("6 450 000 руб", Decimal(6_450_000)),
        ("7,45 млн", Decimal(7_450_000)),
        ("215 тыс. ₽/м²", Decimal(215_000)),
        ("200к", Decimal(200_000)),
        ("30,1 м²", Decimal("30.1")),
        ("18%", Decimal(18)),
    ],
)
def test_extract_formats(text: str, value: Decimal) -> None:
    assert [m.value for m in extract_mentions(text)] == [value]


def test_ignored_tokens() -> None:
    text = (
        "1. Вариант [#12] на 7 этаже, 2-комн., данные от 01.11.2026 12:30, "
        "ссылка https://dogma.ru/flat/123456, площадь 40 м2"
    )
    assert [m.value for m in extract_mentions(text)] == [Decimal(40)]


def test_grounded_draft_passes() -> None:
    draft = (
        "Нашёл студию [#12] в МКР Самолёт: 30,1 м², 6 450 000 ₽ (около 214 тыс. ₽ за м²). "
        "Ещё вариант [#40] за 7,45 млн. При ставке 18% на 20 лет платёж — 79 612 ₽ в месяц. "
        "Это в рамках вашего бюджета 8 млн."
    )
    report = check_grounding(draft, FACTS, user_message="студия до 8 млн")
    assert report.ok, report.issues()
    assert report.numbers_checked >= 6
    assert report.refs_checked == 2


def test_made_up_numbers_and_refs_are_reported() -> None:
    draft = "Квартира [#77] стоит 5 900 000 ₽, а [#12] — 6,9 млн; площадь 35 м²."
    report = check_grounding(draft, FACTS, user_message="")
    assert not report.ok
    assert report.unknown_refs == [77]
    assert set(report.unsupported_numbers) == {"5 900 000 ₽", "6,9 млн", "35 м²"}
    assert len(report.issues()) == 4


def test_coarse_rounding_within_one_percent_is_accepted() -> None:
    assert check_grounding("около 6,5 млн", FACTS, "").ok
    assert not check_grounding("около 7 млн за #12", FACTS[:1], "").ok


def test_refs_parsed() -> None:
    assert referenced_ids("см. [#3] и #15") == [3, 15]


def test_numbers_from_the_user_share_units() -> None:
    report = check_grounding(
        "Минимальная цена 10 000 000 ₽ больше максимальной 5 000 000 ₽.", [], "от 10 до 5 млн"
    )
    assert report.ok
