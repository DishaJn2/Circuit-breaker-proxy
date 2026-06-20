import os
import time
from uuid import uuid4

import pytest
import pytest_asyncio

from app.breaker.lua_scripts import record_failure, resolve_half_open_test
from app.breaker.redis_client import (
    close_redis,
    cooldown_until_key,
    failures_key,
    half_open_claim_key,
    initialize_redis,
    state_key,
)
from app.breaker.state_machine import decide_path, reset_breaker


@pytest_asyncio.fixture
async def redis_connection():
    redis = await initialize_redis(os.environ["REDIS_URL"])
    yield redis
    await close_redis()


def service_name(label: str) -> str:
    return f"test-{label}-{uuid4().hex}"


@pytest.mark.asyncio
async def test_missing_state_is_treated_as_closed_path_a(redis_connection):
    service = service_name("missing")

    assert await decide_path(service) == "A"


@pytest.mark.asyncio
async def test_closed_to_open_on_failure_threshold_exceeded(redis_connection):
    service = service_name("threshold")

    results = [
        await record_failure(service, 10, 5, 15)
        for _ in range(5)
    ]

    assert results == ["still_closed"] * 4 + ["tripped"]
    assert await redis_connection.get(state_key(service)) == "open"

    await redis_connection.delete(
        failures_key(service),
        state_key(service),
        cooldown_until_key(service),
    )


@pytest.mark.asyncio
async def test_open_stays_rejected_before_cooldown(redis_connection):
    service = service_name("cooldown-active")
    await redis_connection.set(state_key(service), "open")
    await redis_connection.set(cooldown_until_key(service), int(time.time()) + 30)

    assert await decide_path(service) == "B"
    assert await redis_connection.get(state_key(service)) == "open"

    await redis_connection.delete(state_key(service), cooldown_until_key(service))


@pytest.mark.asyncio
async def test_open_to_half_open_after_cooldown(redis_connection):
    service = service_name("cooldown-elapsed")
    await redis_connection.set(state_key(service), "open")
    await redis_connection.set(cooldown_until_key(service), int(time.time()) - 1)

    assert await decide_path(service) == "C"
    assert await redis_connection.get(state_key(service)) == "half_open"

    await redis_connection.delete(
        state_key(service),
        cooldown_until_key(service),
        half_open_claim_key(service),
    )


@pytest.mark.asyncio
async def test_half_open_to_closed_when_test_succeeds(redis_connection):
    service = service_name("half-open-success")
    await redis_connection.set(state_key(service), "half_open")
    await redis_connection.set(failures_key(service), 5)
    await redis_connection.set(half_open_claim_key(service), "1", ex=5)

    assert await resolve_half_open_test(service, "success", 15) == "closed"
    assert await redis_connection.get(state_key(service)) == "closed"
    assert await redis_connection.get(failures_key(service)) is None
    assert await redis_connection.get(half_open_claim_key(service)) is None

    await redis_connection.delete(state_key(service))


@pytest.mark.asyncio
async def test_half_open_to_open_when_test_fails(redis_connection):
    service = service_name("half-open-failure")
    before = int(time.time())
    await redis_connection.set(state_key(service), "half_open")
    await redis_connection.set(half_open_claim_key(service), "1", ex=5)

    assert await resolve_half_open_test(service, "failure", 15) == "reopened"
    assert await redis_connection.get(state_key(service)) == "open"
    assert int(await redis_connection.get(cooldown_until_key(service))) >= before + 15
    assert await redis_connection.get(half_open_claim_key(service)) is None

    await redis_connection.delete(state_key(service), cooldown_until_key(service))


@pytest.mark.asyncio
async def test_manual_reset_returns_breaker_to_closed(redis_connection):
    service = service_name("manual-reset")
    await redis_connection.set(state_key(service), "open")
    await redis_connection.set(failures_key(service), 5)

    assert await reset_breaker(service) == "closed"
    assert await redis_connection.get(state_key(service)) == "closed"
    assert await redis_connection.get(failures_key(service)) is None

    await redis_connection.delete(state_key(service))
