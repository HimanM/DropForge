from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import sqrt
from typing import Any


TWITCH_MIN_STAKE = 10
TWITCH_MAX_STAKE = 250_000
RISK_FRACTIONS = (0.25, 0.5, 1.0)
RISK_LABELS = ("Conservative", "Balanced", "Adventurous")


@dataclass(slots=True)
class PredictionOutcome:
    id: str
    title: str
    color: str = "BLUE"
    points: int = 0
    users: int = 0


@dataclass(slots=True)
class PredictionState:
    channel_id: int
    channel: str
    event_id: str = ""
    title: str = ""
    status: str = "IDLE"
    created_at: str = ""
    window_seconds: int = 0
    outcomes: list[PredictionOutcome] = field(default_factory=list)
    balance: int | None = None
    tos_accepted: bool | None = None
    picked_outcome_id: str = ""
    stake: int = 0
    result: str = ""
    points_won: int | None = None
    winning_outcome_id: str = ""
    suggested_outcome_id: str = ""
    suggested_outcome_title: str = ""
    suggested_stake: int = 0
    suggested_edge: float = 0.0
    closes_at: str = ""
    scheduled_at: str = ""
    decision: str = "Waiting for an open prediction."
    last_error: str = ""
    circuit_until: str = ""
    updated_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class PredictionDecision:
    outcome_id: str = ""
    outcome_title: str = ""
    amount: int = 0
    edge: float = 0.0
    reason: str = ""


def _wilson_lower(successes: int, total: int, z: float = 1.28) -> float:
    if total <= 0:
        return 0.0
    observed = successes / total
    denominator = 1 + z * z / total
    centre = observed + z * z / (2 * total)
    spread = z * sqrt((observed * (1 - observed) + z * z / (4 * total)) / total)
    return max(0.0, (centre - spread) / denominator)


def conservative_underdog(
    outcomes: list[PredictionOutcome],
    balance: int,
    settings: dict[str, Any],
) -> PredictionDecision:
    total_points = sum(max(0, outcome.points) for outcome in outcomes)
    total_users = sum(max(0, outcome.users) for outcome in outcomes)
    if len(outcomes) < 2:
        return PredictionDecision(reason="At least two outcomes are required.")
    if total_users < int(settings["min_users"]):
        return PredictionDecision(reason=f"Waiting for {settings['min_users']} participants.")
    if total_points < int(settings["min_pool"]):
        return PredictionDecision(reason=f"Waiting for a {settings['min_pool']:,}-point pool.")

    equal_share = 1 / len(outcomes)
    required_edge = float(settings["edge_percent"]) / 100
    candidates: list[tuple[float, float, PredictionOutcome]] = []
    for outcome in outcomes:
        if outcome.points <= 0:
            continue
        market_share = outcome.points / total_points
        if market_share >= equal_share:
            continue
        probability_floor = _wilson_lower(outcome.users, total_users)
        edge = probability_floor - market_share
        if edge >= required_edge:
            candidates.append((edge, market_share, outcome))
    if not candidates:
        return PredictionDecision(reason="No underdog has enough conservative edge.")

    edge, market_share, outcome = max(candidates, key=lambda item: item[0])
    available = max(0, balance - int(settings["reserve"]))
    minimum = TWITCH_MIN_STAKE if int(settings["min_stake"]) == -1 else int(settings["min_stake"])
    if available < minimum:
        return PredictionDecision(reason="The configured balance reserve leaves no stake available.")
    fractional_kelly = RISK_FRACTIONS[int(settings["risk_level"])] * edge / (1 - market_share)
    amount = int(available * fractional_kelly)
    if amount < minimum:
        return PredictionDecision(
            reason=f"The conservative stake is below the configured {minimum:,}-point minimum."
        )
    amount = min(amount, int(settings["max_stake"]), TWITCH_MAX_STAKE, available)
    if amount < TWITCH_MIN_STAKE:
        return PredictionDecision(reason="The calculated stake is below Twitch's 10-point minimum.")
    return PredictionDecision(
        outcome_id=outcome.id,
        outcome_title=outcome.title,
        amount=amount,
        edge=edge,
        reason=f"{edge:.1%} conservative edge on {outcome.title}.",
    )
