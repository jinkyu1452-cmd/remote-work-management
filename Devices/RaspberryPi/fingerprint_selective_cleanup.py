"""Explicit per-slot maintenance only; no serial open, DB writes or reset API.

The caller must pin a reviewed manifest, stop/drain the service, hold its existing
runtime.lock and exclusively own UART. A failed command is never replayed here.
"""
from fingerprint_inventory import read_inventory


class CleanupError(RuntimeError):
    pass


def _slots(values):
    if (type(values) not in (list, tuple) or not values
            or any(type(v) is not int or not 0 <= v <= 65535 for v in values)
            or len(set(values)) != len(values)):
        raise CleanupError("invalid_explicit_slots")
    return set(values)


def cleanup_selected(sensor, ok, *, protected, approved, expected_capacity,
                     ensure_idle, record):
    """Record before each command and after fresh count/list reconciliation.

    Partial completion is physical state, not a DB transaction. Stop on errors;
    a later explicit run must take a new inventory and only delete survivors.
    A durable record callback failure before a command prevents that command.
    """
    keep, targets = _slots(protected), _slots(approved)
    if keep & targets or type(expected_capacity) is not int or expected_capacity <= 0:
        raise CleanupError("invalid_cleanup_scope")

    def inventory():
        ensure_idle()
        report = read_inventory(sensor, ok)
        ensure_idle()
        current = set(report["occupied_slots"])
        if report["reported_capacity"] != expected_capacity:
            record({"phase": "inventory_rejected", "code": "sensor_capacity_changed", "inventory": report})
            raise CleanupError("sensor_capacity_changed")
        if not keep <= current:
            record({"phase": "inventory_rejected", "code": "protected_slot_missing", "inventory": report})
            raise CleanupError("protected_slot_missing")
        if current - keep - targets:
            record({"phase": "inventory_rejected", "code": "unexpected_occupied_slot", "inventory": report})
            raise CleanupError("unexpected_occupied_slot")
        return report, current

    before, current = inventory()
    record({"phase": "before", "inventory": before})
    absent = sorted(targets - current)
    deleted = []
    for slot in sorted(targets & current):
        ensure_idle()
        record({"phase": "delete_intent", "slot": slot})
        ensure_idle()
        try:
            outcome = sensor.delete_model(slot)
        except Exception:
            record({"phase": "delete_uncertain", "slot": slot})
            raise CleanupError("delete_command_uncertain") from None
        # Even a non-OK return may accompany a physical change. Re-read before
        # reporting and never retry a command on the basis of its return alone.
        after, remaining = inventory()
        expected = current - {slot}
        good = type(outcome) is int and outcome == ok and remaining == expected
        record({"phase": "delete_observed", "slot": slot, "command_ok": type(outcome) is int and outcome == ok,
                "exact_change": remaining == expected, "inventory": after})
        if not good:
            raise CleanupError("delete_result_requires_review")
        deleted.append(slot)
        current = remaining
    final, remaining = inventory()
    if remaining != keep:
        raise CleanupError("cleanup_incomplete")
    result = {"phase": "completed", "deleted_slots": deleted, "already_absent_slots": absent,
              "protected_slots": sorted(keep), "remaining_slots": sorted(remaining), "inventory": final,
              "server_reallocation_authorized": False}
    record(result)
    return result
