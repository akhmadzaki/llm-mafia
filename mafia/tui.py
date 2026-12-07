"""Textual terminal UI: a live player table, action feed, and public record.

The engine blocks on HTTP calls, so it runs on a daemon thread and hands its
``mafia.events`` to this app with ``post_message``, which is thread-safe. All
widget access happens on the UI thread.
"""

from __future__ import annotations

import threading

from rich.markup import escape
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import DataTable, Footer, Header, RichLog, Static
from textual.widgets.data_table import CellDoesNotExist

from .events import (
    Action,
    Death,
    Diagnostic,
    Event,
    Phase,
    PublicEvent,
    Resolution,
    Result,
    Setup,
    Status,
)
from .game import MafiaGame

ROLE_STYLES = {
    "Mafia": "bold red",
    "Detective": "bold cyan",
    "Doctor": "bold green",
    "Villager": "white",
}


class GameEvent(Message):
    """Carries one engine event from the worker thread to the UI thread."""

    def __init__(self, event: Event) -> None:
        super().__init__()
        self.event = event


class MafiaApp(App[None]):
    """Spectator view for a single match."""

    TITLE = "Mafia"

    CSS = """
    Screen {
        background: $surface;
    }

    #phase {
        height: 1;
        padding: 0 1;
        content-align: left middle;
        background: $primary;
        color: $text;
        text-style: bold;
    }

    #body {
        height: 1fr;
    }

    #side {
        width: 38;
    }

    #players {
        height: auto;
        max-height: 60%;
        border: round $primary;
    }

    #actions {
        height: 1fr;
        border: round $secondary;
    }

    #public {
        width: 1fr;
        border: round $accent;
    }
    """

    BINDINGS = [
        ("q", "quit", "Quit"),
    ]

    def __init__(self, player_count: int, subtitle: str = "") -> None:
        super().__init__()
        self.player_count = player_count
        self.subtitle_text = subtitle
        self._phase_label = "SETUP"
        self._status = "dealing the roles"
        self._alive = player_count
        self._finished = False
        self._dots = 0
        self._worker: threading.Thread | None = None

    # ---------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(id="phase")
        with Horizontal(id="body"):
            with Vertical(id="side"):
                table = DataTable(id="players", zebra_stripes=True)
                table.border_title = "Players"
                yield table
                actions = RichLog(id="actions", markup=True, wrap=True)
                actions.border_title = "Night actions & votes"
                yield actions
            public = RichLog(id="public", markup=True, wrap=True)
            public.border_title = "Public record"
            yield public
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = self.subtitle_text
        table = self.query_one("#players", DataTable)
        table.cursor_type = "none"
        table.add_column("Player", key="player")
        table.add_column("Role", key="role")
        table.add_column("State", key="state")
        self.query_one("#public", RichLog).write(
            "[dim]Every player at this table is an LLM subagent.[/dim]"
        )
        self._refresh_phase()
        self.set_interval(0.5, self._pulse)
        # A daemon thread, not a Textual worker: the interpreter must be able
        # to exit immediately even if a provider request is still in flight.
        self._worker = threading.Thread(
            target=self._play, name="mafia-game", daemon=True
        )
        self._worker.start()

    # ----------------------------------------------------------- game thread

    def _play(self) -> None:
        try:
            MafiaGame(self.player_count, reporter=self._report).run()
        except Exception as exc:  # a failed match must still leave the UI usable
            self._report(Diagnostic(f"fatal: {exc}"))
            self._report(Status("the game stopped unexpectedly", finished=True))

    def _report(self, event: Event) -> None:
        """Thread-safe hand-off; dropped once the app has shut down."""
        self.post_message(GameEvent(event))

    # ------------------------------------------------------------- rendering

    def on_game_event(self, message: GameEvent) -> None:
        self._render(message.event)

    def _render(self, event: Event) -> None:
        if isinstance(event, Phase):
            self._phase_label = event.label
            self._refresh_phase()
        elif isinstance(event, Setup):
            self._render_setup(event)
        elif isinstance(event, PublicEvent):
            self.query_one("#public", RichLog).write(self._public_line(event.text))
        elif isinstance(event, Action):
            self._actions_log().write(
                f"[cyan]{escape(event.actor)}[/cyan] {escape(event.verb)} "
                f"[b]{escape(event.target)}[/b]"
            )
        elif isinstance(event, Resolution):
            self.query_one("#public", RichLog).write(
                f"[i]{escape(event.text)}[/i]"
            )
        elif isinstance(event, Death):
            self._mark_dead(event.names)
        elif isinstance(event, Diagnostic):
            self._actions_log().write(
                f"[yellow]{escape(event.text)}[/yellow]"
            )
        elif isinstance(event, Status):
            self._status = event.text
            self._finished = self._finished or event.finished
            self._refresh_phase()
        elif isinstance(event, Result):
            self._render_result(event)

    def _actions_log(self) -> RichLog:
        return self.query_one("#actions", RichLog)

    def _render_setup(self, event: Setup) -> None:
        table = self.query_one("#players", DataTable)
        table.clear()
        self._alive = event.player_count
        for name, role, teammates in event.players:
            style = ROLE_STYLES.get(role, "white")
            detail = f"{role} ({', '.join(teammates)})" if teammates else role
            table.add_row(
                escape(name),
                f"[{style}]{escape(detail)}[/]",
                "[green]alive[/green]",
                key=name,
            )
        self._refresh_phase()

    def _mark_dead(self, names: tuple[str, ...]) -> None:
        table = self.query_one("#players", DataTable)
        for name in names:
            try:
                table.update_cell(name, "state", "[red]dead[/red]")
            except CellDoesNotExist:  # no row for this name: nothing to mark
                continue
            self._alive = max(self._alive - 1, 0)
        self._refresh_phase()

    def _render_result(self, event: Result) -> None:
        self._finished = True
        self._alive = sum(1 for _, _, alive in event.players if alive)
        self._status = "no winner" if event.winner == "Draw" else f"{event.winner} wins"
        self._refresh_phase()

        log = self.query_one("#public", RichLog)
        log.write("")
        if event.winner == "Draw":
            log.write(f"[b yellow]No winner after {event.round} rounds.[/b yellow]")
        else:
            log.write(
                f"[b yellow]{escape(event.winner)} wins in round {event.round}."
                "[/b yellow]"
            )
        for name, role, alive in event.players:
            state = "alive" if alive else "dead"
            colour = "green" if alive else "red"
            log.write(
                f"  {escape(name):<10} {escape(role):<10} "
                f"[{colour}]{state}[/{colour}]"
            )

    @staticmethod
    def _public_line(text: str) -> str:
        """Style a broadcast line without ever interpreting player text."""
        tag, _, rest = text.partition("] ")
        if tag.startswith("[DAWN"):
            return f"[bold yellow]{escape(text)}[/bold yellow]"
        speaker, sep, speech = rest.partition(": ")
        if tag.startswith("[DAY") and sep:
            return (
                f"[dim]{escape(tag)}][/dim] "
                f"[bold cyan]{escape(speaker)}[/bold cyan]: {escape(speech)}"
            )
        return escape(text)

    def _pulse(self) -> None:
        if self._finished:
            return
        self._dots = (self._dots + 1) % 4
        self._refresh_phase()

    def _refresh_phase(self) -> None:
        parts = [f"[b]{self._phase_label}[/b]"]
        if self._status:
            if self._finished:
                parts.append(f"[dim]{escape(self._status)}[/dim]")
            else:
                dots = "." * self._dots
                parts.append(f"[dim]waiting: {escape(self._status)}{dots}[/dim]")
        parts.append(f"[dim]{self._alive} alive[/dim]")
        self.query_one("#phase", Static).update("   ".join(parts))


def run_tui(player_count: int, subtitle: str = "") -> None:
    """Play one match inside the Textual app."""
    MafiaApp(player_count, subtitle).run()
