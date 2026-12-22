"""Persistent SQLite memory store, history compaction, and async background consolidation."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from awardscout.observability import redact_pii


class AwardScoutMemoryStore:
    """SQLite-backed session history, points wallet, and watchlist store."""

    def __init__(self, db_path: str | Path = "data/awardscout_local.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS session_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_preferences (
                    user_id TEXT PRIMARY KEY,
                    preferences_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS simulated_holds (
                    hold_reference TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    promo_id TEXT NOT NULL,
                    card_program TEXT NOT NULL,
                    travel_date TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def append_event(self, session_id: str, role: str, content: str) -> None:
        """Persist a PII-redacted conversational event."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO session_events (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (session_id, role, redact_pii(content), now),
            )
            conn.commit()

    def get_session_events(self, session_id: str) -> list[dict[str, str]]:
        """Retrieve ordered conversational events for a session."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content, created_at FROM session_events WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        return [{"role": r[0], "content": r[1], "created_at": r[2]} for r in rows]

    def upsert_preferences(self, user_id: str, preferences: dict[str, Any]) -> None:
        """Store consolidated travel preferences after PII scrubbing."""
        now = datetime.now(timezone.utc).isoformat()
        safe_prefs = redact_pii(preferences)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_preferences (user_id, preferences_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    preferences_json = excluded.preferences_json,
                    updated_at = excluded.updated_at
                """,
                (user_id, json.dumps(safe_prefs), now),
            )
            conn.commit()

    def get_preferences(self, user_id: str) -> dict[str, Any]:
        """Load saved preferences for a user."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT preferences_json FROM user_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def record_simulated_hold(
        self,
        hold_reference: str,
        user_id: str,
        promo_id: str,
        card_program: str,
        travel_date: str,
    ) -> None:
        """Persist an approved simulated hold."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO simulated_holds
                (hold_reference, user_id, promo_id, card_program, travel_date, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (hold_reference, user_id, promo_id, card_program, travel_date, now),
            )
            conn.commit()


def compact_history(
    events: list[dict[str, str]],
    max_recent: int = 4,
    max_summary_chars: int = 320,
) -> dict[str, Any]:
    """Sliding-window history compaction keeping recent turns verbatim and older turns summarized."""
    if len(events) <= max_recent:
        return {
            "summary": "",
            "recent_events": events,
            "compacted_count": 0,
        }

    older = events[:-max_recent]
    recent = events[-max_recent:]
    snippets = [f"{e['role']}: {e['content'][:60]}" for e in older]
    raw_summary = " | ".join(snippets)
    if len(raw_summary) > max_summary_chars:
        raw_summary = raw_summary[: max_summary_chars - 3] + "..."

    return {
        "summary": f"Compacted {len(older)} earlier turns: {raw_summary}",
        "recent_events": recent,
        "compacted_count": len(older),
    }


async def consolidate_preferences_async(
    store: AwardScoutMemoryStore,
    user_id: str,
    session_id: str,
) -> dict[str, Any]:
    """Background async task extracting travel preferences from recent session history."""
    await asyncio.sleep(0)  # Yield to event loop so foreground response is never blocked.
    events = store.get_session_events(session_id)
    joined = " ".join(e["content"].lower() for e in events)
    existing = store.get_preferences(user_id)

    detected_cabins = list(existing.get("preferred_cabins", []))
    for cabin in ("business", "premium_economy", "economy", "first"):
        if cabin.replace("_", " ") in joined or cabin in joined:
            if cabin not in detected_cabins:
                detected_cabins.append(cabin)

    detected_regions = list(existing.get("watched_regions", []))
    for region in ("europe", "asia"):
        if region in joined and region.title() not in detected_regions:
            detected_regions.append(region.title())

    updated = {
        **existing,
        "preferred_cabins": detected_cabins,
        "watched_regions": detected_regions,
        "last_event_count": len(events),
    }
    store.upsert_preferences(user_id, updated)
    return updated
