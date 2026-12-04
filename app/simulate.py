"""CLI simulation runner (`python -m app.simulate`) executing 20 1v1 matches across games."""

from __future__ import annotations

import random
from typing import Any

import psycopg

from app.db import get_connection
from app.service import (
    complete_match,
    create_manual_match,
    enqueue_player,
    get_active_season,
    get_leaderboard,
    matchmake_pair,
    register_player,
)

SIM_PLAYERS: list[tuple[str, str]] = [
    ("sim_valkyrie", "sim_valkyrie@elo.local"),
    ("sim_orion", "sim_orion@elo.local"),
    ("sim_kestrel", "sim_kestrel@elo.local"),
    ("sim_titan", "sim_titan@elo.local"),
    ("sim_mirage", "sim_mirage@elo.local"),
    ("sim_cipher", "sim_cipher@elo.local"),
    ("sim_aurora", "sim_aurora@elo.local"),
    ("sim_zenith", "sim_zenith@elo.local"),
]


def _ensure_sim_players(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Fetch or create repeatable simulation players and clear any stale waiting entries."""
    players: list[dict[str, Any]] = []
    for username, email in SIM_PLAYERS:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT player_id, username, email, created_at FROM players WHERE username = %s",
                    (username,),
                )
                existing = cur.fetchone()
        if existing is not None:
            players.append(dict(existing))
        else:
            players.append(register_player(conn, username=username, email=email))

    sim_ids = [int(p["player_id"]) for p in players]
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE matchmaking_queue
                SET status = 'cancelled',
                    resolved_at = GREATEST(NOW(), enqueued_at)
                WHERE player_id = ANY(%s)
                  AND status = 'waiting'
                """,
                (sim_ids,),
            )
    return players


def _is_player_waiting(conn: psycopg.Connection, player_id: int) -> bool:
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM matchmaking_queue
                WHERE player_id = %s AND status = 'waiting'
                """,
                (player_id,),
            )
            return cur.fetchone() is not None


def _fetch_games(conn: psycopg.Connection) -> list[dict[str, Any]]:
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT game_id, code, name, allow_draws, default_rating,
                       k_factor_standard, k_factor_calibration, calibration_matches
                FROM games
                WHERE team_size = 1
                ORDER BY game_id ASC
                """
            )
            return [dict(r) for r in cur.fetchall()]


def _print_leaderboard(game_name: str, game_code: str, rows: list[dict[str, Any]]) -> None:
    print(f"\n=== Leaderboard: {game_name} ({game_code}) ===")
    header = (
        f"{'Rank':>4}  {'Player':<16} {'Rating':>6} {'Peak':>6} "
        f"{'W-L-D':<11} {'Win%':>6} {'Calib':<5} {'Tier':<12}"
    )
    print(header)
    print("-" * len(header))
    for row in rows:
        wld = f"{row['wins']}-{row['losses']}-{row['draws']}"
        calib = "yes" if row["is_calibrated"] else "no"
        print(
            f"{row['leaderboard_rank']:>4}  "
            f"{row['username']:<16} "
            f"{row['current_rating']:>6} "
            f"{row['peak_rating']:>6} "
            f"{wld:<11} "
            f"{row['win_rate_pct']:>5.1f}% "
            f"{calib:<5} "
            f"{row['tier_name']:<12}"
        )


def run_simulation(total_matches: int = 20, seed: int = 42) -> dict[str, Any]:
    """Run matchmaking and manual 1v1 matches across all configured 1v1 games."""
    rng = random.Random(seed)

    with get_connection() as conn:
        season = get_active_season(conn)
        games = _fetch_games(conn)
        if not games:
            raise RuntimeError("No 1v1 games found in database; load sql/02_seed.sql first.")

        sim_players = _ensure_sim_players(conn)
        sim_ids = [int(p["player_id"]) for p in sim_players]

        print(
            f"Starting Elo simulation in active season '{season['name']}' "
            f"(season_id={season['season_id']}) across {len(games)} games..."
        )

        completed_summaries: list[dict[str, Any]] = []

        for step in range(total_matches):
            game = games[step % len(games)]
            game_id = int(game["game_id"])
            allow_draws = bool(game["allow_draws"])

            # Use matchmaking queue for 16 matches and manual match creation for 4 matches
            if step % 5 != 4:
                available = [pid for pid in sim_ids if not _is_player_waiting(conn, pid)]
                chosen_pair = rng.sample(available, 2)
                for pid in chosen_pair:
                    enqueue_player(conn, player_id=pid, game_id=game_id, max_rating_diff=1200)

                matched = matchmake_pair(conn, game_id=game_id)
                if matched is None:
                    # Fallback if front-of-queue needed wider spread
                    p1, p2 = chosen_pair
                    matched = create_manual_match(
                        conn,
                        game_id=game_id,
                        player1_id=p1,
                        player2_id=p2,
                        submitted_by="simulator_fallback",
                    )
                submitter = "sim_matchmaker"
            else:
                p1, p2 = rng.sample(sim_ids, 2)
                matched = create_manual_match(
                    conn,
                    game_id=game_id,
                    player1_id=p1,
                    player2_id=p2,
                    submitted_by="sim_referee",
                )
                submitter = "sim_referee"

            if allow_draws and step % 6 == 0:
                winner_side: int | None = None
            else:
                winner_side = rng.choice([1, 2])

            completed = complete_match(
                conn,
                match_id=int(matched["match_id"]),
                winner_side=winner_side,
                submitted_by=submitter,
            )
            completed_summaries.append(completed)

        # Clean up any leftover waiting simulation entries so repeated runs stay tidy
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE matchmaking_queue
                    SET status = 'cancelled',
                        resolved_at = GREATEST(NOW(), enqueued_at)
                    WHERE player_id = ANY(%s)
                      AND status = 'waiting'
                    """,
                    (sim_ids,),
                )

        print(f"\nCompleted {len(completed_summaries)} simulated 1v1 matches.")

        leaderboards: dict[str, list[dict[str, Any]]] = {}
        for game in games:
            code = str(game["code"])
            rows = get_leaderboard(conn, game_code=code, limit=15)
            leaderboards[code] = rows
            _print_leaderboard(str(game["name"]), code, rows)

        return {
            "season": season,
            "matches_completed": len(completed_summaries),
            "leaderboards": leaderboards,
        }


if __name__ == "__main__":
    run_simulation()
