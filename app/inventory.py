"""Night-by-night availability computed from the confirmed reservation ledger.

Each function reads the overlapping reservations once and counts in Python, so a
check costs one or two queries whatever the stay length (fast on a remote DB).
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta

from . import database

ACTIVE_STATUSES = ("CONFIRMEE", "SEJOUR_REALISE")
ORDER = ("STANDARD", "SUPERIEURE", "SUITE_VUE_MER")


def _nights(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days)]


def _booked(db, start: date, end: date, room_type: str | None = None, exclude_public_id: str | None = None,
            accessible_only: bool = False) -> dict[tuple[str, str], int]:
    """{(night_iso, room_type): rooms booked} for nights in [start, end)."""
    sql = ("SELECT arrival,departure,room_type,rooms FROM reservations WHERE status IN (?,?) AND arrival<? AND departure>?")
    params: list = [*ACTIVE_STATUSES, end.isoformat(), start.isoformat()]
    if room_type:
        sql += " AND room_type=?"
        params.append(room_type)
    if exclude_public_id:
        sql += " AND public_id<>?"
        params.append(exclude_public_id)
    if accessible_only:
        sql += " AND (lower(note) LIKE '%pmr%' OR lower(note) LIKE '%accessible%')"
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for row in db.execute(sql, params).fetchall():
        first = max(date.fromisoformat(row["arrival"]), start)
        last = min(date.fromisoformat(row["departure"]), end)
        for night in _nights(first, last):
            counts[(night.isoformat(), row["room_type"])] += int(row["rooms"])
    return counts


def period_inventory(db, room_type: str, arrival: date, departure: date, rooms: int = 1, exclude_public_id: str | None = None) -> list[dict]:
    category = db.execute("SELECT stock,label FROM room_types WHERE code=? AND active=1", (room_type,)).fetchone()
    if not category or departure <= arrival:
        return []
    booked = _booked(db, arrival, departure, room_type, exclude_public_id)
    days = []
    for night in _nights(arrival, departure):
        n = booked[(night.isoformat(), room_type)]
        days.append({"date": night.isoformat(), "total": category["stock"], "booked": n,
                     "available": max(0, category["stock"] - n), "requested": rooms})
    return days


def check_availability(room_type: str, arrival: date, departure: date, rooms: int = 1) -> dict:
    with database.connect() as db:
        nights = period_inventory(db, room_type, arrival, departure, rooms)
    unavailable = [night for night in nights if night["available"] < rooms]
    return {"available": bool(nights) and not unavailable, "nights": nights, "unavailable_nights": unavailable}


def check_accessible_availability(arrival: date, departure: date, rooms: int = 1) -> dict:
    """Check the fictional accessible-room allocation against bookings explicitly tagged PMR."""
    with database.connect() as db:
        setting = db.execute("SELECT value,source FROM settings WHERE key='accessible_rooms_json'").fetchone()
        try:
            config = json.loads(setting["value"]) if setting and setting["source"] in {"VALIDEE", "SCENARIO_FICTIF"} else None
            room_type, total = str(config["room_type"]), int(config["rooms"])
        except (TypeError, ValueError, KeyError):
            return {"available": False, "configured": False, "nights": []}
        if total < 0 or rooms < 1 or departure <= arrival:
            return {"available": False, "configured": False, "nights": []}
        stock_row = db.execute("SELECT stock FROM room_types WHERE code=? AND active=1", (room_type,)).fetchone()
        stock = int(stock_row["stock"]) if stock_row else 0
        marked = _booked(db, arrival, departure, room_type, accessible_only=True)
        booked = _booked(db, arrival, departure, room_type)
    nights = []
    for night in _nights(arrival, departure):
        key = (night.isoformat(), room_type)
        available = min(max(0, total - marked[key]), max(0, stock - booked[key]))
        nights.append({"date": key[0], "total": total, "booked_accessible": marked[key], "available": available})
    unavailable = [n for n in nights if n["available"] < rooms]
    return {"available": bool(nights) and not unavailable, "configured": True, "room_type": room_type,
            "nights": nights, "unavailable_nights": unavailable}


def upgrade_option(room_type: str, arrival: date, departure: date, rooms: int, guests: int) -> dict:
    try:
        target_code = ORDER[ORDER.index(room_type) + 1]
    except (ValueError, IndexError):
        return {"available": False, "room_type": None, "room_label": None}
    with database.connect() as db:
        target = db.execute("SELECT label,max_guests FROM room_types WHERE code=? AND active=1", (target_code,)).fetchone()
    if not target or guests > int(target["max_guests"]) * rooms:
        return {"available": False, "room_type": None, "room_label": None}
    availability = check_availability(target_code, arrival, departure, rooms)
    ok = availability["available"]
    return {"available": ok, "room_type": target_code if ok else None, "room_label": target["label"] if ok else None,
            "unavailable_nights": availability["unavailable_nights"]}


def alternatives(room_type: str, arrival: date, departure: date, rooms: int, guests: int, limit: int = 3) -> list[dict]:
    """Closest stays (same length, ±14 days, any fitting category) that are fully available."""
    window_start, window_end = arrival - timedelta(days=14), departure + timedelta(days=14)
    with database.connect() as db:
        categories = db.execute(
            "SELECT code,label,max_guests,stock FROM room_types WHERE active=1 ORDER BY CASE code WHEN ? THEN 0 ELSE 1 END,stock DESC",
            (room_type,)).fetchall()
        booked = _booked(db, window_start, window_end)
    candidates = []
    for shift in [0, *[n for offset in range(1, 15) for n in (-offset, offset)]]:
        start, end = arrival + timedelta(days=shift), departure + timedelta(days=shift)
        for category in categories:
            if guests > category["max_guests"] * rooms:
                continue
            if all(category["stock"] - booked[(n.isoformat(), category["code"])] >= rooms for n in _nights(start, end)):
                candidates.append({"arrival": start.isoformat(), "departure": end.isoformat(), "room_type": category["code"],
                                   "room_label": category["label"], "rooms": rooms, "shift_days": shift})
                if len(candidates) >= limit:
                    return candidates
    return candidates


def dashboard_inventory(start: date, days: int = 7) -> list[dict]:
    end = start + timedelta(days=days)
    with database.connect() as db:
        categories = db.execute("SELECT code,label,stock FROM room_types WHERE active=1 ORDER BY code").fetchall()
        booked = _booked(db, start, end)
    result = []
    for night in _nights(start, end):
        counts = []
        for category in categories:
            n = booked[(night.isoformat(), category["code"])]
            counts.append({"room_type": category["code"], "label": category["label"], "total": category["stock"],
                           "booked": n, "available": max(0, category["stock"] - n)})
        result.append({"date": night.isoformat(), "categories": counts,
                       "total_rooms": sum(c["total"] for c in counts),
                       "booked_rooms": sum(c["booked"] for c in counts),
                       "available_rooms": sum(c["available"] for c in counts)})
    return result
