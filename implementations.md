# Implementations so far

Status at the end of Phase 0, Phase 1 and the playbook rewrite (plan step 2.1). Nothing has been committed since `da46cff Initial commit`. Run the checks at the bottom, then commit.

Source of truth for what to build next: `.agents/ARBITER_PLAN.md`. Data pack: `BE/data/arbio/`.

## 1. What exists

### Infra (Phase 0)
| Item | Where | Notes |
|---|---|---|
| Postgres 17 + Mailpit | `docker-compose.yml`, `infra/postgres/init.sql` | DB `arbiter`, test DB `arbiter_test`; Mailpit SMTP 1025, UI http://localhost:8025 |
| Settings | `BE/app/config.py`, `BE/.env.example` | `.env` is gitignored; `SESSION_SECRET` must be 32+ chars |
| DB | `BE/app/db.py` | SQLAlchemy 2 async + psycopg 3, `prepare_threshold=None` for the Neon pooler |
| Migrations | `BE/migrations/`, one revision `0001_initial` | Alembic autogenerate; constraint naming convention on `Base.metadata` |
| CI | `.github/workflows/ci.yml` | BE: ruff, pyrefly, alembic, pytest on Postgres 17. FE: build, lint. **Not run yet** (needs a push) |
| Tests | `BE/tests/` | Truncates tables after each test; app points at the test DB |

ORM: SQLAlchemy 2.0 (async). Migrations: Alembic.

### Auth (Phase 1)
| Principal | Mechanism | Cookie |
|---|---|---|
| Staff (specialist, manager) | email + password, DB session, 12 h | `arbiter_staff` |
| Guest | reusable magic link per reservation, session scoped to that reservation | `arbiter_guest` |
| Field | signed 7-day link per ticket assignment (utility only; endpoints come in step 5.5) | none |

- Backend: `app/auth/` (tokens, passwords, sessions, cookies, deps, field_links), `app/api/auth.py`, `app/api/guest_auth.py`, `app/use_cases/guest_links.py`.
- Routes: `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/guest/exchange`, `GET /api/auth/guest/me`, `POST /api/auth/guest/logout`, `POST /api/reservations/{id}/guest-link` (staff).
- Only token hashes are stored. Login failures (wrong password, unknown email, no-password field user) return the identical 401 `Invalid email or password`.
- Realtime skeleton: `app/realtime/hub.py` (in-process pub/sub), `/api/ws/staff` and `/api/ws/guest`, 4401 close before accept when unauthenticated. The guest socket has no topic yet (conversations arrive in step 3.1). **Run uvicorn with one worker.**

### Arbio data (BE/data/arbio, `app/adapters/arbio_import.py`)
- `import-arbio` upserts 10 units, 95 guests, 95 reservations (0 orphans). Field mapping is in `README.md` under "Data mapping".
- Guests are inline on reservations, so `guests.id = {reservation id}-guest`. Languages in the data: en, de, it, fr, es.
- `BE/evals/arbio_cases.jsonl` holds the 14 situations (S01 to S14).
- **Not imported yet** (files are there): conversations, knowledge, smart locks and access codes, cleaning and repair jobs, emails.

### Staff users (`app/adapters/arbio_people.py`, CLI `seed-staff`)
Derived from `people.json`, all sharing `SEED_STAFF_PASSWORD`:
- Specialists: Lena Hartmann, Tomás Ribeiro, Aylin Demir, Marek Nowak (`@arbio.example`).
- Managers: Jonas Albrecht, Katharina Gruber, Priya Menon.
- Field (no password): Sophie Wendt, Stefan Huber, Haustechnik Kowalczyk, ElektroBlitz Berlin, Installateur Wagner, Schädlingsfrei Wien, CleanCrew Berlin, Sauber & Co Wien.
- Emails are the real ones from `people.json`, not the plan's `marco@arbiter.test`.

### Playbook (plan step 2.1, rewritten from `HOW_WE_WORK.md` and `SITUATIONS.md`)
- `BE/playbook/playbook.yaml`: 22 case types, 8 teams, response targets per priority, guardrails, emergency text in 5 languages (each names 112), unit-closure options without amounts.
- Schema `app/domain/playbook.py` (strict), loader `app/adapters/playbook/yaml_provider.py` (hot reload; invalid at startup stops the app; invalid on reload keeps the last good version and logs `playbook reload failed`), `GET /api/playbook` (staff).
- Pests, noise and pets have no written Arbio process; their steps are marked as assumptions in `unsettled`. A few other steps are my own safety/tone defaults (for example not removing a smoke detector's battery). Confirm with a mentor.

### Frontend
- Design tokens ported into `FE/src/index.css` with shadcn-style semantic aliases (`bg-card`, `text-muted-foreground`, `bg-primary`, `bg-destructive`, `bg-success`, `bg-warning`).
- Hand-written primitives in `FE/src/components/ui/`: button (with loading dots), input, label, card, skeleton. Others are added when a screen needs them.
- Routes (`FE/src/router.tsx`, react-router 8 data mode): `/login`, `/g/:token`, `/guest`, `/f/:token`, `/console`, `/board`, `/manager`, `/`, `*`.
- `features/auth/`: `LoginPage`, `RequireStaff`, `StaffShell` (nav, health dot, dark toggle, logout, demo banner, reconnect banner), `GuestLinkPage`, `HomeRedirect`, `NotFoundPage`. `features/guest/`: `RequireGuest`, `GuestHeader`, `InvalidLinkCard`, `GuestPage`.
- `lib/api.ts` turns every failed call into an `ApiError` with the status; any 401 on a staff query sends the user to `/login?next=` with a toast.
- `lib/live.ts`: WebSocket hook with backoff 1, 2, 5, 10 s.
- Placeholders: console, board, manager show their empty-state sentence; the field page is an empty card; the guest page shows only the agent greeting (no composer yet).
- Generated client: `FE/src/client` (regenerate with `pnpm gen` while the backend runs).

## 2. Deliberate differences from `ARBITER_PLAN.md`
- Staff seed from `people.json` instead of Marco, Sofia, Tomasz, Ana, Jonas.
- Playbook: 22 real case types and the real team list, not the plan's 8 guesses.
- Single initial migration instead of `0001_auth`, `0002_directory`, `0003_guest_links`.
- Dependency versions relaxed to what resolves (for example `sqlalchemy>=2.0.40`, `react-router@^8.5.3`).
- shadcn CLI not used; components hand-written.

## 3. What you have to test before committing

Setup once:
```sh
docker compose up -d
cd BE && cp .env.example .env     # fill SESSION_SECRET (32+ chars) and SEED_STAFF_PASSWORD
uv sync && uv run alembic upgrade head
uv run python -m app.cli import-arbio      # expect: units=10 guests=95 reservations=95 orphans=[]
uv run python -m app.cli seed-staff        # expect 15 lines
uv run python -m app.cli issue-guest-links --limit 3
uv run uvicorn app.main:app --reload --workers 1
cd ../FE && pnpm install && pnpm dev       # http://localhost:5173
```

### Automated (must all pass)
```sh
cd BE && uv run ruff check && uv run pyrefly check && uv run pytest     # 34 tests
cd BE && uv run alembic check                                           # "No new upgrade operations detected"
cd FE && pnpm build && pnpm lint
```

### Manual checklist
| # | Do | Expect |
|---|---|---|
| 1 | Open http://localhost:5173/console while logged out | Redirect to `/login?next=%2Fconsole` |
| 2 | Log in as `lena.hartmann@arbio.example` with a wrong password | Inline "Invalid email or password", focus back in Email |
| 3 | Same email, right password (`SEED_STAFF_PASSWORD`) | Lands on `/console`, reload keeps you logged in |
| 4 | Open `/manager` as Lena | "You don't have access to this page." card inside the shell |
| 5 | Log out, log in as `jonas.albrecht@arbio.example` | Lands on `/board`, nav shows Console, Board, Manager |
| 6 | Try `sophie.wendt@arbio.example` with any password | Same "Invalid email or password" (field users cannot log in) |
| 7 | Open a link from `issue-guest-links` in the **same browser** while staff is logged in | Lands on `/guest`, token gone from the address bar, staff tab still logged in |
| 8 | Open `/g/garbage` | "This link is invalid or has expired…" card (German if the browser language is German) |
| 9 | Open `/nope` | "This page doesn't exist." |
| 10 | Toggle dark mode (header button) | All surfaces swap; chips and banner still readable |
| 11 | Stop the backend for about 5 s while on `/board`, restart | "Reconnecting…" banner after about 3 s, then gone; health dot turns red then dark |
| 12 | `curl localhost:8000/api/playbook` without a cookie | 401; with a staff cookie, 22 case types |
| 13 | Edit `BE/playbook/playbook.yaml` (for example `house_info.agent_may_resolve: false`), reload `/api/playbook` | Value changes with no restart |
| 14 | Put `team: plumbing` on a case while running | API still serves the old playbook; log shows `playbook reload failed` |
| 15 | Start the app with that broken file | Startup fails with `PlaybookError` naming the file and the team |
| 16 | http://localhost:8025 after `docker compose up` | Mailpit inbox opens |

Not yet verified: the GitHub Actions workflow (needs a push), the 360 px and German-string layout checks from `UX_GUIDELINES.md` §12.1, and Neon (only the local Postgres has been used).

## 4. Known gaps and open questions
- Gemini, Tavily and Gradium smoke script (step 2.2) not built; keys must be put into `BE/.env`.
- Aikido connection (step 2.3) is manual.
- Mentors still need to confirm: assumption cases (pests, noise, pets), the unsettled points in the playbook (early check-in free or paid, empty-flat blocking time, who assigns repair jobs), compensation limits.
- Persona choice: Lena is a seeded specialist, while the plan casts a guest named "Lena". Situation S01 (Anna Zielińska, Lindenhof Loft 31, boiler fault, Haustechnik Kowalczyk) is a better demo story; decision pending.
- Italian, French and Spanish guests exist in the data; the UI chrome is only DE and EN (the agent mirrors the guest's language).

## 5. Suggested commits
1. `Phase 0: compose, config, DB, Alembic, CI` (docker-compose.yml, infra/, BE config, db, migrations, CI)
2. `Phase 1: staff, guest and field auth, realtime skeleton` (BE auth, API, tests; FE auth, design tokens, router)
3. `Add Arbio mock data pack and directory import` (BE/data/arbio, importer, people seed, README mapping)
4. `Playbook v1 from HOW_WE_WORK and SITUATIONS` (playbook.yaml, schema, provider, endpoint, tests)

`BE/.env` and `.agents/` are gitignored. `FE/src/client` must be committed.

## 6. Next
G1 walking skeleton (plan Phase 3): conversations and messages, ticket store, minimal Gemini turn, guest chat page, board v0. Before that, the partner smoke script once the keys are in.

## 7. Added since the first three commits

### Partner smoke script (plan 2.2): `cd BE && uv run python -m app.cli smoke`
One real call per service, in parallel; prints `service status ms detail`, exits non-zero on any failure. Last run, all OK:
- Gemini: `gemini-3.5-flash-lite`, `gemini-3.8-flash` and `gemini-4-neon` all accepted (the plan's model IDs are real for this key).
- Decision 1 (`models/gemini-decision-1`, v1beta, `client.aio.decisions.create`): 5 of 5 sample messages classified correctly in EN and DE (confidence 0.55 to 0.99; the weakest is "There is no hot water" at 0.55). About 400 ms per call.
- Tavily: 3 results for "pharmacy near Alexanderplatz Berlin". Gradium: token endpoint answers (the token is never printed).
- Not yet done: Aikido (manual).

### Phase C core, domain only (plan C.1 to C.3; no database yet)
Pure, no IO, no LLM, covered by `tests/domain` (93 tests in the suite).
- `domain/sla.py`: `due_at` from priority; medium = end of the working day (Mon to Fri 18:00 Berlin, next working day after 18:00 or on weekends; public holidays not modelled). Playbook gained `response_minutes`.
- `domain/tasks.py`: `Case`, `Task`, `expand_case` (owner/decision task, execution tasks for maintenance, cleaning and field ops, a `guest_contact` task, non-blocking `info` tasks), `closure_blockers` / `can_resolve` (fix confirmed, guest told, blocking tasks done, resolution note, no active hold), `derived_status`, `owner_line` (`Fix: ... · Guest: ...`).
- `domain/events.py` + `domain/reconcile.py`: `reconcile(event, analysis, candidates, playbook, now) -> list[Command]` implementing rules 1 to 12 of plan C.2. Commands: create case, update case, add/update task, reopen, set facts, propose close, set priority, link case, flag.
- `domain/checks.py`: `find_issues` for closed-without-guest-told, guest-waiting-without-time (EN/DE heuristic), task without owner (after 15 min), overdue, no next step, cleaning not moved with check-out, old departure cleaning after an extension, request with a wrong team.
- Design notes: rule 11 links open cases of the same owning team in the affected units to a building-wide parent. The unit-hold checks (plan C.9) are not built yet. `job_done_but_problem_persists` is raised by the reconciler.

### Persistence for cases and tasks (migration `0002_cases_and_tasks`)
- Tables: `tickets` (the case; `number` identity gives `ARB-n`), `tasks`, `ticket_reservations`, `ticket_units`, `ticket_events` (append-only audit trail with a cause on every row).
- `ports/tickets.py` (`TicketStore` protocol) and `adapters/db/ticket_store.py` (`PostgresTicketStore`): `open_cases(reservation, unit)` for ID routing, `get_case`, and `apply(commands, now)` which applies a reconciler batch inside the caller's transaction and returns created ids, touched ids and flags.
- The closure rule is enforced in the store: a case reaches `resolved_by_agent` only when `closure_blockers` is empty. An agent "resolve" with open work is downgraded to `close_proposed` with the blockers on the record; creating an invalid resolved case raises.
- Status follows the open tasks (`derived_status`); a reopened fix task clears `fix_confirmed_at` and reopens the case.
- Tested end to end against Postgres (reconcile then apply): same problem updates the case, S01 technician note then fix then guest told ends in `close_proposed`, reopen, building-wide parent linking. 106 tests in total.

### Not built yet (next)
- C.4 data import of people, jobs, locks, knowledge, emails and conversations; resolving a technician's `assignee_ref` from the people table.
- Conversations and the thin agent (3.1 to 3.3), event ingestion (C.5), scheduler (C.6), replay (C.7), unit holds (C.9), board and drawer UI (C.8).

## 8. What to test for section 7 (smoke script, case engine, persistence)

Nothing in section 7 has a UI or an API route yet, so there is no browser check. It is all commands. Everything below needs Postgres running (`docker compose up -d`) and `BE/.env` filled in (the smoke script needs your three API keys).

| # | Run (from `BE/`) | Expect |
|---|---|---|
| 1 | `uv run alembic upgrade head` | Runs `0001_initial` then `0002_cases_and_tasks` (skip if already at head) |
| 2 | `uv run alembic check` | `No new upgrade operations detected.` |
| 3 | `uv run python -m app.cli smoke` | Four lines, all `OK`: gemini (three models), decision-1 (five `=` marks, no `!=`), tavily (3 results), gradium (token issued). Exit code 0 |
| 4 | `uv run python -m app.cli smoke` with `TAVILY_API_KEY=` emptied in `BE/.env` | That line says `FAIL`, the others stay `OK`, exit code 1 (restore the key after) |
| 5 | `uv run ruff check && uv run pyrefly check` | Both clean |
| 6 | `uv run pytest -q` | 106 passed |
| 7 | `uv run pytest tests/domain -q` | 70 passed, no database used (the pure case engine) |
| 8 | `uv run pytest tests/adapters/test_ticket_store.py -v` | 13 passed: the S01 story (update not duplicate, technician note, fix, guest told, close proposed), reopen, building parent |
| 9 | Optional: `psql` into `arbiter_test` is wiped by tests; for the dev DB run `docker compose exec postgres psql -U arbiter -d arbiter -c '\dt'` | Tables `tickets`, `tasks`, `ticket_events`, `ticket_reservations`, `ticket_units` exist (empty: nothing writes to them outside tests yet) |

Things worth a manual read, because tests cannot judge them:
- `BE/playbook/playbook.yaml`: whether the 22 case types, the `response_minutes` and the guardrails match how Arbio really works. The assumption cases (pests, noise, pets) are marked in `unsettled`.
- `BE/app/domain/reconcile.py` rule 11 (a building-wide problem links open cases of the same owning team in the affected units as children) is my own choice, not from the docs.
- The "guest waiting without a time" check (`domain/checks.py`) is an EN/DE keyword heuristic: try a few of your own sentences through `promises_wait_without_time` if you care about its limits.

Expected to be unchanged: the browser checks in section 3 still apply (login, guest link, playbook endpoint); the only UI change since then is that input fields are visible on cards.

## 9. G1 walking skeleton (backend)

### Built
- Guest chat: `GET /api/guest/conversation` and `POST /api/guest/messages` (`app/api/guest.py`, operation ids `guestConversation`, `sendGuestMessage`).
- Staff board: `GET /api/tickets` and `GET /api/tickets/{ticket_id}` (`app/api/tickets.py`, roles specialist and manager; ids `listTickets`, `getTicket`).
- Agent turn (`app/use_cases/handle_guest_message.py`): keyword emergency check first (no model call), then Gemini behind `app/ports/llm.py` (adapter `app/adapters/gemini/llm.py`, tier fast, 20 s timeout). Reconcile and `PostgresTicketStore.apply` create or update the case.
- Model failure: fallback reply in the guest's language, a `needs_human` case, and `agent_turn` (with `error`) plus `agent_error` events on the ticket.
- Emergency: playbook emergency text (contains 112), no model call, urgent case, conversation flips to human.
- Migration `0003_conversations`: `conversations`, `messages`, `knowledge_items`.
- Knowledge import: `uv run python -m app.cli import-arbio` loads published and AI-eligible items (17 of 18) and prints `knowledge=`.
- Emergency keywords are data in `playbook/playbook.yaml` (`emergency.keywords`, en/de/it/fr/es).
- Realtime: the guest socket subscribes to `conversation:{id}` and gets `{"type":"message","message":…}` for the guest and agent messages. The staff socket on `board` gets `{"type":"ticket","ticket_id":…}` after each commit.
- Tokens and latency: one `agent_turn` event per touched ticket; `llm` totals on `TicketDetail`.
- Tests: 118 passing in total, including 5 use-case tests (`tests/use_cases/`), 4 guest API tests and 3 tickets API tests. They use `tests/fakes.py` `FakeLLM`.

### Manual test (from `BE/` unless noted)
1. `uv run alembic upgrade head`, then `uv run python -m app.cli import-arbio`. Expect `knowledge=17`.
2. Put the Gemini key in `BE/.env` (do not copy `.env.example` over it), start the API and the frontend.
3. As staff, `POST /api/reservations/rsv-3eeb36b503f1/guest-link`, open the returned `/g/…` URL, send "No hot water since this morning". A reply appears.
4. Log in as `marco@arbiter.test`. The board lists one ticket. Its detail shows `what`, `why`, tasks, and `llm` with calls, tokens and latency.
5. Break the key on purpose. The guest gets the fallback text, the case still appears, and its events include `agent_error`.
6. Send "There is a fire in the kitchen". The reply contains 112, the ticket is urgent, and the next guest message gets `reply: null`.

### Contract notes
- The hub envelope is flat: `Hub.publish(topic, {"type": …})`, not nested under `data`.
- The guest socket pushes both the guest and the agent message. The frontend dedupes by message id.
- The use case commits inside a per-reservation lock. Routes publish only after the commit.

### Limitations
- Gemini was not called live. All automated tests use `FakeLLM`. Step 3 is the first live check.
- Plain questions with no case: usage is stored in `Message.llm_meta` only, not on a ticket.
- Conversations flip to human only on emergency. There is no endpoint to hand them back.
- A human-owned conversation skips agent work: the reply is null and no ticket is touched.
- The socket push is not covered by an automated test.
- Knowledge import only upserts. Items removed from `knowledge.json` are not deleted.
