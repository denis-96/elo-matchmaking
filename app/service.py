"""Transactional domain services for players, matchmaking queue, matches, and leaderboards."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import psycopg

from app.elo import GameEloConfig, PlayerRatingInput, calculate_1v1_elo


class DomainError(Exception):
    """Base class for domain-level service errors."""


class NotFoundError(DomainError):
    """Raised when a requested entity (game, season, player, match) does not exist."""


class ConflictError(DomainError):
    """Raised when an operation conflicts with current entity state."""


class ValidationError(DomainError):
    """Raised when input arguments violate business rules."""


class _SkipAnchor(Exception):
    """Internal control-flow signal used to roll back an unmatchable anchor savepoint."""


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    """Convert Decimal values (such as win_rate_pct) into JSON-friendly floats."""
    normalized: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, Decimal):
            normalized[key] = float(value)
        else:
            normalized[key] = value
    return normalized


def get_active_season(conn: psycopg.Connection) -> dict[str, Any]:
    """Fetch the single active season from `seasons`."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT season_id, name, starts_at, ends_at, is_active
            FROM seasons
            WHERE is_active = TRUE
            """
        )
        season = cur.fetchone()
    if season is None:
        raise NotFoundError("No active season is configured")
    return dict(season)


def get_game(
    conn: psycopg.Connection,
    *,
    game_id: int | None = None,
    game_code: str | None = None,
) -> dict[str, Any]:
    """Fetch a game row by `game_id` or `code`."""
    if game_id is None and game_code is None:
        raise ValidationError("Either game_id or game_code must be provided")

    with conn.cursor() as cur:
        if game_id is not None:
            cur.execute("SELECT * FROM games WHERE game_id = %s", (game_id,))
        else:
            cur.execute("SELECT * FROM games WHERE code = %s", (game_code,))
        game = cur.fetchone()

    if game is None:
        identifier = f"game_id={game_id}" if game_id is not None else f"code={game_code!r}"
        raise NotFoundError(f"Game not found ({identifier})")
    return dict(game)


def register_player(
    conn: psycopg.Connection,
    username: str,
    email: str,
) -> dict[str, Any]:
    """Register a new player in `players`."""
    clean_username = username.strip()
    clean_email = email.strip()
    if not clean_username or not clean_email:
        raise ValidationError("username and email must be non-empty")

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO players (username, email)
                VALUES (%s, %s)
                RETURNING player_id, username, email, created_at
                """,
                (clean_username, clean_email),
            )
            row = cur.fetchone()
            assert row is not None
            return dict(row)


def ensure_player_rating(
    conn: psycopg.Connection,
    player_id: int,
    game_id: int,
    season_id: int,
) -> dict[str, Any]:
    """Ensure a `player_ratings` row exists for `(player_id, game_id, season_id)`.

    If missing, initializes rating at `games.default_rating` and appends a
    `'season_init'` event to `rating_history`.
    """
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT *
                FROM player_ratings
                WHERE player_id = %s AND game_id = %s AND season_id = %s
                """,
                (player_id, game_id, season_id),
            )
            existing = cur.fetchone()
            if existing is not None:
                return dict(existing)

            game = get_game(conn, game_id=game_id)
            default_rating = int(game["default_rating"])
            initial_calibrated = int(game["calibration_matches"]) == 0

            cur.execute("SELECT 1 FROM players WHERE player_id = %s", (player_id,))
            if cur.fetchone() is None:
                raise NotFoundError(f"Player not found (player_id={player_id})")

            cur.execute("SELECT 1 FROM seasons WHERE season_id = %s", (season_id,))
            if cur.fetchone() is None:
                raise NotFoundError(f"Season not found (season_id={season_id})")

            cur.execute(
                """
                INSERT INTO player_ratings (
                    player_id, game_id, season_id,
                    current_rating, peak_rating,
                    games_played, wins, losses, draws, is_calibrated
                )
                VALUES (%s, %s, %s, %s, %s, 0, 0, 0, 0, %s)
                ON CONFLICT (player_id, game_id, season_id) DO NOTHING
                RETURNING *
                """,
                (
                    player_id,
                    game_id,
                    season_id,
                    default_rating,
                    default_rating,
                    initial_calibrated,
                ),
            )
            inserted = cur.fetchone()
            if inserted is not None:
                cur.execute(
                    """
                    INSERT INTO rating_history (
                        player_id, game_id, season_id,
                        event_type, match_id,
                        rating_before, rating_after, rating_delta,
                        k_factor_used, was_calibration
                    )
                    VALUES (%s, %s, %s, 'season_init', NULL, %s, %s, 0, NULL, FALSE)
                    """,
                    (
                        player_id,
                        game_id,
                        season_id,
                        default_rating,
                        default_rating,
                    ),
                )
                return dict(inserted)

            cur.execute(
                """
                SELECT *
                FROM player_ratings
                WHERE player_id = %s AND game_id = %s AND season_id = %s
                """,
                (player_id, game_id, season_id),
            )
            raced = cur.fetchone()
            assert raced is not None
            return dict(raced)


def enqueue_player(
    conn: psycopg.Connection,
    player_id: int,
    game_id: int,
    max_rating_diff: int = 100,
) -> dict[str, Any]:
    """Place a player into `matchmaking_queue` for the active season."""
    if max_rating_diff < 0:
        raise ValidationError("max_rating_diff must be >= 0")

    with conn.transaction():
        season = get_active_season(conn)
        season_id = int(season["season_id"])
        rating_row = ensure_player_rating(conn, player_id, game_id, season_id)

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO matchmaking_queue (
                    player_id, game_id, season_id,
                    rating_snapshot, max_rating_diff, status
                )
                VALUES (%s, %s, %s, %s, %s, 'waiting')
                RETURNING *
                """,
                (
                    player_id,
                    game_id,
                    season_id,
                    int(rating_row["current_rating"]),
                    max_rating_diff,
                ),
            )
            entry = cur.fetchone()
            assert entry is not None
            return dict(entry)


def matchmake_pair(
    conn: psycopg.Connection,
    game_id: int,
    *,
    expand_tolerance_per_minute: int = 0,
) -> dict[str, Any] | None:
    """Atomically claim two compatible waiting players using `FOR UPDATE SKIP LOCKED`.

    Uses a per-anchor savepoint so that if the oldest unlocked player currently has
    no compatible partner in the queue, their row lock is released immediately while
    remaining waiting pairs behind them can still be matched without contention.
    """
    with conn.transaction():
        get_game(conn, game_id=game_id)
        season = get_active_season(conn)
        season_id = int(season["season_id"])

        excluded_entry_ids: list[int] = []
        anchor: dict[str, Any] | None = None
        partner: dict[str, Any] | None = None

        while True:
            try:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT queue_entry_id, player_id, game_id, season_id,
                                   rating_snapshot, max_rating_diff, enqueued_at
                            FROM matchmaking_queue
                            WHERE game_id = %s
                              AND season_id = %s
                              AND status = 'waiting'
                              AND NOT (queue_entry_id = ANY(%s))
                            ORDER BY enqueued_at ASC, queue_entry_id ASC
                            LIMIT 1
                            FOR UPDATE SKIP LOCKED
                            """,
                            (game_id, season_id, excluded_entry_ids),
                        )
                        cand_anchor = cur.fetchone()
                        if cand_anchor is None:
                            return None

                        cur.execute(
                            """
                            SELECT queue_entry_id, player_id, game_id, season_id,
                                   rating_snapshot, max_rating_diff, enqueued_at
                            FROM matchmaking_queue
                            WHERE game_id = %s
                              AND season_id = %s
                              AND status = 'waiting'
                              AND queue_entry_id <> %s
                              AND player_id <> %s
                              AND ABS(rating_snapshot - %s) <= (
                                  LEAST(max_rating_diff, %s)
                                  + GREATEST(
                                      0,
                                      FLOOR(
                                          EXTRACT(EPOCH FROM (NOW() - LEAST(enqueued_at, %s))) / 60.0
                                      )::INTEGER * %s
                                  )
                              )
                            ORDER BY ABS(rating_snapshot - %s) ASC,
                                     enqueued_at ASC,
                                     queue_entry_id ASC
                            LIMIT 1
                            FOR UPDATE SKIP LOCKED
                            """,
                            (
                                game_id,
                                season_id,
                                cand_anchor["queue_entry_id"],
                                cand_anchor["player_id"],
                                cand_anchor["rating_snapshot"],
                                cand_anchor["max_rating_diff"],
                                cand_anchor["enqueued_at"],
                                expand_tolerance_per_minute,
                                cand_anchor["rating_snapshot"],
                            ),
                        )
                        cand_partner = cur.fetchone()
                        if cand_partner is None:
                            excluded_entry_ids.append(int(cand_anchor["queue_entry_id"]))
                            raise _SkipAnchor

                        anchor = dict(cand_anchor)
                        partner = dict(cand_partner)
                        break
            except _SkipAnchor:
                continue

        assert anchor is not None and partner is not None

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO matches (game_id, season_id, source, status, started_at)
                VALUES (%s, %s, 'matchmaking', 'in_progress', NOW())
                RETURNING *
                """,
                (game_id, season_id),
            )
            match_row = cur.fetchone()
            assert match_row is not None
            match_id = int(match_row["match_id"])

            cur.execute(
                """
                INSERT INTO match_participants (match_id, player_id, side, outcome)
                VALUES (%s, %s, 1, NULL), (%s, %s, 2, NULL)
                RETURNING match_id, player_id, side, outcome
                """,
                (match_id, anchor["player_id"], match_id, partner["player_id"]),
            )
            participants = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """
                UPDATE matchmaking_queue
                SET status = 'matched',
                    matched_match_id = %s,
                    resolved_at = GREATEST(NOW(), enqueued_at)
                WHERE queue_entry_id IN (%s, %s)
                """,
                (match_id, anchor["queue_entry_id"], partner["queue_entry_id"]),
            )

        result = dict(match_row)
        result["participants"] = participants
        result["matched_queue_entry_ids"] = [
            int(anchor["queue_entry_id"]),
            int(partner["queue_entry_id"]),
        ]
        return result


def create_manual_match(
    conn: psycopg.Connection,
    game_id: int,
    player1_id: int,
    player2_id: int,
    submitted_by: str,
    *,
    status: str = "in_progress",
) -> dict[str, Any]:
    """Create a manual 1v1 match (`scheduled` or `in_progress`) in the active season."""
    if player1_id == player2_id:
        raise ValidationError("player1_id and player2_id must be distinct players")
    if status not in ("scheduled", "in_progress"):
        raise ValidationError("Manual match initial status must be 'scheduled' or 'in_progress'")
    clean_submitter = submitted_by.strip()
    if not clean_submitter:
        raise ValidationError("submitted_by must be non-empty")

    with conn.transaction():
        get_game(conn, game_id=game_id)
        season = get_active_season(conn)
        season_id = int(season["season_id"])

        for pid in sorted((player1_id, player2_id)):
            ensure_player_rating(conn, pid, game_id, season_id)

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO matches (
                    game_id, season_id, source, status, submitted_by, started_at
                )
                VALUES (
                    %s, %s, 'manual', %s, %s,
                    CASE WHEN %s = 'in_progress' THEN NOW() ELSE NULL END
                )
                RETURNING *
                """,
                (game_id, season_id, status, clean_submitter, status),
            )
            match_row = cur.fetchone()
            assert match_row is not None
            match_id = int(match_row["match_id"])

            cur.execute(
                """
                INSERT INTO match_participants (match_id, player_id, side, outcome)
                VALUES (%s, %s, 1, NULL), (%s, %s, 2, NULL)
                RETURNING match_id, player_id, side, outcome
                """,
                (match_id, player1_id, match_id, player2_id),
            )
            participants = [dict(r) for r in cur.fetchall()]

        result = dict(match_row)
        result["participants"] = participants
        return result


def complete_match(
    conn: psycopg.Connection,
    match_id: int,
    winner_side: int | None,
    submitted_by: str,
) -> dict[str, Any]:
    """Atomically finalize a match, update Elo ratings, and append `rating_history` rows.

    Locks the match row first, verifies `allow_draws`, ensures and locks both
    `player_ratings` rows in deterministic `player_id ASC` order to prevent deadlocks,
    updates participant outcomes before marking the match `'completed'` (satisfying
    immutability triggers), updates `player_ratings`, and writes two `'match'` audit rows.
    """
    if winner_side not in (1, 2, None):
        raise ValidationError(f"winner_side must be 1, 2, or None; got {winner_side!r}")
    clean_submitter = submitted_by.strip()
    if not clean_submitter:
        raise ValidationError("submitted_by must be non-empty")

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT *
                FROM matches
                WHERE match_id = %s
                FOR UPDATE
                """,
                (match_id,),
            )
            match_row = cur.fetchone()
            if match_row is None:
                raise NotFoundError(f"Match not found (match_id={match_id})")
            if match_row["status"] not in ("scheduled", "in_progress"):
                raise ConflictError(
                    f"Match {match_id} cannot be completed from status={match_row['status']!r}"
                )

            game_id = int(match_row["game_id"])
            season_id = int(match_row["season_id"])
            game = get_game(conn, game_id=game_id)

            if winner_side is None and not bool(game["allow_draws"]):
                raise ValidationError(f"Draws are not allowed for game {game['code']!r}")

            cur.execute(
                """
                SELECT match_id, player_id, side, outcome
                FROM match_participants
                WHERE match_id = %s
                ORDER BY side ASC, player_id ASC
                """,
                (match_id,),
            )
            participants = [dict(r) for r in cur.fetchall()]

        side1_rows = [p for p in participants if int(p["side"]) == 1]
        side2_rows = [p for p in participants if int(p["side"]) == 2]
        if len(side1_rows) != 1 or len(side2_rows) != 1:
            raise ValidationError(
                f"Expected exactly 1 participant per side for 1v1 Elo completion on match {match_id}"
            )

        p1_id = int(side1_rows[0]["player_id"])
        p2_id = int(side2_rows[0]["player_id"])

        for pid in sorted((p1_id, p2_id)):
            ensure_player_rating(conn, pid, game_id, season_id)

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT *
                FROM player_ratings
                WHERE game_id = %s
                  AND season_id = %s
                  AND player_id IN (%s, %s)
                ORDER BY player_id ASC
                FOR UPDATE
                """,
                (game_id, season_id, p1_id, p2_id),
            )
            locked_ratings = {int(r["player_id"]): dict(r) for r in cur.fetchall()}

            r1 = locked_ratings[p1_id]
            r2 = locked_ratings[p2_id]

            elo_config = GameEloConfig(
                default_rating=int(game["default_rating"]),
                min_rating=int(game["min_rating"]),
                k_factor_standard=int(game["k_factor_standard"]),
                k_factor_calibration=int(game["k_factor_calibration"]),
                calibration_matches=int(game["calibration_matches"]),
            )

            upd1, upd2 = calculate_1v1_elo(
                side1=PlayerRatingInput(
                    rating=int(r1["current_rating"]),
                    games_played=int(r1["games_played"]),
                    is_calibrated=bool(r1["is_calibrated"]),
                ),
                side2=PlayerRatingInput(
                    rating=int(r2["current_rating"]),
                    games_played=int(r2["games_played"]),
                    is_calibrated=bool(r2["is_calibrated"]),
                ),
                winner_side=winner_side,
                config=elo_config,
            )

            updates_by_pid = {p1_id: upd1, p2_id: upd2}

            # 1. Update match_participants BEFORE marking match completed (trigger guard)
            for pid in sorted((p1_id, p2_id)):
                upd = updates_by_pid[pid]
                cur.execute(
                    """
                    UPDATE match_participants
                    SET outcome = %s
                    WHERE match_id = %s AND player_id = %s
                    """,
                    (upd.outcome, match_id, pid),
                )

            # 2. Update player_ratings & insert rating_history in deterministic player_id order
            history_rows: list[dict[str, Any]] = []
            updated_ratings: list[dict[str, Any]] = []

            for pid in sorted((p1_id, p2_id)):
                old_rating = locked_ratings[pid]
                upd = updates_by_pid[pid]
                new_peak = max(int(old_rating["peak_rating"]), upd.rating_after)
                new_wins = int(old_rating["wins"]) + (1 if upd.outcome == "win" else 0)
                new_losses = int(old_rating["losses"]) + (1 if upd.outcome == "loss" else 0)
                new_draws = int(old_rating["draws"]) + (1 if upd.outcome == "draw" else 0)

                cur.execute(
                    """
                    UPDATE player_ratings
                    SET current_rating = %s,
                        peak_rating    = %s,
                        games_played   = %s,
                        wins           = %s,
                        losses         = %s,
                        draws          = %s,
                        is_calibrated  = %s,
                        updated_at     = NOW()
                    WHERE player_id = %s AND game_id = %s AND season_id = %s
                    RETURNING *
                    """,
                    (
                        upd.rating_after,
                        new_peak,
                        upd.next_games_played,
                        new_wins,
                        new_losses,
                        new_draws,
                        upd.next_is_calibrated,
                        pid,
                        game_id,
                        season_id,
                    ),
                )
                updated_row = cur.fetchone()
                assert updated_row is not None
                updated_ratings.append(dict(updated_row))

                cur.execute(
                    """
                    INSERT INTO rating_history (
                        player_id, game_id, season_id,
                        event_type, match_id,
                        rating_before, rating_after, rating_delta,
                        k_factor_used, was_calibration
                    )
                    VALUES (%s, %s, %s, 'match', %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        pid,
                        game_id,
                        season_id,
                        match_id,
                        upd.rating_before,
                        upd.rating_after,
                        upd.rating_delta,
                        upd.k_factor_used,
                        upd.was_calibration,
                    ),
                )
                hist_row = cur.fetchone()
                assert hist_row is not None
                history_rows.append(dict(hist_row))

            # 3. Transition match to immutable 'completed' status last
            cur.execute(
                """
                UPDATE matches
                SET status       = 'completed',
                    submitted_by = %s,
                    started_at   = COALESCE(started_at, GREATEST(NOW(), created_at)),
                    completed_at = GREATEST(NOW(), created_at)
                WHERE match_id = %s
                RETURNING *
                """,
                (clean_submitter, match_id),
            )
            completed_match = cur.fetchone()
            assert completed_match is not None

        result = dict(completed_match)
        result["participants"] = [
            {"match_id": match_id, "player_id": p1_id, "side": 1, "outcome": upd1.outcome},
            {"match_id": match_id, "player_id": p2_id, "side": 2, "outcome": upd2.outcome},
        ]
        result["updated_ratings"] = updated_ratings
        result["rating_history"] = history_rows
        return result


def get_leaderboard(
    conn: psycopg.Connection,
    game_code: str,
    season_id: int | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Query `v_season_leaderboard` for a game (defaults to active season)."""
    if limit < 1:
        raise ValidationError("limit must be >= 1")

    with conn.transaction():
        get_game(conn, game_code=game_code)
        with conn.cursor() as cur:
            if season_id is None:
                cur.execute(
                    """
                    SELECT *
                    FROM v_season_leaderboard
                    WHERE game_code = %s
                      AND season_is_active = TRUE
                    ORDER BY leaderboard_rank ASC, current_rating DESC, wins DESC, player_id ASC
                    LIMIT %s
                    """,
                    (game_code, limit),
                )
            else:
                cur.execute(
                    """
                    SELECT *
                    FROM v_season_leaderboard
                    WHERE game_code = %s
                      AND season_id = %s
                    ORDER BY leaderboard_rank ASC, current_rating DESC, wins DESC, player_id ASC
                    LIMIT %s
                    """,
                    (game_code, season_id, limit),
                )
            rows = cur.fetchall()
            return [_normalize_row(dict(r)) for r in rows]
