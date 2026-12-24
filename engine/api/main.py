"""FastAPI entry point. Run: uv run uvicorn engine.api.main:app --port 8100 --reload"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from engine.config import get_settings
from engine.db import create_tables

from .routes import router

logging.basicConfig(level=get_settings().log_level,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await run_in_threadpool(create_tables)
    yield


app = FastAPI(title="Mail Engine", lifespan=lifespan)
app.include_router(router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
