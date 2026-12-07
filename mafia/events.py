"""Structured game events, so any front end can render a match.

The engine never formats output itself. It emits the dataclasses below to a
``Reporter`` callable, and the front end decides what they look like:
``ConsoleReporter`` reproduces the original plain-text transcript, while
``mafia.tui`` turns them into live terminal UI updates.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Union

# Phases whose heading never carries a round number.
ROUNDLESS_PHASES = frozenset({"SETUP", "GAME OVER"})


@dataclass(frozen=True)
class Phase:
    """A new stage of play has begun."""

    name: str
    round: int = 0

    @property
    def label(self) -> str:
        if self.name in ROUNDLESS_PHASES or not self.round:
            return self.name
        return f"{self.name} {self.round}"


@dataclass(frozen=True)
class Setup:
    """The table was dealt. Roles are spectator information only."""

    players: tuple[tuple[str, str, tuple[str, ...]], ...]
    player_count: int
    max_rounds: int


@dataclass(frozen=True)
class PublicEvent:
    """A line every living player also receives in their own history."""

    text: str
    round: int


@dataclass(frozen=True)
class Action:
    """A private choice: a night action or a vote."""

    actor: str
    verb: str
    target: str
    round: int


@dataclass(frozen=True)
class Resolution:
    """The outcome of a simultaneous night resolution."""

    text: str
    round: int


@dataclass(frozen=True)
class Death:
    """Players removed from the table, so a UI can mark them."""

    names: tuple[str, ...]
    cause: str  # "night" or "vote"


@dataclass(frozen=True)
class Diagnostic:
    """A retry, fallback, or other non-narrative notice."""

    text: str


@dataclass(frozen=True)
class Status:
    """What the engine is waiting on right now."""

    text: str
    finished: bool = False


@dataclass(frozen=True)
class Result:
    """Final outcome plus every role, revealed once the match is over."""

    winner: str
    round: int
    players: tuple[tuple[str, str, bool], ...]


Event = Union[
    Phase,
    Setup,
    PublicEvent,
    Action,
    Resolution,
    Death,
    Diagnostic,
    Status,
    Result,
]
Reporter = Callable[[Event], None]


class ConsoleReporter:
    """Render events as the original plain-text transcript.

    Used for ``--plain``, redirected output, and any run without Textual.
    """

    def __call__(self, event: Event) -> None:
        if isinstance(event, Phase):
            print(f"\n=== {event.label} ===")
        elif isinstance(event, Setup):
            print(f"  Players: {event.player_count} | Max rounds: {event.max_rounds}")
            for name, role, teammates in event.players:
                suffix = (
                    f" (teammates: {', '.join(teammates)})" if teammates else ""
                )
                print(f"  {name:<8} {role}{suffix}")
        elif isinstance(event, PublicEvent):
            print(f"  {event.text}")
        elif isinstance(event, Action):
            print(f"  {event.actor} {event.verb} {event.target}")
        elif isinstance(event, Resolution):
            print(f"  {event.text}")
        elif isinstance(event, Diagnostic):
            print(f"    {event.text}")
        elif isinstance(event, Result):
            if event.winner == "Draw":
                print(f"  No winner after {event.round} rounds.")
            else:
                print(f"  Winner: {event.winner}")
            print("  Final roles:")
            for name, role, alive in event.players:
                status = "alive" if alive else "dead"
                print(f"    {name:<8} {role:<9} {status}")
        # Death and Status carry no information the console needs: the
        # resolution line and the public broadcast already say the same thing.
