"""FastAPI HTTP prototype exposing player, queue, matchmaking, match, and leaderboard APIs."""

from __future__ import annotations

from os import getenv
from secrets import compare_digest
from typing import Annotated, Any, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, model_validator

from app.db import get_db_dependency
from app.service import (
    ConflictError,
    NotFoundError,
    ValidationError,
    complete_match,
    create_manual_match,
    enqueue_player,
    get_active_season,
    get_game,
    get_leaderboard,
    matchmake_pair,
    register_player,
)

app = FastAPI(
    title="Elo Matchmaking & Rating API",
    description="1v1 Elo rating, calibration, seasonal leaderboards, and concurrent PostgreSQL matchmaking.",
    version="1.0.0",
)

DbConn = Annotated[psycopg.Connection, Depends(get_db_dependency)]
operator_bearer = HTTPBearer(auto_error=False)


def require_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(operator_bearer)],
) -> str:
    token = getenv("ELO_OPERATOR_TOKEN", "")
    operator = getenv("ELO_OPERATOR_NAME", "api_operator").strip()
    if not token or not 1 <= len(operator) <= 100:
        raise HTTPException(status_code=503, detail="Operator access is not configured")
    if credentials is None or not compare_digest(
        credentials.credentials.encode("utf-8"), token.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="An operator bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return operator


Operator = Annotated[str, Depends(require_operator)]


@app.exception_handler(NotFoundError)
async def handle_not_found(_request: Request, exc: NotFoundError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})


@app.exception_handler(ConflictError)
async def handle_conflict(_request: Request, exc: ConflictError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})


@app.exception_handler(ValidationError)
async def handle_validation(_request: Request, exc: ValidationError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})


@app.exception_handler(psycopg.errors.UniqueViolation)
async def handle_pg_unique(_request: Request, exc: psycopg.errors.UniqueViolation) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc).strip()})


@app.exception_handler(psycopg.errors.ForeignKeyViolation)
async def handle_pg_fk(_request: Request, exc: psycopg.errors.ForeignKeyViolation) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc).strip()})


@app.exception_handler(psycopg.errors.CheckViolation)
async def handle_pg_check(_request: Request, exc: psycopg.errors.CheckViolation) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc).strip()})


@app.exception_handler(psycopg.errors.RaiseException)
async def handle_pg_trigger_exception(
    _request: Request,
    exc: psycopg.errors.RaiseException,
) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc).strip()})


class GameTargetMixin(BaseModel):
    """Allows callers to target a game by numeric `game_id` or string `game_code`."""

    game_id: int | None = None
    game_code: str | None = None

    @model_validator(mode="after")
    def _ensure_game_identifier(self) -> GameTargetMixin:
        if self.game_id is None and not self.game_code:
            raise ValueError("Either game_id or game_code must be provided")
        return self

    def resolve_game_id(self, conn: psycopg.Connection) -> int:
        if self.game_id is not None:
            game = get_game(conn, game_id=self.game_id)
        else:
            game = get_game(conn, game_code=self.game_code)
        return int(game["game_id"])


class CreatePlayerRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    email: str = Field(..., min_length=3, max_length=255)


class EnqueuePlayerRequest(GameTargetMixin):
    player_id: int = Field(..., ge=1)
    max_rating_diff: int = Field(default=100, ge=0, le=5000)


class RunMatchmakingRequest(GameTargetMixin):
    expand_tolerance_per_minute: int = Field(default=0, ge=0, le=500)


class CreateManualMatchRequest(GameTargetMixin):
    player1_id: int = Field(..., ge=1)
    player2_id: int = Field(..., ge=1)
    status: Literal["scheduled", "in_progress"] = "in_progress"


class CompleteMatchRequest(BaseModel):
    winner_side: Literal[1, 2] | None = None


@app.get("/health")
def health_check(conn: DbConn) -> dict[str, Any]:
    """Verify PostgreSQL connectivity and report active season metadata."""
    with conn.transaction():
        season = get_active_season(conn)
    return {
        "status": "ok",
        "database": "connected",
        "active_season": {
            "season_id": season["season_id"],
            "name": season["name"],
        },
    }


@app.post("/players", status_code=status.HTTP_201_CREATED)
def api_register_player(payload: CreatePlayerRequest, conn: DbConn) -> dict[str, Any]:
    """Register a new player account."""
    return register_player(conn, username=payload.username, email=payload.email)


@app.post("/queue", status_code=status.HTTP_201_CREATED)
def api_enqueue_player(payload: EnqueuePlayerRequest, conn: DbConn) -> dict[str, Any]:
    """Place a player into the active-season matchmaking queue."""
    resolved_game_id = payload.resolve_game_id(conn)
    return enqueue_player(
        conn,
        player_id=payload.player_id,
        game_id=resolved_game_id,
        max_rating_diff=payload.max_rating_diff,
    )


@app.post("/matchmaking/run", dependencies=[Depends(require_operator)])
def api_run_matchmaking(payload: RunMatchmakingRequest, conn: DbConn) -> dict[str, Any]:
    """Attempt to atomically pair two compatible waiting players for the given game."""
    resolved_game_id = payload.resolve_game_id(conn)
    match = matchmake_pair(
        conn,
        game_id=resolved_game_id,
        expand_tolerance_per_minute=payload.expand_tolerance_per_minute,
    )
    return {
        "matched": match is not None,
        "match": match,
    }


@app.post("/matches/manual", status_code=status.HTTP_201_CREATED)
def api_create_manual_match(
    payload: CreateManualMatchRequest,
    operator: Operator,
    conn: DbConn,
) -> dict[str, Any]:
    """Create a manual scheduled or in-progress 1v1 match."""
    resolved_game_id = payload.resolve_game_id(conn)
    return create_manual_match(
        conn,
        game_id=resolved_game_id,
        player1_id=payload.player1_id,
        player2_id=payload.player2_id,
        submitted_by=operator,
        status=payload.status,
    )


@app.post("/matches/{match_id}/complete")
def api_complete_match(
    match_id: int,
    payload: CompleteMatchRequest,
    operator: Operator,
    conn: DbConn,
) -> dict[str, Any]:
    """Finalize a match, update Elo ratings and calibration state, and write audit history."""
    return complete_match(
        conn,
        match_id=match_id,
        winner_side=payload.winner_side,
        submitted_by=operator,
    )


@app.get("/leaderboard/{game_code}")
def api_get_leaderboard(
    game_code: str,
    conn: DbConn,
    season_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """Return ranked seasonal leaderboard entries from `v_season_leaderboard`."""
    entries = get_leaderboard(conn, game_code=game_code, season_id=season_id, limit=limit)
    return {
        "game_code": game_code,
        "season_id": season_id,
        "count": len(entries),
        "entries": entries,
    }
