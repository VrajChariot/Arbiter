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
