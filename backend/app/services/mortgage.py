"""Annuity mortgage maths in Decimal (no floating point in money)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, getcontext

getcontext().prec = 40
_RUB = Decimal(1)


class MortgageInputError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class MortgageResult:
    price: int
    down_payment: int
    loan_amount: int
    rate_percent: Decimal
    years: int
    monthly_payment: int
    total_paid: int
    overpayment: int


def annuity(*, price: int, down_payment: int, rate_percent: Decimal, years: int) -> MortgageResult:
    if price <= 0:
        raise MortgageInputError("цена должна быть больше нуля")
    if not 0 <= down_payment < price:
        raise MortgageInputError("первый взнос должен быть не меньше 0 и меньше цены")
    if not 1 <= years <= 40:
        raise MortgageInputError("срок должен быть от 1 до 40 лет")
    if not Decimal(0) <= rate_percent <= Decimal(100):
        raise MortgageInputError("ставка должна быть от 0 до 100%")
    loan = Decimal(price - down_payment)
    months = years * 12
    if rate_percent == 0:
        payment = loan / months
    else:
        monthly_rate = rate_percent / Decimal(1200)
        growth = (1 + monthly_rate) ** months
        payment = loan * monthly_rate * growth / (growth - 1)
    monthly = int(payment.quantize(_RUB, rounding=ROUND_HALF_UP))
    total = monthly * months
    return MortgageResult(
        price=price,
        down_payment=down_payment,
        loan_amount=int(loan),
        rate_percent=rate_percent,
        years=years,
        monthly_payment=monthly,
        total_paid=total,
        overpayment=total - int(loan),
    )
