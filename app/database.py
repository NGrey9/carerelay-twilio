"""SQLite persistence layer with atomic anti-double-booking transactions."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


SEEDED_SLOTS: list[tuple[str, str, str]] = [
    ("Dr. Sarah Chen", "General Medicine", "2027-01-20T09:00"),
    ("Dr. Sarah Chen", "General Medicine", "2027-01-20T10:30"),
    ("Dr. Sarah Chen", "General Medicine", "2027-01-20T14:00"),
    ("Dr. Sarah Chen", "General Medicine", "2027-01-21T09:30"),
    ("Dr. Marcus Patel", "Cardiology", "2027-01-20T11:00"),
    ("Dr. Marcus Patel", "Cardiology", "2027-01-20T15:30"),
    ("Dr. Marcus Patel", "Cardiology", "2027-01-21T10:00"),
    ("Dr. Elena Rossi", "Urgent Care", "2027-01-20T09:30"),
    ("Dr. Elena Rossi", "Urgent Care", "2027-01-20T13:00"),
    ("Dr. Elena Rossi", "Urgent Care", "2027-01-21T11:30"),
]

SEEDED_ORDERS: list[tuple[str, str, str, str, str, str]] = [
    (
        "RX-4091",
        "prescription",
        "Alex Rivera",
        "Ready for pickup",
        "Amoxicillin 500mg (30 capsules) is verified and ready at Harbor Pharmacy Window 2 until 7:00 PM.",
        "2027-01-20T19:00",
    ),
    (
        "RX-5512",
        "prescription",
        "Minh Nguyen",
        "Out for courier delivery",
        "Metformin 500mg refill left our central pharmacy at 8:15 AM. Courier ETA is today between 2:00 PM and 4:00 PM.",
        "2027-01-20T16:00",
    ),
    (
        "ORD-8821",
        "logistics",
        "Jordan Lee",
        "In transit — Priority Cold-Chain",
        "Medical supply shipment ORD-8821 cleared customs at Oakland Hub and is scheduled for delivery tomorrow by 11:00 AM.",
        "2027-01-21T11:00",
    ),
    (
        "TKT-305",
        "ticket",
        "Taylor Brooks",
        "Assigned to Billing Specialist",
        "Insurance pre-authorization ticket TKT-305 is under active review with BlueShield. Expected resolution within 4 business hours.",
        "2027-01-20T17:00",
    ),
]


class CareRelayDatabase:
    """Thread-safe SQLite database with strict anti-double-booking constraints."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._memory_conn: sqlite3.Connection | None = None
        if self.db_path == ":memory:":
            self._memory_conn = self._open_raw_connection()
        else:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()
        self.seed_defaults()

    def _open_raw_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _connect(self) -> sqlite3.Connection:
        if self._memory_conn is not None:
            return self._memory_conn
        return self._open_raw_connection()

    def _close_if_transient(self, conn: sqlite3.Connection) -> None:
        if self._memory_conn is None:
            conn.close()

    def close(self) -> None:
        with self._lock:
            if self._memory_conn is not None:
                self._memory_conn.close()
                self._memory_conn = None

    def init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS calls (
                        call_sid TEXT PRIMARY KEY,
                        session_id TEXT DEFAULT '',
                        caller_from TEXT DEFAULT '',
                        caller_to TEXT DEFAULT '',
                        caller_name TEXT DEFAULT '',
                        language TEXT DEFAULT 'en-US',
                        status TEXT DEFAULT 'active',
                        severity TEXT DEFAULT 'routine',
                        confidence REAL DEFAULT 0.95,
                        interrupt_count INTEGER DEFAULT 0,
                        turn_count INTEGER DEFAULT 0,
                        avg_latency_ms REAL DEFAULT 0.0,
                        llm_provider TEXT DEFAULT 'local',
                        clinical_flag TEXT DEFAULT '',
                        redactions_blocked INTEGER DEFAULT 0,
                        handoff_data TEXT,
                        started_at TEXT NOT NULL,
                        ended_at TEXT
                    );

                    CREATE TABLE IF NOT EXISTS transcript_turns (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        call_sid TEXT NOT NULL,
                        role TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        content TEXT NOT NULL,
                        latency_ms REAL,
                        metadata_json TEXT DEFAULT '{}',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS tool_calls (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        call_sid TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT NOT NULL,
                        result_json TEXT NOT NULL,
                        success INTEGER NOT NULL,
                        latency_ms REAL NOT NULL,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS provider_slots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        provider TEXT NOT NULL,
                        specialty TEXT NOT NULL,
                        slot_start TEXT NOT NULL,
                        UNIQUE(provider, slot_start)
                    );

                    CREATE TABLE IF NOT EXISTS appointments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        confirmation_code TEXT NOT NULL UNIQUE,
                        patient_name TEXT NOT NULL,
                        caller_phone TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        specialty TEXT NOT NULL DEFAULT 'General Medicine',
                        slot_start TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT 'General consultation',
                        status TEXT NOT NULL DEFAULT 'booked',
                        call_sid TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE UNIQUE INDEX IF NOT EXISTS idx_appointments_unique_booked
                    ON appointments(provider, slot_start)
                    WHERE status = 'booked';

                    CREATE TABLE IF NOT EXISTS orders_tickets (
                        reference_code TEXT PRIMARY KEY,
                        item_type TEXT NOT NULL,
                        customer_name TEXT NOT NULL,
                        status TEXT NOT NULL,
                        details TEXT NOT NULL,
                        eta TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS escalations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ticket_id TEXT NOT NULL UNIQUE,
                        call_sid TEXT NOT NULL,
                        caller_phone TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        target_queue TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        clinical_flag TEXT DEFAULT '',
                        handoff_json TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'open',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS sms_outbox (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        call_sid TEXT,
                        to_number TEXT NOT NULL,
                        body TEXT NOT NULL,
                        delivery_mode TEXT NOT NULL,
                        twilio_sid TEXT,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                self._ensure_column(conn, "calls", "clinical_flag", "TEXT DEFAULT ''")
                self._ensure_column(conn, "calls", "redactions_blocked", "INTEGER DEFAULT 0")
                self._ensure_column(conn, "escalations", "clinical_flag", "TEXT DEFAULT ''")
            finally:
                self._close_if_transient(conn)

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def seed_defaults(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                for provider, specialty, slot_start in SEEDED_SLOTS:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO provider_slots (provider, specialty, slot_start)
                        VALUES (?, ?, ?)
                        """,
                        (provider, specialty, slot_start),
                    )
                for ref, item_type, customer, status, details, eta in SEEDED_ORDERS:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO orders_tickets
                            (reference_code, item_type, customer_name, status, details, eta)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (ref, item_type, customer, status, details, eta),
                    )
                # Pre-book one slot so the calendar visibly shows booked vs open slots on first load
                existing_demo = conn.execute(
                    "SELECT 1 FROM appointments WHERE confirmation_code = 'CR-1001'"
                ).fetchone()
                if not existing_demo:
                    now = utc_now_iso()
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO appointments (
                            confirmation_code, patient_name, caller_phone, provider,
                            specialty, slot_start, reason, status, call_sid, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'booked', NULL, ?, ?)
                        """,
                        (
                            "CR-1001",
                            "Alex Rivera",
                            "+14155550101",
                            "Dr. Sarah Chen",
                            "General Medicine",
                            "2027-01-20T09:00",
                            "Annual physical follow-up",
                            now,
                            now,
                        ),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    # =========================================================================
    # Call Lifecycle & Telemetry Queries
    # =========================================================================

    def upsert_call(
        self,
        *,
        call_sid: str,
        session_id: str = "",
        caller_from: str = "",
        caller_to: str = "",
        caller_name: str = "",
        language: str = "en-US",
        status: str = "active",
        llm_provider: str = "local",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO calls (
                        call_sid, session_id, caller_from, caller_to, caller_name,
                        language, status, llm_provider, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(call_sid) DO UPDATE SET
                        session_id = COALESCE(NULLIF(excluded.session_id, ''), calls.session_id),
                        caller_from = COALESCE(NULLIF(excluded.caller_from, ''), calls.caller_from),
                        caller_to = COALESCE(NULLIF(excluded.caller_to, ''), calls.caller_to),
                        caller_name = COALESCE(NULLIF(excluded.caller_name, ''), calls.caller_name),
                        language = excluded.language,
                        status = excluded.status,
                        llm_provider = excluded.llm_provider
                    """,
                    (
                        call_sid,
                        session_id,
                        caller_from,
                        caller_to,
                        caller_name,
                        language,
                        status,
                        llm_provider,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM calls WHERE call_sid = ?", (call_sid,)).fetchone()
                conn.execute("COMMIT")
                return dict(row) if row else {}
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    def update_call(self, call_sid: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "session_id",
            "language",
            "status",
            "severity",
            "confidence",
            "interrupt_count",
            "turn_count",
            "avg_latency_ms",
            "clinical_flag",
            "redactions_blocked",
            "handoff_data",
            "ended_at",
            "caller_name",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_call(call_sid)

        set_clause = ", ".join(f"{col} = ?" for col in updates)
        values = list(updates.values()) + [call_sid]
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(f"UPDATE calls SET {set_clause} WHERE call_sid = ?", values)
                row = conn.execute("SELECT * FROM calls WHERE call_sid = ?", (call_sid,)).fetchone()
                conn.execute("COMMIT")
                return dict(row) if row else None
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    def increment_call_redactions(self, call_sid: str, count: int) -> dict[str, Any] | None:
        if count <= 0:
            return self.get_call(call_sid)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE calls SET redactions_blocked = COALESCE(redactions_blocked, 0) + ? WHERE call_sid = ?",
                    (int(count), call_sid),
                )
                row = conn.execute("SELECT * FROM calls WHERE call_sid = ?", (call_sid,)).fetchone()
                conn.execute("COMMIT")
                return dict(row) if row else None
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    def get_call(self, call_sid: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM calls WHERE call_sid = ?", (call_sid,)).fetchone()
                return dict(row) if row else None
            finally:
                self._close_if_transient(conn)

    def list_calls(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM calls ORDER BY started_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                self._close_if_transient(conn)

    def add_transcript_turn(
        self,
        *,
        call_sid: str,
        role: str,
        event_type: str,
        content: str,
        latency_ms: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    INSERT INTO transcript_turns
                        (call_sid, role, event_type, content, latency_ms, metadata_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (call_sid, role, event_type, content, latency_ms, meta_json, now),
                )
                turn_id = cur.lastrowid
                if latency_ms is not None and role == "assistant":
                    stats = conn.execute(
                        """
                        SELECT COUNT(*) AS cnt, AVG(latency_ms) AS avg_lat
                        FROM transcript_turns
                        WHERE call_sid = ? AND role = 'assistant' AND latency_ms IS NOT NULL
                        """,
                        (call_sid,),
                    ).fetchone()
                    conn.execute(
                        "UPDATE calls SET turn_count = ?, avg_latency_ms = ? WHERE call_sid = ?",
                        (int(stats["cnt"]), round(float(stats["avg_lat"] or 0.0), 2), call_sid),
                    )
                conn.execute("COMMIT")
                return {
                    "id": turn_id,
                    "call_sid": call_sid,
                    "role": role,
                    "event_type": event_type,
                    "content": content,
                    "latency_ms": latency_ms,
                    "metadata": metadata or {},
                    "created_at": now,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    def get_transcript(self, call_sid: str) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM transcript_turns WHERE call_sid = ? ORDER BY id ASC",
                    (call_sid,),
                ).fetchall()
                result = []
                for r in rows:
                    item = dict(r)
                    item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
                    result.append(item)
                return result
            finally:
                self._close_if_transient(conn)

    def record_tool_call(
        self,
        *,
        call_sid: str,
        tool_name: str,
        arguments: dict[str, Any],
        result: dict[str, Any],
        success: bool,
        latency_ms: float,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    INSERT INTO tool_calls
                        (call_sid, tool_name, arguments_json, result_json, success, latency_ms, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        call_sid,
                        tool_name,
                        json.dumps(arguments, ensure_ascii=False),
                        json.dumps(result, ensure_ascii=False),
                        1 if success else 0,
                        round(latency_ms, 2),
                        now,
                    ),
                )
                row_id = cur.lastrowid
                conn.execute("COMMIT")
                return {
                    "id": row_id,
                    "call_sid": call_sid,
                    "tool_name": tool_name,
                    "arguments": arguments,
                    "result": result,
                    "success": success,
                    "latency_ms": round(latency_ms, 2),
                    "created_at": now,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    def list_tool_calls(self, call_sid: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if call_sid:
                    rows = conn.execute(
                        "SELECT * FROM tool_calls WHERE call_sid = ? ORDER BY id DESC LIMIT ?",
                        (call_sid, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM tool_calls ORDER BY id DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                items = []
                for r in rows:
                    d = dict(r)
                    d["arguments"] = json.loads(d.pop("arguments_json"))
                    d["result"] = json.loads(d.pop("result_json"))
                    d["success"] = bool(d["success"])
                    items.append(d)
                return items
            finally:
                self._close_if_transient(conn)

    # =========================================================================
    # Atomic Appointment Operations (Double-Booking Proof)
    # =========================================================================

    def list_available_slots(
        self,
        *,
        date_prefix: str | None = None,
        provider: str | None = None,
        specialty: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                query = """
                    SELECT ps.provider, ps.specialty, ps.slot_start
                    FROM provider_slots ps
                    LEFT JOIN appointments a
                      ON a.provider = ps.provider
                     AND a.slot_start = ps.slot_start
                     AND a.status = 'booked'
                    WHERE a.id IS NULL
                """
                params: list[Any] = []
                if date_prefix:
                    query += " AND ps.slot_start LIKE ?"
                    params.append(f"{date_prefix}%")
                if provider:
                    query += " AND LOWER(ps.provider) LIKE ?"
                    params.append(f"%{provider.lower()}%")
                if specialty:
                    query += " AND LOWER(ps.specialty) LIKE ?"
                    params.append(f"%{specialty.lower()}%")
                query += " ORDER BY ps.slot_start ASC, ps.provider ASC"
                rows = conn.execute(query, params).fetchall()
                return [dict(r) for r in rows]
            finally:
                self._close_if_transient(conn)

    def _generate_confirmation_code(self, conn: sqlite3.Connection) -> str:
        for _ in range(20):
            code = f"CR-{secrets.randbelow(9000) + 1000}"
            exists = conn.execute(
                "SELECT 1 FROM appointments WHERE confirmation_code = ?", (code,)
            ).fetchone()
            if not exists:
                return code
        return f"CR-{secrets.token_hex(3).upper()}"

    def book_appointment(
        self,
        *,
        patient_name: str,
        caller_phone: str,
        provider: str,
        slot_start: str,
        reason: str = "General consultation",
        call_sid: str | None = None,
    ) -> dict[str, Any]:
        """Atomically book an appointment. Rejects double-bookings at SQLite UNIQUE constraint level."""
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                slot_row = conn.execute(
                    """
                    SELECT provider, specialty, slot_start
                    FROM provider_slots
                    WHERE LOWER(provider) = LOWER(?) AND slot_start = ?
                    """,
                    (provider.strip(), slot_start.strip()),
                ).fetchone()

                if slot_row is None:
                    # Try fuzzy provider match on the requested slot_start
                    slot_row = conn.execute(
                        """
                        SELECT provider, specialty, slot_start
                        FROM provider_slots
                        WHERE LOWER(provider) LIKE ? AND slot_start = ?
                        LIMIT 1
                        """,
                        (f"%{provider.strip().lower()}%", slot_start.strip()),
                    ).fetchone()

                if slot_row is None:
                    conn.execute("ROLLBACK")
                    alternatives = self.list_available_slots(provider=provider)[:3]
                    if not alternatives:
                        alternatives = self.list_available_slots()[:3]
                    return {
                        "booked": False,
                        "error": "slot_not_found",
                        "message": f"No schedule slot found for {provider} at {slot_start}.",
                        "alternatives": alternatives,
                    }

                canonical_provider = slot_row["provider"]
                canonical_specialty = slot_row["specialty"]
                canonical_slot = slot_row["slot_start"]
                code = self._generate_confirmation_code(conn)

                try:
                    conn.execute(
                        """
                        INSERT INTO appointments (
                            confirmation_code, patient_name, caller_phone, provider,
                            specialty, slot_start, reason, status, call_sid, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'booked', ?, ?, ?)
                        """,
                        (
                            code,
                            patient_name.strip(),
                            caller_phone.strip(),
                            canonical_provider,
                            canonical_specialty,
                            canonical_slot,
                            reason.strip(),
                            call_sid,
                            now,
                            now,
                        ),
                    )
                    conn.execute("COMMIT")
                except sqlite3.IntegrityError:
                    conn.execute("ROLLBACK")
                    alternatives = self.list_available_slots(provider=canonical_provider)[:3]
                    if not alternatives:
                        alternatives = self.list_available_slots()[:3]
                    return {
                        "booked": False,
                        "error": "slot_already_booked",
                        "message": f"{canonical_provider} at {canonical_slot} is already booked.",
                        "alternatives": alternatives,
                    }

                return {
                    "booked": True,
                    "confirmation_code": code,
                    "patient_name": patient_name.strip(),
                    "caller_phone": caller_phone.strip(),
                    "provider": canonical_provider,
                    "specialty": canonical_specialty,
                    "slot_start": canonical_slot,
                    "reason": reason.strip(),
                    "status": "booked",
                }
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._close_if_transient(conn)

    def reschedule_appointment(
        self,
        *,
        confirmation_code: str,
        new_slot_start: str,
        new_provider: str | None = None,
    ) -> dict[str, Any]:
        """Atomically move an existing booked appointment to a new open slot."""
        now = utc_now_iso()
        code = confirmation_code.strip().upper()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM appointments WHERE confirmation_code = ? AND status = 'booked'",
                    (code,),
                ).fetchone()
                if not existing:
                    conn.execute("ROLLBACK")
                    return {
                        "rescheduled": False,
                        "error": "appointment_not_found",
                        "message": f"No active booking found for code {code}.",
                    }

                target_provider = (new_provider or existing["provider"]).strip()
                slot_row = conn.execute(
                    """
                    SELECT provider, specialty, slot_start
                    FROM provider_slots
                    WHERE LOWER(provider) LIKE ? AND slot_start = ?
                    LIMIT 1
                    """,
                    (f"%{target_provider.lower()}%", new_slot_start.strip()),
                ).fetchone()
                if not slot_row:
                    conn.execute("ROLLBACK")
                    return {
                        "rescheduled": False,
                        "error": "slot_not_found",
                        "message": f"Slot {new_slot_start} for {target_provider} does not exist.",
                        "alternatives": self.list_available_slots(provider=target_provider)[:3],
                    }

                try:
                    conn.execute(
                        """
                        UPDATE appointments
                        SET provider = ?, specialty = ?, slot_start = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            slot_row["provider"],
                            slot_row["specialty"],
                            slot_row["slot_start"],
                            now,
                            existing["id"],
                        ),
                    )
                    conn.execute("COMMIT")
                except sqlite3.IntegrityError:
                    conn.execute("ROLLBACK")
                    return {
                        "rescheduled": False,
                        "error": "slot_already_booked",
                        "message": f"{slot_row['provider']} at {slot_row['slot_start']} is already taken.",
                        "alternatives": self.list_available_slots(provider=slot_row["provider"])[:3],
                    }

                return {
                    "rescheduled": True,
                    "confirmation_code": code,
                    "patient_name": existing["patient_name"],
                    "previous_slot": existing["slot_start"],
                    "provider": slot_row["provider"],
                    "specialty": slot_row["specialty"],
                    "slot_start": slot_row["slot_start"],
                    "status": "booked",
                }
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._close_if_transient(conn)

    def cancel_appointment(self, confirmation_code: str) -> dict[str, Any]:
        """Cancel a booked appointment and immediately release its slot."""
        now = utc_now_iso()
        code = confirmation_code.strip().upper()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM appointments WHERE confirmation_code = ? AND status = 'booked'",
                    (code,),
                ).fetchone()
                if not existing:
                    conn.execute("ROLLBACK")
                    return {
                        "cancelled": False,
                        "error": "appointment_not_found",
                        "message": f"No active booking found for confirmation code {code}.",
                    }
                conn.execute(
                    "UPDATE appointments SET status = 'cancelled', updated_at = ? WHERE id = ?",
                    (now, existing["id"]),
                )
                conn.execute("COMMIT")
                return {
                    "cancelled": True,
                    "confirmation_code": code,
                    "patient_name": existing["patient_name"],
                    "provider": existing["provider"],
                    "released_slot": existing["slot_start"],
                }
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            finally:
                self._close_if_transient(conn)

    def list_appointments(self, include_cancelled: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if include_cancelled:
                    rows = conn.execute(
                        "SELECT * FROM appointments ORDER BY slot_start ASC, id DESC"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM appointments WHERE status = 'booked' ORDER BY slot_start ASC"
                    ).fetchall()
                return [dict(r) for r in rows]
            finally:
                self._close_if_transient(conn)

    def get_appointment_by_code(self, confirmation_code: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM appointments WHERE confirmation_code = ?",
                    (confirmation_code.strip().upper(),),
                ).fetchone()
                return dict(row) if row else None
            finally:
                self._close_if_transient(conn)

    # =========================================================================
    # Orders / Prescriptions / Tickets, Escalations & SMS Outbox
    # =========================================================================

    def lookup_order_or_ticket(self, reference_code: str) -> dict[str, Any] | None:
        code = reference_code.strip().upper()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM orders_tickets WHERE UPPER(reference_code) = ?",
                    (code,),
                ).fetchone()
                return dict(row) if row else None
            finally:
                self._close_if_transient(conn)

    def list_orders_tickets(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT * FROM orders_tickets ORDER BY reference_code ASC").fetchall()
                return [dict(r) for r in rows]
            finally:
                self._close_if_transient(conn)

    def create_escalation(
        self,
        *,
        call_sid: str,
        caller_phone: str,
        severity: str,
        target_queue: str,
        reason: str,
        summary: str,
        handoff_payload: dict[str, Any],
        clinical_flag: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        ticket_id = f"ESC-{secrets.randbelow(9000) + 1000}"
        effective_flag = clinical_flag or ("EMERGENCY_ESCALATED" if severity == "emergency" else "HUMAN_HANDOFF")
        handoff_json = json.dumps(handoff_payload, ensure_ascii=False)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO escalations (
                        ticket_id, call_sid, caller_phone, severity, target_queue,
                        reason, summary, clinical_flag, handoff_json, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                    """,
                    (
                        ticket_id,
                        call_sid,
                        caller_phone,
                        severity,
                        target_queue,
                        reason,
                        summary,
                        effective_flag,
                        handoff_json,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE calls SET status = 'escalated', severity = ?, clinical_flag = ?, handoff_data = ? WHERE call_sid = ?",
                    (severity, effective_flag, handoff_json, call_sid),
                )
                conn.execute("COMMIT")
                return {
                    "ticket_id": ticket_id,
                    "call_sid": call_sid,
                    "caller_phone": caller_phone,
                    "severity": severity,
                    "target_queue": target_queue,
                    "reason": reason,
                    "summary": summary,
                    "clinical_flag": effective_flag,
                    "handoff_payload": handoff_payload,
                    "status": "open",
                    "created_at": now,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    def list_escalations(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM escalations ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
                items = []
                for r in rows:
                    d = dict(r)
                    d["handoff_payload"] = json.loads(d.pop("handoff_json"))
                    items.append(d)
                return items
            finally:
                self._close_if_transient(conn)

    def record_sms(
        self,
        *,
        call_sid: str | None,
        to_number: str,
        body: str,
        delivery_mode: str,
        twilio_sid: str | None,
        status: str,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    INSERT INTO sms_outbox
                        (call_sid, to_number, body, delivery_mode, twilio_sid, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (call_sid, to_number, body, delivery_mode, twilio_sid, status, now),
                )
                row_id = cur.lastrowid
                conn.execute("COMMIT")
                return {
                    "id": row_id,
                    "call_sid": call_sid,
                    "to_number": to_number,
                    "body": body,
                    "delivery_mode": delivery_mode,
                    "twilio_sid": twilio_sid,
                    "status": status,
                    "created_at": now,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)

    def list_sms(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM sms_outbox ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                self._close_if_transient(conn)

    def get_dashboard_metrics(self) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                active_calls = conn.execute(
                    "SELECT COUNT(*) FROM calls WHERE status = 'active'"
                ).fetchone()[0]
                total_calls = conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
                booked_count = conn.execute(
                    "SELECT COUNT(*) FROM appointments WHERE status = 'booked'"
                ).fetchone()[0]
                open_slots = len(self.list_available_slots())
                escalations_count = conn.execute(
                    "SELECT COUNT(*) FROM escalations"
                ).fetchone()[0]
                emergency_count = conn.execute(
                    "SELECT COUNT(*) FROM escalations WHERE severity = 'emergency'"
                ).fetchone()[0]
                interrupts_total = conn.execute(
                    "SELECT COALESCE(SUM(interrupt_count), 0) FROM calls"
                ).fetchone()[0]
                redactions_total = conn.execute(
                    "SELECT COALESCE(SUM(redactions_blocked), 0) FROM calls"
                ).fetchone()[0]
                emergency_flagged = conn.execute(
                    "SELECT COUNT(*) FROM calls WHERE clinical_flag = 'EMERGENCY_ESCALATED'"
                ).fetchone()[0]
                avg_latency_row = conn.execute(
                    "SELECT AVG(latency_ms) FROM transcript_turns WHERE role = 'assistant' AND latency_ms IS NOT NULL"
                ).fetchone()[0]
                tool_count = conn.execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0]
                return {
                    "active_calls": int(active_calls),
                    "total_calls": int(total_calls),
                    "booked_appointments": int(booked_count),
                    "open_slots": int(open_slots),
                    "total_escalations": int(escalations_count),
                    "emergency_alerts": int(emergency_count),
                    "emergency_escalated_calls": int(emergency_flagged),
                    "barge_in_interrupts": int(interrupts_total),
                    "redactions_blocked": int(redactions_total),
                    "avg_turn_latency_ms": round(float(avg_latency_row or 0.0), 1),
                    "total_tool_calls": int(tool_count),
                }
            finally:
                self._close_if_transient(conn)

    def reset_demo_state(self) -> None:
        """Clear runtime calls/bookings/escalations and re-seed default clinic data."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                for tbl in (
                    "transcript_turns",
                    "tool_calls",
                    "appointments",
                    "escalations",
                    "sms_outbox",
                    "calls",
                ):
                    conn.execute(f"DELETE FROM {tbl}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._close_if_transient(conn)
        self.seed_defaults()
