import asyncpg


DDL = """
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
    path_taken      TEXT NOT NULL,
    outcome         TEXT,
    latency_ms      INTEGER NOT NULL,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_requests_service_time ON request_events(service_id, occurred_at DESC);
"""


def _asyncpg_url(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def initialize_database(database_url: str) -> None:
    connection = await asyncpg.connect(_asyncpg_url(database_url))
    try:
        tables_exist = await connection.fetchval(
            "SELECT to_regclass('public.services') IS NOT NULL"
        )
        if not tables_exist:
            async with connection.transaction():
                await connection.execute(DDL)
    finally:
        await connection.close()
