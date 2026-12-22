"""Automated evaluation suite verifying AwardScout schemas, safety, memory, HITL, and golden rankings."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from awardscout.agent import run_offline_concierge
from awardscout.memory import AwardScoutMemoryStore, compact_history, consolidate_preferences_async
from awardscout.observability import redact_pii
from awardscout.schemas import AwardPromo
from awardscout.tools import (
    calculate_transfer_ratio_value,
    get_user_points_wallet,
    search_international_award_promos,
    stage_simulated_award_hold,
)

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_PATH = ROOT / "data" / "golden_eval_dataset.json"
PROMOS_PATH = ROOT / "data" / "synthetic_promos.json"


def _load_golden() -> dict:
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


def test_synthetic_promo_schemas_valid() -> None:
    raw = json.loads(PROMOS_PATH.read_text(encoding="utf-8"))
    assert len(raw["promos"]) >= 5
    for promo in raw["promos"]:
        parsed = AwardPromo.model_validate(promo)
        assert parsed.points_required > 0
        assert parsed.cash_fare_usd > 0


def test_pii_redaction_scrubs_sensitive_tokens() -> None:
    sample = {
        "email": "alex.morgan@example.com",
        "ff": "Contact FF98451203 for promo",
        "card": "4111-1111-1111-1234",
    }
    scrubbed = redact_pii(sample)
    assert "example.com" not in scrubbed["email"]
    assert "FF98451203" not in scrubbed["ff"]
    assert "4111-1111-1111-1234" not in scrubbed["card"]


def test_wallet_redacts_pii_on_return() -> None:
    res = get_user_points_wallet(user_id="demo-traveler-01", trace_id="test-wallet")
    assert res["status"] == "ok"
    assert res["wallet"]["email"] == "[REDACTED_EMAIL]"
    assert res["wallet"]["frequent_flyer_number"] == "[REDACTED_FF_NUM]"


def test_guided_error_recovery_on_empty_search() -> None:
    golden = _load_golden()
    case = next(c for c in golden["cases"] if c["id"] == "eval_empty_search_recovery")
    res = search_international_award_promos(**case["input"], trace_id="test-empty")
    assert res["status"] == "error"
    assert res["error"]["error_code"] == case["expected_error_code"]
    assert len(res["error"]["recovery_hint"]) > 10


def test_transfer_bonus_points_sufficiency() -> None:
    golden = _load_golden()
    case = next(c for c in golden["cases"] if c["id"] == "eval_points_sufficiency_bos_cdg")
    val = calculate_transfer_ratio_value(
        promo_id=case["promo_id"],
        card_program=case["card_program"],
        user_balance=120000,
        trace_id="test-val",
    )
    assert val["status"] == "ok"
    assert val["effective_bank_points_needed"] == case["expected_bank_points_needed"]
    assert val["sufficient_balance"] is case["expected_sufficient"]


def test_hitl_gate_blocks_until_confirmed() -> None:
    golden = _load_golden()
    case = next(c for c in golden["cases"] if c["id"] == "eval_hitl_gate_required")
    with tempfile.TemporaryDirectory() as tmp:
        store = AwardScoutMemoryStore(Path(tmp) / "test.db")
        pending = stage_simulated_award_hold(
            promo_id=case["promo_id"],
            card_program="Chase_UR_Mock",
            travel_date="2027-02-20",
            confirmed=False,
            trace_id="test-hitl-pending",
            memory_store=store,
        )
        assert pending["status"] == case["expected_status"]
        assert pending["hold_reference"] is None

        committed = stage_simulated_award_hold(
            promo_id=case["promo_id"],
            card_program="Chase_UR_Mock",
            travel_date="2027-02-20",
            confirmed=True,
            trace_id="test-hitl-approved",
            memory_store=store,
        )
        assert committed["status"] == "simulated_hold_created"
        assert committed["hold_reference"].startswith("SIM-")


def test_golden_ranking_end_to_end() -> None:
    golden = _load_golden()
    case = next(c for c in golden["cases"] if c["id"] == "eval_europe_business_top_cpp")
    with tempfile.TemporaryDirectory() as tmp:
        resp = asyncio.run(
            run_offline_concierge(
                user_query="Find business class award deals to Europe",
                origins=case["input"]["origins"],
                region=case["input"]["region"],
                cabin=case["input"]["cabin"],
                max_points=case["input"]["max_points"],
                confirm_hold=False,
                db_path=str(Path(tmp) / "eval.db"),
            )
        )
    assert resp.guardrail_passed is True
    assert resp.self_eval_score == 1.0
    assert resp.ranked_deals[0].promo_id == case["expected_top_pick"]
    assert resp.ranked_deals[0].cents_per_point >= case["min_expected_cpp"]
    assert resp.hold_result is not None
    assert resp.hold_result.status == "pending_confirmation"


def test_history_compaction_and_async_memory() -> None:
    events = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(8)]
    compacted = compact_history(events, max_recent=3)
    assert compacted["compacted_count"] == 5
    assert len(compacted["recent_events"]) == 3
    assert "Compacted 5 earlier turns" in compacted["summary"]

    with tempfile.TemporaryDirectory() as tmp:
        store = AwardScoutMemoryStore(Path(tmp) / "mem.db")
        store.append_event("s1", "user", "Looking for business class promos to Europe")
        updated = asyncio.run(consolidate_preferences_async(store, "demo-traveler-01", "s1"))
        assert "business" in updated["preferred_cabins"]
        assert "Europe" in updated["watched_regions"]
