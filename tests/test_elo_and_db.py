"""Unit, PostgreSQL 16 integration, concurrency, and FastAPI endpoint test suite."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import uuid

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi.testclient import TestClient
import psycopg
import pytest

from app.db import get_connection, get_database_url
from app.elo import (
    GameEloConfig,
    PlayerRatingInput,
    calculate_1v1_elo,
    expected_score,
)
from app.main import app
from app.service import (
    ConflictError,
    ValidationError,
    complete_match,
    create_manual_match,
    enqueue_player,
    ensure_player_rating,
    get_active_season,
    get_game,
    get_leaderboard,
    matchmake_pair,
    register_player,
)

SCHEMA_SQL_PATH = PROJECT_ROOT / "sql" / "01_schema.sql"
SEED_SQL_PATH = PROJECT_ROOT / "sql" / "02_seed.sql"


# =============================================================================
# 1. Pure Unit Tests for app/elo.py
# =============================================================================


def test_elo_calibration_vs_standard_k_factor() -> None:
    config = GameEloConfig(
        default_rating=1200,
        min_rating=100,
        k_factor_standard=20,
        k_factor_calibration=40,
        calibration_matches=10,
    )

    # Uncalibrated players (games_played=0 < 10) use k_factor_calibration=40
    uncal_p1 = PlayerRatingInput(rating=1200, games_played=0, is_calibrated=False)
    uncal_p2 = PlayerRatingInput(rating=1200, games_played=0, is_calibrated=False)
    upd1, upd2 = calculate_1v1_elo(uncal_p1, uncal_p2, winner_side=1, config=config)

    assert upd1.k_factor_used == 40
    assert upd1.was_calibration is True
    assert upd1.rating_after == 1220
    assert upd1.rating_delta == 20
    assert upd1.next_games_played == 1
    assert upd1.next_is_calibrated is False

    assert upd2.k_factor_used == 40
    assert upd2.was_calibration is True
    assert upd2.rating_after == 1180
    assert upd2.rating_delta == -20
    assert upd2.next_is_calibrated is False

    # Calibrated players (games_played=10 >= 10) use k_factor_standard=20
    cal_p1 = PlayerRatingInput(rating=1200, games_played=10, is_calibrated=True)
    cal_p2 = PlayerRatingInput(rating=1200, games_played=15, is_calibrated=True)
    std1, std2 = calculate_1v1_elo(cal_p1, cal_p2, winner_side=1, config=config)

    assert std1.k_factor_used == 20
    assert std1.was_calibration is False
    assert std1.rating_after == 1210
    assert std1.rating_delta == 10
    assert std1.next_is_calibrated is True

    assert std2.k_factor_used == 20
    assert std2.was_calibration is False
    assert std2.rating_after == 1190
    assert std2.rating_delta == -10


def test_elo_calibration_boundary_and_asymmetric_players() -> None:
    config = GameEloConfig(
        default_rating=1200,
        min_rating=100,
        k_factor_standard=20,
        k_factor_calibration=40,
        calibration_matches=10,
    )

    # 10th match (games_played=9 -> 10) uses calibration K, then flips next_is_calibrated=True
    tenth_game_player = PlayerRatingInput(rating=1200, games_played=9, is_calibrated=False)
    veteran_player = PlayerRatingInput(rating=1200, games_played=2, is_calibrated=True)
    u1, u2 = calculate_1v1_elo(tenth_game_player, veteran_player, winner_side=2, config=config)

    assert u1.k_factor_used == 40
    assert u1.was_calibration is True
    assert u1.next_games_played == 10
    assert u1.next_is_calibrated is True
    assert u1.rating_delta == -20

    assert u2.k_factor_used == 20
    assert u2.was_calibration is False
    assert u2.next_is_calibrated is True
    assert u2.rating_delta == 10


def test_elo_draw_outcomes() -> None:
    config = GameEloConfig()

    # Equal ratings draw -> zero change
    equal_a = PlayerRatingInput(rating=1400, games_played=12, is_calibrated=True)
    equal_b = PlayerRatingInput(rating=1400, games_played=12, is_calibrated=True)
    d1, d2 = calculate_1v1_elo(equal_a, equal_b, winner_side=None, config=config)
    assert d1.outcome == "draw" and d2.outcome == "draw"
    assert d1.rating_delta == 0 and d2.rating_delta == 0

    # Unequal ratings draw -> favorite drops points, underdog gains points
    fav = PlayerRatingInput(rating=1600, games_played=12, is_calibrated=True)
    dog = PlayerRatingInput(rating=1200, games_played=12, is_calibrated=True)
    fav_upd, dog_upd = calculate_1v1_elo(fav, dog, winner_side=None, config=config)
    assert expected_score(1600, 1200) > 0.9
    assert fav_upd.rating_delta < 0
    assert dog_upd.rating_delta > 0
    assert fav_upd.rating_delta == -dog_upd.rating_delta


def test_elo_min_rating_floor_clamp() -> None:
    config = GameEloConfig(
        default_rating=1200,
        min_rating=100,
        k_factor_standard=20,
        k_factor_calibration=40,
        calibration_matches=10,
    )
    low_player = PlayerRatingInput(rating=105, games_played=0, is_calibrated=False)
    opp_player = PlayerRatingInput(rating=105, games_played=0, is_calibrated=False)

    loser_upd, winner_upd = calculate_1v1_elo(low_player, opp_player, winner_side=2, config=config)
    assert loser_upd.rating_after == 100
    assert loser_upd.rating_delta == -5  # rating_after (100) - rating_before (105)
    assert winner_upd.rating_after == 125
    assert winner_upd.rating_delta == 20


# =============================================================================
# 2. Isolated PostgreSQL 16 Schema Fixture
# =============================================================================


@pytest.fixture(scope="module")
def isolated_db_schema() -> str:
    """Provision an isolated PostgreSQL schema loaded with 01_schema.sql and 02_seed.sql."""
    import os

    schema_name = f"test_elo_{uuid.uuid4().hex[:10]}"
    base_dsn = get_database_url()
    schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    seed_sql = SEED_SQL_PATH.read_text(encoding="utf-8")

    with psycopg.connect(base_dsn, autocommit=True) as admin_conn:
        with admin_conn.cursor() as cur:
            cur.execute(f"CREATE SCHEMA {schema_name}")
            cur.execute(f"SET search_path TO {schema_name}")
            cur.execute(schema_sql)
            cur.execute(seed_sql)

    previous_search_path = os.environ.get("DB_SEARCH_PATH")
    os.environ["DB_SEARCH_PATH"] = schema_name
    try:
        yield schema_name
    finally:
        if previous_search_path is None:
            os.environ.pop("DB_SEARCH_PATH", None)
        else:
            os.environ["DB_SEARCH_PATH"] = previous_search_path

        with psycopg.connect(base_dsn, autocommit=True) as cleanup_conn:
            with cleanup_conn.cursor() as cur:
                cur.execute(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE")


def _unique_tag() -> str:
    return uuid.uuid4().hex[:8]


# =============================================================================
# 3. Database Integration, Trigger, Constraint & Concurrency Tests
# =============================================================================


def test_ensure_player_rating_is_idempotent_and_logs_season_init(
    isolated_db_schema: str,
) -> None:
    tag = _unique_tag()
    with get_connection() as conn:
        player = register_player(conn, f"init_user_{tag}", f"init_{tag}@elo.local")
        game = get_game(conn, game_code="chess_blitz")
        season = get_active_season(conn)

        r1 = ensure_player_rating(
            conn,
            player_id=player["player_id"],
            game_id=game["game_id"],
            season_id=season["season_id"],
        )
        r2 = ensure_player_rating(
            conn,
            player_id=player["player_id"],
            game_id=game["game_id"],
            season_id=season["season_id"],
        )

        assert r1["current_rating"] == game["default_rating"]
        assert r2["current_rating"] == game["default_rating"]

        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT event_type, match_id, rating_before, rating_after,
                           rating_delta, k_factor_used, was_calibration
                    FROM rating_history
                    WHERE player_id = %s AND game_id = %s AND season_id = %s
                    """,
                    (player["player_id"], game["game_id"], season["season_id"]),
                )
                history = cur.fetchall()

        assert len(history) == 1
        assert history[0]["event_type"] == "season_init"
        assert history[0]["match_id"] is None
        assert history[0]["k_factor_used"] is None
        assert history[0]["rating_delta"] == 0


def test_complete_match_atomicity_and_rating_history_audit_trail(
    isolated_db_schema: str,
) -> None:
    tag = _unique_tag()
    with get_connection() as conn:
        p1 = register_player(conn, f"atomic_p1_{tag}", f"p1_{tag}@elo.local")
        p2 = register_player(conn, f"atomic_p2_{tag}", f"p2_{tag}@elo.local")
        chess = get_game(conn, game_code="chess_blitz")
        sf6 = get_game(conn, game_code="street_fighter_6")
        season = get_active_season(conn)

        # 1) Verify rollback / atomicity when attempting a disallowed draw on Street Fighter 6
        sf6_match = create_manual_match(
            conn,
            game_id=sf6["game_id"],
            player1_id=p1["player_id"],
            player2_id=p2["player_id"],
            submitted_by="test_ref",
        )
        with pytest.raises(ValidationError, match="Draws are not allowed"):
            complete_match(
                conn,
                match_id=sf6_match["match_id"],
                winner_side=None,
                submitted_by="test_ref",
            )

        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT status FROM matches WHERE match_id = %s", (sf6_match["match_id"],))
                still_open = cur.fetchone()
                assert still_open is not None and still_open["status"] == "in_progress"

                cur.execute(
                    "SELECT COUNT(*) AS cnt FROM rating_history WHERE match_id = %s",
                    (sf6_match["match_id"],),
                )
                hist_cnt = cur.fetchone()
                assert hist_cnt is not None and hist_cnt["cnt"] == 0

        # 2) Complete a valid Chess Blitz match and verify ratings + audit history
        chess_match = create_manual_match(
            conn,
            game_id=chess["game_id"],
            player1_id=p1["player_id"],
            player2_id=p2["player_id"],
            submitted_by="test_ref",
        )
        with pytest.raises(psycopg.errors.RaiseException, match="rating event for every participant"):
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE match_participants
                    SET outcome = CASE WHEN side = 1 THEN 'win' ELSE 'loss' END
                    WHERE match_id = %s
                    """,
                    (chess_match["match_id"],),
                )
                cur.execute(
                    "UPDATE matches SET status = 'completed', completed_at = NOW() WHERE match_id = %s",
                    (chess_match["match_id"],),
                )
                cur.execute("SET CONSTRAINTS trg_matches_completed_consistency IMMEDIATE")
        completed = complete_match(
            conn,
            match_id=chess_match["match_id"],
            winner_side=1,
            submitted_by="test_ref",
        )
        assert completed["status"] == "completed"
        assert completed["completed_at"] is not None

        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT player_id, current_rating, peak_rating, games_played, wins, losses, draws
                    FROM player_ratings
                    WHERE game_id = %s AND season_id = %s AND player_id IN (%s, %s)
                    ORDER BY player_id ASC
                    """,
                    (chess["game_id"], season["season_id"], p1["player_id"], p2["player_id"]),
                )
                ratings_by_pid = {r["player_id"]: r for r in cur.fetchall()}

                assert ratings_by_pid[p1["player_id"]]["current_rating"] == 1220
                assert ratings_by_pid[p1["player_id"]]["peak_rating"] == 1220
                assert ratings_by_pid[p1["player_id"]]["wins"] == 1
                assert ratings_by_pid[p2["player_id"]]["current_rating"] == 1180
                assert ratings_by_pid[p2["player_id"]]["peak_rating"] == 1200
                assert ratings_by_pid[p2["player_id"]]["losses"] == 1

                cur.execute(
                    """
                    SELECT player_id, event_type, rating_before, rating_after,
                           rating_delta, k_factor_used, was_calibration
                    FROM rating_history
                    WHERE match_id = %s
                    """,
                    (chess_match["match_id"],),
                )
                match_hist = {r["player_id"]: r for r in cur.fetchall()}

                assert len(match_hist) == 2
                assert match_hist[p1["player_id"]]["rating_delta"] == 20
                assert match_hist[p1["player_id"]]["k_factor_used"] == 40
                assert match_hist[p1["player_id"]]["was_calibration"] is True
                assert match_hist[p2["player_id"]]["rating_delta"] == -20


def test_immutability_triggers_block_mutation_of_completed_match_and_history(
    isolated_db_schema: str,
) -> None:
    tag = _unique_tag()
    with get_connection() as conn:
        p1 = register_player(conn, f"imm_p1_{tag}", f"imm1_{tag}@elo.local")
        p2 = register_player(conn, f"imm_p2_{tag}", f"imm2_{tag}@elo.local")
        chess = get_game(conn, game_code="chess_blitz")

        match = create_manual_match(
            conn,
            game_id=chess["game_id"],
            player1_id=p1["player_id"],
            player2_id=p2["player_id"],
            submitted_by="auditor",
        )
        completed = complete_match(
            conn,
            match_id=match["match_id"],
            winner_side=2,
            submitted_by="auditor",
        )
        match_id = completed["match_id"]
        hist_id = completed["rating_history"][0]["history_id"]

        # Service rejects re-completing an already completed match
        with pytest.raises(ConflictError):
            complete_match(conn, match_id=match_id, winner_side=1, submitted_by="auditor")

        # Trigger trg_matches_immutable_completed blocks UPDATE and DELETE on completed match
        with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE matches SET status = 'cancelled' WHERE match_id = %s",
                        (match_id,),
                    )

        with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM matches WHERE match_id = %s", (match_id,))

        # Trigger trg_match_participants_guard blocks participant edits on completed match
        with pytest.raises(psycopg.errors.RaiseException, match="completed match"):
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE match_participants SET outcome = 'draw' WHERE match_id = %s",
                        (match_id,),
                    )

        # Trigger trg_rating_history_append_only blocks UPDATE and DELETE on rating_history
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE rating_history SET rating_after = 1500, rating_delta = 300 WHERE history_id = %s",
                        (hist_id,),
                    )

        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM rating_history WHERE history_id = %s", (hist_id,))


def test_partial_unique_index_prevents_duplicate_waiting_queue_entry(
    isolated_db_schema: str,
) -> None:
    tag = _unique_tag()
    with get_connection() as conn:
        p1 = register_player(conn, f"q_dup1_{tag}", f"q1_{tag}@elo.local")
        p2 = register_player(conn, f"q_dup2_{tag}", f"q2_{tag}@elo.local")

        # Create dedicated game so queue matching is isolated to p1 and p2
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO games (code, name, team_size, allow_draws)
                    VALUES (%s, %s, 1, TRUE)
                    RETURNING game_id
                    """,
                    (f"duel_{tag}", f"Duel {tag}"),
                )
                row = cur.fetchone()
                assert row is not None
                game_id = int(row["game_id"])

        first_entry = enqueue_player(conn, player_id=p1["player_id"], game_id=game_id)
        assert first_entry["status"] == "waiting"

        # Partial unique index uq_queue_one_waiting_per_player blocks second 'waiting' entry
        with pytest.raises(psycopg.errors.UniqueViolation):
            enqueue_player(conn, player_id=p1["player_id"], game_id=game_id)

        # Once p1 is matched with p2, p1's status becomes 'matched', allowing p1 to re-queue
        enqueue_player(conn, player_id=p2["player_id"], game_id=game_id)
        matched = matchmake_pair(conn, game_id=game_id)
        assert matched is not None

        requeued = enqueue_player(conn, player_id=p1["player_id"], game_id=game_id)
        assert requeued["status"] == "waiting"
        assert requeued["queue_entry_id"] != first_entry["queue_entry_id"]


def test_concurrent_matchmaking_skip_locked_never_double_matches(
    isolated_db_schema: str,
) -> None:
    tag = _unique_tag()
    num_players = 12
    num_workers = 10  # More threads than available pairs (6 pairs) to test contention + None path

    with get_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO games (code, name, team_size, allow_draws, default_rating)
                    VALUES (%s, %s, 1, TRUE, 1200)
                    RETURNING game_id
                    """,
                    (f"conc_{tag}", f"Concurrent Arena {tag}"),
                )
                game_row = cur.fetchone()
                assert game_row is not None
                conc_game_id = int(game_row["game_id"])

        player_ids: list[int] = []
        for idx in range(num_players):
            p = register_player(
                conn,
                username=f"conc_p{idx}_{tag}",
                email=f"conc_p{idx}_{tag}@elo.local",
            )
            pid = int(p["player_id"])
            player_ids.append(pid)
            enqueue_player(conn, player_id=pid, game_id=conc_game_id, max_rating_diff=150)

    barrier = threading.Barrier(num_workers)

    def _worker(_worker_id: int) -> dict[str, object] | None:
        barrier.wait(timeout=10.0)
        with get_connection() as worker_conn:
            return matchmake_pair(worker_conn, game_id=conc_game_id)

    with ThreadPoolExecutor(max_workers=num_workers) as pool:
        results = list(pool.map(_worker, range(num_workers)))

    created_matches = [r for r in results if r is not None]
    empty_results = [r for r in results if r is None]

    assert len(created_matches) == num_players // 2
    assert len(empty_results) == num_workers - (num_players // 2)

    matched_player_ids: list[int] = []
    for m in created_matches:
        parts = m["participants"]
        assert isinstance(parts, list) and len(parts) == 2
        matched_player_ids.extend(int(part["player_id"]) for part in parts)

    # Every player matched ONCE and ONLY ONCE
    assert len(matched_player_ids) == num_players
    assert set(matched_player_ids) == set(player_ids)

    with get_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT status, COUNT(*) AS cnt
                    FROM matchmaking_queue
                    WHERE game_id = %s
                    GROUP BY status
                    """,
                    (conc_game_id,),
                )
                counts = {r["status"]: r["cnt"] for r in cur.fetchall()}
                assert counts == {"matched": num_players}


# =============================================================================
# 4. FastAPI TestClient Smoke Tests
# =============================================================================


def test_fastapi_endpoints_smoke(isolated_db_schema: str, monkeypatch: pytest.MonkeyPatch) -> None:
    tag = _unique_tag()
    monkeypatch.setenv("ELO_OPERATOR_TOKEN", "local-test-operator-token")
    monkeypatch.setenv("ELO_OPERATOR_NAME", "api_test_ref")
    operator_headers = {"Authorization": "Bearer local-test-operator-token"}
    client = TestClient(app)

    # 1) /health
    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["status"] == "ok"

    # 2) /players
    r_p1 = client.post(
        "/players",
        json={"username": f"api_alice_{tag}", "email": f"alice_{tag}@elo.local"},
    )
    assert r_p1.status_code == 201
    p1_id = r_p1.json()["player_id"]

    r_p2 = client.post(
        "/players",
        json={"username": f"api_bob_{tag}", "email": f"bob_{tag}@elo.local"},
    )
    assert r_p2.status_code == 201
    p2_id = r_p2.json()["player_id"]

    # Duplicate username -> 409 Conflict
    dup_player = client.post(
        "/players",
        json={"username": f"api_alice_{tag}", "email": f"other_{tag}@elo.local"},
    )
    assert dup_player.status_code == 409

    # 3) /queue + /matchmaking/run on table_tennis_1v1 (empty waiting queue in seed)
    q1 = client.post(
        "/queue",
        json={"player_id": p1_id, "game_code": "table_tennis_1v1", "max_rating_diff": 200},
    )
    assert q1.status_code == 201

    # Duplicate waiting queue -> 409 Conflict
    q1_dup = client.post(
        "/queue",
        json={"player_id": p1_id, "game_code": "table_tennis_1v1", "max_rating_diff": 200},
    )
    assert q1_dup.status_code == 409

    q2 = client.post(
        "/queue",
        json={"player_id": p2_id, "game_code": "table_tennis_1v1", "max_rating_diff": 200},
    )
    assert q2.status_code == 201

    mm_resp = client.post(
        "/matchmaking/run", json={"game_code": "table_tennis_1v1"}, headers=operator_headers
    )
    assert mm_resp.status_code == 200
    mm_data = mm_resp.json()
    assert mm_data["matched"] is True
    mm_match_id = mm_data["match"]["match_id"]

    # Complete the matchmade Table Tennis match
    denied = client.post(f"/matches/{mm_match_id}/complete", json={"winner_side": 1})
    assert denied.status_code == 401
    comp_mm = client.post(
        f"/matches/{mm_match_id}/complete",
        json={"winner_side": 1},
        headers=operator_headers,
    )
    assert comp_mm.status_code == 200
    assert comp_mm.json()["status"] == "completed"
    assert comp_mm.json()["submitted_by"] == "api_test_ref"

    # 4) /matches/manual + /matches/{match_id}/complete
    manual_resp = client.post(
        "/matches/manual",
        json={
            "game_code": "chess_blitz",
            "player1_id": p1_id,
            "player2_id": p2_id,
            "status": "scheduled",
        },
        headers=operator_headers,
    )
    assert manual_resp.status_code == 201
    manual_match_id = manual_resp.json()["match_id"]

    comp_manual = client.post(
        f"/matches/{manual_match_id}/complete",
        json={"winner_side": None},
        headers=operator_headers,
    )
    assert comp_manual.status_code == 200
    assert comp_manual.json()["status"] == "completed"

    # Re-completing returns 409 Conflict
    comp_again = client.post(
        f"/matches/{manual_match_id}/complete",
        json={"winner_side": 1},
        headers=operator_headers,
    )
    assert comp_again.status_code == 409

    # 5) /leaderboard/{game_code}
    lb_resp = client.get("/leaderboard/table_tennis_1v1?limit=10")
    assert lb_resp.status_code == 200
    lb_json = lb_resp.json()
    assert lb_json["game_code"] == "table_tennis_1v1"
    assert lb_json["count"] >= 2
    usernames = {entry["username"] for entry in lb_json["entries"]}
    assert f"api_alice_{tag}" in usernames
    assert f"api_bob_{tag}" in usernames
