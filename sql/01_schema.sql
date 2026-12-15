-- =============================================================================
-- Elo Matchmaking & Rating System — PostgreSQL 16 Schema
-- =============================================================================

-- 1. games
CREATE TABLE games (
    game_id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code                 VARCHAR(50)  NOT NULL UNIQUE,
    name                 VARCHAR(120) NOT NULL UNIQUE,
    team_size            SMALLINT     NOT NULL DEFAULT 1    CHECK (team_size >= 1),
    allow_draws          BOOLEAN      NOT NULL DEFAULT TRUE,
    default_rating       INTEGER      NOT NULL DEFAULT 1200 CHECK (default_rating BETWEEN 100 AND 5000),
    min_rating           INTEGER      NOT NULL DEFAULT 100  CHECK (min_rating >= 0 AND min_rating <= default_rating),
    k_factor_standard    SMALLINT     NOT NULL DEFAULT 20   CHECK (k_factor_standard BETWEEN 1 AND 100),
    k_factor_calibration SMALLINT     NOT NULL DEFAULT 40   CHECK (k_factor_calibration >= k_factor_standard AND k_factor_calibration <= 150),
    calibration_matches  SMALLINT     NOT NULL DEFAULT 10   CHECK (calibration_matches >= 0 AND calibration_matches <= 100),
    created_at           TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- 2. seasons (single global season calendar across all games)
CREATE TABLE seasons (
    season_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       VARCHAR(100) NOT NULL UNIQUE,
    starts_at  TIMESTAMPTZ  NOT NULL,
    ends_at    TIMESTAMPTZ  NOT NULL,
    is_active  BOOLEAN      NOT NULL DEFAULT FALSE,
    CONSTRAINT chk_seasons_dates CHECK (ends_at > starts_at)
);

CREATE UNIQUE INDEX uq_seasons_single_active
    ON seasons (is_active)
    WHERE is_active = TRUE;

-- 3. rank_tiers
CREATE TABLE rank_tiers (
    tier_id    SMALLINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       VARCHAR(40) NOT NULL UNIQUE,
    name       VARCHAR(80) NOT NULL UNIQUE,
    min_rating INTEGER     NOT NULL CHECK (min_rating >= 0),
    max_rating INTEGER     CHECK (max_rating IS NULL OR max_rating > min_rating),
    tier_order SMALLINT    NOT NULL UNIQUE CHECK (tier_order >= 1),
    CONSTRAINT excl_rank_tiers_overlap
        EXCLUDE USING gist ((int8range(min_rating::BIGINT, max_rating::BIGINT, '[]')) WITH &&)
);

-- 4. players
CREATE TABLE players (
    player_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username   VARCHAR(64)  NOT NULL UNIQUE,
    email      VARCHAR(255) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_players_email_format CHECK (email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$')
);

CREATE UNIQUE INDEX uq_players_username_lower ON players (LOWER(username));
CREATE UNIQUE INDEX uq_players_email_lower    ON players (LOWER(email));

-- 5. player_ratings
CREATE TABLE player_ratings (
    player_id      BIGINT      NOT NULL REFERENCES players(player_id) ON DELETE RESTRICT,
    game_id        BIGINT      NOT NULL REFERENCES games(game_id)     ON DELETE RESTRICT,
    season_id      BIGINT      NOT NULL REFERENCES seasons(season_id) ON DELETE RESTRICT,
    current_rating INTEGER     NOT NULL CHECK (current_rating >= 0),
    peak_rating    INTEGER     NOT NULL CHECK (peak_rating >= current_rating),
    games_played   INTEGER     NOT NULL DEFAULT 0 CHECK (games_played >= 0),
    wins           INTEGER     NOT NULL DEFAULT 0 CHECK (wins >= 0),
    losses         INTEGER     NOT NULL DEFAULT 0 CHECK (losses >= 0),
    draws          INTEGER     NOT NULL DEFAULT 0 CHECK (draws >= 0),
    is_calibrated  BOOLEAN     NOT NULL DEFAULT FALSE,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (player_id, game_id, season_id),
    CONSTRAINT chk_player_ratings_wdl_sum CHECK (wins + losses + draws = games_played)
);

CREATE INDEX idx_player_ratings_leaderboard
    ON player_ratings (game_id, season_id, current_rating DESC, wins DESC);

-- 6. matches
CREATE TABLE matches (
    match_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    game_id      BIGINT      NOT NULL REFERENCES games(game_id)     ON DELETE RESTRICT,
    season_id    BIGINT      NOT NULL REFERENCES seasons(season_id) ON DELETE RESTRICT,
    source       VARCHAR(20) NOT NULL CHECK (source IN ('matchmaking', 'manual')),
    status       VARCHAR(20) NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'in_progress', 'completed', 'cancelled')),
    submitted_by VARCHAR(100),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at   TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    CONSTRAINT uq_matches_id_game_season  UNIQUE (match_id, game_id, season_id),
    CONSTRAINT chk_matches_completed_at   CHECK ((status = 'completed') = (completed_at IS NOT NULL)),
    CONSTRAINT chk_matches_submitted_by   CHECK (status <> 'completed' OR submitted_by IS NOT NULL),
    CONSTRAINT chk_matches_started_ge_crt CHECK (started_at IS NULL OR started_at >= created_at),
    CONSTRAINT chk_matches_compl_ge_crt   CHECK (completed_at IS NULL OR completed_at >= created_at)
);

CREATE INDEX idx_matches_game_season_status
    ON matches (game_id, season_id, status);

CREATE OR REPLACE FUNCTION fn_matches_immutable_completed()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.status = 'completed' THEN
        RAISE EXCEPTION 'Completed match (match_id=%) is immutable and cannot be %',
            OLD.match_id, LOWER(TG_OP);
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_matches_immutable_completed
    BEFORE UPDATE OR DELETE ON matches
    FOR EACH ROW
    EXECUTE FUNCTION fn_matches_immutable_completed();

CREATE OR REPLACE FUNCTION fn_matches_completed_consistency()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_team_size        SMALLINT;
    v_allow_draws      BOOLEAN;
    v_side1_count      INTEGER;
    v_side2_count      INTEGER;
    v_null_outcomes    INTEGER;
    v_draw_count       INTEGER;
    v_side1_win        INTEGER;
    v_side1_loss       INTEGER;
    v_side2_win        INTEGER;
    v_side2_loss       INTEGER;
BEGIN
    SELECT g.team_size, g.allow_draws
    INTO v_team_size, v_allow_draws
    FROM games g
    WHERE g.game_id = NEW.game_id;

    SELECT
        COUNT(*) FILTER (WHERE side = 1),
        COUNT(*) FILTER (WHERE side = 2),
        COUNT(*) FILTER (WHERE outcome IS NULL),
        COUNT(*) FILTER (WHERE outcome = 'draw'),
        COUNT(*) FILTER (WHERE side = 1 AND outcome = 'win'),
        COUNT(*) FILTER (WHERE side = 1 AND outcome = 'loss'),
        COUNT(*) FILTER (WHERE side = 2 AND outcome = 'win'),
        COUNT(*) FILTER (WHERE side = 2 AND outcome = 'loss')
    INTO
        v_side1_count,
        v_side2_count,
        v_null_outcomes,
        v_draw_count,
        v_side1_win,
        v_side1_loss,
        v_side2_win,
        v_side2_loss
    FROM match_participants
    WHERE match_id = NEW.match_id;

    IF v_side1_count <> v_team_size OR v_side2_count <> v_team_size THEN
        RAISE EXCEPTION 'Completed match (match_id=%) must have exactly % participant(s) per side (got side1=%, side2=%)',
            NEW.match_id, v_team_size, v_side1_count, v_side2_count;
    END IF;

    IF v_null_outcomes > 0 THEN
        RAISE EXCEPTION 'Completed match (match_id=%) cannot have NULL participant outcomes',
            NEW.match_id;
    END IF;

    IF v_draw_count > 0 THEN
        IF NOT v_allow_draws THEN
            RAISE EXCEPTION 'Completed match (match_id=%) has draw outcomes, but game_id=% disallows draws',
                NEW.match_id, NEW.game_id;
        END IF;
        IF v_draw_count <> 2 * v_team_size THEN
            RAISE EXCEPTION 'Completed match (match_id=%) has partial draw outcomes; all participants must have outcome = draw',
                NEW.match_id;
        END IF;
    ELSIF NOT (
        (v_side1_win = v_team_size AND v_side2_loss = v_team_size)
        OR
        (v_side2_win = v_team_size AND v_side1_loss = v_team_size)
    ) THEN
        RAISE EXCEPTION 'Completed match (match_id=%) must have one winning side and one losing side',
            NEW.match_id;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM match_participants mp
        WHERE mp.match_id = NEW.match_id
          AND NOT EXISTS (
              SELECT 1
              FROM rating_history rh
              WHERE rh.match_id = mp.match_id AND rh.player_id = mp.player_id
          )
    ) THEN
        RAISE EXCEPTION 'Completed match (match_id=%) must have a rating event for every participant',
            NEW.match_id;
    END IF;

    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_matches_completed_consistency
    AFTER INSERT OR UPDATE OF status ON matches
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (NEW.status = 'completed')
    EXECUTE FUNCTION fn_matches_completed_consistency();

-- 7. match_participants
CREATE TABLE match_participants (
    match_id  BIGINT      NOT NULL REFERENCES matches(match_id)  ON DELETE CASCADE,
    player_id BIGINT      NOT NULL REFERENCES players(player_id) ON DELETE RESTRICT,
    side      SMALLINT    NOT NULL CHECK (side IN (1, 2)),
    outcome   VARCHAR(10) CHECK (outcome IN ('win', 'loss', 'draw')),
    PRIMARY KEY (match_id, player_id)
);

CREATE INDEX idx_match_participants_player
    ON match_participants (player_id, match_id);

CREATE OR REPLACE FUNCTION fn_match_participants_guard()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_match_status   VARCHAR(20);
    v_old_status     VARCHAR(20);
    v_team_size      SMALLINT;
    v_side_count     INTEGER;
BEGIN
    IF TG_OP = 'DELETE' THEN
        SELECT status INTO v_match_status
        FROM matches
        WHERE match_id = OLD.match_id
        FOR UPDATE;

        IF v_match_status = 'completed' THEN
            RAISE EXCEPTION 'Cannot remove participant from completed match (match_id=%)', OLD.match_id;
        END IF;

        RETURN OLD;
    END IF;

    IF TG_OP = 'UPDATE' AND NEW.match_id <> OLD.match_id THEN
        SELECT status INTO v_old_status
        FROM matches
        WHERE match_id = OLD.match_id
        FOR UPDATE;

        IF v_old_status = 'completed' THEN
            RAISE EXCEPTION 'Cannot move participant out of completed match (match_id=%)', OLD.match_id;
        END IF;
    END IF;

    SELECT m.status, g.team_size
    INTO v_match_status, v_team_size
    FROM matches m
    JOIN games g ON g.game_id = m.game_id
    WHERE m.match_id = NEW.match_id
    FOR UPDATE OF m;

    IF v_match_status = 'completed' THEN
        RAISE EXCEPTION 'Cannot % participant on completed match (match_id=%)',
            LOWER(TG_OP), NEW.match_id;
    END IF;

    SELECT COUNT(*)
    INTO v_side_count
    FROM match_participants mp
    WHERE mp.match_id = NEW.match_id
      AND mp.side = NEW.side
      AND NOT (TG_OP = 'UPDATE' AND mp.match_id = OLD.match_id AND mp.player_id = OLD.player_id);

    IF v_side_count + 1 > v_team_size THEN
        RAISE EXCEPTION 'Side % of match_id=% already has % participant(s), exceeding team_size=%',
            NEW.side, NEW.match_id, v_side_count, v_team_size;
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_match_participants_guard
    BEFORE INSERT OR UPDATE OR DELETE ON match_participants
    FOR EACH ROW
    EXECUTE FUNCTION fn_match_participants_guard();

-- 8. matchmaking_queue
CREATE TABLE matchmaking_queue (
    queue_entry_id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    player_id        BIGINT      NOT NULL REFERENCES players(player_id) ON DELETE CASCADE,
    game_id          BIGINT      NOT NULL REFERENCES games(game_id)     ON DELETE RESTRICT,
    season_id        BIGINT      NOT NULL REFERENCES seasons(season_id) ON DELETE RESTRICT,
    rating_snapshot  INTEGER     NOT NULL CHECK (rating_snapshot >= 0),
    max_rating_diff  INTEGER     NOT NULL DEFAULT 100 CHECK (max_rating_diff >= 0),
    status           VARCHAR(20) NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'matched', 'cancelled', 'expired')),
    matched_match_id BIGINT      REFERENCES matches(match_id) ON DELETE RESTRICT,
    enqueued_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at      TIMESTAMPTZ,
    CONSTRAINT fk_queue_match_game_season
        FOREIGN KEY (matched_match_id, game_id, season_id)
        REFERENCES matches(match_id, game_id, season_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_queue_waiting_resolved CHECK ((status = 'waiting') = (resolved_at IS NULL)),
    CONSTRAINT chk_queue_matched_match    CHECK ((status = 'matched') = (matched_match_id IS NOT NULL))
);

CREATE UNIQUE INDEX uq_queue_one_waiting_per_player
    ON matchmaking_queue (player_id)
    WHERE status = 'waiting';

CREATE INDEX idx_queue_waiting_lookup
    ON matchmaking_queue (game_id, season_id, rating_snapshot, enqueued_at)
    WHERE status = 'waiting';

CREATE INDEX idx_queue_player
    ON matchmaking_queue (player_id);

CREATE INDEX idx_queue_matched_match
    ON matchmaking_queue (matched_match_id)
    WHERE matched_match_id IS NOT NULL;

-- 9. rating_history
CREATE TABLE rating_history (
    history_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    player_id       BIGINT      NOT NULL,
    game_id         BIGINT      NOT NULL,
    season_id       BIGINT      NOT NULL,
    event_type      VARCHAR(20) NOT NULL CHECK (event_type IN ('match', 'season_init')),
    match_id        BIGINT,
    rating_before   INTEGER     NOT NULL CHECK (rating_before >= 0),
    rating_after    INTEGER     NOT NULL CHECK (rating_after >= 0),
    rating_delta    INTEGER     NOT NULL,
    k_factor_used   SMALLINT    CHECK (k_factor_used BETWEEN 1 AND 150),
    was_calibration BOOLEAN     NOT NULL DEFAULT FALSE,
    recorded_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_rating_history_player_rating
        FOREIGN KEY (player_id, game_id, season_id)
        REFERENCES player_ratings(player_id, game_id, season_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_rating_history_match_participant
        FOREIGN KEY (match_id, player_id)
        REFERENCES match_participants(match_id, player_id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_rating_history_match_game_season
        FOREIGN KEY (match_id, game_id, season_id)
        REFERENCES matches(match_id, game_id, season_id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_rating_history_match_id
        CHECK ((event_type = 'match') = (match_id IS NOT NULL)),
    CONSTRAINT chk_rating_history_k_factor
        CHECK ((event_type = 'match') = (k_factor_used IS NOT NULL)),
    CONSTRAINT chk_rating_history_delta
        CHECK (rating_delta = rating_after - rating_before)
);

CREATE UNIQUE INDEX uq_rating_history_match_player
    ON rating_history (match_id, player_id)
    WHERE match_id IS NOT NULL;

CREATE OR REPLACE FUNCTION fn_rating_history_match_completed()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM matches
        WHERE match_id = NEW.match_id AND status = 'completed'
    ) THEN
        RAISE EXCEPTION 'A rating event requires a completed match (match_id=%)', NEW.match_id;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_rating_history_match_completed
    AFTER INSERT ON rating_history
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (NEW.event_type = 'match')
    EXECUTE FUNCTION fn_rating_history_match_completed();

CREATE INDEX idx_rating_history_player_timeline
    ON rating_history (player_id, game_id, season_id, history_id);

CREATE OR REPLACE FUNCTION fn_rating_history_append_only()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'rating_history is append-only; % is not allowed', TG_OP;
END;
$$;

CREATE TRIGGER trg_rating_history_append_only
    BEFORE UPDATE OR DELETE ON rating_history
    FOR EACH ROW
    EXECUTE FUNCTION fn_rating_history_append_only();

-- 10. View v_season_leaderboard
CREATE OR REPLACE VIEW v_season_leaderboard AS
SELECT
    pr.game_id,
    g.code AS game_code,
    g.name AS game_name,
    pr.season_id,
    s.name AS season_name,
    s.is_active AS season_is_active,
    pr.player_id,
    p.username,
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
    END AS win_rate_pct,
    pr.is_calibrated,
    rt.code AS tier_code,
    rt.name AS tier_name,
    rt.tier_order,
    DENSE_RANK() OVER (
        PARTITION BY pr.game_id, pr.season_id
        ORDER BY pr.current_rating DESC, pr.wins DESC
    ) AS leaderboard_rank,
    pr.updated_at
FROM player_ratings pr
JOIN players p
    ON p.player_id = pr.player_id
JOIN games g
    ON g.game_id = pr.game_id
JOIN seasons s
    ON s.season_id = pr.season_id
LEFT JOIN rank_tiers rt
    ON pr.current_rating >= rt.min_rating
   AND (rt.max_rating IS NULL OR pr.current_rating <= rt.max_rating);
