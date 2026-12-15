"""HTTP layer for the drill UI. Run with: python -m web"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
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


class AnswerRequest(BaseModel):
    key: str
    uci: str
    ms: int | None = None


def create_app(service: Service) -> FastAPI:
    app = FastAPI(title="LogiChess", docs_url=None, redoc_url=None)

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

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    if CHESSGROUND.exists():
        app.mount("/vendor/chessground", StaticFiles(directory=CHESSGROUND), name="cg")
    if SOUNDS.exists():
        app.mount("/sounds", StaticFiles(directory=SOUNDS), name="sounds")
    return app
