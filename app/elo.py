"""Pure standard Elo rating engine with calibration K-factors and rating floors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MatchOutcome = Literal["win", "loss", "draw"]

OUTCOME_SCORES: dict[MatchOutcome, float] = {
    "win": 1.0,
    "draw": 0.5,
    "loss": 0.0,
}


@dataclass(frozen=True, slots=True)
class GameEloConfig:
    """Per-game Elo configuration mirroring columns in the `games` table."""

    default_rating: int = 1200
    min_rating: int = 100
    k_factor_standard: int = 20
    k_factor_calibration: int = 40
    calibration_matches: int = 10

    def __post_init__(self) -> None:
        if self.min_rating < 0:
            raise ValueError("min_rating must be >= 0")
        if self.default_rating < self.min_rating:
            raise ValueError("default_rating must be >= min_rating")
        if self.k_factor_standard < 1:
            raise ValueError("k_factor_standard must be >= 1")
        if self.k_factor_calibration < self.k_factor_standard:
            raise ValueError("k_factor_calibration must be >= k_factor_standard")
        if self.calibration_matches < 0:
            raise ValueError("calibration_matches must be >= 0")


@dataclass(frozen=True, slots=True)
class PlayerRatingInput:
    """Snapshot of a player's current rating state prior to match completion."""

    rating: int
    games_played: int
    is_calibrated: bool = False


@dataclass(frozen=True, slots=True)
class PlayerEloUpdate:
    """Computed Elo transition for a single player after a 1v1 match."""

    outcome: MatchOutcome
    expected_score: float
    actual_score: float
    rating_before: int
    rating_after: int
    rating_delta: int
    k_factor_used: int
    was_calibration: bool
    next_games_played: int
    next_is_calibrated: bool


def expected_score(rating_a: float, rating_b: float, scale: float = 400.0) -> float:
    """Compute standard logistic Elo expected score for player A vs player B."""
    return 1.0 / (1.0 + 10.0 ** ((rating_b - rating_a) / scale))


def select_k_factor(
    games_played: int,
    config: GameEloConfig,
    *,
    is_calibrated: bool = False,
) -> tuple[int, bool]:
    """Return `(k_factor_used, was_calibration)` based on calibration state before the match."""
    if not is_calibrated and games_played < config.calibration_matches:
        return config.k_factor_calibration, True
    return config.k_factor_standard, False


def compute_single_player_update(
    player: PlayerRatingInput,
    opponent_rating: float,
    outcome: MatchOutcome,
    config: GameEloConfig | None = None,
) -> PlayerEloUpdate:
    """Compute new rating, delta, calibration flags, and K-factor for one player."""
    cfg = config or GameEloConfig()
    if outcome not in OUTCOME_SCORES:
        raise ValueError(f"Invalid match outcome: {outcome!r}")

    actual = OUTCOME_SCORES[outcome]
    expected = expected_score(player.rating, opponent_rating)
    k_factor, was_calibration = select_k_factor(
        player.games_played,
        cfg,
        is_calibrated=player.is_calibrated,
    )

    unclamped_after = int(round(player.rating + k_factor * (actual - expected)))
    rating_after = max(cfg.min_rating, unclamped_after)
    rating_delta = rating_after - player.rating

    next_games_played = player.games_played + 1
    next_is_calibrated = bool(player.is_calibrated or next_games_played >= cfg.calibration_matches)

    return PlayerEloUpdate(
        outcome=outcome,
        expected_score=expected,
        actual_score=actual,
        rating_before=player.rating,
        rating_after=rating_after,
        rating_delta=rating_delta,
        k_factor_used=k_factor,
        was_calibration=was_calibration,
        next_games_played=next_games_played,
        next_is_calibrated=next_is_calibrated,
    )


def calculate_1v1_elo(
    side1: PlayerRatingInput,
    side2: PlayerRatingInput,
    winner_side: int | None,
    config: GameEloConfig | None = None,
) -> tuple[PlayerEloUpdate, PlayerEloUpdate]:
    """Calculate Elo updates for both sides of a 1v1 match.

    Args:
        side1: Rating snapshot of side 1 prior to match completion.
        side2: Rating snapshot of side 2 prior to match completion.
        winner_side: `1` if side 1 won, `2` if side 2 won, or `None` for a draw.
        config: Game Elo configuration (defaults to standard 1200/100/20/40/10).
    """
    if winner_side is None:
        outcome1, outcome2 = "draw", "draw"
    elif winner_side == 1:
        outcome1, outcome2 = "win", "loss"
    elif winner_side == 2:
        outcome1, outcome2 = "loss", "win"
    else:
        raise ValueError(f"winner_side must be 1, 2, or None; got {winner_side!r}")

    cfg = config or GameEloConfig()
    update1 = compute_single_player_update(side1, side2.rating, outcome1, cfg)
    update2 = compute_single_player_update(side2, side1.rating, outcome2, cfg)
    return update1, update2
