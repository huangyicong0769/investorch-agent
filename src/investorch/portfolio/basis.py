"""Exact holding arithmetic for a single instrument at one account location."""

from __future__ import annotations

from dataclasses import dataclass, field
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
    cost: Decimal | Fraction | None

    def __post_init__(self) -> None:
        if not isinstance(self.origin, str) or not self.origin.strip():
            raise ValueError("missing acquisition origin")
        _quantity(self.quantity)
        if self.cost is not None and (
            not isinstance(self.cost, Decimal | Fraction)
            or (isinstance(self.cost, Decimal) and not self.cost.is_finite())
            or self.cost < 0
        ):
            raise ValueError("invalid acquisition cost")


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
    def acquire(cls, origin: str, quantity: Decimal, cost: Decimal | Fraction | None) -> Position:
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


@dataclass(frozen=True, slots=True)
class Combination:
    """Refer only to earlier rows in this snapshot, with quantities at the time of the join."""

    left: int
    left_quantity: Decimal
    right: int
    right_quantity: Decimal


type Component = Acquisition | Combination


@dataclass(frozen=True, slots=True)
class TransferSnapshot:
    """Freeze the incoming basis without relying on the source ledger or recursive serialization."""

    quantity: Decimal
    rows: tuple[Component, ...]
    position: Position = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.rows, tuple) or not self.rows:
            raise ValueError("a transfer snapshot requires components")
        # Release intermediate totals after their last use. Their denominators can be very large.
        last_use = {}
        for i, row in enumerate(self.rows):
            if isinstance(row, Combination):
                for ref in (row.left, row.right):
                    if type(ref) is not int or not 0 <= ref < i:
                        raise ValueError("invalid transfer component reference")
                    last_use[ref] = i
        positions = {}
        for i, row in enumerate(self.rows):
            if isinstance(row, Acquisition):
                positions[i] = Position.acquire(row.origin, row.quantity, row.cost)
            elif isinstance(row, Combination):
                left = positions[row.left].portion(_quantity(row.left_quantity))
                right = positions[row.right].portion(_quantity(row.right_quantity))
                positions[i] = left.join(right)
                for ref in {row.left, row.right}:
                    if last_use[ref] == i:
                        del positions[ref]
            else:
                raise ValueError("invalid transfer component")
        if len(positions) != 1:
            raise ValueError("unreachable transfer component")
        root = positions[len(self.rows) - 1].portion(_quantity(self.quantity))
        object.__setattr__(self, "position", root)

    @classmethod
    def capture(cls, position: Position) -> TransferSnapshot:
        """Flatten the basis in postorder, sharing repeated components after a round trip."""
        seen: dict[int, int] = {}
        indices: dict[Component, int] = {}
        pending = [position.basis]
        while pending:
            node = pending.pop()
            if id(node) in seen:
                continue
            if isinstance(node, Acquisition):
                row = node
            elif id(node.left) not in seen or id(node.right) not in seen:
                pending.extend((node, node.right, node.left))
                continue
            else:
                row = Combination(
                    seen[id(node.left)],
                    decimal_value(node.left_quantity),
                    seen[id(node.right)],
                    decimal_value(node.right_quantity),
                )
            seen[id(node)] = indices.setdefault(row, len(indices))
        return cls(decimal_value(position.quantity), tuple(indices))

    def components(self) -> dict[str, tuple[Fraction, Cost]]:
        """Expand exact remaining quantities and costs by original acquisition on demand."""
        weights = {len(self.rows) - 1: self.position.quantity}
        result = {}
        for i in reversed(range(len(self.rows))):
            row = self.rows[i]
            quantity = weights.pop(i)
            if isinstance(row, Acquisition):
                cost = None if row.cost is None else Fraction(row.cost) * quantity / Fraction(row.quantity)
                previous, basis = result.get(row.origin, (Fraction(), Fraction()))
                result[row.origin] = previous + quantity, add_cost(basis, cost)
            else:
                left, right = Fraction(row.left_quantity), Fraction(row.right_quantity)
                left_part = quantity * left / (left + right)
                weights[row.left] = weights.get(row.left, Fraction()) + left_part
                weights[row.right] = weights.get(row.right, Fraction()) + quantity - left_part
        return result


def _quantity(value: Decimal) -> Fraction:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise ValueError("invalid transfer component quantity")
    return Fraction(value)
