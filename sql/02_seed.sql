-- =============================================================================
-- Elo Matchmaking & Rating System — Realistic Seed Data
-- =============================================================================

BEGIN;

-- 1. Rank Tiers (6 non-overlapping tiers)
INSERT INTO rank_tiers (code, name, min_rating, max_rating, tier_order) VALUES
    ('bronze',      'Bronze',      0,    999,  1),
    ('silver',      'Silver',      1000, 1199, 2),
    ('gold',        'Gold',        1200, 1499, 3),
    ('platinum',    'Platinum',    1500, 1799, 4),
    ('diamond',     'Diamond',     1800, 2099, 5),
    ('grandmaster', 'Grandmaster', 2100, NULL, 6);

-- 2. Games (3 games; street_fighter_6 & table_tennis_1v1 disallow draws)
INSERT INTO games (code, name, team_size, allow_draws, default_rating, min_rating, k_factor_standard, k_factor_calibration, calibration_matches) VALUES
    ('chess_blitz',      'Chess Blitz',       1, TRUE,  1200, 100, 20, 40, 10),
    ('street_fighter_6', 'Street Fighter 6',  1, FALSE, 1200, 100, 24, 48, 8),
    ('table_tennis_1v1', 'Table Tennis 1v1',  1, FALSE, 1200, 200, 16, 32, 5);

-- 3. Seasons (Season 1 archived, Season 2 active)
INSERT INTO seasons (name, starts_at, ends_at, is_active) VALUES
    ('Season 1 - Alpha', '2026-01-01 00:00:00+00', '2026-06-30 23:59:59+00', FALSE),
    ('Season 2 - Rise',  '2026-07-01 00:00:00+00', '2026-12-31 23:59:59+00', TRUE);

-- 4. Players (12 players)
INSERT INTO players (username, email) VALUES
    ('gm_kaspar',    'kaspar@elo.local'),
    ('tactician_li', 'li@elo.local'),
    ('blitz_nova',   'nova@elo.local'),
    ('rook_vortex',  'vortex@elo.local'),
    ('ryu_main',     'ryu@elo.local'),
    ('ken_rush',     'ken@elo.local'),
    ('chun_frame',   'chun@elo.local'),
    ('spin_ace',     'spin@elo.local'),
    ('paddle_zen',   'zen@elo.local'),
    ('elo_rookie',   'rookie@elo.local'),
    ('shadow_k',     'shadow@elo.local'),
    ('pixel_fox',    'fox@elo.local');

-- 5. Player Ratings, Matches, Participants, Rating History & Matchmaking Queue
DO $$
DECLARE
    v_g_chess   BIGINT;
    v_g_sf6     BIGINT;
    v_g_tt      BIGINT;

    v_s1        BIGINT;
    v_s2        BIGINT;

    v_p_kaspar  BIGINT;
    v_p_li      BIGINT;
    v_p_nova    BIGINT;
    v_p_vortex  BIGINT;
    v_p_ryu     BIGINT;
    v_p_ken     BIGINT;
    v_p_chun    BIGINT;
    v_p_spin    BIGINT;
    v_p_zen     BIGINT;
    v_p_rookie  BIGINT;
    v_p_shadow  BIGINT;
    v_p_fox     BIGINT;

    v_m1  BIGINT;
    v_m2  BIGINT;
    v_m3  BIGINT;
    v_m4  BIGINT;
    v_m5  BIGINT;
    v_m6  BIGINT;
    v_m7  BIGINT;
    v_m8  BIGINT;
    v_m9  BIGINT;
    v_m10 BIGINT;
BEGIN
    SELECT game_id INTO v_g_chess FROM games WHERE code = 'chess_blitz';
    SELECT game_id INTO v_g_sf6   FROM games WHERE code = 'street_fighter_6';
    SELECT game_id INTO v_g_tt    FROM games WHERE code = 'table_tennis_1v1';

    SELECT season_id INTO v_s1 FROM seasons WHERE name = 'Season 1 - Alpha';
    SELECT season_id INTO v_s2 FROM seasons WHERE name = 'Season 2 - Rise';

    SELECT player_id INTO v_p_kaspar FROM players WHERE username = 'gm_kaspar';
    SELECT player_id INTO v_p_li     FROM players WHERE username = 'tactician_li';
    SELECT player_id INTO v_p_nova   FROM players WHERE username = 'blitz_nova';
    SELECT player_id INTO v_p_vortex FROM players WHERE username = 'rook_vortex';
    SELECT player_id INTO v_p_ryu    FROM players WHERE username = 'ryu_main';
    SELECT player_id INTO v_p_ken    FROM players WHERE username = 'ken_rush';
    SELECT player_id INTO v_p_chun   FROM players WHERE username = 'chun_frame';
    SELECT player_id INTO v_p_spin   FROM players WHERE username = 'spin_ace';
    SELECT player_id INTO v_p_zen    FROM players WHERE username = 'paddle_zen';
    SELECT player_id INTO v_p_rookie FROM players WHERE username = 'elo_rookie';
    SELECT player_id INTO v_p_shadow FROM players WHERE username = 'shadow_k';
    SELECT player_id INTO v_p_fox    FROM players WHERE username = 'pixel_fox';

    -- Player Ratings: Season 1 (Chess Blitz)
    INSERT INTO player_ratings (player_id, game_id, season_id, current_rating, peak_rating, games_played, wins, losses, draws, is_calibrated, updated_at) VALUES
        (v_p_kaspar, v_g_chess, v_s1, 1220, 1220, 2, 1, 0, 1, FALSE, '2026-05-15 18:20:00+00'),
        (v_p_li,     v_g_chess, v_s1, 1180, 1200, 1, 0, 1, 0, FALSE, '2026-05-10 14:10:00+00'),
        (v_p_nova,   v_g_chess, v_s1, 1200, 1200, 1, 0, 0, 1, FALSE, '2026-05-15 18:20:00+00');

    -- Player Ratings: Season 2 (Chess Blitz)
    INSERT INTO player_ratings (player_id, game_id, season_id, current_rating, peak_rating, games_played, wins, losses, draws, is_calibrated, updated_at) VALUES
        (v_p_kaspar, v_g_chess, v_s2, 2120, 2120, 1, 1, 0, 0, TRUE,  '2026-08-01 12:15:00+00'),
        (v_p_li,     v_g_chess, v_s2, 1840, 1840, 1, 1, 0, 0, TRUE,  '2026-08-02 15:30:00+00'),
        (v_p_nova,   v_g_chess, v_s2, 1520, 1520, 2, 1, 1, 0, FALSE, '2026-08-03 19:45:00+00'),
        (v_p_vortex, v_g_chess, v_s2, 1160, 1200, 1, 0, 1, 0, FALSE, '2026-08-02 15:30:00+00'),
        (v_p_rookie, v_g_chess, v_s2,  960, 1000, 1, 0, 1, 0, FALSE, '2026-08-03 19:45:00+00'),
        (v_p_shadow, v_g_chess, v_s2, 1200, 1200, 0, 0, 0, 0, FALSE, '2026-07-10 09:00:00+00');

    -- Player Ratings: Season 2 (Street Fighter 6)
    INSERT INTO player_ratings (player_id, game_id, season_id, current_rating, peak_rating, games_played, wins, losses, draws, is_calibrated, updated_at) VALUES
        (v_p_ryu,  v_g_sf6, v_s2, 1548, 1548, 2, 2, 0, 0, TRUE,  '2026-08-05 20:20:00+00'),
        (v_p_ken,  v_g_sf6, v_s2, 1276, 1300, 1, 0, 1, 0, FALSE, '2026-08-04 17:20:00+00'),
        (v_p_chun, v_g_sf6, v_s2, 1176, 1200, 1, 0, 1, 0, FALSE, '2026-08-05 20:20:00+00'),
        (v_p_fox,  v_g_sf6, v_s2, 1200, 1200, 0, 0, 0, 0, FALSE, '2026-07-15 11:00:00+00');

    -- Player Ratings: Season 2 (Table Tennis 1v1)
    INSERT INTO player_ratings (player_id, game_id, season_id, current_rating, peak_rating, games_played, wins, losses, draws, is_calibrated, updated_at) VALUES
        (v_p_spin, v_g_tt, v_s2, 1316, 1316, 1, 1, 0, 0, FALSE, '2026-08-06 16:15:00+00'),
        (v_p_zen,  v_g_tt, v_s2, 1184, 1200, 1, 0, 1, 0, FALSE, '2026-08-06 16:15:00+00');

    -- Season Init entries in rating_history
    INSERT INTO rating_history (player_id, game_id, season_id, event_type, match_id, rating_before, rating_after, rating_delta, k_factor_used, was_calibration, recorded_at) VALUES
        (v_p_kaspar, v_g_chess, v_s1, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-01-01 00:05:00+00'),
        (v_p_li,     v_g_chess, v_s1, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-01-01 00:05:00+00'),
        (v_p_nova,   v_g_chess, v_s1, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-01-01 00:05:00+00'),
        (v_p_kaspar, v_g_chess, v_s2, 'season_init', NULL, 2100, 2100, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_li,     v_g_chess, v_s2, 'season_init', NULL, 1820, 1820, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_nova,   v_g_chess, v_s2, 'season_init', NULL, 1500, 1500, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_vortex, v_g_chess, v_s2, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_rookie, v_g_chess, v_s2, 'season_init', NULL, 1000, 1000, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_shadow, v_g_chess, v_s2, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-07-10 09:00:00+00'),
        (v_p_ryu,    v_g_sf6,   v_s2, 'season_init', NULL, 1500, 1500, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_ken,    v_g_sf6,   v_s2, 'season_init', NULL, 1300, 1300, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_chun,   v_g_sf6,   v_s2, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_fox,    v_g_sf6,   v_s2, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-07-15 11:00:00+00'),
        (v_p_spin,   v_g_tt,    v_s2, 'season_init', NULL, 1300, 1300, 0, NULL, FALSE, '2026-07-01 00:05:00+00'),
        (v_p_zen,    v_g_tt,    v_s2, 'season_init', NULL, 1200, 1200, 0, NULL, FALSE, '2026-07-01 00:05:00+00');

    -- Matches: insert as in_progress/scheduled first so match_participants trigger allows inserting participants,
    -- then transition completed matches to status = 'completed'.
    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_chess, v_s1, 'matchmaking', 'in_progress', '2026-05-10 14:00:00+00', '2026-05-10 14:01:00+00')
    RETURNING match_id INTO v_m1;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_chess, v_s1, 'manual', 'in_progress', '2026-05-15 18:00:00+00', '2026-05-15 18:02:00+00')
    RETURNING match_id INTO v_m2;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_chess, v_s2, 'matchmaking', 'in_progress', '2026-08-01 12:00:00+00', '2026-08-01 12:01:00+00')
    RETURNING match_id INTO v_m3;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_chess, v_s2, 'matchmaking', 'in_progress', '2026-08-02 15:10:00+00', '2026-08-02 15:12:00+00')
    RETURNING match_id INTO v_m4;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_chess, v_s2, 'manual', 'in_progress', '2026-08-03 19:20:00+00', '2026-08-03 19:22:00+00')
    RETURNING match_id INTO v_m5;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_chess, v_s2, 'matchmaking', 'in_progress', '2026-08-10 10:00:00+00', '2026-08-10 10:01:00+00')
    RETURNING match_id INTO v_m6;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_sf6, v_s2, 'matchmaking', 'in_progress', '2026-08-04 17:00:00+00', '2026-08-04 17:02:00+00')
    RETURNING match_id INTO v_m7;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_sf6, v_s2, 'matchmaking', 'in_progress', '2026-08-05 20:00:00+00', '2026-08-05 20:03:00+00')
    RETURNING match_id INTO v_m8;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_sf6, v_s2, 'manual', 'scheduled', '2026-08-11 09:00:00+00', NULL)
    RETURNING match_id INTO v_m9;

    INSERT INTO matches (game_id, season_id, source, status, created_at, started_at)
    VALUES (v_g_tt, v_s2, 'matchmaking', 'in_progress', '2026-08-06 16:00:00+00', '2026-08-06 16:01:00+00')
    RETURNING match_id INTO v_m10;

    -- Match Participants
    INSERT INTO match_participants (match_id, player_id, side, outcome) VALUES
        (v_m1,  v_p_kaspar, 1, 'win'),
        (v_m1,  v_p_li,     2, 'loss'),
        (v_m2,  v_p_kaspar, 1, 'draw'),
        (v_m2,  v_p_nova,   2, 'draw'),
        (v_m3,  v_p_kaspar, 1, 'win'),
        (v_m3,  v_p_nova,   2, 'loss'),
        (v_m4,  v_p_li,     1, 'win'),
        (v_m4,  v_p_vortex, 2, 'loss'),
        (v_m5,  v_p_nova,   1, 'win'),
        (v_m5,  v_p_rookie, 2, 'loss'),
        (v_m6,  v_p_kaspar, 1, NULL),
        (v_m6,  v_p_li,     2, NULL),
        (v_m7,  v_p_ryu,    1, 'win'),
        (v_m7,  v_p_ken,    2, 'loss'),
        (v_m8,  v_p_ryu,    1, 'win'),
        (v_m8,  v_p_chun,   2, 'loss'),
        (v_m9,  v_p_ken,    1, NULL),
        (v_m9,  v_p_chun,   2, NULL),
        (v_m10, v_p_spin,   1, 'win'),
        (v_m10, v_p_zen,    2, 'loss');

    -- Transition finished matches to completed
    UPDATE matches SET status = 'completed', submitted_by = 'matchmaker', completed_at = '2026-05-10 14:10:00+00' WHERE match_id = v_m1;
    UPDATE matches SET status = 'completed', submitted_by = 'admin_ref',  completed_at = '2026-05-15 18:20:00+00' WHERE match_id = v_m2;
    UPDATE matches SET status = 'completed', submitted_by = 'matchmaker', completed_at = '2026-08-01 12:15:00+00' WHERE match_id = v_m3;
    UPDATE matches SET status = 'completed', submitted_by = 'matchmaker', completed_at = '2026-08-02 15:30:00+00' WHERE match_id = v_m4;
    UPDATE matches SET status = 'completed', submitted_by = 'admin_ref',  completed_at = '2026-08-03 19:45:00+00' WHERE match_id = v_m5;
    UPDATE matches SET status = 'completed', submitted_by = 'matchmaker', completed_at = '2026-08-04 17:20:00+00' WHERE match_id = v_m7;
    UPDATE matches SET status = 'completed', submitted_by = 'matchmaker', completed_at = '2026-08-05 20:20:00+00' WHERE match_id = v_m8;
    UPDATE matches SET status = 'completed', submitted_by = 'matchmaker', completed_at = '2026-08-06 16:15:00+00' WHERE match_id = v_m10;

    -- Match Rating History (consistent with player_ratings)
    INSERT INTO rating_history (player_id, game_id, season_id, event_type, match_id, rating_before, rating_after, rating_delta, k_factor_used, was_calibration, recorded_at) VALUES
        -- M1 (S1 chess_blitz)
        (v_p_kaspar, v_g_chess, v_s1, 'match', v_m1, 1200, 1220,  20, 40, TRUE, '2026-05-10 14:10:00+00'),
        (v_p_li,     v_g_chess, v_s1, 'match', v_m1, 1200, 1180, -20, 40, TRUE, '2026-05-10 14:10:00+00'),
        -- M2 (S1 chess_blitz draw)
        (v_p_kaspar, v_g_chess, v_s1, 'match', v_m2, 1220, 1220,   0, 40, TRUE, '2026-05-15 18:20:00+00'),
        (v_p_nova,   v_g_chess, v_s1, 'match', v_m2, 1200, 1200,   0, 40, TRUE, '2026-05-15 18:20:00+00'),
        -- M3 (S2 chess_blitz)
        (v_p_kaspar, v_g_chess, v_s2, 'match', v_m3, 2100, 2120,  20, 20, FALSE, '2026-08-01 12:15:00+00'),
        (v_p_nova,   v_g_chess, v_s2, 'match', v_m3, 1500, 1480, -20, 40, TRUE,  '2026-08-01 12:15:00+00'),
        -- M4 (S2 chess_blitz)
        (v_p_li,     v_g_chess, v_s2, 'match', v_m4, 1820, 1840,  20, 20, FALSE, '2026-08-02 15:30:00+00'),
        (v_p_vortex, v_g_chess, v_s2, 'match', v_m4, 1200, 1160, -40, 40, TRUE,  '2026-08-02 15:30:00+00'),
        -- M5 (S2 chess_blitz)
        (v_p_nova,   v_g_chess, v_s2, 'match', v_m5, 1480, 1520,  40, 40, TRUE,  '2026-08-03 19:45:00+00'),
        (v_p_rookie, v_g_chess, v_s2, 'match', v_m5, 1000,  960, -40, 40, TRUE,  '2026-08-03 19:45:00+00'),
        -- M7 (S2 street_fighter_6)
        (v_p_ryu,    v_g_sf6,   v_s2, 'match', v_m7, 1500, 1524,  24, 24, FALSE, '2026-08-04 17:20:00+00'),
        (v_p_ken,    v_g_sf6,   v_s2, 'match', v_m7, 1300, 1276, -24, 48, TRUE,  '2026-08-04 17:20:00+00'),
        -- M8 (S2 street_fighter_6)
        (v_p_ryu,    v_g_sf6,   v_s2, 'match', v_m8, 1524, 1548,  24, 24, FALSE, '2026-08-05 20:20:00+00'),
        (v_p_chun,   v_g_sf6,   v_s2, 'match', v_m8, 1200, 1176, -24, 48, TRUE,  '2026-08-05 20:20:00+00'),
        -- M10 (S2 table_tennis_1v1)
        (v_p_spin,   v_g_tt,    v_s2, 'match', v_m10, 1300, 1316,  16, 32, TRUE, '2026-08-06 16:15:00+00'),
        (v_p_zen,    v_g_tt,    v_s2, 'match', v_m10, 1200, 1184, -16, 32, TRUE, '2026-08-06 16:15:00+00');

    -- Matchmaking Queue: 2 historical matched entries + 4 waiting entries
    INSERT INTO matchmaking_queue (player_id, game_id, season_id, rating_snapshot, max_rating_diff, status, matched_match_id, enqueued_at, resolved_at) VALUES
        (v_p_ryu,    v_g_sf6,   v_s2, 1500, 250, 'matched', v_m7, '2026-08-04 16:58:00+00', '2026-08-04 17:00:00+00'),
        (v_p_ken,    v_g_sf6,   v_s2, 1300, 250, 'matched', v_m7, '2026-08-04 16:59:10+00', '2026-08-04 17:00:00+00'),
        (v_p_vortex, v_g_chess, v_s2, 1160, 150, 'waiting', NULL, '2026-08-11 10:00:00+00', NULL),
        (v_p_rookie, v_g_chess, v_s2,  960, 250, 'waiting', NULL, '2026-08-11 10:02:00+00', NULL),
        (v_p_shadow, v_g_chess, v_s2, 1200, 100, 'waiting', NULL, '2026-08-11 10:03:30+00', NULL),
        (v_p_fox,    v_g_sf6,   v_s2, 1200, 150, 'waiting', NULL, '2026-08-11 10:05:00+00', NULL);
END;
$$;

COMMIT;
