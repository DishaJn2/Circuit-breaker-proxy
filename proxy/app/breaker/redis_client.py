from redis.asyncio import Redis


_redis: Redis | None = None


def key_prefix(service: str) -> str:
    return f"breaker:{service}"


def state_key(service: str) -> str:
    return f"{key_prefix(service)}:state"


def failures_key(service: str) -> str:
    return f"{key_prefix(service)}:failures"


def half_open_claim_key(service: str) -> str:
    return f"{key_prefix(service)}:half_open_claim"


def cooldown_until_key(service: str) -> str:
    return f"{key_prefix(service)}:cooldown_until"


def inflight_key(service: str) -> str:
    return f"{key_prefix(service)}:inflight"


async def initialize_redis(redis_url: str) -> Redis:
    global _redis

    _redis = Redis.from_url(redis_url, decode_responses=True)
    await _redis.ping()

    from app.breaker.lua_scripts import register_lua_scripts

    register_lua_scripts(_redis)
    return _redis


def get_redis() -> Redis:
    if _redis is None:
        raise RuntimeError("Redis has not been initialized")
    return _redis


async def close_redis() -> None:
    global _redis

    if _redis is not None:
        await _redis.aclose()
        _redis = None


async def increment_inflight(service: str) -> int:
    return int(await get_redis().incr(inflight_key(service)))


async def decrement_inflight(service: str) -> int:
    return int(await get_redis().decr(inflight_key(service)))


async def get_inflight(service: str) -> int:
    value = await get_redis().get(inflight_key(service))
    return int(value or 0)
