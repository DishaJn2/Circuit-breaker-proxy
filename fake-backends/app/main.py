import asyncio
import os
from typing import Any

from fastapi import FastAPI


app = FastAPI(title="Fake Backend")
service_name = os.environ["SERVICE_NAME"]
chaos_configuration: dict[str, Any] = {"enabled": False}


@app.get("/work")
async def work() -> dict[str, str]:
    await asyncio.sleep(0.1)
    return {"status": "ok", "service": service_name}


@app.post("/chaos")
async def chaos(configuration: dict[str, Any]) -> dict[str, Any]:
    chaos_configuration.clear()
    chaos_configuration.update(configuration)
    return chaos_configuration
