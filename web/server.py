"""HTTP layer for the drill UI. Run with: python -m web"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from web.service import Service

HERE = Path(__file__).parent
CHESSGROUND = HERE / "node_modules" / "chessground"
SOUNDS = HERE / "sounds"


class BuildRequest(BaseModel):
    name: str
    color: str
    moves: list[str]


class ModelStartRequest(BaseModel):
    key: str
    skip: int = 0


class GuessRequest(BaseModel):
    fen: str
    guess: str
    game: str


class SessionRequest(BaseModel):
    title: str = ""
    spec: dict
    prompt: str | None = None


class SessionPatch(BaseModel):
    title: str | None = None
    context: str | None = None
    archived: bool | None = None


class MovesRequest(BaseModel):
    moves: list[str] = []
    session: str | None = None


class ParseRequest(BaseModel):
    text: str
    use_model: bool = True


class AnswerRequest(BaseModel):
    key: str
    uci: str
    ms: int | None = None


class PlayStart(BaseModel):
    fen: str | None = None
    moves: list[str] | None = None  # UCI from the start, when there is no FEN
    color: str | None = None
    session: str | None = None
    line: list[str] | None = None  # SAN that led to `fen`, for the coach's context


class LinePlayed(BaseModel):
    mistakes: int = 0


class PlayMove(BaseModel):
    uci: str


def create_app(service: Service) -> FastAPI:
    app = FastAPI(title="LogiChess", docs_url=None, redoc_url=None)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Without this an unexpected failure (say, Stockfish timing out on
        # start) reaches the page as plain "Internal Server Error", which the
        # front end cannot read as JSON. Say what failed instead.
        logging.getLogger("web").exception("%s failed", request.url.path)
        return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"[:300]}, status_code=500)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(HERE / "static" / "index.html")

    @app.get("/api/state")
    def state() -> dict:
        return service.state()

    @app.get("/api/position")
    def position(moves: str = "") -> dict:
        try:
            return service.position([m for m in moves.split(",") if m])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/build")
    def build(req: BuildRequest) -> dict:
        try:
            job = service.start_build(req.name, req.color, req.moves)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"job": job.id}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str) -> dict:
        j = service.jobs.get(job_id)
        if j is None:
            raise HTTPException(404, "no such job")
        return {"status": j.status, "message": j.message, "name": j.name, "result": j.result}

    @app.get("/api/gaps/{rep}")
    def gaps(rep: str, limit: int = 10) -> dict:
        try:
            return service.gaps(rep, limit)
        except KeyError as e:
            raise HTTPException(404, "no such repertoire") from e

    @app.post("/api/model/{rep}/start")
    def model_start(rep: str, req: ModelStartRequest) -> dict:
        try:
            return service.model_start(rep, req.key, req.skip)
        except KeyError as e:
            raise HTTPException(404, "no such card") from e

    @app.post("/api/model/guess")
    def model_guess(req: GuessRequest) -> dict:
        try:
            return service.model_guess(req.fen, req.guess, req.game)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/drill/{rep}/next")
    def next_card(rep: str, new_per_day: int = 12) -> dict:
        return service.next_card(rep, new_per_day)

    @app.post("/api/drill/{rep}/answer")
    def answer(rep: str, req: AnswerRequest) -> dict:
        try:
            return service.answer(rep, req.key, req.uci, req.ms)
        except KeyError as e:
            raise HTTPException(404, "no such card") from e

    # -- sessions --------------------------------------------------------

    def moves_of(text: str) -> list[str]:
        return [m for m in text.split(",") if m]

    @app.get("/api/vocab")
    def vocab() -> dict:
        return service.vocabulary()

    @app.get("/api/sessions")
    def sessions(archived: bool = False) -> dict:
        return service.list_sessions(archived)

    @app.post("/api/sessions")
    def create_session(req: SessionRequest) -> dict:
        try:
            return service.create_session(req.title, req.spec, req.prompt)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/sessions/{sid}")
    def get_session(sid: str) -> dict:
        try:
            return service.get_session(sid)
        except KeyError as e:
            raise HTTPException(404, "no such session") from e

    @app.patch("/api/sessions/{sid}")
    def patch_session(sid: str, req: SessionPatch) -> dict:
        try:
            return service.update_session(sid, req.model_dump(exclude_none=True))
        except KeyError as e:
            raise HTTPException(404, "no such session") from e

    @app.post("/api/sessions/{sid}/preferred")
    def add_preferred(sid: str, req: MovesRequest) -> dict:
        try:
            return service.add_preferred(sid, req.moves)
        except KeyError as e:
            raise HTTPException(404, "no such session") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.delete("/api/sessions/{sid}/preferred/{index}")
    def remove_preferred(sid: str, index: int) -> dict:
        try:
            return service.remove_preferred(sid, index)
        except KeyError as e:
            raise HTTPException(404, "no such session") from e

    @app.post("/api/sessions/{sid}/rebuild")
    def rebuild(sid: str) -> dict:
        try:
            service.get_session(sid)
        except KeyError as e:
            raise HTTPException(404, "no such session") from e
        return {"job": service.start_session_build(sid).id}

    @app.get("/api/sessions/{sid}/positions")
    def session_positions(sid: str) -> dict:
        try:
            return service.session_positions(sid)
        except KeyError as e:
            raise HTTPException(404, "no such session") from e

    @app.post("/api/sessions/{sid}/notes")
    def session_notes(sid: str) -> dict:
        try:
            return {"job": service.start_session_notes(sid).id}
        except KeyError as e:
            raise HTTPException(404, "no such session") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/parse")
    def parse(req: ParseRequest) -> dict:
        return service.parse_request(req.text, req.use_model)

    # -- explorer --------------------------------------------------------

    @app.get("/api/explore")
    def explore(moves: str = "", session: str | None = None) -> dict:
        try:
            return service.explore(moves_of(moves), session)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/engine")
    def engine(moves: str = "") -> dict:
        try:
            return service.engine_lines(moves_of(moves))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except Exception as e:  # no Stockfish installed, for example
            raise HTTPException(503, f"engine unavailable: {e}") from e

    @app.post("/api/explain")
    def explain(req: MovesRequest) -> dict:
        try:
            return service.explain_position(req.moves, req.session)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    # -- course (opening sessions) -------------------------------------------

    @app.get("/api/sessions/{sid}/course")
    def course(sid: str) -> dict:
        try:
            return service.course(sid)
        except KeyError as e:
            raise HTTPException(404, f"no session {e}") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/sessions/{sid}/course/{lid}")
    def course_line(sid: str, lid: str) -> dict:
        try:
            return service.course_line(sid, lid)
        except KeyError as e:
            raise HTTPException(404, f"not found: {e}") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/sessions/{sid}/course/{lid}/notes")
    def course_notes(sid: str, lid: str) -> dict:
        try:
            return {"job": service.start_line_notes(sid, lid).id}
        except KeyError as e:
            raise HTTPException(404, f"not found: {e}") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/sessions/{sid}/course/{lid}/watched")
    def course_watched(sid: str, lid: str) -> dict:
        try:
            return service.line_watched(sid, lid)
        except KeyError as e:
            raise HTTPException(404, f"not found: {e}") from e

    @app.post("/api/sessions/{sid}/course/{lid}/played")
    def course_played(sid: str, lid: str, req: LinePlayed) -> dict:
        try:
            return service.line_played(sid, lid, req.mistakes)
        except KeyError as e:
            raise HTTPException(404, f"not found: {e}") from e

    # -- play-outs ---------------------------------------------------------

    @app.post("/api/play")
    def play_start(req: PlayStart) -> dict:
        try:
            return service.play_start(req.fen, req.moves, req.color, req.session, req.line)
        except KeyError as e:
            raise HTTPException(404, f"no session {e}") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/play/{pid}")
    def play_get(pid: str) -> dict:
        try:
            return service.play_get(pid)
        except KeyError as e:
            raise HTTPException(404, "no such game") from e

    @app.post("/api/play/{pid}/move")
    def play_move(pid: str, req: PlayMove) -> dict:
        try:
            return service.play_move(pid, req.uci)
        except KeyError as e:
            raise HTTPException(404, "no such game") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/play/{pid}/finish")
    def play_finish(pid: str) -> dict:
        try:
            job = service.play_finish(pid)
        except KeyError as e:
            raise HTTPException(404, "no such game") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"job": job.id}

    @app.get("/api/sessions/{sid}/playouts")
    def session_playouts(sid: str) -> dict:
        return service.session_playouts(sid)

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    if CHESSGROUND.exists():
        app.mount("/vendor/chessground", StaticFiles(directory=CHESSGROUND), name="cg")
    if SOUNDS.exists():
        app.mount("/sounds", StaticFiles(directory=SOUNDS), name="sounds")
    return app
