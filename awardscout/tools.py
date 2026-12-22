"""Typed, documented, guardrail-checked tools for AwardScout."""

from __future__ import annotations

import json
import math
import os
import uuid
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from awardscout.guardrails import validate_output_safety, validate_search_policy
from awardscout.memory import AwardScoutMemoryStore
from awardscout.observability import (
    get_structured_logger,
    log_tool_intent,
    log_tool_outcome,
    redact_pii,
    traced_span,
)
from awardscout.schemas import (
    AwardHoldInput,
    AwardHoldOutput,
    AwardPromo,
    PromoSearchInput,
    PromoSearchOutput,
    ToolError,
    TransferPartner,
    TransferValuationInput,
    TransferValuationOutput,
    WalletProfile,
)

_LOGGER = get_structured_logger("awardscout.tools")
_DEFAULT_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "synthetic_promos.json"


def _load_fixture_data() -> dict[str, Any]:
    path = Path(os.getenv("AWARDSCOUT_PROMOS_PATH", str(_DEFAULT_DATA_PATH)))
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def get_user_points_wallet(
    user_id: str = "demo-traveler-01",
    trace_id: str = "local-trace",
) -> dict[str, Any]:
    """Retrieve a traveler's synthetic points wallet and saved travel preferences.

    Args:
        user_id: Synthetic traveler identifier (defaults to "demo-traveler-01").
        trace_id: Correlation identifier for structured logs and OpenTelemetry spans.

    Returns:
        Dictionary containing the validated wallet profile with PII redacted for logging.
        If the user is not found, returns a structured ToolError with a recovery hint.
    """
    started = log_tool_intent(_LOGGER, "get_user_points_wallet", trace_id, {"user_id": user_id})
    with traced_span("tool.get_user_points_wallet", trace_id, {"user_id": user_id}, _LOGGER):
        data = _load_fixture_data()
        raw_wallet = data.get("default_wallet", {})
        if raw_wallet.get("user_id") != user_id:
            result = {
                "status": "error",
                "error": ToolError(
                    error_code="USER_NOT_FOUND",
                    message=f"No synthetic wallet profile exists for '{user_id}'.",
                    recovery_hint="Retry with user_id='demo-traveler-01' for the sample traveler profile.",
                ).model_dump(),
            }
            log_tool_outcome(
                _LOGGER, "get_user_points_wallet", trace_id, started, "error", result
            )
            return result

        wallet = WalletProfile.model_validate(raw_wallet)
        safe_view = redact_pii(wallet.model_dump())
        log_tool_outcome(
            _LOGGER,
            "get_user_points_wallet",
            trace_id,
            started,
            "ok",
            {"user_id": wallet.user_id, "program_count": len(wallet.balances)},
        )
        return {"status": "ok", "wallet": safe_view}


def search_international_award_promos(
    origins: list[str],
    region: str | None = None,
    cabin: str | None = None,
    max_points: int | None = None,
    avoid_dates: list[str] | None = None,
    trace_id: str = "local-trace",
) -> dict[str, Any]:
    """Search synthetic US-to-international airline promotional award feeds.

    Queries mock Flying Blue Promo Rewards, United/Star Alliance Saver,
    AA/Oneworld Off-Peak, and Virgin/Avios drops and filters against user constraints.

    Args:
        origins: One or more 3-letter US departure IATA airport codes (e.g., ["BOS", "JFK"]).
        region: Optional destination region filter (e.g., "Europe", "Asia").
        cabin: Optional cabin class filter: "economy", "premium_economy", "business", or "first".
        max_points: Optional upper bound on airline miles required per ticket.
        avoid_dates: Optional ISO-format dates (YYYY-MM-DD) that must not be blacked out.
        trace_id: Correlation identifier for structured logs and OpenTelemetry spans.

    Returns:
        Serialized PromoSearchOutput JSON dict with matching promos or a guided ToolError.
    """
    raw_args = {
        "origins": origins,
        "region": region,
        "cabin": cabin,
        "max_points": max_points,
        "avoid_dates": avoid_dates or [],
    }
    started = log_tool_intent(_LOGGER, "search_international_award_promos", trace_id, raw_args)

    with traced_span(
        "tool.search_international_award_promos", trace_id, {"region": region, "cabin": cabin}, _LOGGER
    ):
        policy_ok, policy_msg = validate_search_policy(origins, max_points)
        if not policy_ok:
            out = PromoSearchOutput(
                status="error",
                error=ToolError(
                    error_code="POLICY_VALIDATION_FAILED",
                    message=policy_msg or "Search violated policy constraints.",
                    recovery_hint="Fix airport codes to 3-letter uppercase IATA values and keep max_points <= 250000.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "search_international_award_promos", trace_id, started, "error", out
            )
            return out

        try:
            validated = PromoSearchInput(
                origins=[o.upper() for o in origins],
                region=region,
                cabin=cabin,  # type: ignore[arg-type]
                max_points=max_points,
                avoid_dates=avoid_dates or [],
            )
        except ValidationError as exc:
            out = PromoSearchOutput(
                status="error",
                error=ToolError(
                    error_code="INVALID_INPUT_SCHEMA",
                    message=f"Schema validation failed: {exc.error_count()} error(s).",
                    recovery_hint="Use cabin in ['economy','premium_economy','business','first'] and positive max_points.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "search_international_award_promos", trace_id, started, "error", out
            )
            return out

        fixture = _load_fixture_data()
        all_promos = [AwardPromo.model_validate(p) for p in fixture.get("promos", [])]
        origin_set = set(validated.origins)
        avoid_set = set(validated.avoid_dates)

        matches: list[AwardPromo] = []
        for promo in all_promos:
            if promo.origin not in origin_set:
                continue
            if validated.region and promo.region.lower() != validated.region.lower():
                continue
            if validated.cabin and promo.cabin != validated.cabin:
                continue
            if validated.max_points is not None and promo.points_required > validated.max_points:
                continue
            if avoid_set and (avoid_set & set(promo.blackout_dates)):
                continue
            if promo.seats_available <= 0:
                continue
            matches.append(promo)

        if not matches:
            out = PromoSearchOutput(
                status="error",
                total_scanned=len(all_promos),
                error=ToolError(
                    error_code="NO_PROMOS_FOUND",
                    message="No synthetic promotional award seats matched the requested filters.",
                    recovery_hint=(
                        "Broaden origins (e.g. include BOS, JFK, EWR, SFO, DFW, IAD), "
                        "remove the cabin/region filter, or raise max_points."
                    ),
                    details={"total_scanned": len(all_promos)},
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER,
                "search_international_award_promos",
                trace_id,
                started,
                "error",
                {"error_code": "NO_PROMOS_FOUND", "total_scanned": len(all_promos)},
            )
            return out

        out = PromoSearchOutput(
            status="ok",
            matches=matches,
            total_scanned=len(all_promos),
        ).model_dump()
        log_tool_outcome(
            _LOGGER,
            "search_international_award_promos",
            trace_id,
            started,
            "ok",
            {"match_count": len(matches), "total_scanned": len(all_promos)},
        )
        return out


def calculate_transfer_ratio_value(
    promo_id: str,
    card_program: str,
    user_balance: int,
    trace_id: str = "local-trace",
) -> dict[str, Any]:
    """Calculate effective bank points required and cents-per-point (CPP) value for a promo.

    Applies any active synthetic transfer bonus ratio from the specified credit-card program
    to the airline loyalty program, subtracts taxes/fees from the benchmark cash fare, and
    checks whether the user's current points balance covers the transfer.

    Args:
        promo_id: Exact synthetic promo identifier (e.g., "FB-2027-BOS-CDG-J").
        card_program: Credit-card currency key (e.g., "Chase_UR_Mock", "Amex_MR_Mock").
        user_balance: User's available points balance in that credit-card currency.
        trace_id: Correlation identifier for structured logs and OpenTelemetry spans.

    Returns:
        Serialized TransferValuationOutput JSON dict with CPP and sufficiency flag, or ToolError.
    """
    raw_args = {
        "promo_id": promo_id,
        "card_program": card_program,
        "user_balance": user_balance,
    }
    started = log_tool_intent(_LOGGER, "calculate_transfer_ratio_value", trace_id, raw_args)

    with traced_span(
        "tool.calculate_transfer_ratio_value",
        trace_id,
        {"promo_id": promo_id, "card_program": card_program},
        _LOGGER,
    ):
        try:
            validated = TransferValuationInput(**raw_args)
        except ValidationError:
            out = TransferValuationOutput(
                status="error",
                error=ToolError(
                    error_code="INVALID_VALUATION_INPUT",
                    message="user_balance must be a non-negative integer.",
                    recovery_hint="Pass user_balance >= 0 fetched from get_user_points_wallet.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "calculate_transfer_ratio_value", trace_id, started, "error", out
            )
            return out

        fixture = _load_fixture_data()
        promos = {p["promo_id"]: AwardPromo.model_validate(p) for p in fixture.get("promos", [])}
        promo = promos.get(validated.promo_id)
        if not promo:
            out = TransferValuationOutput(
                status="error",
                error=ToolError(
                    error_code="PROMO_NOT_FOUND",
                    message=f"Promo '{validated.promo_id}' was not found.",
                    recovery_hint="Call search_international_award_promos first to obtain valid promo_id values.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "calculate_transfer_ratio_value", trace_id, started, "error", out
            )
            return out

        partners = [
            TransferPartner.model_validate(tp) for tp in fixture.get("transfer_partners", [])
        ]
        partner = next(
            (
                tp
                for tp in partners
                if tp.card_program == validated.card_program
                and tp.airline_program == promo.program
            ),
            None,
        )
        if not partner:
            valid_cards = [tp.card_program for tp in partners if tp.airline_program == promo.program]
            out = TransferValuationOutput(
                status="error",
                error=ToolError(
                    error_code="PARTNER_NOT_SUPPORTED",
                    message=f"'{validated.card_program}' does not transfer to '{promo.program}'.",
                    recovery_hint=f"Use a supported card_program for this airline: {valid_cards}.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "calculate_transfer_ratio_value", trace_id, started, "error", out
            )
            return out

        effective_multiplier = partner.base_ratio * (1.0 + partner.promo_bonus_pct / 100.0)
        bank_points_needed = math.ceil(promo.points_required / effective_multiplier)
        net_cash_value = round(promo.cash_fare_usd - promo.taxes_usd, 2)
        cpp = round((net_cash_value / bank_points_needed) * 100.0, 2)
        discount_pct = round(
            ((promo.standard_points - promo.points_required) / promo.standard_points) * 100.0, 1
        )
        sufficient = validated.user_balance >= bank_points_needed

        out = TransferValuationOutput(
            status="ok",
            promo_id=promo.promo_id,
            airline_program=promo.program,
            card_program=validated.card_program,
            airline_miles_required=promo.points_required,
            promo_bonus_pct=partner.promo_bonus_pct,
            effective_bank_points_needed=bank_points_needed,
            sufficient_balance=sufficient,
            net_cash_value_usd=net_cash_value,
            cents_per_point=cpp,
            discount_vs_standard_pct=discount_pct,
        ).model_dump()
        log_tool_outcome(
            _LOGGER,
            "calculate_transfer_ratio_value",
            trace_id,
            started,
            "ok",
            {"promo_id": promo.promo_id, "cpp": cpp, "bank_points_needed": bank_points_needed},
        )
        return out


def stage_simulated_award_hold(
    promo_id: str,
    card_program: str,
    travel_date: str,
    confirmed: bool = False,
    user_id: str = "demo-traveler-01",
    trace_id: str = "local-trace",
    memory_store: AwardScoutMemoryStore | None = None,
) -> dict[str, Any]:
    """Stage or commit a simulated award hold behind an explicit Human-in-the-Loop gate.

    When `confirmed` is False (default), this tool does NOT commit any hold; it pauses and
    returns `status="pending_confirmation"` with a human-readable approval prompt. Only when
    the caller explicitly re-invokes with `confirmed=True` is the simulated hold persisted.

    Args:
        promo_id: Exact synthetic promo identifier to hold.
        card_program: Credit-card currency selected for the simulated transfer.
        travel_date: Departure date in ISO format (YYYY-MM-DD).
        confirmed: Human approval flag. Must be True to commit the simulated hold.
        user_id: Synthetic traveler identifier.
        trace_id: Correlation identifier for structured logs and OpenTelemetry spans.
        memory_store: Optional SQLite store for persisting approved simulated holds.

    Returns:
        Serialized AwardHoldOutput JSON dict indicating pending confirmation or hold reference.
    """
    raw_args = {
        "promo_id": promo_id,
        "card_program": card_program,
        "user_id": user_id,
        "travel_date": travel_date,
        "confirmed": confirmed,
    }
    started = log_tool_intent(_LOGGER, "stage_simulated_award_hold", trace_id, raw_args)

    with traced_span(
        "tool.stage_simulated_award_hold",
        trace_id,
        {"promo_id": promo_id, "confirmed": confirmed},
        _LOGGER,
    ):
        try:
            validated = AwardHoldInput(**raw_args)
        except ValidationError:
            out = AwardHoldOutput(
                status="error",
                error=ToolError(
                    error_code="INVALID_HOLD_INPUT",
                    message="travel_date must be formatted as YYYY-MM-DD.",
                    recovery_hint="Provide a valid ISO travel_date inside the promo window.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "stage_simulated_award_hold", trace_id, started, "error", out
            )
            return out

        fixture = _load_fixture_data()
        promos = {p["promo_id"]: AwardPromo.model_validate(p) for p in fixture.get("promos", [])}
        promo = promos.get(validated.promo_id)
        if not promo:
            out = AwardHoldOutput(
                status="error",
                error=ToolError(
                    error_code="PROMO_NOT_FOUND",
                    message=f"Promo '{validated.promo_id}' does not exist.",
                    recovery_hint="Verify promo_id via search_international_award_promos before staging a hold.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "stage_simulated_award_hold", trace_id, started, "error", out
            )
            return out

        if validated.travel_date in promo.blackout_dates:
            out = AwardHoldOutput(
                status="error",
                error=ToolError(
                    error_code="BLACKOUT_DATE_CONFLICT",
                    message=f"Date {validated.travel_date} is blacked out for {promo.promo_id}.",
                    recovery_hint=f"Choose a date outside blackout_dates: {promo.blackout_dates}.",
                ),
            ).model_dump()
            log_tool_outcome(
                _LOGGER, "stage_simulated_award_hold", trace_id, started, "error", out
            )
            return out

        if not validated.confirmed:
            out = AwardHoldOutput(
                status="pending_confirmation",
                promo_id=promo.promo_id,
                confirmation_prompt=(
                    f"Approve simulated 24h hold on {promo.origin}->{promo.destination} "
                    f"({promo.cabin}, {promo.program}) for {validated.travel_date} using "
                    f"{validated.card_program}? Re-run with confirmed=True to commit."
                ),
                summary={
                    "route": f"{promo.origin}->{promo.destination}",
                    "cabin": promo.cabin,
                    "points_required": promo.points_required,
                    "taxes_usd": promo.taxes_usd,
                    "travel_date": validated.travel_date,
                    "synthetic_only": True,
                },
            ).model_dump()
            log_tool_outcome(
                _LOGGER,
                "stage_simulated_award_hold",
                trace_id,
                started,
                "pending_confirmation",
                {"promo_id": promo.promo_id},
            )
            return out

        hold_ref = f"SIM-{uuid.uuid4().hex[:8].upper()}"
        if memory_store is not None:
            memory_store.record_simulated_hold(
                hold_reference=hold_ref,
                user_id=validated.user_id,
                promo_id=promo.promo_id,
                card_program=validated.card_program,
                travel_date=validated.travel_date,
            )

        out = AwardHoldOutput(
            status="simulated_hold_created",
            hold_reference=hold_ref,
            promo_id=promo.promo_id,
            summary={
                "route": f"{promo.origin}->{promo.destination}",
                "cabin": promo.cabin,
                "program": promo.program,
                "travel_date": validated.travel_date,
                "synthetic_only": True,
            },
        ).model_dump()
        safety_ok, safety_msg = validate_output_safety(out)
        if not safety_ok:
            raise ValueError(safety_msg)

        log_tool_outcome(
            _LOGGER,
            "stage_simulated_award_hold",
            trace_id,
            started,
            "simulated_hold_created",
            {"hold_reference": hold_ref, "promo_id": promo.promo_id},
        )
        return out
