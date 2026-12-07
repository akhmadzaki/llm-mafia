# Mafia Game Orchestrator

A terminal game of Mafia with a live [Textual](https://textual.textualize.io/) UI, where **every player is an LLM subagent**. A Python orchestrator owns all game state, prompts each player privately, resolves night actions simultaneously, runs the day discussion, tallies votes, and announces deaths without ever revealing roles.

Runs in Docker, so no Python install is needed. OpenRouter is the default backend, with OpenAI and Anthropic selectable per run.

---

## Requirements

- Docker with Compose v2
- An API key for **one** of the supported providers
- Outbound HTTPS access to that provider

Python is not required on the host: the image carries its own interpreter and dependencies.

---

## Quick start

```bash
# 1. Create your environment file
cp .env.example .env

# 2. Put one key in .env, e.g.
#    OPENROUTER_API_KEY=sk-or-...

# 3. Play
docker compose run --build --rm mafia        # 7 players (default)
docker compose run --build --rm mafia 8      # 8 players
docker compose run --build --rm mafia 12     # 12 players
```

`.env` is git-ignored and excluded from the build context by `.dockerignore`, so keys never enter an image layer. Compose injects them at runtime with `env_file`.

Exit codes: `0` on a completed game, `1` for a bad player count, missing key, or unknown provider, `130` on `Ctrl-C`.

---

## Terminal UI

A run opens a live Textual app instead of a scrolling transcript:

```text
 GAME OVER   Mafia wins   2 alive
╭─ Players ──────────────────────────╮╭─ Public record ───────────────────────────╮
│ Player  Role       State           ││[DAWN 4] Last night, nobody died.          │
│ Iris    Detective  dead            ││[DAY 4] Arthur: Marcus said nothing today. │
│ Ingrid  Mafia      alive           ││[DAY 4] Marcus was voted out.              │
╰────────────────────────────────────╯│Mafia wins in round 4.                     │
╭─ Night actions & votes ────────────╮│                                           │
│Ingrid targets Marcus               ││                                           │
╰────────────────────────────────────╯╰───────────────────────────────────────────╯
 q Quit
```

- **Players** — name, role, and whether the player is still alive, updated as deaths resolve.
- **Night actions & votes** — every private choice, plus the `[retry n/3]` and `[fallback]` notices.
- **Public record** — exactly what the table is told, in order, with speakers highlighted.
- The bar under the title shows the current phase, what the engine is waiting on, and the living count.

Keys: `q` quits and `^p` opens the command palette. Quitting mid-match is safe: the engine runs on a daemon thread, so the process never waits for an in-flight provider request.

The UI needs a real TTY. When output is redirected, or `textual` is not installed, the run falls back to the plain transcript automatically. Force that behaviour with `--plain`:

```bash
docker compose run --build --rm mafia --plain 8
python3 main.py --plain 8
```

---

## Providers

| Provider | `LLM_PROVIDER` | Key variable | Default model | Structured output |
|---|---|---|---|---|
| OpenRouter (default) | `openrouter` | `OPENROUTER_API_KEY` (or legacy `API_KEY`) | `deepseek/deepseek-v4.1-flash-1017` | Strict `json_schema`, target constrained to an enum |
| OpenAI | `openai` | `OPENAI_API_KEY` | `gpt-6.2-sol` | Strict `json_schema`, target constrained to an enum |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` | `claude-sonnet-5-5` | Prompt-driven JSON, validated in code |

Only the key for the selected provider is read. The shipped model names are defaults, not guarantees: if your account does not expose one, override it with `MODEL` or `--model` rather than editing code.

### Selecting a provider

By environment, which is what a container normally uses:

```bash
LLM_PROVIDER=openai docker compose run --build --rm mafia 8
```

Or by flag, which overrides the environment:

```bash
docker compose run --build --rm mafia --provider anthropic --model claude-sonnet-5-5
```

The resolution order is `--provider` / `--model`, then `LLM_PROVIDER` / `MODEL`, then the built-in defaults.

---

## Running without Compose

```bash
docker build -t mafia-game .

docker run --rm -it --env-file .env mafia-game 8

docker run --rm -it --env-file .env -e LLM_PROVIDER=openai mafia-game 8
```

`-it` keeps console output readable and lets `Ctrl-C` behave like a local run.

---

## Game rules

- **Players:** 7-12. Role deck is 1 Detective + 1 Doctor + a size-dependent Mafia team + Villagers.
- **Mafia count:** 7-9 → 2 Mafia; 10-12 → 3 Mafia.
- **Night:** the Mafia team kills by plurality (a tie means no kill). The Detective learns one player's alignment. The Doctor protects one player, may self-protect, but never the same player on consecutive nights.
- **Day:** a shuffled speaking order, two speeches per living player, each hard-capped at 30 words, then a simultaneous vote. Ties mean no elimination.
- **Win conditions:** Town wins at zero Mafia; Mafia wins when alive Mafia ≥ alive Town. Checked after the night resolution and again after the vote.
- **Round cap:** 20 rounds with no winner ends in a draw.
- **Deaths never reveal roles** — only names are announced.

---

## Architecture

### Module map

```text
main.py              # Thin CLI: arg parsing, validation, error handling, exit codes
mafia/
  __init__.py        # Package docstring only; submodules are imported explicitly
  game.py            # Engine: setup, round loop, night resolution, day phase, voting, win checks
  events.py          # Event dataclasses plus the plain-text ConsoleReporter
  tui.py             # Textual app: player table, action feed, public record
  player.py          # Role enum, Player model, role deck, teammate wiring
  rand.py            # OS-entropy choice/shuffle/sample/uniform; no seedable PRNG
  llm.py             # Provider dispatch, transport, retries, parsing, legal-choice fallback
  prompts.py         # Role system prompts and per-phase instruction builders
  schemas.py         # Strict JSON schemas plus per-provider capability checks
plans/               # Design documents
Dockerfile           # Slim image, unprivileged user, entrypoint is main.py
docker-compose.yml   # Single service, env_file based configuration
.dockerignore        # Keeps .env, venv, and git history out of the image
.env.example         # Documented environment template
```

### Control flow

```text
main.py
  ├─ parse players, --provider, --model, --plain
  ├─ llm.configure()          # resolve provider, model, key, endpoint
  ├─ plain transcript (--plain, redirected output, or no textual)
  │    └─ MafiaGame(players).run()        # default ConsoleReporter
  └─ mafia.tui.run_tui(players)           # Textual app
       └─ worker thread: MafiaGame(players, reporter=app.report).run()
            ├─ sample names, assign roles, wire Mafia teammates
            ├─ seed each player's message history with a role system prompt
            └─ run()
                 └─ while round_num < 20
                      ├─ _run_night()   # collect all actions, then _resolve_night()
                      ├─ _check_winner()
                      ├─ _run_day()     # dawn announcement, speeches, _run_vote()
                      └─ _check_winner()
```

Every step publishes `mafia.events` dataclasses to a reporter; the engine never prints.

### Separation of concerns

| Layer | Responsibility | Never does |
|---|---|---|
| `main.py` | CLI surface, validation, exit codes | Touch game state |
| `MafiaGame` | All state, ordering, resolution, event emission | Format output or speak to HTTP |
| `events.py` | Event dataclasses, plain-text rendering | Know how the game is played |
| `tui.py` | Terminal UI, thread hand-off | Mutate game state or call the provider |
| `llm.py` | Provider dispatch, transport, retries, parsing, fallback | Know what a role is |
| `prompts.py` | Prompt text only | Mutate state |
| `schemas.py` | Enum-constrained JSON schemas, provider capability flags | Decide anything |
| `player.py` | Data model and role helpers | Perform I/O |

The game engine is the only component that mutates state, which keeps the round loop readable and makes the resolution rules auditable in one file.

---

## Key design decisions

### One transport, three providers

`llm.py` keeps a small table of provider specs: base URL, request path, key variables, default model, and a `style` of `openai` or `anthropic`. OpenRouter and OpenAI share the chat-completions shape, so they differ only in endpoint and routing fields. Anthropic gets its own body builder and response parser.

**Why:** a provider SDK per backend would triple the dependency surface for what is a handful of JSON differences. With `requests` already present, one dispatch table is smaller and easier to audit than three client objects.

Fields that only OpenRouter understands — the `provider` routing block and the `reasoning` toggle — are attached only when the provider is OpenRouter. Sending them elsewhere is either rejected or silently ignored, and silent ignoring is the worse failure because the cost and quality difference is invisible.

`API_KEY` remains a supported alias for `OPENROUTER_API_KEY`, so existing `.env` files keep working unchanged.

### Structured output is a capability, not an assumption

Night actions and votes ask for `response_format` with `json_schema` and `strict: true`, where `target` is an **enum of legal player names**. That is sent to OpenRouter and OpenAI. Anthropic has no stable equivalent, so the field is omitted and the reply is parsed and validated in code.

**Why:** the enum converts "did the model hallucinate a player?" into a provider-side constraint, which is strictly better than catching it afterwards. Where that is unavailable, the existing retry-then-random-legal-fallback path is the safety net: an illegal target can never enter game state, it just costs a retry.

### Anthropic history is normalised before sending

Each player's history accumulates many consecutive `user` messages: public events are appended one line at a time, and private facts are appended as separate turns. The Anthropic body builder merges consecutive same-role turns and lifts `system` messages into the top-level `system` field.

**Why:** the messages API expects a system prompt outside the turn list and an alternating conversation. Normalising at the transport boundary keeps `game.py` and `player.py` provider-agnostic, so the engine never has to think about which backend is in use.

### Stateful per-player message history

Each `Player` carries its own `history` list, seeded with a role-specific system prompt and appended to on every turn. The orchestrator never re-sends a full transcript; it appends deltas and lets the provider handle context.

**Why:** it keeps prompts short, keeps per-player context independent, and makes private information leaks structurally impossible — a fact is delivered only by appending it to the histories that should see it.

- Public events go through `_broadcast()`, which writes to `public_log`, emits a `PublicEvent`, and appends to every **living** player.
- Private facts go through `record_secret()`, which prefixes `[PRIVATE]` and touches exactly one history.

### Simultaneous night resolution

All night actions are collected against a single pre-resolution snapshot in `_run_night()`, and only then applied in `_resolve_night()`. Mafia members do not see each other's live votes during the same night.

**Why:** this removes order-of-resolution bias. A Doctor who protects the kill target always succeeds regardless of call order, and the Detective's result depends on whether *they* survived — not on whether they were prompted first.

### Plurality with ties meaning nothing happens

`_plurality()` returns a name only when there is a *unique* highest count, otherwise `None`.

**Why:** a tie is a genuine game outcome (a chaotic night, a split town), not an error to break. It also removes any need for a tiebreak RNG that could leak information or feel arbitrary.

### Failure handling is loud and bounded

Every model call gets up to 3 attempts. After that, the game degrades gracefully instead of crashing:

- A choice falls back to a random legal target.
- An empty speech falls back to a fixed placeholder line.

Both paths emit a `[retry n/3]` / `[fallback]` diagnostic, so degraded calls are visible rather than silently absorbed. The console reporter prints them; the Textual UI puts them in the action feed. HTTP failures surface the provider's own error text, which is what makes a wrong model name or an exhausted quota obvious immediately.

**Why:** a 6-player game makes hundreds of model calls. One transient error or malformed reply should not destroy a 20-round match, but it must be observable.

### Reasoning disabled for short speech replies

On OpenRouter, `reasoning` tokens count against `max_completion_tokens`. Day speeches get a 120-token budget, so reasoning is disabled for them to keep the whole budget for visible content. JSON calls keep reasoning enabled with a 400-token budget.

### Word cap enforced in code, not just in the prompt

`truncate_words()` hard-caps speeches at 30 words after cleaning. The prompt asks for brevity; the code guarantees it.

### Thin CLI, fat engine

`main.py` only parses arguments, validates the player count, resolves provider settings, picks a front end, and maps failures to exit codes. Everything else lives in `mafia/`. This keeps the game importable and testable without a CLI, and keeps provider resolution out of the engine.

### Engine and UI are decoupled by events

`MafiaGame` publishes `mafia.events` dataclasses to a `Reporter` callable and never prints. `ConsoleReporter` renders them as plain text; `mafia/tui.py` renders them as a Textual app.

**Why:** a UI that reads `print` output can only ever be a skin over stdout. With an event stream, the terminal UI gets structured facts (who died, who is alive, what phase it is) instead of having to parse narration, and the plain-text path stays byte-identical to the pre-UI behaviour.

The UI runs the blocking engine on a daemon thread and hands events back with `post_message`, which is thread-safe. A Textual worker was rejected on purpose: worker threads come from a shared executor that the interpreter joins at exit, so quitting mid-match would hang until an in-flight HTTP request finished.

---

## Edge cases covered

| Case | Behavior |
|---|---|
| Key for the selected provider missing | `ValueError` with the exact variable name, surfaced as a clean exit code `1` |
| Unknown `--provider` or `LLM_PROVIDER` | Error listing the valid providers, exit code `1` |
| Wrong model name | Provider's own error text is printed on the first call; fix `MODEL` or `--model` |
| Player count out of range | Error message and exit code `1`, before any network call |
| Mafia kill vote tie | No kill that night; Mafia members are told their team's vote tied |
| Day vote tie | No elimination |
| Doctor picks last night's target | Excluded from the schema enum, so it cannot be selected |
| Doctor save blocks a kill | Save is recorded unconditionally; the Doctor is not told whether it mattered |
| Detective killed the same night | Investigation produces no result and is not recorded |
| Detective re-investigates a known player | Allowed; prompts discourage it |
| Model returns an off-list name | Retry, then random legal fallback |
| Speech over 30 words | Truncated at the word boundary |
| Empty or fenced speech | Fences stripped, whitespace collapsed; empty reply retried, then placeholder |
| All Mafia dead | Win check runs before any further prompting |
| 20 rounds reached | Game ends as a draw |
| `Ctrl-C` | Prints `interrupted`, exit code `130` |
| Output redirected, or `textual` missing | Falls back to the plain transcript; `--plain` forces it |
| Quit the UI mid-match | Exits immediately; the daemon engine thread is abandoned, never awaited |
| Provider failure inside the UI | `fatal: ...` in the action feed, phase bar stops spinning, app stays open for reading |

---

## Run variety

The game imports no `random` module and has no seed flag. `mafia/rand.py` draws everything from `secrets`, which reads `os.urandom`:

- player name sampling and role deck shuffling
- day speaking order
- the legal-target fallback when a model reply is unusable
- a per-call temperature in `[0.75, 1.0)`, so no two runs share a sampling profile

Nothing is reproducible on purpose. Two consecutive runs differ in names, roles, order, and sampling, which is what keeps the benchmark from collapsing into one memorised game.

---

## Development

Docker is the supported path. To work on the code without a host Python install:

```bash
# Rebuild after code changes
docker compose build

# Syntax check across the package
docker compose run --build --rm --entrypoint python3 mafia -m py_compile main.py mafia/*.py

# Inspect resolved provider settings without making a call
docker compose run --build --rm --entrypoint python3 mafia -c \
  "from mafia import llm; s = llm.configure(); print(s.provider, s.model, s.url)"
```

For a local virtual environment, `pip install -r requirements.txt` is enough to run the game and the UI. `pip install textual-dev` is optional and only adds `textual console` (live logging while the app runs) and `textual run --dev main.py`:

```bash
source venv/bin/activate
python3 main.py 8            # Textual UI
python3 main.py --plain 8    # plain transcript
```

Adding a dependency: add it to `requirements.txt`, then rebuild. Keep the list short — `requests`, `python-dotenv`, and `textual` are the runtime dependencies, and every provider is spoken to over plain HTTP.

There is no test suite yet; the practical check is a full run that reaches a winner or a draw.

---

## Configuration

### Environment

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `openrouter` | Backend: `openrouter`, `openai`, or `anthropic` |
| `MODEL` | per provider | Overrides the provider's default model |
| `OPENROUTER_API_KEY` | none | OpenRouter key |
| `OPENAI_API_KEY` | none | OpenAI key |
| `ANTHROPIC_API_KEY` | none | Anthropic key |
| `API_KEY` | none | Legacy alias for `OPENROUTER_API_KEY` |

### Constants

Defaults live as module constants and are a one-line change each:

| Setting | Location | Default |
|---|---|---|
| Provider table and default models | `mafia/llm.py` | see the Providers table above |
| OpenRouter routing | `mafia/llm.py` | `deepinfra/fp8` first, fallbacks allowed, ZDR, no data collection |
| Max attempts | `mafia/llm.py` | `3` |
| Request timeout | `mafia/llm.py` | `60` s |
| Speech word limit | `mafia/llm.py` | `30` |
| Max rounds | `mafia/game.py` | `20` |
| Speech passes per day | `mafia/game.py` | `2` |
| Player count bounds | `mafia/player.py` | `7`-`12` |

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `error: OPENROUTER_API_KEY or API_KEY is not set ...` | Add the key for your selected provider to `.env` |
| UI renders as plain text | Output is redirected or stdin is not a TTY; run from an interactive shell, or pass `--plain` on purpose |
| `warning: textual is not installed` | Run `pip install -r requirements.txt` (or rebuild the image) |
| `error: unknown LLM provider '...'` | Use `openrouter`, `openai`, or `anthropic` |
| `HTTP 404` or `model not found` on the first call | The default model is not available to your account; set `MODEL` to one it exposes |
| `HTTP 401` | Key rejected; check it matches the selected provider |
| `HTTP 402` | OpenRouter account out of credits |
| `HTTP 429` | Rate limited; retries will print `[retry n/3]`, and a persistent run should use a smaller model |
| Frequent `[retry 1/3]` / `[fallback]` lines | Provider throttling or schema rejection; check the provider dashboard, or switch `MODEL` |
| `env file ... not found` from Compose | Run `cp .env.example .env` first |
| Games ending in a draw often | Town never converges; expected at 30-word speeches, but raising `MAX_ROUNDS` is a one-line change |
| Two runs differ | Expected by design: names, roles, speaking order, temperature, and fallbacks all come from OS entropy |

---

## Out of scope

Persistence to disk, a web UI, per-role model selection, human players, local model hosting, and extra roles (Jester, Serial Killer, etc.).
