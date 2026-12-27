"""The FastAPI app: the API on the books, and the built pages at the same address."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .books import Books
from .config import Settings, get_settings
from .routers.api import router as api_router
from .routers.deps import answer_errors
from .routers.guard import WriteGuard
from .services.bank_sync import Banks
from .services.overview import UNEXPLAINED
from .services.schedule import at_times


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    banks = Banks(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.books = books = open_books(cfg)
        with at_times(cfg.sync_time_list(), partial(banks.sync_due, books)):
            yield

    app = FastAPI(title="finances-v2 API", version=cfg.app_version, lifespan=lifespan)
    app.state.settings = cfg
    app.state.banks = banks
    answer_errors(app)
    app.add_middleware(WriteGuard, allowed_origins=cfg.cors_origin_list())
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


def open_books(settings: Settings) -> Books:
    """The books in BOOKS_DIR, or new ones if there's nothing there yet."""
    folder, hledger = settings.books_dir, settings.hledger_bin
    if folder.is_dir() and any(folder.glob("*.journal")):
        return Books.open(folder, hledger=hledger)
    return Books.create(folder, hledger=hledger, accounts=[UNEXPLAINED])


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
