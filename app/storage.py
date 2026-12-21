from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .config import Settings
from .parsing import SourceItem


class Storage:
    def __init__(self, settings: Settings):
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = settings.data_dir / "app.sqlite3"
        self._lock = threading.RLock()
        self._init_db()
        if settings.owner_id is not None:
            self.set_setting("owner_id", str(settings.owner_id))

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    discount_percent INTEGER,
                    report_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(id DESC);
                CREATE TABLE IF NOT EXISTS pending_discounts (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    items_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_store_choices (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    choices_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    # --- key/value settings -------------------------------------------------
    def get_setting(self, key: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def get_owner_id(self) -> int | None:
        raw = self.get_setting("owner_id")
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def claim_owner_if_empty(self, user_id: int) -> tuple[bool, int | None]:
        """First private user claims an unconfigured bot. Returns (allowed, owner_id)."""
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT value FROM settings WHERE key = 'owner_id'").fetchone()
            if existing:
                try:
                    owner = int(existing["value"])
                except ValueError:
                    owner = None
                return (owner == user_id), owner
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('owner_id', ?)", (str(user_id),)
            )
            return True, user_id

    def reset_owner(self) -> None:
        """Local maintenance helper: let the next private message claim the bot again."""
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'owner_id'")
            conn.execute("DELETE FROM pending_discounts")
            conn.execute("DELETE FROM pending_store_choices")

    # --- active store -------------------------------------------------------
    def get_active_store(self) -> dict[str, Any] | None:
        raw = self.get_setting("active_store")
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) and value.get("code") else None

    def set_active_store(self, store: dict[str, Any]) -> None:
        self.set_setting("active_store", json.dumps(store, ensure_ascii=False))

    def save_store_choices(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        choices: list[dict[str, Any]],
    ) -> None:
        now = datetime.now().astimezone().isoformat()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM pending_store_choices WHERE created_at < ?", ((datetime.now().astimezone() - timedelta(hours=12)).isoformat(),))
            conn.execute(
                "INSERT OR REPLACE INTO pending_store_choices(token, user_id, chat_id, choices_json, created_at) VALUES(?, ?, ?, ?, ?)",
                (token, user_id, chat_id, json.dumps(choices, ensure_ascii=False), now),
            )

    def pop_store_choices(self, token: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT token, user_id, chat_id, choices_json, created_at FROM pending_store_choices WHERE token = ?",
                (token,),
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM pending_store_choices WHERE token = ?", (token,))
        try:
            choices = json.loads(row["choices_json"])
        except (ValueError, TypeError):
            return None
        if not isinstance(choices, list):
            return None
        return {"token": row["token"], "user_id": row["user_id"], "chat_id": row["chat_id"], "choices": choices}

    # --- pending discount choices ------------------------------------------
    def save_pending(
        self,
        token: str,
        user_id: int,
        chat_id: int,
        items: list[SourceItem],
    ) -> None:
        payload = json.dumps([_item_to_dict(item) for item in items], ensure_ascii=False)
        now = datetime.now().astimezone().isoformat()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM pending_discounts WHERE created_at < ?", ((datetime.now().astimezone() - timedelta(hours=12)).isoformat(),))
            conn.execute(
                "INSERT OR REPLACE INTO pending_discounts(token, user_id, chat_id, items_json, created_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (token, user_id, chat_id, payload, now),
            )

    def get_pending(self, token: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT token, user_id, chat_id, items_json, created_at FROM pending_discounts WHERE token = ?",
                (token,),
            ).fetchone()
        if not row:
            return None
        try:
            items = [_item_from_dict(x) for x in json.loads(row["items_json"])]
        except (ValueError, TypeError):
            return None
        return {"token": row["token"], "user_id": row["user_id"], "chat_id": row["chat_id"], "items": items}

    def delete_pending(self, token: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM pending_discounts WHERE token = ?", (token,))

    def pop_pending(self, token: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT token, user_id, chat_id, items_json, created_at FROM pending_discounts WHERE token = ?",
                (token,),
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM pending_discounts WHERE token = ?", (token,))
        try:
            items = [_item_from_dict(x) for x in json.loads(row["items_json"])]
        except (ValueError, TypeError):
            return None
        return {"token": row["token"], "user_id": row["user_id"], "chat_id": row["chat_id"], "items": items}

    # --- reports ------------------------------------------------------------
    def save_report(self, report: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO reports(created_at, source_type, discount_percent, report_json) VALUES(?, ?, ?, ?)",
                (
                    report["created_at"],
                    report.get("source_type") or "text",
                    report.get("discount_percent"),
                    json.dumps(report, ensure_ascii=False),
                ),
            )
            report_id = int(cur.lastrowid)
            report["id"] = report_id
            conn.execute(
                "UPDATE reports SET report_json = ? WHERE id = ?",
                (json.dumps(report, ensure_ascii=False), report_id),
            )
        return report

    def get_latest_report(self, store_code: str | None = None) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            if store_code is None:
                rows = conn.execute(
                    "SELECT report_json FROM reports ORDER BY id DESC LIMIT 1"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT report_json FROM reports ORDER BY id DESC"
                ).fetchall()
        for row in rows:
            try:
                report = json.loads(row["report_json"])
            except ValueError:
                continue
            if store_code is None:
                return report
            if str((report.get("store") or {}).get("code") or "") == str(store_code):
                return report
        return None

    def get_report(self, report_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT report_json FROM reports WHERE id = ?", (report_id,)
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["report_json"])
        except ValueError:
            return None


def _item_to_dict(item: SourceItem) -> dict[str, Any]:
    return {
        "name": item.name,
        "source_price": item.source_price,
        "source_qty": item.source_qty,
        "discount_percent": item.discount_percent,
        "alt_names": item.alt_names,
        "source_title": item.source_title,
        "store_formats": item.store_formats,
        "detail": item.detail,
        "from_ocr": item.from_ocr,
    }


def _item_from_dict(data: dict[str, Any]) -> SourceItem:
    return SourceItem(
        name=str(data.get("name") or ""),
        source_price=data.get("source_price"),
        source_qty=data.get("source_qty"),
        discount_percent=data.get("discount_percent"),
        alt_names=list(data.get("alt_names") or []),
        source_title=str(data.get("source_title") or ""),
        store_formats=list(data.get("store_formats") or []),
        detail=bool(data.get("detail")),
        from_ocr=bool(data.get("from_ocr")),
    )
