"""Tests for SQLite atomic scheduling, concurrent anti-double-booking, reschedule & orders."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from app.database import CareRelayDatabase


def test_atomic_booking_prevents_concurrent_double_booking(tmp_path):
    """8 concurrent callers racing for the exact same slot -> strictly 1 succeeds, 7 fail."""
    db = CareRelayDatabase(tmp_path / "concurrent.db")
    target_provider = "Dr. Sarah Chen"
    target_slot = "2027-01-20T10:30"

    def attempt_book(idx: int):
        return db.book_appointment(
            patient_name=f"Caller {idx}",
            caller_phone=f"+141555501{idx:02d}",
            provider=target_provider,
            slot_start=target_slot,
            reason="Checkup",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt_book, range(8)))

    successes = [r for r in results if r.get("booked") is True]
    conflicts = [r for r in results if r.get("error") == "slot_already_booked"]

    assert len(successes) == 1
    assert len(conflicts) == 7
    assert all(len(c.get("alternatives", [])) > 0 for c in conflicts)

    # Confirm the booked slot no longer appears in available slots
    open_slots = db.list_available_slots(provider=target_provider)
    assert all(s["slot_start"] != target_slot for s in open_slots)
    db.close()


def test_reschedule_rollback_on_conflict_and_cancel_releases_slot(tmp_path):
    db = CareRelayDatabase(tmp_path / "reschedule.db")

    first = db.book_appointment(
        patient_name="Alice",
        caller_phone="+14155550201",
        provider="Dr. Sarah Chen",
        slot_start="2027-01-20T10:30",
    )
    assert first["booked"] is True
    code = first["confirmation_code"]

    # Attempting to reschedule onto already-booked seeded slot 2027-01-20T09:00 must fail safely
    conflict = db.reschedule_appointment(
        confirmation_code=code,
        new_slot_start="2027-01-20T09:00",
    )
    assert conflict["rescheduled"] is False
    assert conflict["error"] == "slot_already_booked"

    # Original booking must still be intact at 10:30!
    still_there = db.get_appointment_by_code(code)
    assert still_there is not None
    assert still_there["slot_start"] == "2027-01-20T10:30"
    assert still_there["status"] == "booked"

    # Reschedule onto open slot 2027-01-20T14:00 succeeds and releases 10:30
    moved = db.reschedule_appointment(
        confirmation_code=code,
        new_slot_start="2027-01-20T14:00",
    )
    assert moved["rescheduled"] is True
    assert moved["slot_start"] == "2027-01-20T14:00"

    open_after_move = {s["slot_start"] for s in db.list_available_slots(provider="Dr. Sarah Chen")}
    assert "2027-01-20T10:30" in open_after_move
    assert "2027-01-20T14:00" not in open_after_move

    # Cancel booking and confirm 14:00 is immediately bookable again
    cancelled = db.cancel_appointment(code)
    assert cancelled["cancelled"] is True
    rebooked = db.book_appointment(
        patient_name="Bob",
        caller_phone="+14155550202",
        provider="Dr. Sarah Chen",
        slot_start="2027-01-20T14:00",
    )
    assert rebooked["booked"] is True
    db.close()


def test_order_and_ticket_lookup(tmp_path):
    db = CareRelayDatabase(tmp_path / "orders.db")
    rx = db.lookup_order_or_ticket("rx-4091")
    assert rx is not None
    assert rx["reference_code"] == "RX-4091"
    assert "Ready for pickup" in rx["status"]

    ord_item = db.lookup_order_or_ticket("ORD-8821")
    assert ord_item is not None
    assert ord_item["item_type"] == "logistics"

    assert db.lookup_order_or_ticket("UNKNOWN-999") is None
    db.close()
