# PROJECT_CONTEXT.md — Circuit Breaker Resilience Proxy
## Single Source of Truth — Read This Entirely Before Writing Any Code

> **Instruction to whoever (or whatever) is building this:** This file is the complete and only specification for this project. Do not invent requirements, endpoints, schemas, or behaviors not described here. If something genuinely seems ambiguous after reading this fully, stop and ask rather than guessing — but the goal of this document is that you should never need to. If you notice this document contradicting itself anywhere, treat that as a bug in the document and flag it rather than silently picking one interpretation.

---

# PART 1 — WHAT AND WHY

## 1.1 One-paragraph summary

Build a **circuit breaker resilience proxy**: a FastAPI service that sits between callers and a set of backend services, monitors each backend's success/failure rate independently, and when a backend starts failing repeatedly, stops forwarding requests to it entirely (failing in milliseconds instead of making callers wait out real timeouts). After a cooldown period it sends exactly one cautious test request to check recovery, and only resumes normal traffic if that succeeds. This is the pattern popularized by Netflix's Hystrix library. The system includes a Redis-backed state machine, a Postgres-backed audit trail, three deliberately controllable fake backend services, a React dashboard with live WebSocket updates, full Docker Compose and Kubernetes deployment, and a Locust load test proving the core latency claim.

**One-sentence pitch:** *When a downstream service is dying, stop hitting it — fail fast, then carefully check if it's back before trusting it again.*

## 1.2 Motivation and goals

- **Learning goal:** implement a named, interview-relevant distributed systems pattern correctly, not just describe it.
- **Portfolio goal:** instantly recognizable to anyone with backend experience — no explanation needed to convey value.
- **Relevance to builder's existing experience:** generalizes a concept already encountered informally (handling unreliable connectors, retries, partial pipeline failures in a prior bug-triage system) into an explicit, properly engineered, reusable pattern.
- **Timebox:** 2 weeks, part-time pace.

## 1.3 Explicit non-goals

- This is **not** a production-grade service mesh. No mTLS, no sidecar injection, no multi-cluster federation.
- This is **not** a feature-complete reimplementation of Hystrix or Resilience4j. One well-understood slice only: the breaker state machine, the proxy layer, fallbacks, and bulkheads.
- **No authentication/authorization** anywhere in this system — neither on the proxy's public endpoints nor the dashboard. This is a backend infra demo, not a multi-user product.
- **No** automatic/adaptive threshold tuning. Thresholds are fixed, human-chosen config values (see Part 6 for how those values were derived).
- **No** dynamically-tunable bulkhead limits from the dashboard. Concurrency limits are fixed in config for this build. (Decision history: this was explicitly considered and deferred — see Part 8, Decision Log, row "Bulkhead limit tunability.")
- **No** distributed tracing / OpenTelemetry integration.
- **No** Redis clustering — single Redis instance only.
- **No** retry-on-the-caller's-behalf logic inside the proxy. The proxy never queues or replays a rejected request. Retrying is exclusively the calling client's decision and responsibility (see Part 3.5 for the full reasoning).

## 1.4 Definition of done

All of the following must be true and independently demonstrable when the build is complete:

1. Toggling chaos mode on a fake backend causes its breaker to transition `closed -> open` within the configured failure threshold and window.
2. While a breaker is `open`, every request to that backend returns in single-digit milliseconds with a fallback response -- the real backend is never contacted.
3. After the cooldown elapses, the breaker automatically enters `half_open` and allows **exactly one** test request through, regardless of how many requests arrive concurrently during that window.
4. A successful half-open test returns the breaker to `closed` and resets the failure counter. A failed half-open test returns the breaker to `open` and restarts the cooldown.
5. The React dashboard reflects all state changes live via WebSocket -- no manual refresh, no polling for state updates (polling is only used for the initial page load).
6. Postgres contains a complete, queryable, chronological log of every state transition and every proxied request outcome.
7. The full system deploys to a local `kind` Kubernetes cluster via `kubectl apply -f k8s/`, with the proxy running as 2 replicas that demonstrably share consistent breaker state through Redis.
8. A Locust load test produces and prints a concrete number: average response latency calling a dead backend **with** the breaker active vs **without** it (bypassing the proxy directly).
9. A `README.md` documents setup steps and a demo script (Part 10 of this document is the source for that script).

---

# PART 2 — SYSTEM ARCHITECTURE

## 2.1 Component diagram

```
                              +-------------------------+
                              |   React Dashboard (SPA)  |
                              |   - service state cards  |
                              |   - chaos toggle buttons |
                              |   - event timeline       |
                              +------------+--------------+
                                           | HTTP (REST) + WebSocket
                                           v
                              +-------------------------+
                              |  Circuit Breaker Proxy   |
                              |       (FastAPI)          |
                              |                          |
                              |  /proxy/{service}        |
                              |  /admin/...              |
                              |  /ws/events               |
                              +--+----------+--------------+
                                 |          |
                  reads/writes  |          |  writes audit events
                  breaker state |          |  (async, off hot path)
                                 v          v
                         +-----------+  +-----------+
                         |   Redis   |  |  Postgres |
                         | (hot path)|  | (history) |
                         +-----------+  +-----------+

                                 |
                                 | forwards request (only if allowed)
                                 v
                  +---------------------------------------+
                  |   Fake Backend Services (x3)            |
                  |   payments-service                      |
                  |   inventory-service                      |
                  |   shipping-service                       |
                  |   each exposes:                          |
                  |     GET  /work    (normal response)      |
                  |     POST /chaos   (toggle failure mode)   |
                  +---------------------------------------+
```

**Exactly five logical component types exist in this system: dashboard, proxy, Redis, Postgres, fake backends.** Do not introduce a sixth without first updating Part 1.3 (non-goals).

## 2.2 Component responsibility boundaries

### 2.2.1 Circuit Breaker Proxy (FastAPI)
**Responsible for:**
- Receiving every inbound request meant for a backend, via `/proxy/{service_name}`
- Reading the backend's current breaker state from Redis before doing anything else
- Deciding the request's path: forward / reject-as-open / treat-as-half-open-test (see Part 3 for the full decision tree -- there are exactly three valid outcomes)
- Forwarding allowed requests to the real backend over HTTP with a strict timeout
- Recording the outcome (success/failure) of every forwarded request back into Redis
- Writing an audit record of every decision to Postgres, asynchronously
- Broadcasting state-change events over WebSocket to connected dashboard clients
- Exposing admin endpoints for inspecting and resetting breaker state, and for the dashboard to trigger chaos on backends

**Explicitly NOT responsible for:**
- Any authentication of incoming requests
- Retrying failed requests on the caller's behalf
- Load-balancing across multiple replicas of the same backend (each fake backend in this build has exactly one logical identity, even though the *proxy itself* runs as 2 K8s replicas)
- Transforming, inspecting, or modifying request/response bodies -- it is a pass-through decision layer only

### 2.2.2 Redis
**Responsible for:**
- Holding current breaker state per backend
- Holding the sliding-window failure counter per backend
- Holding the half-open "claim" flag that guarantees exactly one test request
- Holding the bulkhead in-flight request counter per backend

**Explicitly NOT responsible for:**
- Long-term storage of anything -- every key has a defined TTL or explicit lifecycle (see Part 4.1)
- Being talked to directly by the dashboard -- only the proxy ever touches Redis

### 2.2.3 Postgres
**Responsible for:**
- Storing every state transition (timestamp, service, from-state, to-state, reason)
- Storing every proxied request's outcome (timestamp, service, path taken, outcome, latency)
- Serving as the data source for the dashboard's event timeline, via the proxy's `/admin/{service}/events` endpoint

**Explicitly NOT responsible for:**
- Anything in the hot path -- no request-handling code path awaits a Postgres write before returning a response to the caller
- Holding the *current* breaker state -- if Postgres and Redis ever disagree on "what state is it in right now," Redis is correct. Postgres only records what state it *was* in, historically.

### 2.2.4 Fake Backend Services
**Responsible for:**
- Responding to `GET /work` with a normal response after a small artificial delay (50-150ms), simulating real work, when chaos mode is off
- Exposing `POST /chaos` to toggle failure behavior on/off, with a selectable failure mode
- Behaving consistently and reproducibly once a chaos mode is active

**Explicitly NOT responsible for:** anything resembling real business logic.

### 2.2.5 React Dashboard
**Responsible for:**
- Displaying current breaker state per service (fetched once on load, then updated live via WebSocket -- never polled repeatedly for state)
- Providing UI controls that call the proxy's admin endpoints (reset, trigger chaos)
- Rendering the event timeline by querying the proxy's history endpoint

**Explicitly NOT responsible for:** any breaker logic or decision-making. It is a thin display and control layer.

---

# PART 3 — REQUEST LIFECYCLE AND DECISION LOGIC

## 3.1 The complete decision tree

Every request to `POST /proxy/{service_name}` resolves to exactly one of three paths. There is no fourth path. If an implementation has a code path that doesn't map to A, B, or C below, that is a bug.

```
Request arrives at POST /proxy/{service_name}
            |
            v
   GET breaker:{service}:state from Redis
            |
   +--------+----------+--------------------+
   v                    v                     v
 missing OR "closed"   "open"              "half_open"
   |                    |                     |
   |                    |          Attempt atomic claim:
   |                    |          SET breaker:{service}:half_open_claim
   |                    |          "1" NX EX 5
   |                    |                     |
   |                    |            +--------+---------+
   |                    |            v                   v
   |                    |         claimed             not claimed
   v                    v            v                   v
 [PATH A]            [PATH B]     [PATH C]            [PATH B]
 forward             reject       forward as          reject
 normally            instantly    THE test request     instantly
```

A missing Redis key (e.g. first-ever request to a service, or Redis was just restarted) is treated identically to `"closed"`. This is a deliberate safe default -- see Part 3.6.

## 3.2 Path A — Forward normally (closed, or first-ever request)

Step-by-step, in order:

1. Check bulkhead capacity: read `breaker:{service}:inflight`. If it is `>=` the service's configured `bulkhead_max_inflight`, immediately return `503` with body `{"error": "bulkhead_full", "service": "{service}"}`. Log this as a distinct `request_events` row with `path_taken = "rejected_bulkhead"`. **Stop here -- do not proceed to step 2.**
2. `INCR breaker:{service}:inflight`.
3. Forward the original request body/method to the real backend's `/work` endpoint, using a hard timeout (`timeout_seconds` from config, default `2.0`).
4. On response, regardless of outcome: `DECR breaker:{service}:inflight` (this must happen in a `finally`-equivalent block -- it must run even if the backend call raised an exception).
5. Branch on outcome:
   - **Success** (HTTP 2xx received within the timeout): return the backend's response to the caller, unchanged. No change to the failure counter. Log a `request_events` row with `path_taken = "forwarded"`, `outcome = "success"`.
   - **Failure** (HTTP 5xx, or timeout exceeded, or connection error): run the `record_failure` Lua script (Part 4.3, Script 1) for this service.
     - If the script reports `"tripped"`: this request gets the same fallback response as Path B (`503`, `circuit_open` body -- see Part 3.3 step 2 for the exact body). Log a `state_transitions` row (`closed -> open`, reason `"failure_threshold_exceeded"`) AND a `request_events` row (`path_taken = "forwarded"`, `outcome = "failure"`).
     - If the script reports `"still_closed"`: return the backend's actual error response to the caller (proxy the 5xx through, or return `502` if it was a timeout/connection error rather than a real HTTP response). Log a `request_events` row (`path_taken = "forwarded"`, `outcome = "failure"`). No state transition row in this case.

## 3.3 Path B — Reject immediately (open, or half-open claim not won)

1. Do not contact the backend. No network call is made.
2. Return immediately:
   - Status: `503`
   - Body: `{"error": "circuit_open", "service": "{service}", "retry_after_seconds": <seconds remaining until cooldown_until>}`
3. Log a `request_events` row: `path_taken = "rejected_open"`, `outcome = NULL`, `latency_ms` = actual measured time for this whole rejection (should be under 5ms -- this number is what gets quoted in Part 10's Locust comparison).

## 3.4 Path C — Half-open test (claim won)

This request is forwarded exactly like Path A steps 2-4, but its outcome has special consequences:

- **Success:** run the `resolve_half_open_test` Lua script (Part 4.3, Script 2) with outcome `"success"`. This sets state to `closed` and clears the failure counter. Return the backend's real response to the caller. Log a `state_transitions` row (`half_open -> closed`, reason `"half_open_test_succeeded"`) and a `request_events` row (`path_taken = "half_open_test"`, `outcome = "success"`).
- **Failure:** run the `resolve_half_open_test` Lua script with outcome `"failure"`. This sets state back to `open` and restarts the cooldown. Return the fallback response (same shape as Path B, step 2) to the caller -- even though this was technically a real attempt, the caller experiences it identically to a normal rejection. Log a `state_transitions` row (`half_open -> open`, reason `"half_open_test_failed"`) and a `request_events` row (`path_taken = "half_open_test"`, `outcome = "failure"`).

## 3.5 Retry responsibility boundary (read this before implementing anything resembling a queue)

**The proxy never retries, queues, or replays a rejected request.** A request that receives a `503` fallback response has reached the end of its lifecycle the instant that response is sent. It is gone. Nothing about it is held in memory, in Redis, or anywhere else, waiting for the breaker to close.

If the breaker later closes and the original caller wants the work done, that requires the caller to send a **brand new, independent request**. That new request is evaluated completely fresh against whatever the breaker's state is at that later moment -- it has no relationship to, or memory of, the earlier rejected one.

This is deliberate, for three reasons: (1) HTTP callers are already waiting synchronously for a response and cannot be held open indefinitely without their own timeouts firing first; (2) data requested earlier may be stale by the time it would be served; (3) queueing would silently reintroduce the slow, unpredictable waiting that the entire circuit breaker pattern exists to eliminate. If retry behavior is wanted, it belongs in the *calling client*, as a client-side retry-with-backoff wrapper -- which is explicitly out of scope for the proxy itself but may optionally be built as a small example client utility (see Part 1.4, item 9, and Part 8).

## 3.6 Behavior on Redis restart / missing keys

If Redis restarts and all breaker keys are lost, every service is treated as `closed` by default (a missing `breaker:{service}:state` key is read identically to `"closed"`). This is a deliberate, safe default: assuming health and re-discovering real failures within one `window_seconds` period is preferable to assuming failure and requiring manual intervention to recover.

---

# PART 4 — DATA DESIGN

## 4.1 Redis key schema

| Key pattern | Type | Purpose | Lifecycle / TTL |
|---|---|---|---|
| `breaker:{service}:state` | string | Current state: `"closed"`, `"open"`, or `"half_open"` | No TTL. Persists until explicitly changed by a Lua script transition. |
| `breaker:{service}:failures` | string (integer via `INCR`) | Count of failures within the current sliding window | TTL = `window_seconds`, set on first increment of a fresh window. Natural expiry resets the window. |
| `breaker:{service}:half_open_claim` | string | Existence = a test request is currently in flight | TTL = `5` seconds (safety net if the test request hangs or the process crashes without resolving it) |
| `breaker:{service}:cooldown_until` | string (unix timestamp) | The timestamp after which a half-open attempt is allowed | Set on entering `open`. Read (never deleted) when checking eligibility to test. Overwritten on each new `open` transition. |
| `breaker:{service}:inflight` | string (integer via `INCR`/`DECR`) | Current count of in-flight requests, for bulkhead enforcement | No TTL. Must be decremented in every code path that incremented it, including error paths. |

All keys are prefixed `breaker:{service_name}:` for easy debugging (`KEYS breaker:inventory-service:*` in local dev only -- never run `KEYS` in any environment resembling production).

## 4.2 Postgres schema (exact DDL)

```sql
CREATE TABLE services (
    id                      SERIAL PRIMARY KEY,
    name                    TEXT UNIQUE NOT NULL,
    base_url                TEXT NOT NULL,
    failure_threshold       INTEGER NOT NULL DEFAULT 5,
    window_seconds          INTEGER NOT NULL DEFAULT 10,
    cooldown_seconds        INTEGER NOT NULL DEFAULT 15,
    bulkhead_max_inflight   INTEGER NOT NULL DEFAULT 5,
    timeout_seconds         NUMERIC NOT NULL DEFAULT 2.0,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE state_transitions (
    id              SERIAL PRIMARY KEY,
    service_id      INTEGER NOT NULL REFERENCES services(id),
    from_state      TEXT NOT NULL,
    to_state        TEXT NOT NULL,
    reason          TEXT NOT NULL,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_transitions_service_time ON state_transitions(service_id, occurred_at DESC);

CREATE TABLE request_events (
    id              SERIAL PRIMARY KEY,
    service_id      INTEGER NOT NULL REFERENCES services(id),
    path_taken      TEXT NOT NULL,    -- "forwarded" | "rejected_open" | "rejected_bulkhead" | "half_open_test"
    outcome         TEXT,             -- "success" | "failure" | NULL
    latency_ms      INTEGER NOT NULL,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_requests_service_time ON request_events(service_id, occurred_at DESC);
```

**Valid values, exhaustively:**
- `from_state` / `to_state`: `"closed"`, `"open"`, `"half_open"` only.
- `reason`: `"failure_threshold_exceeded"`, `"half_open_test_succeeded"`, `"half_open_test_failed"`, `"manual_reset"`. No other values are valid.
- `path_taken`: `"forwarded"`, `"rejected_open"`, `"rejected_bulkhead"`, `"half_open_test"`. No other values are valid.
- `outcome`: `"success"`, `"failure"`, or SQL `NULL` (used only when `path_taken` is `"rejected_open"` or `"rejected_bulkhead"`, since the backend was never contacted).

**Why `services` is a relational table and not just config values:** the proxy looks up per-service thresholds at runtime on every decision, and the admin reset/inspection endpoints need a natural place to read/write this data. Config values are seeded into this table once at startup (Part 6.1) but are read from Postgres thereafter, not from the YAML file directly.

## 4.3 The two required Lua scripts

These must be implemented as actual Redis Lua scripts (loaded via `EVAL`/`EVALSHA` or a client library's scripting helper), not as multiple sequential Python calls to Redis. The entire point is atomicity -- see Part 5 for why.

**Script 1 -- `record_failure(service_key_prefix, window_seconds, failure_threshold, cooldown_seconds, now_timestamp)`**

```
1. new_count = INCR breaker:{service}:failures
2. IF this was the first increment of a fresh window (new_count == 1):
       EXPIRE breaker:{service}:failures window_seconds
3. IF new_count >= failure_threshold:
       SET breaker:{service}:state "open"
       SET breaker:{service}:cooldown_until (now_timestamp + cooldown_seconds)
       RETURN "tripped"
4. ELSE:
       RETURN "still_closed"
```

**Script 2 -- `resolve_half_open_test(service_key_prefix, outcome, cooldown_seconds, now_timestamp)`**

```
1. DEL breaker:{service}:half_open_claim
2. IF outcome == "success":
       SET breaker:{service}:state "closed"
       DEL breaker:{service}:failures
       RETURN "closed"
3. ELSE:
       SET breaker:{service}:state "open"
       SET breaker:{service}:cooldown_until (now_timestamp + cooldown_seconds)
       RETURN "reopened"
```

A third operation -- claiming the half-open slot -- does **not** need a custom Lua script, because Redis's native `SET key value NX EX seconds` command is already atomic on its own (see Part 5.3).

---

# PART 5 — CONCURRENCY CORRECTNESS (READ CAREFULLY -- THIS IS THE CORE TECHNICAL DIFFICULTY OF THE PROJECT)

## 5.1 The general rule

**Never implement a "read a value, then decide, then write a new value" sequence as separate Redis calls from application code, if more than one request could be running that sequence at the same time.** This applies to every single piece of mutable state in Part 4.1. The fix is always one of:
- A single built-in atomic Redis command (`INCR`, `DECR`, `SET ... NX`), or
- A Lua script, when the operation needs more than one Redis command to happen as one indivisible unit.

## 5.2 Race condition #1 -- the failure counter

**The bug if done wrong:** if failure-counting were implemented as `count = GET(...)` in Python, then `count += 1`, then `SET(..., count)`, two requests failing at nearly the same instant could both read the same starting value, both compute the same incremented value, and both write back that same value -- silently losing one failure from the count. Under real concurrent load this could mean the breaker never trips even though the backend is clearly failing repeatedly.

**The fix:** `INCR` is atomic in Redis by design -- the read, the add, and the write happen as one indivisible step inside Redis itself. This is folded into Script 1 (Part 4.3) alongside the threshold check, because the threshold check and the possible state transition must also happen atomically relative to the increment (two concurrent failures must not both independently conclude "still below threshold" when their *combined* effect crosses it).

## 5.3 Race condition #2 -- the half-open test claim

**The bug if done wrong:** if the half-open logic were "if state is half_open and no test is currently running, then I am the test," implemented as a separate check-then-act sequence, multiple requests arriving in the same instant could all see "no test running yet" and all simultaneously decide they are the test -- sending a burst of traffic to a possibly-still-fragile backend, which is exactly what half-open testing exists to prevent.

**The fix:** `SET breaker:{service}:half_open_claim "1" NX EX 5` is atomic. If 100 requests call this in the same microsecond, Redis guarantees exactly one gets a success response and all 99 others get a failure response, with zero ambiguity or partial states possible. Whichever request's claim succeeds is unambiguously "the" test request; every other request takes Path B.

## 5.4 The bulkhead counter

`INCR`/`DECR` on `breaker:{service}:inflight` are each individually atomic, so no Lua script is required there -- but the **decrement must be guaranteed to run** even when the backend call fails or times out (i.e., implemented with a `try/finally`-equivalent pattern in code), or the in-flight count will drift upward over time and eventually make the bulkhead falsely report "full" forever.

---

# PART 6 — CONFIGURATION

## 6.1 How config values are determined and loaded

Per-service thresholds (`failure_threshold`, `window_seconds`, `cooldown_seconds`, `bulkhead_max_inflight`, `timeout_seconds`) are **fixed values chosen from evidence, not arbitrary defaults.** The intended process (to be carried out during the build, documented in the Decision Log once done -- Part 8):

1. Load test each fake backend in isolation (no proxy involved) with Locust to find its real concurrency ceiling -- the point where added concurrent load causes added latency or errors.
2. Set `bulkhead_max_inflight` per service at roughly 70% of that measured ceiling.
3. Set `failure_threshold` and `window_seconds` such that a real, sustained chaos-mode failure trips the breaker within a few seconds (not from one-off transient errors).
4. Set `cooldown_seconds` long enough that repeatedly toggling chaos on/off in a demo doesn't cause flapping, but short enough that a live demo doesn't require long waits (recommended starting point: 15 seconds).
5. Set `timeout_seconds` based on what a "slow" chaos mode is configured to simulate (Part 6.2) -- it must be shorter than the slow-mode delay, or the timeout would never actually fire.

These values are written into `config/services.yaml` and seeded into the Postgres `services` table once, at application startup, only if the table is empty. After that, the proxy reads thresholds from Postgres, not from the YAML file directly (see Part 4.2's "why `services` is a table" note).

**This is fixed config, not dynamically tunable from the dashboard, for this build** -- that was an explicit decision, not an oversight (see Part 8, Decision Log).

## 6.2 Fake backend chaos modes

Each fake backend's `POST /chaos` endpoint accepts:
```json
{"enabled": true, "mode": "timeout" | "error_500" | "slow"}
```
- `"error_500"`: every `/work` request immediately returns HTTP 500.
- `"timeout"`: every `/work` request hangs (sleeps) for longer than any reasonable `timeout_seconds` value (e.g. 30 seconds), so the proxy's own timeout is what fires.
- `"slow"`: every `/work` request succeeds but with an artificially long delay (e.g. 3-5 seconds) -- useful for demonstrating the bulkhead/in-flight limiting behavior distinctly from the failure-counting behavior.

`{"enabled": false}` turns chaos off regardless of `mode`, returning the backend to normal behavior (50-150ms successful responses).

## 6.3 Environment variables (exhaustive list)

| Variable | Used by | Purpose |
|---|---|---|
| `REDIS_URL` | proxy | Redis connection string |
| `DATABASE_URL` | proxy | Postgres connection string |
| `SERVICES_CONFIG_PATH` | proxy | Path to `config/services.yaml`, default `/app/config/services.yaml` |
| `PROXY_PORT` | proxy | Port the FastAPI app listens on, default `8000` |
| `BACKEND_PORT` | each fake backend | Port the fake backend listens on, default `8000` (each runs in its own container, so port collision across containers is fine) |
| `SERVICE_NAME` | each fake backend | Identifies which logical service this container instance represents (`payments-service` / `inventory-service` / `shipping-service`) -- same code, different env var per container |

No other environment variables exist in this system. Do not invent additional config surface without updating this section first.

---

# PART 7 — API SURFACE (every endpoint, exhaustively)

## 7.1 Proxy endpoints (real traffic)

| Method | Path | Request body | Response |
|---|---|---|---|
| `POST` | `/proxy/{service_name}` | Arbitrary JSON, forwarded as-is to the backend's `/work` if allowed | See Part 3 for the exact response per path (A/B/C) |

## 7.2 Admin / dashboard endpoints

| Method | Path | Request body | Response |
|---|---|---|---|
| `GET` | `/admin/services` | -- | List of all services with current state, failure count, and config |
| `GET` | `/admin/{service_name}/state` | -- | `{"service": str, "state": str, "failure_count": int, "cooldown_remaining_seconds": int or null}` |
| `POST` | `/admin/{service_name}/reset` | -- | Forces state to `closed`, clears failure counter, logs a `state_transitions` row with `reason = "manual_reset"` |
| `GET` | `/admin/{service_name}/events?limit=50` | -- | Combined, time-ordered list of recent `state_transitions` and `request_events` rows for that service |
| `POST` | `/admin/{service_name}/chaos` | `{"enabled": bool, "mode": str}` | Proxies this body through to that backend's own `/chaos` endpoint; returns the backend's response |
| `WS` | `/ws/events` | -- | Pushes `{"type": "state_change", "service": str, "from_state": str, "to_state": str, "reason": str, "occurred_at": str}` on every transition, to every connected client |

## 7.3 Fake backend endpoints (internal -- dashboard never calls these directly, only through `/admin/{service}/chaos`)

| Method | Path | Request body | Response |
|---|---|---|---|
| `GET` | `/work` | -- | Normal: `200 {"status": "ok", "service": str}` after 50-150ms. Chaos-mode behavior per Part 6.2. |
| `POST` | `/chaos` | `{"enabled": bool, "mode": str}` | `200 {"chaos_enabled": bool, "mode": str}` |

---

# PART 8 — DECISION LOG (every alternative considered, and why the chosen option won)

| Decision point | Alternatives considered | Chosen | Why |
|---|---|---|---|
| Where breaker state lives | In-process memory / Redis / Postgres | **Redis** | Must be fast (sub-ms) and shared consistently across multiple proxy replicas; in-process memory would let replicas disagree |
| Where audit history lives | Redis with long TTL / Postgres / both | **Postgres** | Needs durability across restarts and relational/aggregate queryability that Redis doesn't provide well |
| Failure counting strategy | Lifetime counter / fixed window / sliding window | **Sliding window** (via TTL-based reset) | Avoids permanent trips on stale old failures, and avoids under/over-sensitivity from a counter that never resets |
| Number of concurrent half-open test requests allowed | Allow N / allow exactly 1 | **Exactly 1** | Minimizes risk to a possibly-still-fragile recovering backend |
| Concurrency safety mechanism | Application-level distributed locks / Redis Lua scripts + atomic commands | **Redis Lua scripts + atomic commands** | Atomicity guaranteed at the Redis layer itself; no separate lock service needed |
| Breaker granularity | One global breaker / one breaker per backend | **Per-backend** | Bulkhead isolation principle -- one failing dependency must not affect protection for unrelated ones |
| How to simulate backend failure | Rely on a real flaky service / build fake backends with a chaos toggle | **Fake backends with `/chaos` toggle** | Predictable, reproducible, demo-safe, and necessary for a clean Locust comparison |
| Local Kubernetes tooling | `minikube` / `kind` / `k3d` | **`kind`** | Lightest weight, runs as plain Docker containers, fastest to set up/tear down on a normal laptop |
| Frontend live updates | Polling / WebSocket | **WebSocket** | State changes are event-driven, not periodic; polling adds latency and unnecessary load |
| Authentication on dashboard/proxy | Add basic auth / skip entirely | **Skip entirely** | Out of scope -- infra component demo, not a multi-user product |
| Bulkhead limit tunability | Fixed in config / dynamically tunable from dashboard | **Fixed in config** | Tunability is the easy part; the hard, unsolved part is deciding *what number* to set, which requires load-test-derived evidence (Part 6.1) rather than a UI slider. Dynamic tuning is a valid future upgrade but was deferred to keep scope honest -- see also Part 1.3. |
| Retry-on-failure responsibility | Proxy queues and retries internally / caller's responsibility | **Caller's responsibility** | Queueing reintroduces the slow, unpredictable waiting the breaker exists to eliminate, and risks serving stale data -- see Part 3.5 |
| What happens on Redis data loss | Assume worst (treat missing state as `open`) / assume best (treat missing state as `closed`) | **Assume `closed`** | Safer default -- re-discovers real failures quickly rather than requiring manual intervention to recover from an assumed-bad state that may not be accurate |

---

# PART 9 — FOLDER STRUCTURE

```
circuit-breaker-proxy/
|-- proxy/
|   |-- app/
|   |   |-- main.py                      # FastAPI app entrypoint, route registration
|   |   |-- config.py                    # Pydantic settings, reads env vars from Part 6.3
|   |   |-- breaker/
|   |   |   |-- state_machine.py         # High-level breaker decision logic (Part 3)
|   |   |   |-- lua_scripts.py           # The two Lua scripts from Part 4.3, loaded at startup
|   |   |   |-- redis_client.py          # Redis connection + key helpers (Part 4.1)
|   |   |-- api/
|   |   |   |-- proxy_routes.py          # POST /proxy/{service_name}
|   |   |   |-- admin_routes.py          # All /admin/... endpoints
|   |   |   |-- ws_routes.py             # /ws/events WebSocket endpoint
|   |   |-- db/
|   |   |   |-- models.py                # SQLAlchemy models matching Part 4.2 DDL exactly
|   |   |   |-- session.py               # DB session/engine setup
|   |   |   |-- init_db.py               # Creates tables, seeds services.yaml into services table (Part 6.1)
|   |   |-- services/
|   |       |-- proxy_service.py         # Orchestrates the full request lifecycle (Part 3)
|   |       |-- audit_service.py         # Async Postgres writers (Part 5.4 / cross-cutting async logging)
|   |-- config/
|   |   |-- services.yaml                # Per-service thresholds, seeded once (Part 6.1)
|   |-- tests/
|   |   |-- test_state_machine.py        # Unit tests for closed/open/half_open transitions
|   |   |-- test_concurrency.py          # Tests specifically targeting race conditions in Part 5
|   |   |-- test_api.py                  # Integration tests against the running API
|   |-- Dockerfile
|   |-- requirements.txt
|
|-- fake-backends/
|   |-- app/
|   |   |-- main.py                      # GET /work, POST /chaos (Part 6.2) -- same code, different SERVICE_NAME env var per container
|   |-- Dockerfile
|   |-- requirements.txt
|
|-- dashboard/
|   |-- src/
|   |   |-- components/
|   |   |   |-- ServiceCard.jsx          # One card per backend, color-coded by state
|   |   |   |-- EventTimeline.jsx        # Renders /admin/{service}/events
|   |   |   |-- ChaosControls.jsx        # Buttons calling /admin/{service}/chaos
|   |   |-- hooks/
|   |   |   |-- useBreakerSocket.js      # Connects to /ws/events, updates state live
|   |   |-- api/
|   |   |   |-- client.js                # Fetch wrappers for all /admin endpoints
|   |   |-- App.jsx
|   |-- Dockerfile
|   |-- package.json
|
|-- load-test/
|   |-- locustfile.py                    # The comparison test from Part 1.4, item 8
|
|-- k8s/
|   |-- proxy-deployment.yaml             # 2 replicas, per Part 11's deployment topology
|   |-- fake-backend-deployments.yaml     # 3 separate Deployments, 1 replica each
|   |-- redis-statefulset.yaml
|   |-- postgres-statefulset.yaml
|   |-- dashboard-deployment.yaml
|   |-- services.yaml                     # Kubernetes Service (ClusterIP) objects for internal DNS routing
|
|-- docker-compose.yml                    # Local dev -- all 5 component types on one Docker network
|-- README.md                             # Setup steps + demo script (Part 10 is the source for this)
|-- PROJECT_CONTEXT.md                    # This file
```

**Naming consistency rule:** the three fake backend service names (`payments-service`, `inventory-service`, `shipping-service`) must be used identically and exactly as: (a) container/Deployment names, (b) Kubernetes Service names, (c) the `name` column values in the Postgres `services` table, and (d) the keys used in `config/services.yaml`. Any mismatch between these four will break service lookups.

---

# PART 10 — DEMO SCRIPT (the literal sequence to perform once built)

1. Open the dashboard. All three services show `closed` (green).
2. Click "Trigger chaos" on `inventory-service`, mode `error_500`.
3. Send a few requests via `/proxy/inventory-service` (manual curl or a dashboard trigger button) -- watch the failure count climb live on the dashboard.
4. Once the threshold is crossed, watch `inventory-service`'s card flip to `open` (red) instantly over WebSocket, no page refresh.
5. Send another request -- show it returning in milliseconds with a `circuit_open` error, not a multi-second hang.
6. Wait out the cooldown -- watch the card flip to `half_open` (amber).
7. Turn chaos off on the backend, let the next request through (manually or naturally) -- show the test succeeding and the card flipping back to `closed` (green).
8. Open the event timeline -- show the full sequence of transitions just demonstrated, each with a real Postgres timestamp.
9. Run `locustfile.py` -- show the printed before/after latency comparison number.

---

# PART 11 — DEPLOYMENT TOPOLOGY

## 11.1 Local development (`docker-compose.yml`)
All five component types run as containers on one shared Docker network. The proxy and fake backends address each other by container name (e.g. `http://inventory-service:8000`), matching Part 9's naming consistency rule.

## 11.2 Kubernetes (local `kind` cluster)

| Component | Resource type | Replicas | Notes |
|---|---|---|---|
| Circuit Breaker Proxy | Deployment | **2** | Deliberately more than 1 -- this is what proves Redis-backed shared state actually works across replicas |
| Each fake backend | Deployment | 1 each (3 total Deployments) | Not testing backend-side load balancing, only the proxy's behavior toward a backend |
| Redis | StatefulSet | 1 | Single instance; clustering is explicitly out of scope (Part 1.3) |
| Postgres | StatefulSet | 1 | Persistent volume claim for durability across pod restarts |
| React Dashboard | Deployment | 1 | Static build served behind a simple web server container |

Internal routing uses Kubernetes `Service` objects (ClusterIP) addressed by the same names used in Docker Compose and `services.yaml`, resolved via Kubernetes DNS instead of Docker's network.

---

*End of specification. If any code or future addition contradicts this document, this document wins -- update it explicitly in the same change, never let drift accumulate silently.*
