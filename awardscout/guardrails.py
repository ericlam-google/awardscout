"""Guardrail policy plugins and lightweight self-evaluation scoring."""

from __future__ import annotations

import re
from typing import Any

from awardscout.schemas import ConciergeResponse

_IATA_RE = re.compile(r"^[A-Z]{3}$")
_DISALLOWED_HOST_RE = re.compile(r"(?:corp\.google\.com|internal\.|prod\.)", re.IGNORECASE)
MAX_POINTS_CEILING = 250_000


def validate_search_policy(
    origins: list[str],
    max_points: int | None = None,
) -> tuple[bool, str | None]:
    """Input policy check ensuring valid IATA codes and sane point limits."""
    for code in origins:
        if not _IATA_RE.match(code.upper()):
            return False, f"Invalid origin airport code '{code}'. Use 3-letter IATA codes like BOS."
    if max_points is not None and max_points > MAX_POINTS_CEILING:
        return (
            False,
            f"Requested max_points ({max_points}) exceeds safety cap ({MAX_POINTS_CEILING}).",
        )
    return True, None


def validate_output_safety(payload: dict[str, Any]) -> tuple[bool, str | None]:
    """Output policy check blocking accidental internal/non-synthetic URLs."""
    text = str(payload)
    if _DISALLOWED_HOST_RE.search(text):
        return False, "Blocked output referencing disallowed internal hostname."
    return True, None


def score_concierge_response(response: ConciergeResponse) -> float:
    """Self-evaluation heuristic scoring completeness, ordering, and HITL safety."""
    score = 0.0
    if response.guardrail_passed:
        score += 0.25
    if response.ranked_deals:
        score += 0.25
        cpps = [d.cents_per_point for d in response.ranked_deals]
        if cpps == sorted(cpps, reverse=True):
            score += 0.25
    if response.hold_result is None or response.hold_result.status in {
        "pending_confirmation",
        "simulated_hold_created",
    }:
        score += 0.25
    return round(score, 2)
