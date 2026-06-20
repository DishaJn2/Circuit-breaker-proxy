import time
from collections.abc import Awaitable, Callable
from typing import Any

from redis.asyncio import Redis

from app.breaker.redis_client import (
    cooldown_until_key,
    failures_key,
    get_redis,
    half_open_claim_key,
    state_key,
)


RECORD_FAILURE_SCRIPT = """
local new_count = redis.call('INCR', KEYS[1])
if new_count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
if new_count >= tonumber(ARGV[2]) then
    redis.call('SET', KEYS[2], 'open')
    redis.call('SET', KEYS[3], tonumber(ARGV[4]) + tonumber(ARGV[3]))
    return 'tripped'
end
return 'still_closed'
"""


RESOLVE_HALF_OPEN_TEST_SCRIPT = """
redis.call('DEL', KEYS[1])
if ARGV[1] == 'success' then
    redis.call('SET', KEYS[2], 'closed')
    redis.call('DEL', KEYS[3])
    return 'closed'
end
redis.call('SET', KEYS[2], 'open')
redis.call('SET', KEYS[4], tonumber(ARGV[3]) + tonumber(ARGV[2]))
return 'reopened'
"""


TRANSITION_TO_HALF_OPEN_SCRIPT = """
local state = redis.call('GET', KEYS[1])
if state ~= 'open' then
    return state or 'closed'
end
local cooldown_until = tonumber(redis.call('GET', KEYS[2]) or '0')
if tonumber(ARGV[1]) >= cooldown_until then
    redis.call('SET', KEYS[1], 'half_open')
    return 'half_open'
end
return 'open'
"""


Script = Callable[..., Awaitable[Any]]
_record_failure_script: Script | None = None
_resolve_half_open_test_script: Script | None = None
_transition_to_half_open_script: Script | None = None


def register_lua_scripts(redis: Redis) -> None:
    global _record_failure_script
    global _resolve_half_open_test_script
    global _transition_to_half_open_script

    _record_failure_script = redis.register_script(RECORD_FAILURE_SCRIPT)
    _resolve_half_open_test_script = redis.register_script(
        RESOLVE_HALF_OPEN_TEST_SCRIPT
    )
    _transition_to_half_open_script = redis.register_script(
        TRANSITION_TO_HALF_OPEN_SCRIPT
    )


def _require_script(script: Script | None) -> Script:
    if script is None:
        raise RuntimeError("Lua scripts have not been registered")
    return script


async def record_failure(
    service: str,
    window_seconds: int,
    failure_threshold: int,
    cooldown_seconds: int,
) -> str:
    result = await _require_script(_record_failure_script)(
        keys=[
            failures_key(service),
            state_key(service),
            cooldown_until_key(service),
        ],
        args=[
            window_seconds,
            failure_threshold,
            cooldown_seconds,
            int(time.time()),
        ],
        client=get_redis(),
    )
    return str(result)


async def resolve_half_open_test(
    service: str,
    outcome: str,
    cooldown_seconds: int,
) -> str:
    if outcome not in {"success", "failure"}:
        raise ValueError("outcome must be 'success' or 'failure'")

    result = await _require_script(_resolve_half_open_test_script)(
        keys=[
            half_open_claim_key(service),
            state_key(service),
            failures_key(service),
            cooldown_until_key(service),
        ],
        args=[outcome, cooldown_seconds, int(time.time())],
        client=get_redis(),
    )
    return str(result)


async def transition_open_to_half_open_if_ready(service: str) -> str:
    result = await _require_script(_transition_to_half_open_script)(
        keys=[state_key(service), cooldown_until_key(service)],
        args=[int(time.time())],
        client=get_redis(),
    )
    return str(result)


async def try_claim_half_open_test(service: str) -> bool:
    claimed = await get_redis().set(
        half_open_claim_key(service),
        "1",
        nx=True,
        ex=5,
    )
    return bool(claimed)
