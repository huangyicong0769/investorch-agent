"""Exact holding arithmetic for a single instrument at one account location."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import MAX_EMAX, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

type Cost = Fraction | None


def decimal_value(value: Fraction, *, places: int = 0) -> Decimal:
    """Keep terminating values exact and round repeating values once, independently of the caller."""
    numerator, denominator = value.as_integer_ratio()
    twos = (denominator & -denominator).bit_length() - 1
    rest, fives = denominator >> twos, 0
    while rest % 5 == 0:
        rest //= 5
        fives += 1
    if rest == 1:
        scale = max(twos, fives, places)
        coefficient = numerator * 2 ** (scale - twos) * 5 ** (scale - fives)
        sign, digits, _ = Decimal(coefficient).as_tuple()
        return Decimal((sign, digits, -scale))
    context = Context(prec=28, rounding=ROUND_HALF_EVEN, Emin=MIN_EMIN, Emax=MAX_EMAX, traps=[])
    return context.divide(Decimal(numerator), Decimal(denominator))


def add_cost(left: Cost, right: Cost) -> Cost:
    return None if left is None or right is None else left + right


@dataclass(frozen=True, slots=True)
class Acquisition:
    origin: str
    quantity: Decimal
    cost: Decimal | None


@dataclass(frozen=True, slots=True, eq=False)
class _Mix:
    left: Acquisition | _Mix
    left_quantity: Fraction
    right: Acquisition | _Mix
    right_quantity: Fraction


@dataclass(frozen=True, slots=True)
class Position:
    """Retain acquisition weights across reductions without rewriting every component."""

    quantity: Fraction
    cost: Cost
    basis: Acquisition | _Mix

    @classmethod
    def acquire(cls, origin: str, quantity: Decimal, cost: Decimal | None) -> Position:
        return cls(Fraction(quantity), None if cost is None else Fraction(cost), Acquisition(origin, quantity, cost))

    def join(self, other: Position) -> Position:
        basis = _Mix(self.basis, self.quantity, other.basis, other.quantity)
        return Position(self.quantity + other.quantity, add_cost(self.cost, other.cost), basis)

    def portion(self, quantity: Fraction) -> Position:
        if not 0 < quantity <= self.quantity:
            raise ValueError("invalid position portion")
        if quantity == self.quantity:
            return self
        cost = None if self.cost is None else self.cost * (quantity / self.quantity)
        return Position(quantity, cost, self.basis)

    def split(self, quantity: Fraction) -> tuple[Position | None, Position]:
        removed = self.portion(quantity)
        remaining = None if quantity == self.quantity else self.portion(self.quantity - quantity)
        return remaining, removed
