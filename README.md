# Arbiter

**Architecture:** start with the backend ports-and-adapters (hexagon) diagram, [`architecture-hexagonal/arbiter-hexagon.html`](architecture-hexagonal/arbiter-hexagon.html). Open it in a browser.

## Partner technology used and how

| Partner | How Arbiter uses it |
|---|---|
| **Google Gemini** | The agent's brain. Three model tiers (`lite`, `fast`, `strong`) read the guest's message with the unit facts and the playbook and decide the case type, priority, reply and whether a person is needed. The copilot (`lite`) whispers suggestions to the specialist during a conversation, and the call summary (`fast`) writes the summary and follow-up teams after a call. The **Decision model** (`gemini-decision-1`) classifies inbound partner messages, see below. |
| **Tavily** | Web search for local questions the unit data cannot answer (nearest pharmacy, local tips). Each search is anchored to the apartment's street and city, and the answer is grounded in the returned sources. |
| **Gradium** | Voice for the guest portal: streaming speech-to-text for what the guest says and text-to-speech for the agent's replies (English and German voices). The backend only mints short-lived tokens; audio goes browser to Gradium. The specialist's own speech is transcribed the same way during a takeover. |
| **Aikido** | Security scanning of the GitHub repository. The scan is connected to the repo, and its findings are the basis of the Security section below. |

**The Gemini Decision model** (`DECISION_MODEL=gemini-decision-1`, called through the Gemini Decisions API in `BE/app/adapters/gemini/decision.py`) is the classifier for inbound partner messages: replies from technicians and cleaners, property managers, owners, and mail landing in the inbox. Instead of free text it answers structured questions about each message and returns an answer, class probabilities and a confidence for every one:

- **Category** (choice): what kind of message this is. Below 0.7 confidence the case goes to a person; "emergency" is always honoured.
- **Resolved** (yes/no): does the message say the problem is fixed? This is what lets a technician's "all done" move a task toward closure.
- **Urgency** (score): an ordered level.
- **Which case** (choice, only when two or more cases are open for that unit): the ticket the message belongs to, or none.

It has a 3 second timeout. On any failure or timeout the same questions go to a Gemini Flash classifier, and if that fails too the message becomes "a person decides", so a classification error never closes or ignores a case. The guest-facing agent does not use it (it uses the tiered models above). The golden eval runs the same classifier with `evals.run --mode triage --classifier decision`.

The mock operating data (units, reservations, guests, people, jobs) comes from the Arbio data pack, see [Data mapping](#data-mapping). Everything else is open source: FastAPI, Postgres, React, Mailpit for the demo mailbox.

Every guest problem, decided and tracked until fixed. One case engine with three views: a guest portal (chat and voice, one thread per ticket), a ticket page per case with the live conversation, and a self-updating ticket board. Built for the Big Berlin Hack, Arbio track "From Guest Problem to Fixed".

## What came from the starter

The repo started from the generic template <https://github.com/VrajChariot/Fastapi-React-template> (first commit "Initial commit from generic starter"): FastAPI + uv + Pyrefly in `BE/`, React + Vite + Tailwind + TanStack Query + pnpm in `FE/`, the `/api/health` endpoint and the generated API client setup. Everything else (Compose, Postgres, migrations, auth, data import, design tokens, CI, all product code) was written at the event.

## Setup

```sh
docker compose up -d                      # Postgres 17 (+ arbiter_test DB) and Mailpit (UI http://localhost:8025)
cd BE
cp .env.example .env                      # set SESSION_SECRET (32+ chars) and SEED_STAFF_PASSWORD
uv sync
uv run alembic upgrade head
uv run python -m app.cli import-arbio     # loads BE/data/arbio (units, reservations, guests)
uv run python -m app.cli seed-staff       # staff and field users derived from people.json
uv run uvicorn app.main:app --reload --workers 1   # one worker: the realtime hub is in-process
cd ../FE && pnpm install && pnpm dev      # http://localhost:5173, proxies /api (and WebSockets) to :8000
```

Guest links (the guest has no account): `uv run python -m app.cli issue-guest-links --limit 3`.

Checks: `cd BE && uv run ruff check && uv run pyrefly check && uv run pytest` and `cd FE && pnpm build && pnpm lint`.

After any backend API change: run the backend, then `cd FE && pnpm gen` and commit `FE/src/client`.

## Authentication

| Principal | Mechanism | Cookie |
|---|---|---|
| Staff (specialist, manager) | email + password, DB session (12 h) | `arbiter_staff` |
| Guest | reusable magic link per reservation, DB session scoped to that reservation | `arbiter_guest` |
| Field (technicians, cleaning partners, Field Ops) | no login; signed 7-day link per ticket assignment (`/f/:token`) | none |

Two cookie names let a guest tab and a staff tab stay open in the same browser. Only token hashes are stored.

Staff users are derived from `BE/data/arbio/people.json` (`app/adapters/arbio_people.py`). Logins exist only for Guest Communication (4 specialists) and the Guest Experience manager (Priya Menon). Property managers are people the demo plays itself: they are named on tickets and get mail and the `/fix/:token` link, but have no password. Field Ops employees and technician / cleaning-partner companies with an email are field users (no password, `/f/:token` links). Logged-in staff share `SEED_STAFF_PASSWORD`. With `DEMO_MODE=true` the login page offers one-click shortcuts and the guest demo login.

## Tickets, calls and the copilot

- **Intake.** A new request stays a draft while the agent asks up to two follow-up questions; the ticket is created from the whole conversation. Emergencies (danger to people), a request for a person and complete first messages create it at once. Water problems are `building_emergency` or `broken_in_flat`, not the emergency category.
- **Owner.** Every guest ticket goes to the guest-comms specialist with the fewest open tickets (ties: assigned least recently, then name). Mailing a field task or the property manager puts that task in `waiting`; a specialist taking over starts the "tell the guest" task. The ticket status follows its open tasks.
- **Calls.** A guest on a voice call can tap Talk to a person; the agent also hands off when it must (emergency, agent error, two blocked replies, relocation, a high or urgent case). Routine follow-ups do not ring. Ring stages: ticket owner, then all guest-comms specialists after 20 s, then the manager after 45 s (emergencies ring everyone at once), with a callback task if nobody answers. The first claim wins and becomes the ticket's guest contact. `CALL_RING_TICK_S` sets the ring timer loop.
- **Audio.** After a claim the specialist can talk by browser-to-browser WebRTC (Opus, STUN only, signalling over REST plus the realtime hub), with Mute and End call. Typing stays as the fallback. Audio is not stored; the call transcript is the conversation messages.
- **Copilot.** While a person owns a conversation (chat or call) a sticky panel shows up to three suggestions for the latest turn, updated in real time and visible to staff only. It keeps no history, only a list of what the specialist did with them. Actions come from a server allowlist.
- **After a call.** The transcript is summarised, a private note is written, the teams named in the summary are notified and, where a call is needed, get a task.
- **Web search.** Tavily lookups for local tips are anchored to the apartment's street and city, not to the guest's or the server's location.
- **Voice input.** Speech is sent to the agent after a 900 ms pause and only if the mic rose above room level, so noise does not become turns.

## Security

**Protected:** staff passwords are argon2-hashed; sessions are server-side with hashed tokens (only token hashes are stored) and are revoked on field-role change; login is rate limited (10 per 5 min per IP and email); a second factor can be enabled with Vonage Verify (SMS OTP); the OTP challenge expires after 5 minutes and allows 5 attempts, is single use, and is bound to the user who passed the password; verify failures return the same generic 401; API responses carry `nosniff`, `X-Frame-Options: DENY`, a strict `Content-Security-Policy` for JSON, `no-store`, and a referrer policy; the cookies are `httponly`, `samesite=lax`, `path=/api`.

**Enable 2FA:** set the phone for each staff member with `uv run python -m app.cli set-phone <email> <+E.164>` (the seed never invents numbers; a phone from the data pack is used when present and kept across reseeds otherwise). Then set `TWO_FACTOR_PROVIDER=vonage`, `VONAGE_API_KEY`, `VONAGE_API_SECRET` (and optionally `VONAGE_BRAND`) in `BE/.env`. Users without a phone log in with the password alone.

**Known limits (deliberate for the hackathon):** the rate limiter and OTP challenges are in memory, so they hold for one API worker only; Vonage itself allows 3 PIN checks per request, which is stricter than our 5; there is no CSRF token beyond `SameSite=Lax`; `COOKIE_SECURE` defaults to false, so set `COOKIE_SECURE=true` behind HTTPS; there is no account lockout beyond the rate limit; the front-end security headers come from the host or Vite layer, not from the API.

## Data mapping

Mock data: `BE/data/arbio/` (invented; snapshot Sat 28 Nov 2026, 10:00 Europe/Berlin). Source: <https://github.com/Namainchick/arbio-bbh-2026>. `import-arbio` upserts by id in one transaction, stores each full original record in `raw`, and skips reservations whose unit is unknown (reported as `orphans`).

| Table.column | Source |
|---|---|
| `units.id` | unit `resourceId` |
| `units.name` | `unit.profile.name` |
| `units.address` | first `profile.address.fullAddress` found on unit, building, property (a unit's own value wins) |
| `units.city` | city layer `city`, found via `pmsId` / `parent` (unit, building, property, city) |
| `units.building` | building layer `idReference` |
| `units.access_notes` | `unit.operationalInfo.notes` |
| `units.raw` | `{unit, building, property, city}` layer records, so Wi-Fi, check-in steps and equipment are never lost |
| `guests.id` | `{reservation resourceId}-guest` (guests are inline on reservations) |
| `guests.name/email/phone` | `guest.fullName/email/phone` |
| `guests.language` | `guest.preferredLanguage` (`en`, `de`, `it`, `fr`, `es`), default `en` |
| `guests.emergency_contact` | null (not in the data) |
| `reservations.id` | `resourceId` |
| `reservations.unit_id` | `unitResourceId` |
| `reservations.check_in/check_out` | `arrivalDate` / `departureDate` |
| `reservations.status` | `lifecycleState` (`completed`, `confirmed`, `during_stay`, `pre_checkin`, `cancelled`) |

`evals/arbio_cases.jsonl` holds the 14 example situations (S01 to S14) verbatim, one per line. Imported as read-only reference: `people` (staff directory and external partners, `people.kind` drives assignment), `jobs` (past cleaning and repairs per unit, used for "who did this before"), `smart_devices` (locks, resolved to their unit), `inbound_emails` (partner and owner mail). Still read directly when needed: conversations (replayed through `app.cli replay`).

Unit holds are Arbiter's own state: `unit_holds` is written by Arbiter (`api/unit_holds.py`, `adapters/db/unit_availability.py`) and never synced back to the PMS. Availability (`offerable`, `held`) is derived from it, so the data pack stays read-only.

Relocation (plan C.9): when a flat must change, the agent offers one free replacement and moves the stay only on the guest's clear yes. The defect hold and the replacement hold are Arbiter's "do not offer" state; the demo adapter (`adapters/db/booking.py`) writes our own tables, and the real calendar stays in the Arbio PMS or channel manager. Guards (no fit, arrival within 48 h, group split, downgrade not accepted) send the case to a person.

## API client generation

`FE/src/client` is generated by [@hey-api/openapi-ts](https://heyapi.dev) (SDK + TanStack Query options) from the **running** backend's `/api`-served spec at `http://localhost:8000/openapi.json`. Commit the output.

```sh
cd BE && uv run uvicorn app.main:app      # terminal 1
cd FE && pnpm gen                          # terminal 2, after any BE API change
```

Set `operation_id=` on routes to control generated function names (e.g. `healthOptions`). FE pins TypeScript 6 because openapi-ts needs the JS compiler API, which TypeScript 7 lacks.
