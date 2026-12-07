"""CLI entry point for the Mafia game orchestrator."""

from __future__ import annotations

import argparse
import sys

from mafia.player import MAX_PLAYERS, MIN_PLAYERS

DEFAULT_PLAYERS = 7


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a Mafia game where every player is an LLM subagent.",
    )
    parser.add_argument(
        "players",
        type=int,
        nargs="?",
        default=DEFAULT_PLAYERS,
        help=f"number of players, {MIN_PLAYERS}-{MAX_PLAYERS} (default: {DEFAULT_PLAYERS})",
    )
    parser.add_argument(
        "--provider",
        default=None,
        metavar="NAME",
        help="LLM backend: openrouter, openai, or anthropic (overrides LLM_PROVIDER)",
    )
    parser.add_argument(
        "--model",
        default=None,
        metavar="NAME",
        help="model name for the chosen backend (overrides MODEL)",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="print a plain transcript instead of the terminal UI",
    )
    return parser.parse_args(argv)


def _run_plain(player_count: int) -> int:
    """Play using the plain-text reporter."""
    from mafia.game import MafiaGame

    try:
        MafiaGame(player_count).run()
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not MIN_PLAYERS <= args.players <= MAX_PLAYERS:
        print(
            f"error: player count must be between {MIN_PLAYERS} and {MAX_PLAYERS}, "
            f"got {args.players}",
            file=sys.stderr,
        )
        return 1

    try:
        from mafia import llm

        llm.configure(provider=args.provider, model=args.model)
        settings = llm.current_settings()
    except ValueError as exc:  # missing key or unknown provider
        print(f"error: {exc}", file=sys.stderr)
        return 1

    # A redirected stream or a missing Textual install gets the plain transcript.
    if args.plain or not (sys.stdout.isatty() and sys.stdin.isatty()):
        return _run_plain(args.players)

    try:
        from mafia.tui import run_tui
    except ImportError:
        print(
            "warning: textual is not installed, falling back to plain output",
            file=sys.stderr,
        )
        return _run_plain(args.players)

    try:
        run_tui(args.players, f"{settings.provider} · {settings.model}")
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
