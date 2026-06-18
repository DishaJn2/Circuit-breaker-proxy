# INSTRUCTIONS.md — Build Instructions for Circuit Breaker Resilience Proxy

> **Read `PROJECT_CONTEXT.md` in full before reading this file.** That file is the specification — what to build, every schema, every endpoint, every design decision. This file is the execution plan — the order to build things in, what to verify at each step, and the rules to follow while coding. Do not start writing code before both files have been read completely.

---

## Prerequisites — verify all of these before writing a single line of code

This project runs entirely on the local machine. No cloud accounts, no external sign-ins, no paid services. Everything below is free.

**Target OS: Windows** (these instructions are written for Windows specifically).

### Required tools

| Tool | Purpose | Needed from |
|---|---|---|
| Docker Desktop | Runs all containers (proxy, Redis, Postgres, backends, dashboard) | Phase 1 |
| docker-compose | Orchestrates local dev environment | Phase 1 |
| Node.js (18+) | Builds the React dashboard | Phase 5 |
| Python (3.11+) | Runs the proxy and fake backends | Phase 1 |
| kubectl | Talks to the Kubernetes cluster | Phase 6 |
| kind | Creates a local Kubernetes cluster inside Docker | Phase 6 |

### Install steps (Windows — run in PowerShell as Administrator)

**Docker Desktop** — download and install manually from `https://www.docker.com/products/docker-desktop/`
- During install: select "Use WSL 2 instead of Hyper-V" (default on modern Windows)
- After install: open Docker Desktop, wait for the whale icon in the taskbar to stop animating (fully started)
- Docker Desktop bundles `docker-compose` — no separate install needed

**kubectl:**
```powershell
winget install Kubernetes.kubectl
```

**kind:**
```powershell
winget install Kubernetes.kind
```

**Python 3.11+** — if not already installed:
```powershell
winget install Python.Python.3.11
```

**Node.js 18+** — if not already installed:
```powershell
winget install OpenJS.NodeJS.LTS
```

### Prerequisites verification gate — run ALL of these before starting Phase 1

```powershell
docker --version
docker compose version
kubectl version --client
kind version
python --version
node --version
```

Every command must return a version number without error. If any fail, fix that tool's install before proceeding.

Additionally, confirm Docker Desktop is fully running:
```powershell
docker run hello-world
```

This should print "Hello from Docker!" — if it does, Docker is working correctly.

### Create the kind cluster (do this once, before Phase 6 — but you can do it now to get it out of the way)

```powershell
kind create cluster --name circuit-breaker
kubectl get nodes
```

The `get nodes` command should show one node with status `Ready`. If you do this now, you won't need to revisit it during Phase 6.

**Important:** Docker Desktop must be running whenever you use the kind cluster. If you restart your PC, open Docker Desktop first before running any `kubectl` commands.

### What each tool is and why it is needed

- **Docker Desktop** — runs every component of this project as an isolated container. Redis, Postgres, the proxy, the fake backends, and the dashboard all run inside Docker containers rather than being installed directly on your machine.
- **docker-compose** — a single command (`docker-compose up`) that starts all containers together with the correct networking between them. Used for local development (Phases 1-5).
- **kubectl** — the command-line tool for talking to a Kubernetes cluster. Used in Phase 6 to apply the deployment manifests.
- **kind** — "Kubernetes in Docker" — creates a real, fully functional Kubernetes cluster where each "node" is actually a Docker container running on your laptop. No cloud required, no VM required, no billing. Used in Phase 6 onwards.
- **Python** — the proxy and fake backend services are written in Python (FastAPI).
- **Node.js** — the React dashboard build toolchain requires Node.

---

## 0. Operating rules for this build

### HARD STOP RULE — read this before anything else

**After completing every phase's implementation and running its verification checks, you MUST stop completely. Do not begin the next phase under any circumstances. Instead:**

1. Report the results of every verification check from that phase — pass or fail, with evidence (test output, curl responses, log lines, or whatever is appropriate for that phase's checks).
2. State clearly which phase you just completed and which phase comes next.
3. Wait for the user to explicitly say something like "looks good, continue to Phase X" or "proceed."
4. Only begin the next phase after receiving that explicit confirmation.

**This is a hard requirement, not a suggestion. Automatically proceeding to the next phase — even if all checks passed — is a violation of this rule.** The user must be in the loop at every phase boundary. There are 8 phases, so there are 8 stop points. Do not collapse them.

---

### General operating rules

1. **`PROJECT_CONTEXT.md` is authoritative.** If anything in this file appears to conflict with it, `PROJECT_CONTEXT.md` wins. Flag the conflict rather than silently picking one.
2. **Build in the phase order below, one phase at a time.** Do not work on the next phase while the current one is incomplete. Do not jump ahead. The Hard Stop Rule above governs every phase boundary.
3. **No invented scope.** Do not add endpoints, config values, services, or behaviors that are not in `PROJECT_CONTEXT.md`. If something seems missing, re-read the relevant Part of that file before assuming it's actually missing.
4. **No "GET then SET" Redis patterns.** Every piece of mutable breaker state goes through either a native atomic Redis command or one of the two Lua scripts, exactly as specified in Part 4.3 and Part 5 of `PROJECT_CONTEXT.md`. This rule is non-negotiable and is the single most important correctness requirement in the whole project.
5. **Write tests as you go, not at the end.** Phase 2 below includes concurrency tests specifically because that's where bugs are easiest to introduce and hardest to notice without a test.
6. **Commit after each phase**, with a commit message naming the phase (e.g. `"Phase 2: breaker state machine + Lua scripts"`). This makes it easy to bisect if something breaks later.
7. **When in doubt about a number** (a timeout value, a threshold, a port), use the defaults given in `PROJECT_CONTEXT.md` Part 6 and Part 4.2's DDL. Do not invent different defaults.
8. **If any verification check fails**, fix it before reporting to the user. Report the original failure, what you changed to fix it, and the re-run result confirming the fix. Never report a verification check as passing if it has not actually been run and passed.

---
Do not activate or install into the venv yet — just create it. Installation happens in Phase 1 when the actual code exists.
## Phase 1 — Scaffolding (no business logic yet)

**Goal:** every component exists, talks to its neighbors over the network, and does nothing meaningful yet.

1. Create the full folder structure exactly as specified in `PROJECT_CONTEXT.md` Part 9.
2. Write `docker-compose.yml` bringing up all five component types (proxy, 3 fake backends, Redis, Postgres, dashboard) on one Docker network. Use the exact service names from Part 9's naming consistency rule.
3. Fake backends: implement `GET /work` returning a static `200 {"status": "ok", "service": "<name>"}` with a hardcoded 100ms delay. Implement `POST /chaos` as a no-op that just stores the request body in memory and echoes it back — chaos behavior itself comes in Phase 4.
4. Proxy: a bare FastAPI app with a single `GET /health` endpoint returning `200 {"status": "ok"}`. No breaker logic yet.
5. Postgres: write the exact DDL from `PROJECT_CONTEXT.md` Part 4.2 into an `init_db.py` that runs it on startup if tables don't exist.
6. Redis: confirm the proxy container can connect (a startup log line is enough at this stage).
7. Dashboard: a bare React app that renders "Circuit Breaker Dashboard" and nothing else.

**Phase 2 gate — run all checks below, then STOP. Report results to the user and wait for explicit confirmation before continuing:**
- `docker-compose up` brings up all five containers without crash-looping.
- `curl http://localhost:<proxy_port>/health` returns `200`.
- Each fake backend's `/work` responds with its own correct `service` name.
- Postgres has the three tables (`services`, `state_transitions`, `request_events`) with the exact columns from the DDL.

---

## Phase 2 — Breaker core (the hardest, most important phase)

**Goal:** the state machine and concurrency-safe Redis operations work correctly in isolation, proven by tests, before any HTTP proxying is wired in.

1. Implement `redis_client.py`: connection setup, and key-builder helper functions for every key pattern in `PROJECT_CONTEXT.md` Part 4.1 (e.g. `state_key(service)`, `failures_key(service)`, etc.) — never construct key strings inline elsewhere in the codebase.
2. Implement `lua_scripts.py`: both Lua scripts from Part 4.3, loaded once at startup via the Redis client's scripting registration, exposed as two Python functions: `record_failure(service, window_seconds, failure_threshold, cooldown_seconds) -> "tripped" | "still_closed"` and `resolve_half_open_test(service, outcome, cooldown_seconds) -> "closed" | "reopened"`.
3. Implement the half-open claim as a standalone function using `SET ... NX EX 5` directly (no Lua script needed — see Part 5.3) — name it something explicit like `try_claim_half_open_test(service) -> bool`.
4. Implement `state_machine.py`: a single function, e.g. `decide_path(service) -> "A" | "B" | "C"`, that performs exactly the decision tree in `PROJECT_CONTEXT.md` Part 3.1. This function should be the *only* place in the codebase that reads `breaker:{service}:state`.
5. Write `test_concurrency.py` now, before moving on. At minimum:
   - Spawn N concurrent calls to the failure-recording path and assert the final failure count equals exactly N (proves the `INCR`-based atomicity, Part 5.2).
   - Spawn N concurrent calls to `try_claim_half_open_test` for the same service and assert exactly one returns `True` (proves Part 5.3).
   - Spawn concurrent increment/decrement pairs on the bulkhead counter and assert it returns to its starting value afterward (proves Part 5.4's "must always decrement" requirement).
6. Write `test_state_machine.py` covering every transition named in `PROJECT_CONTEXT.md` Part 8's `reason` enum: `closed -> open` on threshold breach, `open -> half_open` after cooldown, `half_open -> closed` on test success, `half_open -> open` on test failure, and the manual reset path.

**Phase 3 gate — run all checks below, then STOP. Report results to the user and wait for explicit confirmation before continuing:**
- All tests in `test_concurrency.py` and `test_state_machine.py` pass.
- Manually run the failure-recording function 5 times in a row against a fresh service and confirm via `redis-cli` that the state key flips to `"open"` exactly when `failure_threshold` is reached, not before or after.
- Manually confirm a missing Redis key for a brand-new service name is treated as `"closed"` (Part 3.6).

**Do not proceed to Phase 3 until every item above is confirmed. This phase is the foundation everything else depends on.**

---

## Phase 3 — Wire the proxy's request lifecycle

**Goal:** real HTTP requests flow through Paths A, B, and C exactly as specified, including timeouts, audit logging, and bulkhead checks.

1. Implement `proxy_service.py`: the orchestrator function that calls `decide_path()`, then executes the corresponding logic from `PROJECT_CONTEXT.md` Part 3.2 (Path A), 3.3 (Path B), or 3.4 (Path C) — including the bulkhead check as the very first sub-step of Path A (Part 3.2, step 1).
2. Implement the actual outbound HTTP call to a fake backend's `/work`, with the per-service `timeout_seconds` from the `services` table, using an async HTTP client.
3. Implement `audit_service.py`: async (non-blocking) writers for both `state_transitions` and `request_events` rows, using FastAPI `BackgroundTasks` or an async queue+writer coroutine — per `PROJECT_CONTEXT.md` Part 6.4 (Cross-cutting: audit logging is asynchronous; do not `await` a DB write before returning the response).
4. Wire `POST /proxy/{service_name}` in `proxy_routes.py` to call `proxy_service`.
5. Seed the `services` table from `config/services.yaml` on startup (only if empty), per Part 6.1.

**Phase 4 gate — run all checks below, then STOP. Report results to the user and wait for explicit confirmation before continuing:**
- With all three fake backends healthy and chaos off, every `/proxy/{service}` call returns success and a `request_events` row with `path_taken = "forwarded"`, `outcome = "success"`.
- Manually force a backend into `error_500` mode (even via a temporary debug toggle before Phase 4's real chaos logic exists) and confirm: failures accumulate, the breaker trips to `open` at the threshold, and subsequent calls return in single-digit milliseconds with the `circuit_open` body from Part 3.3.
- Confirm the proxy process never blocks waiting on a Postgres write — verify by temporarily pointing `DATABASE_URL` at an unreachable host and confirming `/proxy/{service}` still responds normally (logging will simply fail silently or log an error, but the user-facing response must not hang or fail because of it).

---

## Phase 4 — Real chaos behavior + admin/WebSocket endpoints

**Goal:** fake backends behave per their chaos mode exactly as specified, and the admin API + WebSocket are fully wired for the dashboard to consume.

1. Implement the three chaos modes (`error_500`, `timeout`, `slow`) in each fake backend exactly per `PROJECT_CONTEXT.md` Part 6.2.
2. Implement all `/admin/*` endpoints from Part 7.2: `GET /admin/services`, `GET /admin/{service}/state`, `POST /admin/{service}/reset`, `GET /admin/{service}/events`, `POST /admin/{service}/chaos`.
3. Implement `/ws/events`: on every state transition (in both Lua-script-driven and manual-reset paths), broadcast the JSON message shape from Part 7.2 to all connected WebSocket clients.

**Phase 5 gate — run all checks below, then STOP. Report results to the user and wait for explicit confirmation before continuing:**
- Toggling each of the three chaos modes via `POST /admin/{service}/chaos` produces the expected backend behavior when calling `/proxy/{service}` directly afterward.
- `POST /admin/{service}/reset` immediately returns the breaker to `closed` and is visible in `state_transitions` with `reason = "manual_reset"`.
- A simple WebSocket test client (even a temporary script) receives a message the instant a breaker trips, with no polling.

---

## Phase 5 — Dashboard

**Goal:** the dashboard fully reflects and controls the system per `PROJECT_CONTEXT.md` Part 2.2.5 and Part 10's demo script.

1. `ServiceCard.jsx`: one card per backend, color-coded (green=closed, red=open, amber=half_open), showing failure count and cooldown remaining when applicable.
2. `useBreakerSocket.js`: connects to `/ws/events` on mount, updates the relevant service card's state live on every message.
3. `ChaosControls.jsx`: buttons/inputs to call `POST /admin/{service}/chaos` with each of the three modes, plus a manual reset button.
4. `EventTimeline.jsx`: fetches and renders `GET /admin/{service}/events`.
5. Initial page load: fetch `GET /admin/services` once to populate starting state, then rely exclusively on the WebSocket for updates thereafter (per Part 1.4, item 5 — no repeated polling).

**Phase 6 gate — run all checks below, then STOP. Report results to the user and wait for explicit confirmation before continuing:**
- Performing the full sequence in `PROJECT_CONTEXT.md` Part 10 (the demo script) end-to-end through the dashboard UI alone, with no manual `curl`/API calls, produces the expected visual result at every step.

---

## Phase 6 — Kubernetes deployment

**Goal:** the system runs on a local `kind` cluster per `PROJECT_CONTEXT.md` Part 11.2, with the proxy specifically running as 2 replicas to prove shared Redis state works.

1. Write manifests for all five component types exactly per the replica counts in Part 11.2 (proxy: 2, each fake backend: 1, Redis: 1 StatefulSet, Postgres: 1 StatefulSet, dashboard: 1).
2. Use Kubernetes `Service` (ClusterIP) objects with names matching the naming consistency rule (Part 9).
3. Confirm Postgres uses a PersistentVolumeClaim so data survives a pod restart.

**Phase 7 gate — run all checks below, then STOP. Report results to the user and wait for explicit confirmation before continuing:**
- `kubectl apply -f k8s/` brings up a fully working system identical in behavior to the Docker Compose version.
- Specifically verify the 2-replica claim: trip a breaker, then send several more requests in a way that's likely to hit both proxy pods (e.g. repeated calls in a tight loop), and confirm every one of them sees the breaker as `open` — proving both replicas are reading consistent state from the shared Redis instance, not each maintaining their own independent (and possibly disagreeing) view.

---

## Phase 7 — Load testing and the latency proof

**Goal:** produce the concrete, quotable number described in `PROJECT_CONTEXT.md` Part 1.4, item 8.

1. Write `locustfile.py` with two scenarios:
   - **Baseline:** hit a chaos-enabled (`timeout` mode) fake backend's `/work` directly, bypassing the proxy entirely.
   - **With breaker:** hit the same chaos-enabled backend through `/proxy/{service}`, after the breaker has already tripped to `open`.
2. Run both scenarios and record average latency for each.
3. Print/log a clear before/after comparison (e.g. "Direct to dead backend: ~2000ms avg. Through tripped breaker: ~3ms avg.").

**Phase 8 gate — run all checks below, then STOP. Report results to the user and wait for explicit confirmation before continuing:**
- The comparison number is real, reproducible, and dramatic enough to be worth quoting (the whole point of the project is that this gap should be large).

---

## Phase 8 — Documentation and final polish

1. Write `README.md`: setup instructions (Docker Compose path and Kubernetes path), and the demo script from `PROJECT_CONTEXT.md` Part 10, copied or lightly adapted.
2. Include the Locust comparison numbers from Phase 7 directly in the README as evidence.
3. Do a final read-through of `PROJECT_CONTEXT.md` Part 1.4 (definition of done) and check off every item against the actual running system — not from memory, but by actually performing each check live.

**This project is complete only when every item in `PROJECT_CONTEXT.md` Part 1.4 has been freshly, manually verified against the running system — not assumed from earlier phase verifications.**

---

## Quick reference — what NOT to do (collected from `PROJECT_CONTEXT.md`, repeated here because these are the most common ways this kind of project goes wrong)

- Do not add authentication anywhere.
- Do not implement retry-on-the-caller's-behalf logic inside the proxy.
- Do not let a Postgres write block a response.
- Do not implement any Redis state change as a separate read-then-write from application code.
- Do not allow more than one request to be treated as "the" half-open test at a time.
- Do not add a sixth logical component to the system.
- Do not make bulkhead limits dynamically tunable from the dashboard in this build.
- Do not invent config values that aren't derived per the process in `PROJECT_CONTEXT.md` Part 6.1.

---

## Final completion gate

After Phase 8, do not declare the project complete yourself. Instead:

1. Go through every item in `PROJECT_CONTEXT.md` Part 1.4 (definition of done) one by one.
2. For each item, state: what you did to verify it, and the actual evidence (output, screenshot description, test result).
3. Report this full checklist to the user.
4. Wait for the user to confirm the project is complete.

**The project is complete only when the user says it is — not when you believe all items are done.**
