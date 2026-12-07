"""Player model, role definitions, and role-assignment helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .rand import shuffle

MIN_PLAYERS = 7
MAX_PLAYERS = 12

PLAYER_NAME_POOL = [
    "Marcus",
    "Elena",
    "Clara",
    "Julian",
    "Nadia",
    "Victor",
    "Hannah",
    "Simon",
    "Tessa",
    "Owen",
    "Miriam",
    "Arthur",
    "Kira",
    "Dante",
    "Zara",
    "Milo",
    "Soren",
    "Iris",
    "Caleb",
    "Nora",
    "Axel",
    "Vera",
    "Leo",
    "Freya",
    "Odette",
    "Bastian",
    "Ruth",
    "Emil",
    "Selma",
    "Gideon",
    "Lena",
    "Rafael",
    "Ingrid",
    "Tomas",
    "Delia",
    "Kaspar",
]

# (min_players, max_players, mafia_count)
MAFIA_COUNT_TABLE = ((7, 9, 2), (10, 12, 3))


class Role(str, Enum):
    MAFIA = "Mafia"
    DETECTIVE = "Detective"
    DOCTOR = "Doctor"
    VILLAGER = "Villager"

    @property
    def alignment(self) -> str:
        return "Mafia" if self is Role.MAFIA else "Town"


@dataclass
class Player:
    """A single LLM-driven participant with its own private message history."""

    name: str
    role: Role
    alive: bool = True
    teammates: list[str] = field(default_factory=list)
    history: list[dict[str, str]] = field(default_factory=list)
    secret_log: list[str] = field(default_factory=list)

    @property
    def is_mafia(self) -> bool:
        return self.role is Role.MAFIA

    @property
    def alignment(self) -> str:
        return self.role.alignment

    def add_system(self, content: str) -> None:
        self.history.append({"role": "system", "content": content})

    def add_user(self, content: str) -> None:
        self.history.append({"role": "user", "content": content})

    def add_assistant(self, content: str) -> None:
        self.history.append({"role": "assistant", "content": content})

    def record_secret(self, line: str) -> None:
        """Store a private fact and surface it to this player only."""
        self.secret_log.append(line)
        self.add_user(f"[PRIVATE] {line}")


def mafia_count(player_count: int) -> int:
    """Return how many Mafia players a table of this size should have."""
    if not MIN_PLAYERS <= player_count <= MAX_PLAYERS:
        raise ValueError(
            f"player count must be between {MIN_PLAYERS} and {MAX_PLAYERS}, got {player_count}"
        )
    for low, high, count in MAFIA_COUNT_TABLE:
        if low <= player_count <= high:
            return count
    raise ValueError(f"no mafia count configured for {player_count} players")


def build_role_deck(player_count: int) -> list[Role]:
    """One Detective, one Doctor, a size-dependent Mafia team, rest Villagers."""
    roles = [Role.MAFIA] * mafia_count(player_count)
    roles += [Role.DETECTIVE, Role.DOCTOR]
    roles += [Role.VILLAGER] * (player_count - len(roles))
    return roles


def create_players(names: list[str]) -> list[Player]:
    """Assign shuffled roles to names and wire up Mafia teammates."""
    deck = build_role_deck(len(names))
    shuffle(deck)
    players = [Player(name=name, role=role) for name, role in zip(names, deck)]
    mafia_names = [player.name for player in players if player.is_mafia]
    for player in players:
        if player.is_mafia:
            player.teammates = [name for name in mafia_names if name != player.name]
    return players
