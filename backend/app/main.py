from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import ask, connections, dashboards, explore, insights, predict
from app.storage import init_storage


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_storage()
    yield


app = FastAPI(title="QueryPilot", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(connections.router)
app.include_router(explore.router)
app.include_router(ask.router)
app.include_router(dashboards.router)
app.include_router(insights.router)
app.include_router(predict.router)


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}
