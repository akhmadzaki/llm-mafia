"""Game engine: setup, simultaneous night resolution, day discussion, voting."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from . import llm, prompts, rand
from .events import (
    Action,
    ConsoleReporter,
    Death,
    Diagnostic,
    Event,
    Phase,
    PublicEvent,
    Reporter,
    Resolution,
    Result,
    Setup,
    Status,
)
from .player import (
    MAX_PLAYERS,
    MIN_PLAYERS,
    PLAYER_NAME_POOL,
    Player,
    Role,
    create_players,
)
from .schemas import vote_schema

MAX_ROUNDS = 20
SPEECH_PASSES = 2


class MafiaGame:
    """Owns all game state and drives one full match to completion.

    Progress is published as ``mafia.events`` dataclasses to ``reporter``; the
    engine itself never formats output.
    """

    def __init__(self, player_count: int, reporter: Reporter | None = None) -> None:
        if not MIN_PLAYERS <= player_count <= MAX_PLAYERS:
            raise ValueError(
                f"player count must be between {MIN_PLAYERS} and {MAX_PLAYERS}, "
                f"got {player_count}"
            )
        self.reporter: Reporter = reporter or ConsoleReporter()
        # Retry and fallback notices belong to the same stream as the narration.
        llm.set_diagnostic_hook(self._diagnose)
        self.player_count = player_count
        self.round_num = 0
        self.winner: str | None = None
        self.public_log: list[dict[str, Any]] = []
        self.doctor_last_saved: str | None = None
        self.detective_results: dict[str, Role] = {}
        self.pending_deaths: list[str] = []

        # No seed: every match draws a fresh table and role deck from OS entropy.
        names = rand.sample(PLAYER_NAME_POOL, k=player_count)
        self.players = create_players(names)
        for player in self.players:
            player.add_system(prompts.build_system_prompt(player))

    # ------------------------------------------------------------------ state

    @property
    def alive_players(self) -> list[Player]:
        return [player for player in self.players if player.alive]

    def player(self, name: str) -> Player:
        for candidate in self.players:
            if candidate.name == name:
                return candidate
        raise KeyError(f"unknown player {name!r}")

    def _alive_names(self) -> list[str]:
        return [player.name for player in self.alive_players]

    def _emit(self, event: Event) -> None:
        """Publish one event to the front end."""
        self.reporter(event)

    def _diagnose(self, text: str) -> None:
        """Forward a provider retry or fallback notice to the front end."""
        self._emit(Diagnostic(text))

    def _phase(self, name: str) -> None:
        self._emit(Phase(name, self.round_num))

    def _broadcast(self, line: str) -> None:
        """Record a public event and push it into every living player's history."""
        self.public_log.append({"round": self.round_num, "text": line})
        self._emit(PublicEvent(line, self.round_num))
        for player in self.alive_players:
            player.add_user(line)

    # ------------------------------------------------------------- model calls

    def _ask_choice(
        self,
        player: Player,
        instruction: str,
        targets: list[str],
        *,
        label: str,
        schema: dict[str, Any] | None = None,
    ) -> str:
        player.add_user(instruction)
        self._emit(Status(label))
        target = llm.request_choice(
            player.history,
            targets,
            label=label,
            schema=schema,
        )
        player.add_assistant(json.dumps({"target": target}))
        return target

    def _ask_speech(self, player: Player, instruction: str) -> str:
        player.add_user(instruction)
        self._emit(Status(f"{player.name} speech"))
        speech = llm.request_speech(
            player.history,
            label=f"{player.name} speech",
        )
        player.add_assistant(speech)
        return speech

    # ------------------------------------------------------------------- night

    def _run_night(self) -> None:
        self._phase("NIGHT")
        alive = self.alive_players
        alive_names = [player.name for player in alive]
        mafia = [player for player in alive if player.is_mafia]
        town_targets = [player.name for player in alive if not player.is_mafia]

        mafia_votes: dict[str, str] = {}
        for member in mafia:
            if not town_targets:
                break
            instruction = prompts.night_action_instruction(
                member,
                self.round_num,
                alive_names,
                town_targets,
                teammates=member.teammates,
            )
            mafia_votes[member.name] = self._ask_choice(
                member,
                instruction,
                town_targets,
                label=f"{member.name} mafia kill",
            )
            self._emit(
                Action(member.name, "targets", mafia_votes[member.name], self.round_num)
            )

        detective = next((player for player in alive if player.role is Role.DETECTIVE), None)
        detective_target: str | None = None
        if detective is not None:
            targets = [name for name in alive_names if name != detective.name]
            if targets:
                instruction = prompts.night_action_instruction(
                    detective,
                    self.round_num,
                    alive_names,
                    targets,
                    investigations=self.detective_results,
                )
                detective_target = self._ask_choice(
                    detective,
                    instruction,
                    targets,
                    label=f"{detective.name} investigation",
                )
                self._emit(
                    Action(
                        detective.name,
                        "investigates",
                        detective_target,
                        self.round_num,
                    )
                )

        doctor = next((player for player in alive if player.role is Role.DOCTOR), None)
        doctor_save: str | None = None
        if doctor is not None:
            targets = [name for name in alive_names if name != self.doctor_last_saved]
            if targets:
                instruction = prompts.night_action_instruction(
                    doctor,
                    self.round_num,
                    alive_names,
                    targets,
                    doctor_last_saved=self.doctor_last_saved,
                )
                doctor_save = self._ask_choice(
                    doctor,
                    instruction,
                    targets,
                    label=f"{doctor.name} protection",
                )
                self._emit(
                    Action(doctor.name, "protects", doctor_save, self.round_num)
                )

        # Every action above used the same pre-resolution snapshot; now resolve.
        self._resolve_night(mafia_votes, detective, detective_target, doctor, doctor_save)

    def _resolve_night(
        self,
        mafia_votes: dict[str, str],
        detective: Player | None,
        detective_target: str | None,
        doctor: Player | None,
        doctor_save: str | None,
    ) -> None:
        kill_target = self._plurality(list(mafia_votes.values()))
        deaths: list[str] = []
        if kill_target is not None and kill_target != doctor_save:
            self.player(kill_target).alive = False
            deaths.append(kill_target)
        self.pending_deaths = deaths
        if deaths:
            self._emit(Death(tuple(deaths), "night"))

        for member_name in mafia_votes:
            member = self.player(member_name)
            if kill_target is None:
                member.record_secret(
                    f"[NIGHT {self.round_num}] Your team's kill vote tied, "
                    "so nobody was targeted."
                )
            elif kill_target in deaths:
                member.record_secret(
                    f"[NIGHT {self.round_num}] {kill_target} was eliminated."
                )
            else:
                member.record_secret(
                    f"[NIGHT {self.round_num}] {kill_target} was targeted "
                    "but survived the night."
                )

        if detective is not None and detective_target is not None:
            if detective.alive:
                target_player = self.player(detective_target)
                self.detective_results[detective_target] = target_player.role
                detective.record_secret(
                    f"[NIGHT {self.round_num} RESULT] {detective_target} is "
                    f"{target_player.alignment}."
                )
            else:
                detective.record_secret(
                    f"[NIGHT {self.round_num} RESULT] You were killed before your "
                    "investigation finished, so you learned nothing."
                )

        if doctor is not None and doctor_save is not None:
            # Recorded unconditionally, whether or not it blocked a kill.
            self.doctor_last_saved = doctor_save
            doctor.record_secret(
                f"[NIGHT {self.round_num} ACTION] You protected {doctor_save}."
            )

        if deaths:
            summary = f"Resolution: {', '.join(deaths)} died overnight."
        else:
            summary = "Resolution: nobody died overnight."
        self._emit(Resolution(summary, self.round_num))

    # --------------------------------------------------------------------- day

    def _run_day(self) -> None:
        self._phase("DAY")
        self._broadcast(prompts.dawn_announcement(self.round_num, self.pending_deaths))
        self.pending_deaths = []

        order = self.alive_players[:]
        rand.shuffle(order)
        total_speeches = len(order) * SPEECH_PASSES
        speech_index = 0

        for _ in range(SPEECH_PASSES):
            for speaker in order:
                if not speaker.alive:
                    continue
                speech_index += 1
                instruction = prompts.day_speech_instruction(
                    speaker,
                    self.round_num,
                    self._alive_names(),
                    speech_index=speech_index,
                    total_speeches=total_speeches,
                )
                speech = self._ask_speech(speaker, instruction)
                self._broadcast(f"[DAY {self.round_num}] {speaker.name}: {speech}")

        self._run_vote()

    def _run_vote(self) -> None:
        self._phase("VOTE")
        alive = self.alive_players
        alive_names = [player.name for player in alive]

        votes: dict[str, str] = {}
        for voter in alive:
            targets = [name for name in alive_names if name != voter.name]
            if not targets:
                continue
            instruction = prompts.vote_instruction(self.round_num, alive_names, targets)
            votes[voter.name] = self._ask_choice(
                voter,
                instruction,
                targets,
                label=f"{voter.name} vote",
                schema=vote_schema(targets),
            )
            self._emit(
                Action(voter.name, "votes for", votes[voter.name], self.round_num)
            )

        eliminated = self._plurality(list(votes.values()))
        if eliminated is None:
            self._broadcast(
                f"[DAY {self.round_num}] The vote was tied. Nobody was eliminated."
            )
        else:
            self.player(eliminated).alive = False
            self._emit(Death((eliminated,), "vote"))
            self._broadcast(f"[DAY {self.round_num}] {eliminated} was voted out.")

    # ------------------------------------------------------------ win and loop

    def _check_winner(self) -> str | None:
        alive = self.alive_players
        mafia = sum(1 for player in alive if player.is_mafia)
        town = len(alive) - mafia
        if mafia == 0:
            return "Town"
        if mafia >= town:
            return "Mafia"
        return None

    @staticmethod
    def _plurality(votes: list[str]) -> str | None:
        """Unique highest vote count wins; any tie means no elimination."""
        counts = Counter(votes)
        if not counts:
            return None
        top = max(counts.values())
        leaders = [name for name, count in counts.items() if count == top]
        return leaders[0] if len(leaders) == 1 else None

    def run(self) -> str:
        """Play until a side wins or the round cap produces a draw."""
        self._emit_setup()
        while self.round_num < MAX_ROUNDS:
            self.round_num += 1
            self._run_night()
            self.winner = self._check_winner()
            if self.winner:
                break
            self._run_day()
            self.winner = self._check_winner()
            if self.winner:
                break

        if self.winner is None:
            self.winner = "Draw"
        self._emit_result()
        return self.winner

    # ------------------------------------------------------------------ output

    def _emit_setup(self) -> None:
        self._phase("SETUP")
        players = tuple(
            (player.name, player.role.value, tuple(player.teammates))
            for player in self.players
        )
        self._emit(Setup(players, self.player_count, MAX_ROUNDS))

    def _emit_result(self) -> None:
        self._phase("GAME OVER")
        players = tuple(
            (player.name, player.role.value, player.alive) for player in self.players
        )
        self._emit(Result(self.winner or "Draw", self.round_num, players))
