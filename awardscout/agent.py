"""AwardScout ADK-Python multi-agent Coordinator architecture and offline synthetic demo CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import uuid
from typing import Any

from awardscout.guardrails import score_concierge_response, validate_output_safety
from awardscout.memory import (
    AwardScoutMemoryStore,
    compact_history,
    consolidate_preferences_async,
)
from awardscout.observability import get_structured_logger, traced_span
from awardscout.schemas import AwardHoldOutput, ConciergeResponse, RankedDeal
from awardscout.secrets import get_secret
from awardscout.tools import (
    _load_fixture_data,
    calculate_transfer_ratio_value,
    get_user_points_wallet,
    search_international_award_promos,
    stage_simulated_award_hold,
)

_LOGGER = get_structured_logger("awardscout.agent")

FLASH_MODEL = os.getenv("AWARDSCOUT_FLASH_MODEL", "gemini-2.5-flash")
PRO_MODEL = os.getenv("AWARDSCOUT_PRO_MODEL", "gemini-2.5-pro")

SYSTEM_CONSTITUTION = (
    "You are AwardScout, a personal-life Concierge agent that finds, evaluates, and ranks "
    "strictly synthetic US-to-international airline promotional award tickets. "
    "Rules: (1) Never invent prices, routes, or credentials; rely solely on tool outputs. "
    "(2) Rank deals by effective cents-per-point after active transfer bonuses and taxes. "
    "(3) Always pause for explicit human confirmation before staging a simulated hold or alert. "
    "(4) Return guided recovery hints when searches return zero matches."
)


def build_adk_agent_tree() -> Any:
    """Build the ADK-Python Coordinator + specialist sub-agent graph when `google-adk` is installed.

    Returns None when running in offline local environments without `google-adk`.
    """
    try:
        from google.adk.agents import LlmAgent, SequentialAgent  # type: ignore[import-not-found]
    except ImportError:
        return None

    promo_feed_scanner = LlmAgent(
        name="promo_feed_scanner",
        model=FLASH_MODEL,
        description="Fast Flash agent that scans and filters mock airline award promo feeds.",
        instruction=(
            "Filter synthetic US-to-international promo feeds using search_international_award_promos "
            "and check traveler balances with get_user_points_wallet."
        ),
        tools=[get_user_points_wallet, search_international_award_promos],
    )

    valuation_transfer_optimizer = LlmAgent(
        name="valuation_transfer_optimizer",
        model=PRO_MODEL,
        description="Pro reasoning agent calculating transfer bonuses, CPP rankings, and conflicts.",
        instruction=(
            "Call calculate_transfer_ratio_value for each matching promo and eligible transfer partner. "
            "Rank results descending by cents_per_point and flag whether the user balance is sufficient."
        ),
        tools=[calculate_transfer_ratio_value],
    )

    alert_hold_agent = LlmAgent(
        name="alert_hold_agent",
        model=FLASH_MODEL,
        description="HITL-gated agent preparing alerts and staging simulated award holds.",
        instruction=(
            "Always call stage_simulated_award_hold with confirmed=False first to request human "
            "approval. Only set confirmed=True after explicit user confirmation."
        ),
        tools=[stage_simulated_award_hold],
    )

    pipeline = SequentialAgent(
        name="awardscout_pipeline",
        sub_agents=[promo_feed_scanner, valuation_transfer_optimizer, alert_hold_agent],
    )

    return LlmAgent(
        name="awardscout_coordinator",
        model=FLASH_MODEL,
        description="Root Concierge Coordinator orchestrating AwardScout specialists.",
        instruction=SYSTEM_CONSTITUTION,
        sub_agents=[pipeline],
    )


# Expose `root_agent` for ADK CLI compatibility (`adk run` / `adk web`).
root_agent = build_adk_agent_tree()


async def run_offline_concierge(
    user_query: str,
    origins: list[str],
    region: str = "Europe",
    cabin: str = "business",
    max_points: int = 90000,
    travel_date: str = "2027-02-20",
    confirm_hold: bool = False,
    session_id: str = "demo-session-01",
    db_path: str | None = None,
) -> ConciergeResponse:
    """Execute the full AwardScout multi-agent workflow offline against synthetic fixtures."""
    trace_id = f"tr-{uuid.uuid4().hex[:12]}"
    # Confirm secret lookup uses safe local fallback with zero hardcoded keys.
    _ = get_secret("GEMINI_API_KEY", default=None)

    store = AwardScoutMemoryStore(
        db_path=db_path or os.getenv("AWARDSCOUT_DB_PATH", "data/awardscout_local.db")
    )
    store.append_event(session_id, "user", user_query)
    compacted = compact_history(store.get_session_events(session_id))
    notes: list[str] = []
    if compacted["compacted_count"] > 0:
        notes.append(f"Compacted {compacted['compacted_count']} earlier session event(s).")

    with traced_span("coordinator.handle_query", trace_id, {"region": region, "cabin": cabin}, _LOGGER):
        # 1. Scanner phase (Flash)
        with traced_span("agent.promo_feed_scanner", trace_id, {"model": FLASH_MODEL}, _LOGGER):
            wallet_res = get_user_points_wallet(trace_id=trace_id)
            search_res = search_international_award_promos(
                origins=origins,
                region=region,
                cabin=cabin,
                max_points=max_points,
                avoid_dates=[travel_date],
                trace_id=trace_id,
            )

        if search_res["status"] != "ok":
            notes.append(search_res["error"]["recovery_hint"])
            response = ConciergeResponse(
                user_query=user_query,
                ranked_deals=[],
                guardrail_passed=True,
                self_eval_score=0.5,
                trace_id=trace_id,
                notes=notes,
            )
            store.append_event(session_id, "assistant", f"No matches found: {notes[-1]}")
            return response

        balances: dict[str, int] = wallet_res["wallet"]["balances"]
        partners = _load_fixture_data().get("transfer_partners", [])

        # 2. Valuation & Transfer Optimizer phase (Pro)
        raw_ranked: list[dict[str, Any]] = []
        with traced_span("agent.valuation_transfer_optimizer", trace_id, {"model": PRO_MODEL}, _LOGGER):
            for promo in search_res["matches"]:
                eligible_cards = [
                    tp["card_program"]
                    for tp in partners
                    if tp["airline_program"] == promo["program"] and tp["card_program"] in balances
                ]
                best_val: dict[str, Any] | None = None
                for card in eligible_cards:
                    val = calculate_transfer_ratio_value(
                        promo_id=promo["promo_id"],
                        card_program=card,
                        user_balance=balances[card],
                        trace_id=trace_id,
                    )
                    if val["status"] == "ok":
                        if best_val is None or val["cents_per_point"] > best_val["cents_per_point"]:
                            best_val = val
                if best_val is not None:
                    raw_ranked.append({"promo": promo, "val": best_val})

        raw_ranked.sort(key=lambda item: item["val"]["cents_per_point"], reverse=True)
        ranked_deals = [
            RankedDeal(
                rank=idx + 1,
                promo_id=item["promo"]["promo_id"],
                route=f"{item['promo']['origin']}->{item['promo']['destination']}",
                program=item["promo"]["program"],
                cabin=item["promo"]["cabin"],
                best_card_program=item["val"]["card_program"],
                bank_points_needed=item["val"]["effective_bank_points_needed"],
                taxes_usd=item["promo"]["taxes_usd"],
                cents_per_point=item["val"]["cents_per_point"],
                sufficient_balance=item["val"]["sufficient_balance"],
                promo_bonus_pct=item["val"]["promo_bonus_pct"],
                expires_at=item["promo"]["expires_at"],
            )
            for idx, item in enumerate(raw_ranked)
        ]

        # 3. Alert & Hold Action Agent phase (HITL-gated)
        hold_output: AwardHoldOutput | None = None
        if ranked_deals:
            top = ranked_deals[0]
            with traced_span("agent.alert_hold_agent", trace_id, {"model": FLASH_MODEL}, _LOGGER):
                raw_hold = stage_simulated_award_hold(
                    promo_id=top.promo_id,
                    card_program=top.best_card_program,
                    travel_date=travel_date,
                    confirmed=confirm_hold,
                    trace_id=trace_id,
                    memory_store=store,
                )
                hold_output = AwardHoldOutput.model_validate(raw_hold)

        safety_ok, safety_msg = validate_output_safety(
            {"deals": [d.model_dump() for d in ranked_deals]}
        )
        if not safety_ok and safety_msg:
            notes.append(safety_msg)

        response = ConciergeResponse(
            user_query=user_query,
            ranked_deals=ranked_deals,
            hold_result=hold_output,
            guardrail_passed=safety_ok,
            self_eval_score=0.0,
            trace_id=trace_id,
            notes=notes,
        )
        response.self_eval_score = score_concierge_response(response)
        store.append_event(
            session_id,
            "assistant",
            f"Ranked {len(ranked_deals)} deal(s); top={ranked_deals[0].promo_id if ranked_deals else 'none'}",
        )

        # 4. Async background memory consolidation
        bg_task = asyncio.create_task(
            consolidate_preferences_async(store, "demo-traveler-01", session_id)
        )
        await bg_task
        return response


def main() -> None:
    parser = argparse.ArgumentParser(description="AwardScout offline synthetic demo CLI")
    parser.add_argument("--demo", action="store_true", help="Run the default synthetic Europe business demo.")
    parser.add_argument("--origins", nargs="+", default=["BOS", "JFK", "EWR"])
    parser.add_argument("--region", default="Europe")
    parser.add_argument("--cabin", default="business")
    parser.add_argument("--max-points", type=int, default=90000)
    parser.add_argument("--travel-date", default="2027-02-20")
    parser.add_argument(
        "--confirm-hold",
        action="store_true",
        help="Explicit human confirmation flag to commit the simulated hold.",
    )
    args = parser.parse_args()

    result = asyncio.run(
        run_offline_concierge(
            user_query=f"Find {args.cabin} award promos from {','.join(args.origins)} to {args.region}",
            origins=args.origins,
            region=args.region,
            cabin=args.cabin,
            max_points=args.max_points,
            travel_date=args.travel_date,
            confirm_hold=args.confirm_hold,
        )
    )
    print(json.dumps(result.model_dump(), indent=2))


if __name__ == "__main__":
    main()
