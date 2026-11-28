from __future__ import annotations

import calendar
import random
from collections import defaultdict
from datetime import date, timedelta

from . import database

START = date(2025, 11, 24)
END = date(2026, 11, 23)
ROOMS = {
    "STANDARD": {"stock": 30, "max_guests": 2, "low": 12000, "high": 18000},
    "SUPERIEURE": {"stock": 20, "max_guests": 2, "low": 16000, "high": 23000},
    "SUITE_VUE_MER": {"stock": 10, "max_guests": 4, "low": 24000, "high": 32000},
}
MONTH_TARGET = {1:.34,2:.38,3:.43,4:.49,5:.57,6:.68,7:.91,8:.94,9:.67,10:.52,11:.39,12:.48}
HOLIDAYS = [
    (date(2025,12,20),date(2026,1,4)),
    (date(2026,2,21),date(2026,3,8)),
    (date(2026,4,18),date(2026,5,3)),
    (date(2026,7,4),date(2026,8,31)),
    (date(2026,10,17),date(2026,11,1)),
]
BRIDGES = {date(2026,5,1),date(2026,5,8),date(2026,5,14),date(2026,5,15),date(2026,5,25),date(2026,7,14),date(2026,11,11)}
GROUPS = [
    ("Séminaire fictif Horizon",date(2025,12,8),"STANDARD",4,2),
    ("Agence fictive Escale",date(2026,3,23),"SUPERIEURE",3,3),
    ("Congrès fictif Méditerranée",date(2026,5,18),"STANDARD",5,2),
    ("Mariage fictif Les Embruns",date(2026,9,14),"SUITE_VUE_MER",2,2),
    ("Séminaire fictif Cap Azur",date(2026,11,9),"SUPERIEURE",3,2),
]


def _dates():
    day = START
    while day <= END:
        yield day
        day += timedelta(days=1)


def _add_months(d: date, count: int) -> date:
    month0 = d.month - 1 + count
    year = d.year + month0 // 12
    month = month0 % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def _period_starts():
    return [_add_months(START, i) for i in range(12)]


def _period_for(day: date, starts: list[date]) -> date:
    result = starts[0]
    for start in starts:
        if start <= day:
            result = start
        else:
            break
    return result


def _high_season(day: date) -> bool:
    return day.month in (7, 8) or day in BRIDGES or any(a <= day <= b for a, b in HOLIDAYS)


def _target(day: date) -> float:
    value = MONTH_TARGET[day.month]
    if day.weekday() in (4, 5):
        value += .08
    if day in BRIDGES:
        value += .10
    if any(a <= day <= b for a, b in HOLIDAYS):
        value += .08
    return min(.98, value)


def _new_client(db, number: int, name: str | None = None, segment: str = "INDIVIDUEL") -> int:
    client_name = name or f"Client fictif {number:04d}"
    cursor = db.execute(
        "INSERT INTO simulation_clients(public_id,name,segment,email) VALUES(?,?,?,?)",
        (f"SIM-CLT-{number:05d}", client_name, segment, f"client{number:05d}@exemple-fictif.invalid"),
    )
    return cursor.lastrowid


def _guest_mix(booking: dict) -> tuple[int, int]:
    rooms = booking["rooms"]
    capacity = ROOMS[booking["category"]]["max_guests"] * rooms
    if booking["segment"] == "GROUPE":
        return capacity, 0
    if booking["segment"] == "FAMILLE":
        adults = min(2 * rooms, capacity - 1)
        return adults, min(rooms, capacity - adults)
    return min(rooms, capacity), 0


def generate(db) -> dict:
    rng = random.Random(20261125)
    slots = {category: [[None for _ in range(365)] for _ in range(info["stock"])] for category, info in ROOMS.items()}
    bookings: list[dict] = []
    client_seq = 0

    def allocate(arrival: date, nights: int, category: str, room_count: int, segment: str, group_name: str | None = None) -> bool:
        nonlocal client_seq
        end = arrival + timedelta(days=nights)
        if arrival < START or end > END + timedelta(days=1) or nights < 1:
            return False
        first = (arrival - START).days
        last = (end - START).days
        free_rooms = []
        for room_index, row in enumerate(slots[category]):
            if all(row[day] is None for day in range(first, last)):
                free_rooms.append(room_index)
        if len(free_rooms) < room_count:
            return False
        client_seq += 1
        client_id = _new_client(db, client_seq, group_name, "GROUPE" if group_name else segment)
        booking = {"client_id":client_id,"arrival":arrival,"departure":end,"category":category,"rooms":room_count,"segment":"GROUPE" if group_name else segment,"group":bool(group_name)}
        bookings.append(booking)
        for room_index in free_rooms[:room_count]:
            for day in range(first, last):
                slots[category][room_index][day] = booking
        return True

    # Cinq événements professionnels explicites et fictifs.
    for name, arrival, category, room_count, nights in GROUPS:
        allocate(arrival, nights, category, room_count, "GROUPE", name)

    # Remplissage saisonnier, chambre par chambre, avec des séjours contigus.
    for category, info in ROOMS.items():
        for day in _dates():
            index = (day - START).days
            target = round(info["stock"] * _target(day))
            occupied = sum(1 for row in slots[category] if row[index] is not None)
            deficit = max(0, target - occupied)
            for _ in range(deficit):
                nights = rng.choices([1,2,3,4,5,6],[20,23,21,16,12,8])[0]
                nights = min(nights, (END - day).days + 1)
                segment = "FAMILLE" if rng.random() < .24 else "INDIVIDUEL"
                if not allocate(day, nights, category, 1, segment):
                    break

    # Annullations et no-shows sont conservés dans le registre sans occuper de chambre.
    actual_count = len(bookings)
    for index in range(max(20, round(actual_count * .012))):
        arrival = START + timedelta(days=rng.randrange(365))
        category = rng.choice(list(ROOMS))
        client_seq += 1
        client_id = _new_client(db, client_seq, segment="INDIVIDUEL")
        bookings.append({"client_id":client_id,"arrival":arrival,"departure":min(END + timedelta(days=1),arrival+timedelta(days=rng.randint(1,5))),"category":category,"rooms":1,"segment":"INDIVIDUEL","group":False,"nonoccupying":"ANNULEE"})
    for index in range(max(7, round(actual_count * .003))):
        arrival = START + timedelta(days=rng.randrange(365))
        category = rng.choice(list(ROOMS))
        client_seq += 1
        client_id = _new_client(db, client_seq, segment="INDIVIDUEL")
        bookings.append({"client_id":client_id,"arrival":arrival,"departure":min(END + timedelta(days=1),arrival+timedelta(days=rng.randint(1,3))),"category":category,"rooms":1,"segment":"INDIVIDUEL","group":False,"nonoccupying":"NO_SHOW"})

    counts = defaultdict(int)
    revenue_by_period = defaultdict(int)
    stay_counts = defaultdict(lambda: defaultdict(int))
    for number, booking in enumerate(bookings, 1):
        arrival = booking["arrival"]
        departure = booking["departure"]
        category = booking["category"]
        status = booking.get("nonoccupying", "REALISEE")
        adults, children = _guest_mix(booking)
        nights = (departure - arrival).days
        rate = 0
        discount = 0
        if status == "REALISEE":
            rate = sum(ROOMS[category]["high" if _high_season(arrival + timedelta(days=n)) else "low"] for n in range(nights)) * booking["rooms"]
            if booking["segment"] == "INDIVIDUEL" and nights >= 4 and all(not _high_season(arrival + timedelta(days=n)) for n in range(nights)):
                discount = ROOMS[category]["low"] * booking["rooms"]
                rate -= discount
            for offset in range(nights):
                counts[(arrival + timedelta(days=offset),category)] += booking["rooms"]
        period = _period_for(arrival, _period_starts())
        stay_counts[period][status] += 1
        revenue_by_period[period] += rate
        booking_date = arrival - timedelta(days=rng.randint(7, 150))
        db.execute(
            "INSERT INTO simulation_reservations(public_id,client_id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents,discount_cents,offer_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"SIM-RES-{number:06d}",booking["client_id"],booking_date.isoformat(),arrival.isoformat(),departure.isoformat(),category,booking["rooms"],adults,children,status,rate,discount,"FOURTH_NIGHT" if discount else ""),
        )

    for day in _dates():
        for category, info in ROOMS.items():
            occupied = counts[(day,category)]
            if occupied > info["stock"]:
                raise RuntimeError(f"Dépassement de capacité simulé le {day.isoformat()} ({category}).")
            db.execute(
                "INSERT INTO simulation_inventory(stay_date,room_type,total_rooms,occupied_rooms,available_rooms,occupancy_rate) VALUES(?,?,?,?,?,?)",
                (day.isoformat(),category,info["stock"],occupied,info["stock"]-occupied,occupied/info["stock"]),
            )

    for period in _period_starts():
        period_end = min(_add_months(period,1)-timedelta(days=1), END)
        available = 0
        occupied = 0
        for day in _dates():
            if not period <= day <= period_end:
                continue
            for category, info in ROOMS.items():
                available += info["stock"]
                occupied += counts[(day,category)]
        counts_for_period = stay_counts[period]
        db.execute(
            "INSERT INTO simulation_monthly(month,room_nights_available,room_nights_occupied,occupancy_rate,realized_stays,cancellations,no_shows,room_revenue_cents) VALUES(?,?,?,?,?,?,?,?)",
            (period.isoformat(),available,occupied,(occupied/available if available else 0),counts_for_period["REALISEE"],counts_for_period["ANNULEE"],counts_for_period["NO_SHOW"],revenue_by_period[period]),
        )

    return {"period_start":START.isoformat(),"period_end":END.isoformat(),"days":365,"reservations":len(bookings),"clients":client_seq,"inventory_rows":365*len(ROOMS),"group_events":len(GROUPS),"controls":{"capacity_exceeded":0,"max_guests_exceeded":0,"cancelled_occupancy":0,"all_source_labels":"SIMULATION_FICTIVE"}}


def run_once() -> dict:
    with database.connect() as db:
        existing = db.execute("SELECT COUNT(*) n FROM simulation_reservations").fetchone()["n"]
        if existing:
            raise ValueError("La simulation existe déjà. Elle n’a pas été remplacée.")
        result = generate(db)
        db.execute("INSERT INTO journal(level,operation,message) VALUES('INFO','SIMULATION_GENEREE',?)", (f"{result['reservations']} réservations fictives générées pour {START.isoformat()}–{END.isoformat()}",))
        return result
