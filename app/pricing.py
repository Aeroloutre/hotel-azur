from __future__ import annotations

from datetime import date, timedelta
from typing import Mapping, Sequence


class PricingError(ValueError):
    pass


def calculate_quote(
    arrival: str,
    departure: str,
    room_type: str,
    rooms: int,
    adults: int,
    children: int,
    season_rates_cents: Mapping[str, int],
    seasons: Sequence[str],
    max_guests_per_room: int,
    breakfast_cents_per_guest_morning: int | None = None,
    tax_cents_per_guest_night: int | None = None,
    tax_max_nights: int | None = None,
    audience: str = "INDIVIDUEL",
    offer_choice: str | None = None,
    breakfast_child_cents_per_guest_morning: int | None = None,
    upgrade_available: bool = False,
    upgrade_room_type: str | None = None,
    parking_cents_per_vehicle_night: int | None = None,
    parking_spaces: int = 0,
) -> dict:
    """Deterministic indicative quote. Tax and availability are never invented."""
    try:
        start = date.fromisoformat(arrival)
        end = date.fromisoformat(departure)
    except ValueError as exc:
        raise PricingError("Dates de séjour invalides.") from exc
    nights = (end - start).days
    if nights < 1:
        raise PricingError("Le départ doit être postérieur à l’arrivée.")
    if rooms < 1 or adults < 0 or children < 0 or adults + children < 1:
        raise PricingError("Vérifie le nombre de chambres et de voyageurs.")
    if parking_spaces < 0 or (parking_spaces and parking_cents_per_vehicle_night is None):
        raise PricingError("Le tarif validé du parking est requis pour facturer une place.")
    if parking_cents_per_vehicle_night is not None and parking_cents_per_vehicle_night < 0:
        raise PricingError("Le tarif du parking est invalide.")
    if len(seasons) != nights:
        raise PricingError("Le calendrier tarifaire doit contenir une saison par nuit.")
    if any(s not in season_rates_cents or not isinstance(season_rates_cents[s], int) or season_rates_cents[s] < 0 for s in seasons):
        raise PricingError("Un tarif de nuit est manquant ou invalide.")

    guests = adults + children
    if max_guests_per_room < 1 or guests > max_guests_per_room * rooms:
        raise PricingError("Le nombre de voyageurs dépasse la capacité des chambres demandées.")
    room_nights = [season_rates_cents[s] * rooms for s in seasons]
    room_subtotal = sum(room_nights)
    individual = audience.upper() == "INDIVIDUEL"
    fourth_night_eligible = nights >= 4 and individual and all(s.upper() == "BASSE_SAISON" for s in seasons)
    upgrade_eligible = nights >= 4 and individual and upgrade_available and bool(upgrade_room_type)
    choice = (offer_choice or "").strip().upper()
    if choice not in {"", "AUTO", "NONE", "FOURTH_NIGHT", "UPGRADE"}:
        raise PricingError("L’avantage choisi n’est pas reconnu.")
    if choice in {"", "AUTO"}:
        choice = "UPGRADE" if upgrade_eligible else "FOURTH_NIGHT" if fourth_night_eligible else ""
    elif choice == "NONE":
        choice = ""
    if choice == "FOURTH_NIGHT" and not fourth_night_eligible:
        raise PricingError("La quatrième nuit offerte n’est pas applicable à ce séjour.")
    if choice == "UPGRADE" and not upgrade_eligible:
        raise PricingError("Aucune catégorie supérieure n’est disponible pour toute la durée ou la capacité demandée.")
    offer_choice_required = False
    fourth_night_discount = room_nights[3] if choice == "FOURTH_NIGHT" else 0

    breakfast_total = 0
    breakfast_adults_total = 0
    breakfast_children_total = 0
    if breakfast_cents_per_guest_morning is not None:
        child_rate = breakfast_cents_per_guest_morning if breakfast_child_cents_per_guest_morning is None else breakfast_child_cents_per_guest_morning
        if breakfast_cents_per_guest_morning < 0 or child_rate < 0:
            raise PricingError("Le tarif du petit-déjeuner est invalide.")
        breakfast_adults_total = breakfast_cents_per_guest_morning * adults * nights
        breakfast_children_total = child_rate * children * nights
        breakfast_total = breakfast_adults_total + breakfast_children_total
    parking_total = (parking_cents_per_vehicle_night or 0) * parking_spaces * nights
    tax_total = None
    taxable_nights = None
    if tax_cents_per_guest_night is not None:
        if tax_cents_per_guest_night < 0:
            raise PricingError("Le tarif de taxe configuré est invalide.")
        taxable_nights = min(nights, tax_max_nights) if tax_max_nights and tax_max_nights > 0 else nights
        tax_total = tax_cents_per_guest_night * adults * taxable_nights
    nightly = []
    for index, season in enumerate(seasons):
        discount = room_nights[index] if index == 3 and fourth_night_discount else 0
        adult_breakfast = (breakfast_cents_per_guest_morning or 0) * adults
        child_rate = breakfast_cents_per_guest_morning if breakfast_child_cents_per_guest_morning is None else breakfast_child_cents_per_guest_morning
        child_breakfast = (child_rate or 0) * children
        breakfast = adult_breakfast + child_breakfast
        nightly.append({
            "date": (start + timedelta(days=index)).isoformat(),
            "season": season,
            "room_rate_cents": season_rates_cents[season],
            "rooms": rooms,
            "room_amount_cents": room_nights[index] - discount,
            "discount_cents": discount,
            "breakfast_cents": breakfast,
            "breakfast_adults_cents": adult_breakfast,
            "breakfast_children_cents": child_breakfast,
        })

    if offer_choice_required:
        upgrade_status = "ARBITRAGE_HUMAIN_REQUIS_CHOIX_OFFRE_OU_SURCLASSEMENT"
    elif choice == "FOURTH_NIGHT":
        upgrade_status = "NON_CUMULABLE_AVEC_NUIT_OFFERTE"
    elif upgrade_eligible:
        upgrade_status = "VALIDATION_HUMAINE_REQUISE"
    elif nights >= 4 and not individual:
        upgrade_status = "NON_ELIGIBLE_CLIENTELE"
    else:
        upgrade_status = None
    return {
        "arrival": start.isoformat(),
        "departure": end.isoformat(),
        "nights": nights,
        "room_type": room_type,
        "rooms": rooms,
        "guests": guests,
        "adults": adults,
        "children": children,
        "room_subtotal_cents": room_subtotal,
        "discount_cents": fourth_night_discount,
        "breakfast_cents": breakfast_total,
        "breakfast_adults_cents": breakfast_adults_total,
        "breakfast_children_cents": breakfast_children_total,
        "breakfast_per_guest_morning_cents": breakfast_cents_per_guest_morning,
        "breakfast_child_per_guest_morning_cents": (breakfast_cents_per_guest_morning if breakfast_child_cents_per_guest_morning is None else breakfast_child_cents_per_guest_morning),
        "taxes_cents": tax_total,
        "tax_per_guest_night_cents": tax_cents_per_guest_night,
        "taxable_nights": taxable_nights,
        "taxable_adults": adults if tax_total is not None else None,
        "tax_exempt_children": children if tax_total is not None else None,
        "parking_spaces": parking_spaces,
        "parking_cents_per_vehicle_night": parking_cents_per_vehicle_night,
        "parking_cents": parking_total,
        "total_cents_before_taxes": room_subtotal - fourth_night_discount + breakfast_total + parking_total,
        "total_cents": None if tax_total is None else room_subtotal - fourth_night_discount + breakfast_total + parking_total + tax_total,
        "availability": "A_CONFIRMER_PAR_L_EQUIPE",
        "reservation_confirmed": False,
        "offer_applied": "FOURTH_NIGHT" if fourth_night_discount else None,
        "offer_choice": choice or None,
        "upgrade_available": upgrade_eligible,
        "upgrade_room_type": upgrade_room_type if choice == "UPGRADE" else None,
        "offer_choice_required": offer_choice_required,
        "offer_options": {
            "FOURTH_NIGHT": {
                "eligible": fourth_night_eligible,
                "discount_cents": room_nights[3] if fourth_night_eligible else 0,
                "total_cents_before_taxes": room_subtotal - (room_nights[3] if fourth_night_eligible else 0) + breakfast_total + parking_total,
            },
            "UPGRADE": {"eligible": upgrade_eligible, "requires_human_availability": upgrade_eligible,
                        "room_type": upgrade_room_type if upgrade_eligible else None},
        },
        "upgrade": upgrade_status,
        "nightly": nightly,
    }
