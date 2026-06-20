import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from app.breaker.redis_client import close_redis, initialize_redis
from app.config import get_settings
from app.db.init_db import initialize_database


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    try:
        await initialize_redis(settings.redis_url)
        logger.info("Connected to Redis")
        await initialize_database(settings.database_url)
        logger.info("Postgres schema initialized")
        yield
    finally:
        await close_redis()


app = FastAPI(title="Circuit Breaker Resilience Proxy", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
