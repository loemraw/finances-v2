"""FastAPI application factory with CORS and optional single-origin SPA serving."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import models
from .config import Settings, get_settings
from .db import Base, build_engine, build_session_factory
from .ledger import install_ledger_triggers
from .routers.api import router as api_router


def create_app(settings: Settings | None = None) -> FastAPI:
    _ = models.__all__
    cfg = settings or get_settings()
    engine = build_engine(cfg.database_url)
    session_factory = build_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            install_ledger_triggers(conn, Base.metadata)
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="finances-v2 API",
        version=cfg.app_version,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.engine = engine
    app.state.session_factory = session_factory

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list(),
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router)

    if cfg.web_dir and cfg.web_dir.is_dir():
        _mount_spa(app, cfg.web_dir)

    return app


def _mount_spa(app: FastAPI, web_dir: Path) -> None:
    app_assets = web_dir / "_app"
    if app_assets.is_dir():
        app.mount("/_app", StaticFiles(directory=app_assets), name="spa_assets")

    index_file = web_dir / "index.html"

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/") or full_path == "api":
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (web_dir / full_path).resolve()
        if full_path and candidate.is_file() and web_dir.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index_file)


app = create_app()
