from typing import Literal

from app.breaker.lua_scripts import (
    resolve_half_open_test,
    transition_open_to_half_open_if_ready,
    try_claim_half_open_test,
)
from app.breaker.redis_client import get_redis, state_key


RequestPath = Literal["A", "B", "C"]


async def decide_path(service: str) -> RequestPath:
    state = await get_redis().get(state_key(service))

    if state is None or state == "closed":
        return "A"

    if state == "open":
        state = await transition_open_to_half_open_if_ready(service)
        if state == "open":
            return "B"

    if state == "half_open":
        if await try_claim_half_open_test(service):
            return "C"
        return "B"

    raise ValueError(f"Invalid breaker state for {service}: {state}")


async def reset_breaker(service: str) -> str:
    return await resolve_half_open_test(service, "success", cooldown_seconds=0)
