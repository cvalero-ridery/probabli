"""
main.py — FastAPI application entry point.

Manages the asyncpg connection pool lifecycle via FastAPI lifespan.
The pool is created once at startup and shared across all requests.

Run with uvicorn:
    uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.routes import health, predictions, push, drivers, connections, pipeline, climate
from infrastructure.config.settings import get_settings
from infrastructure.database.db_pool import create_pool, close_pool

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage asyncpg pool: create on startup, close on shutdown."""
    await create_pool()
    yield
    await close_pool()


app = FastAPI(
    title="prob-connect API",
    description="Driver Connectivity Prediction API",
    version="3.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(predictions.router)
app.include_router(push.router)
app.include_router(drivers.router)
app.include_router(connections.router)
app.include_router(pipeline.router)
app.include_router(climate.router)
