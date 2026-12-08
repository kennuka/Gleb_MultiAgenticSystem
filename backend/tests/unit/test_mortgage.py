from decimal import Decimal

import pytest

from app.services.mortgage import MortgageInputError, annuity


def test_known_annuity_value() -> None:
    # 1 000 000 ₽ at 12% for 1 year: textbook monthly payment 88 848.79 ₽.
    result = annuity(price=1_000_000, down_payment=0, rate_percent=Decimal(12), years=1)
    assert result.monthly_payment == 88_849
    assert result.total_paid == 88_849 * 12
    assert result.overpayment == 88_849 * 12 - 1_000_000


def test_zero_rate_is_linear() -> None:
    result = annuity(price=1_200_000, down_payment=0, rate_percent=Decimal(0), years=1)
    assert result.monthly_payment == 100_000
    assert result.overpayment == 0


def test_down_payment_reduces_loan() -> None:
    result = annuity(price=8_000_000, down_payment=1_600_000, rate_percent=Decimal(18), years=20)
    assert result.loan_amount == 6_400_000
    assert 95_000 < result.monthly_payment < 100_000


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"price": 0, "down_payment": 0, "years": 10}, "цена"),
        ({"price": 100, "down_payment": 100, "years": 10}, "взнос"),
        ({"price": 100, "down_payment": 0, "years": 41}, "срок"),
    ],
)
def test_invalid_input(kwargs: dict[str, int], message: str) -> None:
    with pytest.raises(MortgageInputError, match=message):
        annuity(rate_percent=Decimal(10), **kwargs)
