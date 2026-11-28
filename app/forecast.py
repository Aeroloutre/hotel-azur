from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from . import database
from .simulation import ROOMS


def generate_once(today: date | None = None) -> dict:
    """Create the upcoming fictional booking scenario from the previous 365 days."""
    today = today or date.today()
    period_start = today
    period_end = period_start + timedelta(days=364)
    source_start = period_start - timedelta(days=366)
    source_end = period_start - timedelta(days=2)
    source_end_exclusive = source_end + timedelta(days=1)

    with database.connect() as db:
        if db.execute("SELECT 1 FROM forecast_runs WHERE id=1").fetchone():
            raise ValueError("Le scénario de réservations existe déjà et n’a pas été remplacé.")
        rows = db.execute(
            "SELECT id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents,discount_cents "
            "FROM simulation_reservations WHERE arrival>=? AND arrival<? ORDER BY arrival,id",
            (source_start.isoformat(), source_end_exclusive.isoformat()),
        ).fetchall()
        if not rows:
            raise ValueError("Génère d’abord l’historique fictif des 12 mois précédents.")
        inventory_days = db.execute(
            "SELECT COUNT(DISTINCT stay_date) n FROM simulation_inventory WHERE stay_date>=? AND stay_date<?",
            (source_start.isoformat(), source_end_exclusive.isoformat()),
        ).fetchone()["n"]
        if inventory_days != 365:
            raise ValueError("L’historique source doit couvrir les 365 jours précédents sans lacune.")
        tax_setting = db.execute(
            "SELECT value,source FROM settings WHERE key='taxes_json'"
        ).fetchone()
        if not tax_setting or tax_setting["source"] != "VALIDEE":
            raise ValueError("Configure et valide la taxe fictive avant de générer le scénario.")
        tax_data = json.loads(tax_setting["value"])
        tax_per_guest_night_cents = int(Decimal(str(tax_data["per_person_per_night_eur"])) * 100)
        max_taxable_nights = int(tax_data.get("max_taxable_nights") or 0)
        if tax_per_guest_night_cents < 0 or max_taxable_nights < 0:
            raise ValueError("La taxe fictive ou son plafond est invalide.")

        shifted = []
        for row in rows:
            original_arrival = date.fromisoformat(row["arrival"])
            original_departure = date.fromisoformat(row["departure"])
            shift = period_start - source_start
            arrival = original_arrival + shift
            departure = original_departure + shift
            booking_date = date.fromisoformat(row["booking_date"]) + shift
            source_status = row["status"]
            status = {
                "REALISEE": "PREVISIONNELLE",
                "ANNULEE": "ANNULEE_SIMULEE",
                # A no-show is an outcome after arrival; in a future scenario it
                # represents a cancellation before arrival instead.
                "NO_SHOW": "ANNULEE_SIMULEE",
            }.get(source_status)
            if not status:
                continue
            nights = (departure - arrival).days
            tax_nights = min(nights, max_taxable_nights) if max_taxable_nights else nights
            tax = tax_per_guest_night_cents * row["adults"] * tax_nights if status == "PREVISIONNELLE" else 0
            shifted.append({
                "source_id": row["id"],
                "public_id": f"FCT-{row['id']:06d}",
                "booking_date": booking_date.isoformat(),
                "arrival": arrival.isoformat(),
                "departure": departure.isoformat(),
                "room_type": row["room_type"],
                "rooms": row["rooms"],
                "adults": row["adults"],
                "children": row["children"],
                "status": status,
                "room_amount_cents": row["room_amount_cents"],
                "tax_amount_cents": tax,
                "discount_cents": row["discount_cents"],
            })

        occupied = defaultdict(int)
        for row in shifted:
            if row["status"] != "PREVISIONNELLE":
                continue
            night = date.fromisoformat(row["arrival"])
            departure = date.fromisoformat(row["departure"])
            room_type = row["room_type"]
            if room_type not in ROOMS or row["adults"] + row["children"] > ROOMS[room_type]["max_guests"] * row["rooms"]:
                raise ValueError(f"Capacité voyageurs invalide pour la réservation du scénario {row['public_id']}.")
            while night < departure:
                occupied[(night, room_type)] += row["rooms"]
                if occupied[(night, room_type)] > ROOMS[room_type]["stock"]:
                    raise ValueError(f"Capacité de chambres dépassée le {night.isoformat()} ({room_type}).")
                night += timedelta(days=1)

        db.executemany(
            "INSERT INTO forecast_reservations(public_id,source_reservation_id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents,tax_amount_cents,discount_cents) "
            "VALUES(:public_id,:source_id,:booking_date,:arrival,:departure,:room_type,:rooms,:adults,:children,:status,:room_amount_cents,:tax_amount_cents,:discount_cents)",
            shifted,
        )

        monthly_occupancy = defaultdict(int)
        monthly_revenue = defaultdict(int)
        monthly_taxes = defaultdict(int)
        monthly_status = defaultdict(lambda: defaultdict(int))
        for row in shifted:
            month = row["arrival"][:7] + "-01"
            monthly_status[month][row["status"]] += 1
            if row["status"] == "PREVISIONNELLE":
                monthly_revenue[month] += row["room_amount_cents"]
                monthly_taxes[month] += row["tax_amount_cents"]

        day = period_start
        while day <= period_end:
            month = day.replace(day=1).isoformat()
            for room_type, info in ROOMS.items():
                rooms_occupied = occupied[(day, room_type)]
                monthly_occupancy[month] += rooms_occupied
                db.execute(
                    "INSERT INTO forecast_inventory(stay_date,room_type,total_rooms,occupied_rooms,available_rooms,occupancy_rate) VALUES(?,?,?,?,?,?)",
                    (day.isoformat(), room_type, info["stock"], rooms_occupied, info["stock"] - rooms_occupied, rooms_occupied / info["stock"]),
                )
            day += timedelta(days=1)

        month_start = period_start.replace(day=1)
        month_end = period_end.replace(day=1)
        month = month_start
        while month <= month_end:
            next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
            first_day = max(month, period_start)
            last_day = min(next_month - timedelta(days=1), period_end)
            available = sum(ROOMS[room_type]["stock"] for room_type in ROOMS) * ((last_day - first_day).days + 1)
            status_counts = monthly_status[month.isoformat()]
            db.execute(
                "INSERT INTO forecast_monthly(month,room_nights_available,room_nights_occupied,occupancy_rate,forecast_stays,cancellations,no_shows,room_revenue_cents,tax_revenue_cents) VALUES(?,?,?,?,?,?,?,?,?)",
                (month.isoformat(), available, monthly_occupancy[month.isoformat()], monthly_occupancy[month.isoformat()] / available,
                 status_counts["PREVISIONNELLE"], status_counts["ANNULEE_SIMULEE"], status_counts["NO_SHOW_SIMULE"],
                 monthly_revenue[month.isoformat()], monthly_taxes[month.isoformat()]),
            )
            month = next_month

        result = {
            "source_start": source_start.isoformat(), "source_end": source_end.isoformat(),
            "period_start": period_start.isoformat(), "period_end": period_end.isoformat(),
            "reservations": len(shifted), "forecast_stays": sum(r["status"] == "PREVISIONNELLE" for r in shifted),
            "cancellations": sum(r["status"] == "ANNULEE_SIMULEE" for r in shifted),
            "no_shows": sum(r["status"] == "NO_SHOW_SIMULE" for r in shifted),
            "tax_per_guest_night_cents": tax_per_guest_night_cents, "max_taxable_nights": max_taxable_nights,
        }
        db.execute(
            "INSERT INTO forecast_runs(id,source_start,source_end,period_start,period_end,reservations,tax_per_guest_night_cents,max_taxable_nights) VALUES(1,?,?,?,?,?,?,?)",
            (result["source_start"], result["source_end"], result["period_start"], result["period_end"], result["reservations"], tax_per_guest_night_cents, max_taxable_nights),
        )
        database.import_forecast_reservations(db)
        db.execute("INSERT INTO journal(level,operation,message) VALUES('INFO','RESERVATIONS_SCENARIO_GENEREES',?)", (f"{result['reservations']} séjours enregistrés au registre opérationnel du {result['period_start']} au {result['period_end']}, à partir de l’historique des 365 jours précédents.",))
        return result


def summary() -> dict:
    with database.connect() as db:
        run = db.execute("SELECT * FROM forecast_runs WHERE id=1").fetchone()
        if not run:
            return {"reservations": 0}
        reservations = db.execute(
            "SELECT status,COUNT(*) n FROM forecast_reservations GROUP BY status"
        ).fetchall()
        months = db.execute("SELECT * FROM forecast_monthly ORDER BY month").fetchall()
        categories = db.execute(
            "SELECT room_type,ROUND(AVG(occupancy_rate)*100,1) occupancy_percent,MAX(occupied_rooms) peak_occupied FROM forecast_inventory GROUP BY room_type ORDER BY room_type"
        ).fetchall()
        upcoming = db.execute(
            "SELECT public_id,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents,tax_amount_cents FROM forecast_reservations ORDER BY arrival,public_id LIMIT 30"
        ).fetchall()
        room_revenue = db.execute("SELECT COALESCE(SUM(room_revenue_cents),0) n FROM forecast_monthly").fetchone()["n"]
        tax_revenue = db.execute("SELECT COALESCE(SUM(tax_revenue_cents),0) n FROM forecast_monthly").fetchone()["n"]
    counts = {row["status"]: row["n"] for row in reservations}
    return {
        "reservations": run["reservations"], "source_start": run["source_start"], "source_end": run["source_end"],
        "period_start": run["period_start"], "period_end": run["period_end"],
        "forecast_stays": counts.get("PREVISIONNELLE", 0), "cancellations": counts.get("ANNULEE_SIMULEE", 0),
        "no_shows": counts.get("NO_SHOW_SIMULE", 0), "room_revenue_cents": room_revenue, "tax_revenue_cents": tax_revenue,
        "tax_per_guest_night_cents": run["tax_per_guest_night_cents"], "max_taxable_nights": run["max_taxable_nights"],
        "months": [database.row_dict(row) for row in months], "categories": [database.row_dict(row) for row in categories],
        "upcoming": [database.row_dict(row) for row in upcoming],
    }
