"""HTTP API (FastAPI) and the static web app."""

from __future__ import annotations

import contextlib
import logging
from html import escape
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .config import SIGNALS
from .engine import Engine, UnknownReader
from .images import ImageError, ImageProxy, cover_svg
from .session import COOKIE, MAX_AGE, Signer, session_key

log = logging.getLogger("fanlight")

STATIC = Path(__file__).parent / "web" / "static"
Action = Literal["view", "open", "like", "save", "hide"]


class ReaderIn(BaseModel):
    name: str = Field(default="Reader", max_length=60)
    languages: list[str] = Field(default_factory=lambda: ["english"], min_length=1, max_length=4)
    categories: list[str] = Field(default_factory=list, max_length=60)


class ReaderPatch(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    languages: list[str] | None = Field(default=None, min_length=1, max_length=4)
    categories: list[str] | None = Field(default=None, max_length=60)


class EventIn(BaseModel):
    article_id: str = Field(max_length=64)
    action: Action


class EventsIn(BaseModel):
    events: list[EventIn] = Field(min_length=1, max_length=200)


class DeckIn(BaseModel):
    events: list[EventIn] = Field(default_factory=list, max_length=200)
    k: int = Field(default=8, ge=1, le=30)
    break_from_habits: bool = False


#: The swipe deck shows one story at a time, so it needs more variety than a
#: 20-story page (the default 0.25), or a couple of likes lock it onto one topic.
DECK_OVERRIDES = {"hide_seen": True, "require_image": True, "diversity": 0.6}


class EngineSlot:
    """Stands in for the engine while it loads in the background (``background_start``).

    Until :meth:`fill` is called the app answers health checks, serves the static
    pages, shows a "starting up" page at ``/`` and answers the API with 503 and
    Retry-After, which the demo page already waits out. After that every
    attribute comes from the real engine.
    """

    def __init__(self, note: str = "") -> None:
        self._engine: Engine | None = None
        self.error: str | None = None
        #: The host's note shown while waking up (``FANLIGHT_HOSTING_NOTE``).
        self.note = note

    def fill(self, engine: Engine) -> None:
        self._engine = engine

    def fail(self, exc: BaseException) -> None:
        self.error = f"{type(exc).__name__}: {exc}"

    @property
    def ready(self) -> bool:
        return self._engine is not None

    def __getattr__(self, name: str) -> Any:
        engine = self.__dict__.get("_engine")
        if engine is None:
            raise RuntimeError("the engine is still loading")
        return getattr(engine, name)


_STARTING_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#1C1029"><meta http-equiv="refresh" content="4">
<title>Fanlight is waking up</title>
<script>try { if (localStorage.getItem("fanlight:demo") === "1") location.replace("/demo"); } catch (e) {}</script>
<style>
@font-face { font-family: "Limelight"; src: url("/static/fonts/limelight-latin-400-normal.woff2") format("woff2"); font-display: swap; }
@font-face { font-family: "Jost"; src: url("/static/fonts/jost-latin-400-normal.woff2") format("woff2"); font-weight: 400; font-display: swap; }
@font-face { font-family: "Jost"; src: url("/static/fonts/jost-latin-500-normal.woff2") format("woff2"); font-weight: 500; font-display: swap; }
html, body { height: 100%; margin: 0; background: #1C1029; color: #F1E9F7; }
body { display: grid; place-items: center; font: 400 1.05rem/1.5 "Jost", "Segoe UI", system-ui, sans-serif; text-align: center; padding: 1.5rem; }
h1 { font: 400 2.6rem/1 "Limelight", Georgia, serif; color: #D9B46A; margin: 0 0 1rem; }
p { color: #B9A8CF; max-width: 30ch; margin: 0 auto; }
.note { max-width: 34ch; margin: 2.2rem auto 0; padding-top: 1.4rem; border-top: 1px solid #4B2F6B; text-align: left; }
.note h2 { font: 500 .95rem/1.3 "Jost", "Segoe UI", system-ui, sans-serif; color: #D9B46A; margin: 0 0 .4rem; }
.note p { font-size: .92rem; max-width: none; margin: 0; }
.note .by { margin-top: .6rem; color: #D9B46A; font-style: italic; }
</style></head>
<body><main><h1>Fanlight</h1><p>{message}</p>{note}</main></body></html>"""


def _note_html(note: str) -> str:
    """The host's note as HTML: the last line, if there are several, is the signature."""
    if not note:
        return ""
    lines = [line.strip() for line in note.strip().splitlines() if line.strip()]
    body, by = (lines[:-1], lines[-1]) if len(lines) > 1 else (lines, "")
    signature = f'<p class="by">{escape(by)}</p>' if by else ""
    return f'<aside class="note"><h2>Why the wait?</h2><p>{escape(" ".join(body))}</p>{signature}</aside>'


def create_app(engine: Engine | EngineSlot) -> FastAPI:
    app = FastAPI(
        title="Fanlight",
        version=__version__,
        description="Transparent, personalised news ranking.",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.engine = engine
    images = ImageProxy()
    app.state.images = images

    if isinstance(engine, EngineSlot):

        @app.middleware("http")
        async def _starting(request: Request, call_next: Any) -> Response:
            if engine.ready:
                return await call_next(request)
            path = request.url.path
            if engine.error:
                message = f"Fanlight could not load the news. {engine.error}"
            else:
                message = (
                    "Waking up and fetching today's news. This takes a minute or two after a quiet spell."
                )
            if path == "/healthz":
                return JSONResponse({"ok": engine.error is None, "ready": False, "articles": 0})
            if path.startswith("/api/"):
                return JSONResponse(
                    {"detail": message, "starting": engine.error is None, "note": engine.note},
                    status_code=503,
                    headers={"Retry-After": "5"},
                )
            if path == "/":
                page = _STARTING_PAGE.replace("{message}", escape(message)).replace(
                    "{note}", _note_html(engine.note)
                )
                return HTMLResponse(page, headers={"Cache-Control": "no-store"})
            return await call_next(request)  # the demo page and static files work while loading

    @app.exception_handler(UnknownReader)
    async def _unknown(_: Request, exc: UnknownReader) -> JSONResponse:
        return JSONResponse({"detail": f"No reader with id {exc.args[0]!r}"}, status_code=404)

    @app.exception_handler(ValueError)
    async def _invalid(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(PermissionError)
    async def _forbidden(_: Request, exc: PermissionError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=403)

    # ------------------------------------------------------------------ #

    @app.get("/healthz", include_in_schema=False)
    def health() -> dict[str, Any]:
        return {"ok": True, "articles": engine.index.size}

    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        return engine.meta()

    @app.get("/api/readers")
    def readers(
        limit: Annotated[int, Query(ge=1, le=500)] = 60,
        ids: Annotated[str | None, Query(max_length=2000, description="Comma-separated reader ids")] = None,
    ) -> list[dict[str, Any]]:
        if ids is not None:
            return engine.list_readers(ids=[x for x in ids.split(",") if x][:20])
        if engine.settings.public:
            return []  # in public mode nobody can list other people's readers
        return engine.list_readers(limit)

    @app.post("/api/readers", status_code=201)
    def create_reader(body: ReaderIn) -> dict[str, Any]:
        profile = engine.create_reader(body.name, body.languages, body.categories)
        return engine.describe_reader(profile.id)

    @app.get("/api/readers/{reader_id}")
    def reader(reader_id: str) -> dict[str, Any]:
        return engine.describe_reader(reader_id)

    @app.patch("/api/readers/{reader_id}")
    def update_reader(reader_id: str, body: ReaderPatch) -> dict[str, Any]:
        engine.update_reader(reader_id, body.name, body.languages, body.categories)
        return engine.describe_reader(reader_id)

    @app.delete("/api/readers/{reader_id}", status_code=204)
    def delete_reader(reader_id: str) -> None:
        engine.delete_reader(reader_id)

    # The demo's reader, remembered by a signed cookie ------------------- #

    signer: list[Signer] = []  # made on first use: the key comes from the engine's settings

    def _signer() -> Signer:
        if not signer:
            signer.append(Signer(session_key(engine.settings)))
        return signer[0]

    def _cookie_reader(request: Request) -> str | None:
        return _signer().unsign(request.cookies.get(COOKIE))

    def _set_cookie(request: Request, response: Response, reader_id: str) -> None:
        https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").startswith(
            "https"
        )
        response.set_cookie(
            COOKIE,
            _signer().sign(reader_id),
            max_age=MAX_AGE,
            path="/",
            httponly=True,
            samesite="lax",
            secure=https,
        )

    def _session_body(reader_id: str) -> dict[str, Any]:
        return {"reader": engine.describe_reader(reader_id), **engine.deck_state(reader_id)}

    @app.get("/api/demo/session")
    def demo_session(request: Request, response: Response) -> dict[str, Any]:
        """The reader this browser was last time, with their saved stories, or
        ``{"reader": null}`` for a first visit. Each visit renews the cookie."""
        response.headers["Cache-Control"] = "no-store"
        reader_id = _cookie_reader(request)
        if reader_id:
            try:
                body = _session_body(reader_id)
            except UnknownReader:
                response.delete_cookie(COOKIE, path="/")
            else:
                _set_cookie(request, response, reader_id)
                return body
        elif COOKIE in request.cookies:
            response.delete_cookie(COOKIE, path="/")
        return {"reader": None, "saved": [], "tally": None}

    @app.post("/api/demo/session", status_code=201)
    def start_demo_session(request: Request, response: Response, body: ReaderIn) -> dict[str, Any]:
        """A new demo reader for this browser. One it had before is deleted."""
        old = _cookie_reader(request)
        profile = engine.create_reader(body.name, body.languages, body.categories)
        if old and old != profile.id:
            with contextlib.suppress(UnknownReader, PermissionError):
                engine.delete_reader(old)
        _set_cookie(request, response, profile.id)
        response.headers["Cache-Control"] = "no-store"
        return _session_body(profile.id)

    @app.delete("/api/demo/session", status_code=204)
    def end_demo_session(request: Request) -> Response:
        """Reset the demo: forget this browser's reader and everything it did."""
        reader_id = _cookie_reader(request)
        if reader_id:
            with contextlib.suppress(UnknownReader, PermissionError):
                engine.delete_reader(reader_id)
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/api/readers/{reader_id}/feed")
    def feed(
        reader_id: str,
        k: Annotated[int, Query(ge=1, le=100)] = 20,
        category: Annotated[list[str] | None, Query()] = None,
        diversity: Annotated[float | None, Query(ge=0, le=1)] = None,
        discovery: Annotated[float | None, Query(ge=0, le=0.5)] = None,
        half_life_hours: Annotated[float | None, Query(ge=1, le=2160)] = None,
        hide_read: bool | None = None,
        hide_seen: bool | None = None,
        require_image: bool | None = None,
        break_from_habits: bool | None = None,
        w_category: Annotated[float | None, Query(ge=0, le=10)] = None,
        w_tags: Annotated[float | None, Query(ge=0, le=10)] = None,
        w_content: Annotated[float | None, Query(ge=0, le=10)] = None,
        w_freshness: Annotated[float | None, Query(ge=0, le=10)] = None,
        w_source: Annotated[float | None, Query(ge=0, le=10)] = None,
        w_popularity: Annotated[float | None, Query(ge=0, le=10)] = None,
    ) -> dict[str, Any]:
        given = locals()
        weights = {s: given[f"w_{s}"] for s in SIGNALS if given[f"w_{s}"] is not None}
        overrides: dict[str, Any] = {
            "diversity": diversity,
            "discovery": discovery,
            "half_life_hours": half_life_hours,
            "hide_read": hide_read,
            "hide_seen": hide_seen,
            "require_image": require_image,
            "break_from_habits": break_from_habits,
        }
        if weights:
            overrides["weights"] = weights
        return engine.feed(reader_id, k=k, overrides=overrides, categories=category)

    @app.post("/api/readers/{reader_id}/events")
    def record(reader_id: str, body: EventsIn) -> dict[str, int]:
        stored = engine.record(reader_id, [(e.article_id, e.action) for e in body.events])
        return {"stored": stored}

    @app.post("/api/readers/{reader_id}/deck")
    def deck(reader_id: str, body: DeckIn) -> dict[str, Any]:
        """Log the swipes and return the next cards in one round trip: unseen stories
        with images, ranked with the swipes already counted."""
        if body.events:
            engine.record(reader_id, [(e.article_id, e.action) for e in body.events])
        overrides = {**DECK_OVERRIDES, "break_from_habits": body.break_from_habits}
        return engine.feed(reader_id, k=body.k, overrides=overrides)

    @app.delete("/api/readers/{reader_id}/events")
    def undo(reader_id: str, body: Annotated[EventIn, Body()]) -> dict[str, int]:
        return {"removed": engine.undo(reader_id, body.article_id, body.action)}

    @app.delete("/api/readers/{reader_id}/history")
    def reset(reader_id: str) -> dict[str, int]:
        return {"removed": engine.reset_history(reader_id)}

    @app.get("/api/feeds")
    def feeds() -> dict[str, Any]:
        if engine.live is None:
            raise HTTPException(404, "Live feeds are off. Start the server with --source live.")
        return engine.live.status()

    @app.get("/api/articles/{article_id}")
    def article(article_id: str) -> dict[str, Any]:
        i = engine.index.position.get(article_id)
        if i is None:
            raise HTTPException(404, f"No article with id {article_id!r}")
        return engine.article_json(i)

    @app.get("/api/articles/{article_id}/image")
    def article_image(article_id: str) -> Response:
        """The story's image, fetched once and cached (or drawn, for synthetic stories)."""
        found = engine.image_of(article_id)
        if found is None:
            raise HTTPException(404, f"No image for article {article_id!r}")
        url, category = found
        cache = {"Cache-Control": "public, max-age=86400, immutable"}
        if url.startswith("art:"):
            return Response(cover_svg(article_id, category), media_type="image/svg+xml", headers=cache)
        try:
            body, kind = images.get(url)
        except ImageError as exc:
            raise HTTPException(502, f"Image unavailable: {exc}") from exc
        return Response(body, media_type=kind, headers=cache)

    # ------------------------------------------------------------------ #
    # Web app
    # ------------------------------------------------------------------ #

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/demo", include_in_schema=False)
    def demo() -> FileResponse:
        return FileResponse(STATIC / "demo.html", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    return app
