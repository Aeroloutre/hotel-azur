"""Single pricing path for the dashboard form and the email agent.

Amounts always come from the validated reference data and `pricing.calculate_quote`;
the AI never sets a price. PDFs are rebuilt from the stored quote on demand, so
nothing has to be written to disk (works on Vercel's read-only filesystem).
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from . import database
from .inventory import alternatives, check_availability, upgrade_option
from .pricing import calculate_quote

ROOM_TYPES = ("STANDARD", "SUPERIEURE", "SUITE_VUE_MER")


class QuoteError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def settings_map() -> dict[str, dict]:
    with database.connect() as db:
        return {r["key"]: {"value": r["value"], "source": r["source"]} for r in db.execute("SELECT key,value,source FROM settings")}


def _cents(value) -> int:
    return int(Decimal(str(value)) * 100)


def seasons_for(start: date, end: date, settings: dict) -> list[str]:
    calendar = json.loads(settings["season_calendar_json"]["value"])
    seasons = []
    for offset in range((end - start).days):
        night = start + timedelta(days=offset)
        found = [e["season"].upper() for e in calendar if date.fromisoformat(e["start"]) <= night <= date.fromisoformat(e["end"])]
        if len(found) != 1:
            raise QuoteError(f"Le calendrier des saisons ne couvre pas la nuit du {night.isoformat()}.", 409)
        seasons.append(found[0])
    return seasons


def price_stay(room_type: str, arrival: str, departure: str, rooms: int, adults: int, children: int, *,
               infants: int = 0, breakfast: bool = False, parking_spaces: int = 0, audience: str = "INDIVIDUEL",
               offer_choice: str = "", settings: dict | None = None, check_stock: bool = True) -> dict:
    """Availability + deterministic price for one category.

    Returns {"available": True, "pricing": {...}} or
    {"available": False, "unavailable_nights": [...], "alternatives": [...]}.
    """
    room_type = room_type.strip().upper()
    if room_type not in ROOM_TYPES:
        raise QuoteError("Catégorie de chambre inconnue.")
    try:
        start, end = date.fromisoformat(arrival), date.fromisoformat(departure)
    except ValueError as exc:
        raise QuoteError("Dates de séjour invalides.") from exc
    if end <= start:
        raise QuoteError("Le départ doit être postérieur à l’arrivée.")
    settings = settings or settings_map()
    with database.connect() as db:
        room = db.execute("SELECT max_guests FROM room_types WHERE code=? AND active=1", (room_type,)).fetchone()
    guests = adults + children
    if not room or guests < 1 or guests > int(room["max_guests"]) * rooms:
        raise QuoteError("Le nombre de voyageurs dépasse la capacité des chambres demandées.")
    if check_stock:
        availability = check_availability(room_type, start, end, rooms)
        if not availability["available"]:
            return {"available": False, "room_type": room_type, "unavailable_nights": [n["date"] for n in availability["unavailable_nights"]],
                    "alternatives": alternatives(room_type, start, end, rooms, guests)}
    if settings.get("rates_json", {}).get("source") != "VALIDEE" or settings.get("season_calendar_json", {}).get("source") != "VALIDEE":
        raise QuoteError("Valide les tarifs et le calendrier des saisons dans le référentiel avant de calculer un devis.", 409)
    try:
        rates = {k: int(v) for k, v in json.loads(settings["rates_json"]["value"])[room_type].items()}
        seasons = seasons_for(start, end, settings)
        breakfast_adult = breakfast_child = None
        if breakfast:
            if settings.get("breakfast_price_eur", {}).get("source") != "VALIDEE":
                raise QuoteError("Le prix du petit-déjeuner n’est pas validé dans le référentiel.", 409)
            breakfast_adult = _cents(settings["breakfast_price_eur"]["value"])
            breakfast_child = _cents(settings.get("breakfast_children_price_eur", settings["breakfast_price_eur"])["value"])
        tax_rate = max_taxable = None
        if settings.get("taxes_json", {}).get("source") == "VALIDEE":
            taxes = json.loads(settings["taxes_json"]["value"])
            if "per_person_per_night_eur" in taxes:
                tax_rate = _cents(taxes["per_person_per_night_eur"])
            if taxes.get("max_taxable_nights") not in (None, ""):
                max_taxable = int(taxes["max_taxable_nights"])
        parking_price = _cents(settings["parking_price_per_night_eur"]["value"]) if parking_spaces else None
        upgrade = upgrade_option(room_type, start, end, rooms, guests)
        choice = (offer_choice or "").upper()
        pricing = calculate_quote(arrival, departure, room_type, rooms, adults, children, rates, seasons,
                                  int(room["max_guests"]), breakfast_adult, tax_rate, max_taxable, audience.upper(),
                                  "" if choice == "AUTO" else choice, breakfast_child_cents_per_guest_morning=breakfast_child,
                                  upgrade_available=upgrade["available"], upgrade_room_type=upgrade["room_type"],
                                  parking_cents_per_vehicle_night=parking_price, parking_spaces=parking_spaces)
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        if isinstance(exc, QuoteError):
            raise
        raise QuoteError(f"Le devis ne peut pas être calculé : {exc}") from exc
    pricing["infants"] = infants
    pricing["baby_cot_fee_cents"] = 0 if infants else None
    pricing["seasons"] = sorted(set(seasons))
    return {"available": True, "room_type": room_type, "pricing": pricing}


def save_quote(pricing: dict, arrival: str, departure: str, client_name: str = "", client_email: str = "",
               request_id: int | None = None) -> tuple[str, bytes]:
    """Store an indicative quote and return (public_id, pdf_bytes)."""
    from .pdf import build_quote_pdf

    public_id = "AZ-" + date.today().strftime("%Y%m%d") + "-" + uuid4().hex[:6].upper()
    record = {"public_id": public_id, "client_name": client_name or "Client à confirmer", "client_email": client_email,
              "arrival": arrival, "departure": departure, "pricing": pricing}
    pdf = build_quote_pdf(record)
    total = pricing["total_cents"] if pricing.get("total_cents") is not None else pricing["total_cents_before_taxes"]
    with database.connect() as db:
        client_id = None
        if client_email:
            row = db.execute("SELECT id FROM clients WHERE email=? LIMIT 1", (client_email.lower(),)).fetchone()
            client_id = row["id"] if row else None
        if not client_id:
            client_id = db.execute("INSERT INTO clients(name,email) VALUES(?,?)",
                                   (client_name or "Client à confirmer", client_email.lower())).lastrowid
        db.execute("INSERT INTO quotes(public_id,request_id,client_id,arrival,departure,details_json,total_cents,status) "
                   "VALUES(?,?,?,?,?,?,?,'INDICATIF')",
                   (public_id, request_id, client_id, arrival, departure, json.dumps(pricing, ensure_ascii=False), total))
        database.log(db, "INFO", "DEVIS_CREE", f"Devis indicatif {public_id} généré.", request_id)
    return public_id, pdf


def quote_pdf(public_id: str) -> bytes | None:
    from .pdf import build_quote_pdf

    with database.connect() as db:
        row = db.execute("SELECT q.*,c.name client_name,c.email client_email FROM quotes q LEFT JOIN clients c ON c.id=q.client_id "
                         "WHERE q.public_id=?", (public_id,)).fetchone()
    if not row:
        return None
    legacy = Path(row["pdf_path"] or "")
    if row["pdf_path"] and legacy.is_file():  # comparison PDFs from the previous version
        return legacy.read_bytes()
    pricing = json.loads(row["details_json"])
    if "nightly" not in pricing:
        return None
    return build_quote_pdf({"public_id": row["public_id"], "client_name": row["client_name"] or "Client à confirmer",
                            "client_email": row["client_email"] or "", "arrival": row["arrival"],
                            "departure": row["departure"], "pricing": pricing})
