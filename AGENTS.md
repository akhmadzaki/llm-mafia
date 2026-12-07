Instructions and context for AI coding agents working in this repository.

## Overview
- **Purpose:** Mafia game orchestrator with AI subagent as its players
- **Tech Stack:** Python 3, python-dotenv, requests, textual (Use less dependencies if possible), Docker
- **Package Manager:** pip (Always use this package manager)
- **LLM providers:** `openrouter` (default), `openai`, `anthropic`; selected by `LLM_PROVIDER` or `--provider`

## Commands
- **Run (primary, no host Python needed):** `docker compose run --rm mafia [player_count]` (player count 7-12, default 7)
- **Build the image:** `docker compose build`
- **Run without compose:** `docker run --rm -it --env-file .env mafia-game [player_count]`
- **Local dev virtual environment:** `source venv/bin/activate`
- **Install dependencies:** `pip install -r requirements.txt`
- **Add a dependency:** add it to `requirements.txt`, then rebuild the image
- **Run locally:** `python3 main.py [player_count]` (requires `LLM_PROVIDER` plus a provider key, or `OPENROUTER_API_KEY`)
- **Plain transcript (no UI):** `python3 main.py --plain [player_count]`; also the automatic fallback when stdout/stdin is not a TTY
- **Compile check:** `python3 -m py_compile main.py mafia/*.py`
- **Environment template:** copy `.env.example` to `.env`; never commit or bake `.env` into the image

## Repository Structure
```text
├── main.py             # CLI entry point: player count, provider/model/--plain flags, error handling
├── mafia/
│   ├── game.py         # Engine: setup, simultaneous night resolution, day phase, voting, win checks
│   ├── events.py       # Event dataclasses plus the plain-text ConsoleReporter
│   ├── tui.py          # Textual app: player table, action feed, public record
│   ├── player.py       # Role enum, Player model, role deck, teammate wiring
│   ├── rand.py         # OS-entropy choice/shuffle/sample/uniform (no seeded PRNG)
│   ├── llm.py          # Provider dispatch, transport, retries, parsing, legal-choice fallback
│   ├── prompts.py      # Role system prompts and per-phase instruction builders
│   └── schemas.py      # Strict JSON schemas plus per-provider capability checks
├── plans/              # Design documents
├── Dockerfile          # Slim image, unprivileged user, entrypoint is main.py
├── docker-compose.yml  # Single service configured through env_file
├── .dockerignore       # Keeps .env, venv, and git history out of the image
├── .env.example        # Documented environment template
└── requirements.txt
```

## Provider notes
- OpenRouter and OpenAI share the chat-completions shape and receive strict `json_schema` output.
- Anthropic uses `/v1/messages` with a top-level `system` field and gets no `response_format`; replies are validated in code.
- The OpenRouter-only `provider` routing block and `reasoning` flag must never be sent to other backends.
- `API_KEY` is a supported alias for `OPENROUTER_API_KEY`.

## UI notes
- The engine emits `mafia.events` to a `Reporter` and never prints; `ConsoleReporter` is the plain-text default.
- `tui.py` runs the blocking engine on a daemon thread and delivers events with `post_message` (thread-safe). Do not use a Textual thread worker: its executor is joined at interpreter exit, so quitting would hang on an in-flight request.
- Widgets are only touched on the UI thread, inside `on_game_event`.
- Player-authored text (speeches) is always `rich.markup.escape`d before rendering.

## Game Rules
- 7-9 players: 2 Mafia; 10-12: 3 Mafia. Always 1 Detective and 1 Doctor, rest Villagers.
- No RNG seeding: names, roles, speaking order, temperature, and fallbacks all come from OS entropy, so every run differs.
- Night actions are collected against one snapshot, then resolved together. Mafia plurality kill, tie means no kill.
- Doctor may self-protect but never the same player on consecutive nights. Detective learns nothing if killed that night.
- Day: shuffled speaking order, two speeches each under 30 words, then a strict-JSON vote. Ties mean no elimination.
- Town wins at zero Mafia, Mafia wins at parity, 20-round cap ends in a draw. Deaths never reveal roles.

## Agent rules
- Keep minimal diffs
- Don't read,modify, and delete files outside of this root directory
- Don't read .env file