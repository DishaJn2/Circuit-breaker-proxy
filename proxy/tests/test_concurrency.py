import asyncio
import os
from uuid import uuid4

import pytest
import pytest_asyncio

from app.breaker.lua_scripts import record_failure, try_claim_half_open_test
from app.breaker.redis_client import (
    close_redis,
    cooldown_until_key,
    failures_key,
    half_open_claim_key,
    inflight_key,
    increment_inflight,
    decrement_inflight,
    initialize_redis,
    state_key,
)


@pytest_asyncio.fixture
async def redis_connection():
    redis = await initialize_redis(os.environ["REDIS_URL"])
    yield redis
    await close_redis()


def service_name(label: str) -> str:
    return f"test-{label}-{uuid4().hex}"


@pytest.mark.asyncio
async def test_concurrent_failures_are_counted_exactly(redis_connection):
    service = service_name("failures")
    concurrent_failures = 50

    results = await asyncio.gather(
        *(
            record_failure(
                service,
                window_seconds=30,
                failure_threshold=concurrent_failures + 1,
                cooldown_seconds=15,
            )
            for _ in range(concurrent_failures)
        )
    )

    assert results == ["still_closed"] * concurrent_failures
    assert int(await redis_connection.get(failures_key(service))) == concurrent_failures

    await redis_connection.delete(
        failures_key(service),
        state_key(service),
        cooldown_until_key(service),
    )


@pytest.mark.asyncio
async def test_exactly_one_concurrent_half_open_claim_succeeds(redis_connection):
    service = service_name("claim")

    results = await asyncio.gather(
        *(try_claim_half_open_test(service) for _ in range(100))
    )

    assert sum(results) == 1
    await redis_connection.delete(half_open_claim_key(service))


@pytest.mark.asyncio
async def test_concurrent_bulkhead_pairs_restore_starting_value(redis_connection):
    service = service_name("bulkhead")
    starting_value = 7
    await redis_connection.set(inflight_key(service), starting_value)

    async def use_slot() -> None:
        await increment_inflight(service)
        try:
            await asyncio.sleep(0)
        finally:
            await decrement_inflight(service)

    await asyncio.gather(*(use_slot() for _ in range(100)))

    assert int(await redis_connection.get(inflight_key(service))) == starting_value
    await redis_connection.delete(inflight_key(service))
