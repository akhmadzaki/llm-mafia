"""Non-deterministic selection helpers built on OS entropy.

The game deliberately uses no seedable PRNG: every run must produce a different
table, a different role deck, and a different speaking order. ``secrets`` draws
from ``os.urandom``, so nothing here can be reproduced or replayed.
"""

from __future__ import annotations

import secrets
from typing import Sequence, TypeVar

T = TypeVar("T")

_U53 = 1 << 53


def choice(options: Sequence[T]) -> T:
    """Return one element chosen uniformly from a non-empty sequence."""
    if not options:
        raise ValueError("cannot choose from an empty sequence")
    return options[secrets.randbelow(len(options))]


def shuffle(items: list[T]) -> None:
    """Shuffle a list in place with Fisher-Yates using OS entropy."""
    for index in range(len(items) - 1, 0, -1):
        swap = secrets.randbelow(index + 1)
        items[index], items[swap] = items[swap], items[index]


def sample(options: Sequence[T], k: int) -> list[T]:
    """Return ``k`` distinct elements in a non-deterministic order."""
    if not 0 <= k <= len(options):
        raise ValueError(f"cannot sample {k} items from {len(options)} options")
    pool = list(options)
    shuffle(pool)
    return pool[:k]


def uniform(low: float, high: float) -> float:
    """Return a float in ``[low, high)`` using OS entropy."""
    if high < low:
        raise ValueError(f"high ({high}) must be >= low ({low})")
    return low + (secrets.randbelow(_U53) / _U53) * (high - low)
