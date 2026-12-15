-- =============================================================================
-- Elo Matchmaking & Rating System — Operational & Analytical Queries
-- =============================================================================
-- Safe to execute repeatedly via:
--   psql -v ON_ERROR_STOP=1 -U postgres -d elo_matchmaking -f sql/03_queries.sql
-- All mutating operational demos are wrapped in BEGIN ... ROLLBACK blocks so
-- seed data remains untouched.
-- =============================================================================

-- =============================================================================
-- PART 1: CRUD / OPERATIONAL QUERIES (Операционные и CRUD-запросы)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Query 1 [CREATE]: Register a new player and initialize their active-season
-- rating + season_init audit record
-- Запрос 1 [CREATE]: Регистрация нового игрока и инициализация рейтинга
-- в активном сезоне с записью season_init в rating_history
-- -----------------------------------------------------------------------------
BEGIN;

WITH new_player AS (
    INSERT INTO players (username, email)
    VALUES ('demo_challenger', 'demo_challenger@elo.local')
    RETURNING player_id, username
),
target_context AS (
    SELECT g.game_id, g.default_rating, s.season_id
    FROM games g
    CROSS JOIN seasons s
    WHERE g.code = 'chess_blitz'
      AND s.is_active = TRUE
),
init_rating AS (
    INSERT INTO player_ratings (
        player_id, game_id, season_id,
        current_rating, peak_rating,
        games_played, wins, losses, draws, is_calibrated
    )
    SELECT
        np.player_id, tc.game_id, tc.season_id,
        tc.default_rating, tc.default_rating,
        0, 0, 0, 0, FALSE
    FROM new_player np
    CROSS JOIN target_context tc
    RETURNING player_id, game_id, season_id, current_rating
)
INSERT INTO rating_history (
    player_id, game_id, season_id,
    event_type, match_id,
    rating_before, rating_after, rating_delta,
    k_factor_used, was_calibration
)
SELECT
    ir.player_id, ir.game_id, ir.season_id,
    'season_init', NULL,
    ir.current_rating, ir.current_rating, 0,
    NULL, FALSE
FROM init_rating ir
RETURNING history_id, player_id, game_id, season_id, rating_after;

ROLLBACK;

-- -----------------------------------------------------------------------------
-- Query 2 [CREATE]: Enqueue an existing player into the matchmaking queue
-- Запрос 2 [CREATE]: Постановка существующего игрока в очередь матчмейкинга
-- -----------------------------------------------------------------------------
BEGIN;

INSERT INTO matchmaking_queue (
    player_id, game_id, season_id,
    rating_snapshot, max_rating_diff, status
)
SELECT
    p.player_id,
    pr.game_id,
    pr.season_id,
    pr.current_rating,
    150,
    'waiting'
FROM players p
JOIN player_ratings pr ON pr.player_id = p.player_id
JOIN games g           ON g.game_id    = pr.game_id
JOIN seasons s         ON s.season_id  = pr.season_id
WHERE p.username = 'gm_kaspar'
  AND g.code = 'chess_blitz'
  AND s.is_active = TRUE
  AND NOT EXISTS (
      SELECT 1
      FROM matchmaking_queue mq
      WHERE mq.player_id = p.player_id
        AND mq.status = 'waiting'
  )
RETURNING queue_entry_id, player_id, rating_snapshot, max_rating_diff, status;

ROLLBACK;

-- -----------------------------------------------------------------------------
-- Query 3 [READ/MATCHMAKING]: Find compatible opponent for the oldest waiting
-- ticket using LATERAL + FOR UPDATE SKIP LOCKED (avoids O(n^2) self-join) and
-- wait-time rating tolerance expansion
-- Запрос 3 [READ/MATCHMAKING]: Поиск совместимого соперника для самой ранней
-- заявки через LATERAL + FOR UPDATE SKIP LOCKED (без O(n^2) self-join) с
-- расширением допустимого разброса рейтинга по времени ожидания
-- -----------------------------------------------------------------------------
BEGIN;

WITH search_scope AS (
    SELECT g.game_id, s.season_id, 50 AS expand_tolerance_per_minute
    FROM games g
    CROSS JOIN seasons s
    WHERE g.code = 'chess_blitz' AND s.is_active
),
oldest_ticket AS (
    SELECT
        mq.queue_entry_id,
        mq.player_id,
        mq.game_id,
        mq.season_id,
        mq.rating_snapshot,
        mq.max_rating_diff,
        mq.enqueued_at,
        scope.expand_tolerance_per_minute
    FROM matchmaking_queue mq
    JOIN search_scope scope USING (game_id, season_id)
    WHERE mq.status = 'waiting'
    ORDER BY mq.enqueued_at ASC, mq.queue_entry_id ASC
    LIMIT 1
    FOR UPDATE OF mq SKIP LOCKED
)
SELECT
    q1.queue_entry_id                              AS requester_entry_id,
    p1.username                                    AS requester_username,
    q1.rating_snapshot                             AS requester_rating,
    q1.max_rating_diff                             AS requester_base_diff,
    q2.queue_entry_id                              AS opponent_entry_id,
    p2.username                                    AS opponent_username,
    q2.rating_snapshot                             AS opponent_rating,
    ABS(q1.rating_snapshot - q2.rating_snapshot)   AS rating_gap,
    g.code                                         AS game_code,
    q2.enqueued_at                                 AS opponent_enqueued_at
FROM oldest_ticket q1
JOIN players p1 ON p1.player_id = q1.player_id
JOIN games g    ON g.game_id    = q1.game_id
LEFT JOIN LATERAL (
    SELECT
        mq2.queue_entry_id,
        mq2.player_id,
        mq2.rating_snapshot,
        mq2.max_rating_diff,
        mq2.enqueued_at
    FROM matchmaking_queue mq2
    WHERE mq2.game_id   = q1.game_id
      AND mq2.season_id = q1.season_id
      AND mq2.player_id <> q1.player_id
      AND mq2.status    = 'waiting'
      AND ABS(q1.rating_snapshot - mq2.rating_snapshot)
          <= LEAST(q1.max_rating_diff, mq2.max_rating_diff)
             + GREATEST(
                 0,
                 FLOOR(EXTRACT(EPOCH FROM (NOW() - LEAST(q1.enqueued_at, mq2.enqueued_at))) / 60)
                 * q1.expand_tolerance_per_minute
             )
    ORDER BY ABS(q1.rating_snapshot - mq2.rating_snapshot) ASC,
             mq2.enqueued_at ASC, mq2.queue_entry_id ASC
    LIMIT 1
    FOR UPDATE OF mq2 SKIP LOCKED
) q2 ON TRUE
LEFT JOIN players p2 ON p2.player_id = q2.player_id;

ROLLBACK;

-- -----------------------------------------------------------------------------
-- Query 4 [CREATE]: Create a manual scheduled match and assign 2 participants
-- Запрос 4 [CREATE]: Создание ручного запланированного матча и добавление участников
-- -----------------------------------------------------------------------------
BEGIN;

WITH target_game_season AS (
    SELECT g.game_id, s.season_id
    FROM games g
    CROSS JOIN seasons s
    WHERE g.code = 'chess_blitz'
      AND s.is_active = TRUE
),
created_match AS (
    INSERT INTO matches (game_id, season_id, source, status, submitted_by)
    SELECT game_id, season_id, 'manual', 'scheduled', 'admin_moderator'
    FROM target_game_season
    RETURNING match_id
)
INSERT INTO match_participants (match_id, player_id, side, outcome)
SELECT
    cm.match_id,
    p.player_id,
    CASE WHEN p.username = 'shadow_k' THEN 1 ELSE 2 END AS side,
    NULL
FROM created_match cm
JOIN players p ON p.username IN ('shadow_k', 'rook_vortex')
RETURNING match_id, player_id, side, outcome;

ROLLBACK;

-- -----------------------------------------------------------------------------
-- Query 5 [UPDATE]: Cancel a specific scheduled match (scoped to 1 target row)
-- Запрос 5 [UPDATE]: Отмена конкретного запланированного матча (1 целевой матч)
-- -----------------------------------------------------------------------------
BEGIN;

WITH target_match AS (
    SELECT match_id
    FROM matches
    WHERE status = 'scheduled'
    ORDER BY created_at ASC, match_id ASC
    LIMIT 1
    FOR UPDATE
)
UPDATE matches m
SET status = 'cancelled',
    submitted_by = COALESCE(m.submitted_by, 'admin_moderator')
FROM target_match tm
WHERE m.match_id = tm.match_id
RETURNING m.match_id, m.game_id, m.season_id, m.status, m.submitted_by;

ROLLBACK;

-- -----------------------------------------------------------------------------
-- Query 6 [UPDATE]: Update game K-factor settings
-- Запрос 6 [UPDATE]: Обновление коэффициентов K-factor для игры
-- -----------------------------------------------------------------------------
BEGIN;

UPDATE games
SET k_factor_standard    = 22,
    k_factor_calibration = 44
WHERE code = 'chess_blitz'
RETURNING game_id, code, k_factor_standard, k_factor_calibration;

ROLLBACK;

-- -----------------------------------------------------------------------------
-- Query 7 [READ]: Read a player's profile, ratings, and rank tier across games
-- without scanning the full-table leaderboard window view
-- Запрос 7 [READ]: Получение профиля игрока, текущих рейтингов и ранга по играм
-- без полного пересчёта оконной функции по всей таблице
-- -----------------------------------------------------------------------------
SELECT
    p.player_id,
    p.username,
    p.email,
    g.code                                                        AS game_code,
    s.name                                                        AS season_name,
    pr.current_rating,
    pr.peak_rating,
    pr.games_played,
    pr.wins,
    pr.losses,
    pr.draws,
    CASE
        WHEN pr.games_played > 0
            THEN ROUND((pr.wins::NUMERIC / pr.games_played) * 100, 2)
        ELSE 0.00
    END                                                           AS win_rate_pct,
    pr.is_calibrated,
    rt.name                                                       AS tier_name,
    1 + (
        SELECT COUNT(DISTINCT (pr2.current_rating, pr2.wins))
        FROM player_ratings pr2
        WHERE pr2.game_id = pr.game_id
          AND pr2.season_id = pr.season_id
          AND (
              pr2.current_rating > pr.current_rating
              OR (pr2.current_rating = pr.current_rating AND pr2.wins > pr.wins)
          )
    )                                                             AS leaderboard_rank
FROM players p
LEFT JOIN player_ratings pr ON pr.player_id = p.player_id
LEFT JOIN games g           ON g.game_id    = pr.game_id
LEFT JOIN seasons s         ON s.season_id  = pr.season_id
LEFT JOIN rank_tiers rt     ON pr.current_rating >= rt.min_rating
                           AND (rt.max_rating IS NULL OR pr.current_rating <= rt.max_rating)
WHERE p.username = 'gm_kaspar'
ORDER BY s.is_active DESC NULLS LAST, g.code;

-- -----------------------------------------------------------------------------
-- Query 8 [DELETE]: Remove an unused draft game with no dependent records
-- Запрос 8 [DELETE]: Удаление неиспользуемого черновика дисциплины
-- -----------------------------------------------------------------------------
BEGIN;

INSERT INTO games (code, name)
VALUES ('demo_unused_draft', 'Demo unused draft');

DELETE FROM games g
WHERE g.code = 'demo_unused_draft'
  AND NOT EXISTS (SELECT 1 FROM matches m WHERE m.game_id = g.game_id)
  AND NOT EXISTS (SELECT 1 FROM player_ratings pr WHERE pr.game_id = g.game_id)
  AND NOT EXISTS (SELECT 1 FROM matchmaking_queue mq WHERE mq.game_id = g.game_id)
RETURNING g.game_id, g.code;

ROLLBACK;


-- =============================================================================
-- PART 2: ANALYTICAL QUERIES (Аналитические запросы)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Analytics 1: Active season leaderboard with DENSE_RANK, tier distribution,
-- and rating gap to the #1 player in each game
-- Аналитика 1: Таблица лидеров активного сезона с DENSE_RANK, рангом и
-- отставанием от лидера в каждой дисциплине
-- -----------------------------------------------------------------------------
SELECT
    g.code                                                        AS game_code,
    g.name                                                        AS game_name,
    p.username,
    pr.current_rating,
    pr.peak_rating,
    rt.name                                                       AS tier_name,
    pr.games_played,
    ROUND(
        CASE WHEN pr.games_played > 0
             THEN (pr.wins::NUMERIC / pr.games_played) * 100
             ELSE 0
        END, 2
    )                                                             AS win_rate_pct,
    DENSE_RANK() OVER (
        PARTITION BY pr.game_id, pr.season_id
        ORDER BY pr.current_rating DESC, pr.wins DESC
    )                                                             AS rank_in_game,
    FIRST_VALUE(pr.current_rating) OVER (
        PARTITION BY pr.game_id, pr.season_id
        ORDER BY pr.current_rating DESC, pr.wins DESC
    ) - pr.current_rating                                         AS rating_behind_leader
FROM player_ratings pr
JOIN players p     ON p.player_id  = pr.player_id
JOIN games g       ON g.game_id    = pr.game_id
JOIN seasons s     ON s.season_id  = pr.season_id
LEFT JOIN rank_tiers rt ON pr.current_rating >= rt.min_rating
                  AND (rt.max_rating IS NULL OR pr.current_rating <= rt.max_rating)
WHERE s.is_active = TRUE
ORDER BY g.code, rank_in_game, p.username;

-- -----------------------------------------------------------------------------
-- Analytics 2: Player Elo progression with LAG and cumulative season delta
-- Аналитика 2: Динамика изменения Elo игроков (LAG предыдущего рейтинга и
-- накопленная дельта за сезон)
-- -----------------------------------------------------------------------------
SELECT
    p.username,
    g.code                                              AS game_code,
    s.name                                              AS season_name,
    rh.event_type,
    rh.match_id,
    rh.recorded_at,
    rh.rating_before,
    rh.rating_after,
    rh.rating_delta,
    LAG(rh.rating_after) OVER (
        PARTITION BY rh.player_id, rh.game_id, rh.season_id
        ORDER BY rh.recorded_at, rh.history_id
    )                                                   AS prev_recorded_rating,
    SUM(rh.rating_delta) OVER (
        PARTITION BY rh.player_id, rh.game_id, rh.season_id
        ORDER BY rh.recorded_at, rh.history_id
    )                                                   AS cumulative_season_delta,
    rh.k_factor_used,
    rh.was_calibration
FROM rating_history rh
JOIN players p ON p.player_id = rh.player_id
JOIN games g   ON g.game_id   = rh.game_id
JOIN seasons s ON s.season_id = rh.season_id
ORDER BY s.season_id, g.code, p.username, rh.recorded_at, rh.history_id;

-- -----------------------------------------------------------------------------
-- Analytics 3: Winrate & rating summary by game and calibration state,
-- compared against overall game average via subquery
-- Аналитика 3: Статистика побед и среднего рейтинга по играм и статусу
-- калибровки с сравнением со средним рейтингом по игре
-- -----------------------------------------------------------------------------
SELECT
    g.code                                                        AS game_code,
    pr.is_calibrated,
    COUNT(*)                                                      AS player_count,
    ROUND(AVG(pr.current_rating), 1)                              AS avg_rating,
    MAX(pr.peak_rating)                                           AS max_peak_rating,
    SUM(pr.games_played)                                          AS total_games,
    SUM(pr.wins)                                                  AS total_wins,
    ROUND(
        CASE WHEN SUM(pr.games_played) > 0
             THEN (SUM(pr.wins)::NUMERIC / SUM(pr.games_played)) * 100
             ELSE 0
        END, 2
    )                                                             AS group_win_rate_pct,
    ROUND(game_avg.overall_avg_rating, 1)                         AS game_overall_avg_rating
FROM player_ratings pr
JOIN games g   ON g.game_id   = pr.game_id
JOIN seasons s ON s.season_id = pr.season_id
JOIN (
    SELECT game_id, season_id, AVG(current_rating) AS overall_avg_rating
    FROM player_ratings
    GROUP BY game_id, season_id
) game_avg
    ON game_avg.game_id   = pr.game_id
   AND game_avg.season_id = pr.season_id
WHERE s.is_active = TRUE
GROUP BY g.code, pr.is_calibrated, game_avg.overall_avg_rating
ORDER BY g.code, pr.is_calibrated DESC;

-- -----------------------------------------------------------------------------
-- Analytics 4: Matchmaking queue wait-time & rating spread analysis by game/status
-- (separating active waiting time from resolved queue time)
-- Аналитика 4: Анализ очереди матчмейкинга — время ожидания и разброс рейтинга
-- по играм и статусам заявок (разделение текущего ожидания и времени решения)
-- -----------------------------------------------------------------------------
SELECT
    g.code                                                        AS game_code,
    mq.status,
    COUNT(*)                                                      AS queue_entries,
    MIN(mq.rating_snapshot)                                       AS min_rating_in_queue,
    MAX(mq.rating_snapshot)                                       AS max_rating_in_queue,
    MAX(mq.rating_snapshot) - MIN(mq.rating_snapshot)             AS rating_spread,
    ROUND(AVG(mq.max_rating_diff), 1)                             AS avg_allowed_diff,
    ROUND(AVG(
        EXTRACT(EPOCH FROM (NOW() - mq.enqueued_at))
    ) FILTER (WHERE mq.status = 'waiting')::NUMERIC, 1)           AS avg_current_wait_seconds,
    ROUND(AVG(
        EXTRACT(EPOCH FROM (mq.resolved_at - mq.enqueued_at))
    ) FILTER (WHERE mq.status <> 'waiting')::NUMERIC, 1)          AS avg_resolved_wait_seconds,
    SUM(COUNT(*)) OVER (PARTITION BY g.code)                      AS total_entries_for_game
FROM matchmaking_queue mq
JOIN games g ON g.game_id = mq.game_id
GROUP BY g.code, mq.status
ORDER BY g.code, mq.status;
