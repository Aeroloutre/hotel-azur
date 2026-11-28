"""Email agent: analyse → facts computed by code → natural reply → quality check.

1. analyse  (LLM, JSON)   what the client wants, stay details, every question asked;
2. facts    (code)        reference data, availability night by night, exact prices, quote PDF;
3. write    (LLM, text)   the reply, constrained to the facts;
4. check    (code)        no invented amount, no booking confirmation, no fake attachment —
                          otherwise one rewrite with the reasons, then flagged for a human.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from . import llm, prompts
from .config import ROOT
from .quoting import QuoteError, ROOM_TYPES, price_stay, save_quote, settings_map

ROOM_LABELS = {"STANDARD": "Standard", "SUPERIEURE": "Supérieure", "SUITE_VUE_MER": "Suite Vue Mer"}
CAPACITY = {"STANDARD": 2, "SUPERIEURE": 2, "SUITE_VUE_MER": 4}
DOCUMENTS = ROOT / "app" / "documents"


@dataclass
class EmailInput:
    subject: str
    body: str
    sender_name: str = ""
    sender_email: str = ""
    history: list[dict] = field(default_factory=list)


@dataclass
class Draft:
    analysis: dict
    reply: str = ""
    attachments: list[tuple[str, bytes]] = field(default_factory=list)
    quote_id: str | None = None
    issues: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    skip: bool = False  # not a hotel email: no draft


# --------------------------------------------------------------------------- helpers

def euros(cents: int | None) -> str | None:
    if cents is None:
        return None
    value = f"{cents / 100:,.2f}".replace(",", " ").replace(".", ",")
    return value.removesuffix(",00") + " €"


def _int(value) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _json(value) -> object:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


# --------------------------------------------------------------------------- 1. analyse

def analyse(email: EmailInput, today: date) -> tuple[dict, str]:
    history = "\n\n".join(f"[{m['from']}] {m['text']}" for m in email.history) or "(aucun)"
    messages = [
        {"role": "system", "content": prompts.ANALYZER.format(today=today.isoformat())},
        {"role": "user", "content": f"Historique :\n{history}\n\nObjet : {email.subject}\nDe : {email.sender_name} <{email.sender_email}>\n\n{email.body}"},
    ]
    data, used = llm.chat_json(messages, purpose="analyzer")
    data.setdefault("is_hotel_related", True)
    data["language"] = str(data.get("language") or "fr")[:5].lower()
    data["intent"] = str(data.get("intent") or "AUTRE").upper()
    data["priority"] = str(data.get("priority") or "NORMALE").upper()
    for key in ("questions", "special_requests", "missing", "children_ages"):
        if not isinstance(data.get(key), list):
            data[key] = []
    if data.get("room_type") not in ROOM_TYPES:
        data["room_type"] = None
    for key in ("other_date_options", "room_types_considered"):
        if not isinstance(data.get(key), list):
            data[key] = []
    return data, used


# --------------------------------------------------------------------------- 2. facts

def hotel_reference(settings: dict) -> dict:
    """The hotel's validated reference data, money pre-formatted for the writer."""
    value = lambda key, default=None: _json(settings.get(key, {}).get("value", default)) if key in settings else default
    rates = value("rates_json", {}) or {}
    taxes = value("taxes_json", {}) or {}
    calendar = value("season_calendar_json", []) or []
    today = date.today().isoformat()
    return {
        "nom": value("hotel_name", "Hôtel Azur"), "lieu": value("location"), "etoiles": value("star_rating"),
        "chambres": {ROOM_LABELS[c]: {"capacite_max": CAPACITY[c],
                                      "prix_nuit_basse_saison": euros(rates.get(c, {}).get("BASSE_SAISON")),
                                      "prix_nuit_haute_saison": euros(rates.get(c, {}).get("HAUTE_SAISON"))} for c in ROOM_TYPES},
        "haute_saison_a_venir": [f"{p['start']} → {p['end']}" for p in calendar if p.get("season") == "HAUTE_SAISON" and p["end"] >= today][:6],
        "petit_dejeuner": {"adulte": euros(int(float(value("breakfast_price_eur", 0)) * 100)),
                           "enfant": euros(int(float(value("breakfast_children_price_eur", 0)) * 100))},
        "parking_par_nuit": euros(int(float(value("parking_price_per_night_eur", 0)) * 100)),
        "taxe_de_sejour": {"par_adulte_et_par_nuit": euros(int(float(taxes.get("per_person_per_night_eur", 0)) * 100)),
                           "nuits_taxees_max": taxes.get("max_taxable_nights"), "enfants_exoneres": taxes.get("children_exempt")},
        "offres": {"quatrieme_nuit_offerte": "séjour individuel d'au moins 4 nuits entièrement en basse saison : la 4e nuit est offerte",
                   "surclassement": "dès 4 nuits, selon disponibilité et validation de l'équipe",
                   "regle": "les deux avantages ne sont pas cumulables"},
        "annulation_chambres": value("reservation_cancellation_json"),
        "informations": value("hotel_facts_json"),
        "restaurant": {"horaires": value("restaurant_hours_json"), "prix": value("restaurant_prices_json")},
        "spa_tarifs": value("spa_prices_json"),
    }


def _pricing_summary(result: dict, analysis: dict, rooms: int) -> dict:
    p = result["pricing"]
    summary = {
        "categorie": ROOM_LABELS[result["room_type"]], "chambres": rooms, "nuits": p.get("nights"),
        "arrivee": p.get("arrival"), "depart": p.get("departure"),
        "voyageurs": {"adultes": p.get("adults"), "enfants": p.get("children"), "bebes": analysis.get("infants") or 0},
        "saisons": ["haute saison" if s == "HAUTE_SAISON" else "basse saison" for s in p.get("seasons", [])],
        "hebergement": euros(p.get("room_subtotal_cents")),
        "petit_dejeuner": euros(p.get("breakfast_cents")) if p.get("breakfast_cents") else None,
        "parking": euros(p.get("parking_cents")) if p.get("parking_cents") else None,
        "taxe_de_sejour": euros(p.get("taxes_cents")),
        "remise_quatrieme_nuit": euros(p.get("discount_cents")) if p.get("discount_cents") else None,
        "total": euros(p.get("total_cents") if p.get("total_cents") is not None else p.get("total_cents_before_taxes")),
        "lit_bebe": "gratuit, sur demande" if analysis.get("infants") else None,
    }
    return {k: v for k, v in summary.items() if v is not None}


def _price(category: str, arrival: str, departure: str, analysis: dict, audience: str) -> tuple[dict, int]:
    adults, children = _int(analysis.get("adults")) or 0, _int(analysis.get("children")) or 0
    # The client's room count if given, but never fewer rooms than the party needs in this category.
    rooms = max(_int(analysis.get("rooms")) or 1, math.ceil((adults + children) / CAPACITY[category]))
    kwargs = dict(infants=_int(analysis.get("infants")) or 0, breakfast=analysis.get("breakfast") is True,
                  parking_spaces=_int(analysis.get("parking_spaces")) or 0, audience=audience)
    result = price_stay(category, arrival, departure, rooms, adults, children, offer_choice="NONE", **kwargs)
    if not result["available"]:
        return result, rooms
    options = result["pricing"].get("offer_options", {})
    fourth = options.get("FOURTH_NIGHT", {}).get("eligible")
    upgrade = options.get("UPGRADE", {}).get("eligible")
    wanted = analysis.get("offer_requested")
    choice = wanted if wanted in ("FOURTH_NIGHT", "UPGRADE") and options.get(wanted, {}).get("eligible") else \
        "FOURTH_NIGHT" if fourth and not upgrade else "NONE"
    if choice != "NONE":
        result = price_stay(category, arrival, departure, rooms, adults, children, offer_choice=choice, **kwargs)
    result["both_offers"] = bool(fourth and upgrade and choice == "NONE")
    result["upgrade_room"] = ROOM_LABELS.get(options.get("UPGRADE", {}).get("room_type") or "", None)
    result["fourth_discount"] = options.get("FOURTH_NIGHT", {}).get("discount_cents")
    return result, rooms


def _periods(analysis: dict, today: date) -> tuple[list[tuple[str, str]], str | None]:
    """The stay dates to check: the main one plus the alternatives the client hesitates between."""
    candidates = [{"arrival": analysis.get("arrival"), "departure": analysis.get("departure")}]
    candidates += [o for o in analysis.get("other_date_options") or [] if isinstance(o, dict)]
    periods, problem = [], None
    for item in candidates:
        start, end = _date(item.get("arrival")), _date(item.get("departure"))
        if not start or not end:
            continue
        if end <= start:
            problem = "une date de départ est antérieure ou égale à l'arrivée : demander une précision"
        elif start < today:
            problem = "des dates demandées sont passées : demander une précision"
        elif (start.isoformat(), end.isoformat()) not in periods:
            periods.append((start.isoformat(), end.isoformat()))
    return periods[:3], problem


def stay_check(analysis: dict, today: date) -> tuple[dict | None, list[dict]]:
    """Availability and exact prices for each requested period × category. Returns (facts, quotes_to_attach)."""
    periods, problem = _periods(analysis, today)
    if not periods:
        return ({"probleme": problem} if problem else None), []
    facts: dict = {"probleme": problem} if problem else {}
    adults = _int(analysis.get("adults"))
    if not adults:
        facts["a_preciser"] = "nombre d'adultes (et d'enfants) pour vérifier les disponibilités et chiffrer"
        return facts, []
    rooms_requested = _int(analysis.get("rooms")) or 0
    if rooms_requested >= 10:
        facts["groupe"] = "groupe de 10 chambres ou plus : l'équipe prépare une proposition sur mesure (pas de devis automatique)"
        analysis["needs_human"] = True
        return facts, []
    audience = "GROUPE" if analysis.get("group_or_event") else "INDIVIDUEL"
    guests = adults + (_int(analysis.get("children")) or 0)
    considered = [c for c in analysis.get("room_types_considered") or [] if c in ROOM_TYPES]
    categories = [analysis["room_type"]] if analysis.get("room_type") else considered or \
        [c for c in ROOM_TYPES if guests <= CAPACITY[c] * max(1, rooms_requested or 9)]
    options, quotes = [], []
    for arrival, departure in periods:
        for category in categories:
            label = {"categorie": ROOM_LABELS[category], "arrivee": arrival, "depart": departure}
            try:
                result, rooms = _price(category, arrival, departure, analysis, audience)
            except QuoteError as exc:
                options.append({**label, "impossible": str(exc)})
                continue
            if not result["available"]:
                options.append({**label, "disponible": False, "nuits_completes": result["unavailable_nights"],
                                "alternatives": [{"categorie": a["room_label"], "arrivee": a["arrival"], "depart": a["departure"]}
                                                 for a in result["alternatives"]]})
                continue
            option = {"disponible": True, **_pricing_summary(result, analysis, rooms)}
            if result["both_offers"]:
                p = result["pricing"]
                total = p["total_cents"] if p.get("total_cents") is not None else p["total_cents_before_taxes"]
                option["total_sans_avantage"] = option.pop("total")
                option["offer_choice_for_client"] = {
                    "quatrieme_nuit_offerte": {"total": euros(total - result["fourth_discount"]), "economie": euros(result["fourth_discount"])},
                    "surclassement": {"categorie": result["upgrade_room"], "total": euros(total),
                                      "condition": "selon disponibilité confirmée par l'équipe"},
                    "regle": "au choix du client, non cumulables"}
            options.append(option)
            if len(categories) == 1 and (analysis.get("room_type") or considered):
                quotes.append({"result": result, "rooms": rooms, "arrival": arrival, "departure": departure, "option": option})
    facts["options"] = options
    if audience == "GROUPE":
        facts["groupe"] = "tarif groupe : pas d'offre « 4e nuit offerte » (réservée aux séjours individuels)"
    if analysis.get("accessibility_need"):
        facts["accessibilite"] = "chambre accessible à confirmer par l'équipe avant toute proposition ferme"
        analysis["needs_human"] = True
    return facts, quotes


def build_facts(analysis: dict, today: date, settings: dict | None = None) -> tuple[dict, list[dict], list[tuple[str, bytes]]]:
    settings = settings or settings_map()
    facts: dict = {"date_du_jour": today.isoformat(), "hotel": hotel_reference(settings)}
    check, quotes = stay_check(analysis, today)
    if check is not None:
        facts["stay_check"] = check
    if analysis.get("missing"):
        facts["missing"] = analysis["missing"]
    attachments: list[tuple[str, bytes]] = []
    english = analysis.get("language") != "fr"
    for wanted, base in (("wants_spa_menu", "Hotel_Azur_Carte_Spa"), ("wants_restaurant_menu", "Hotel_Azur_Carte_Restaurant")):
        if analysis.get(wanted):
            path = DOCUMENTS / f"{base}{'_EN' if english else ''}.pdf"
            if path.is_file():
                attachments.append((path.name, path.read_bytes()))
    return facts, quotes, attachments


# --------------------------------------------------------------------------- 3. write

def write(email: EmailInput, analysis: dict, facts: dict, attachment_names: list[str], hotel_name: str, location: str,
          feedback: list[str] | None = None, previous: str = "") -> tuple[str, str]:
    public_analysis = {k: v for k, v in analysis.items() if k not in ("models", "summary")}
    history = "\n\n".join(f"[{'Hôtel' if m['from'] == 'hotel' else 'Client'} · {m.get('date', '')}]\n{m['text']}" for m in email.history) or "(premier message)"
    messages = [
        {"role": "system", "content": prompts.WRITER.format(hotel_name=hotel_name, location=location, language=analysis.get("language", "fr"))},
        {"role": "user", "content": prompts.WRITER_USER.format(
            facts=json.dumps({**facts, "attachments": attachment_names}, ensure_ascii=False, separators=(",", ":")),
            history=history, subject=email.subject, sender=email.sender_name or email.sender_email, body=email.body,
            analysis=json.dumps(public_analysis, ensure_ascii=False))},
    ]
    if feedback:
        messages += [{"role": "assistant", "content": previous},
                     {"role": "user", "content": prompts.REVISION.format(issues="\n".join(f"- {i}" for i in feedback))}]
    # A saturated free model can hang: give up after 45 s and let the next provider answer.
    text, used = llm.chat(messages, purpose="writer", temperature=0.6, timeout=45)
    return clean_reply(text), used


def clean_reply(text: str) -> str:
    text = re.sub(r"^\s*(objet|subject)\s*:.*\n+", "", text.strip(), flags=re.I)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# --------------------------------------------------------------------------- 4. check

_AMOUNT = re.compile(r"(\d{1,3}(?:[   .]\d{3})+|\d+)(?:[,.](\d{1,2}))?\s?(?:€|eur\b|euros?\b)", re.I)
_NUMBER = re.compile(r"\d{1,3}(?:[   ]\d{3})+(?:,\d{1,2})?|\d+(?:[,.]\d{1,2})?")
_CONFIRMATION = re.compile(
    r"(r[ée]servation|chambre|s[ée]jour)\s+(est\s+|a [ée]t[ée]\s+)?(bien\s+)?(confirm[ée]e?|bloqu[ée]e?|garantie?)\b"
    r"|nous avons (bien\s+)?(r[ée]serv[ée]|bloqu[ée])"
    r"|(booking|reservation|room)\s+(is|has been)\s+(now\s+)?(confirmed|secured|blocked|guaranteed)"
    r"|we have (reserved|booked|blocked|secured)", re.I)
_ATTACHMENT = re.compile(r"ci-joint|ci-jointe|en pi[èe]ce jointe|joint à (ce|cet)|attached|enclosed|adjunt|anbei|in allegato|en annexe", re.I)
_STOCK_PHRASES = re.compile(r"n['’]h[ée]sitez pas|(nous restons|je reste|restant)\s+à votre (enti[èe]re )?(disposition|[ée]coute)"
                            r"|(do not|don['’]t) hesitate|remain at your (full )?disposal", re.I)
_PLACEHOLDER = re.compile(r"\[[^\]\n]{2,40}\]|\bX{3,}\b|<[A-Z_ ]{3,}>")


def _norm_amount(integer: str, decimals: str | None = None) -> float:
    return round(float(re.sub(r"[   .]", "", integer) + "." + (decimals or "0")), 2)


def allowed_amounts(*texts: str) -> set[float]:
    found = set()
    for text in texts:
        for match in _NUMBER.findall(text):
            whole, _, dec = match.replace(".", ",").partition(",")
            found.add(_norm_amount(whole, dec or None))
    return found


def check(reply: str, facts: dict, attachment_names: list[str], email: EmailInput) -> list[str]:
    issues = []
    if len(reply) < 40:
        issues.append("La réponse est vide ou trop courte.")
    allowed = allowed_amounts(json.dumps(facts, ensure_ascii=False), email.body, " ".join(m["text"] for m in email.history))
    invented = sorted({m.group(0).strip() for m in _AMOUNT.finditer(reply) if _norm_amount(m.group(1), m.group(2)) not in allowed})
    if invented:
        issues.append("Montants absents des FAITS (interdit d'en inventer ou d'en calculer) : " + ", ".join(invented))
    if _CONFIRMATION.search(reply):
        issues.append("La réponse semble confirmer une réservation ou bloquer une chambre : c'est interdit, un devis reste indicatif.")
    if not attachment_names and _ATTACHMENT.search(reply):
        issues.append("La réponse annonce une pièce jointe alors qu'aucune n'est jointe.")
    if _PLACEHOLDER.search(reply):
        issues.append("La réponse contient un champ à compléter entre crochets ou un espace réservé.")
    stock = _STOCK_PHRASES.search(reply)
    if stock:
        issues.append(f"{STYLE} formule toute faite à remplacer par une phrase naturelle et propre à ce client : « {stock.group(0)} ».")
    return issues


STYLE = "Style :"


# --------------------------------------------------------------------------- orchestration

def prepare(email: EmailInput, today: date | None = None, request_id: int | None = None, persist: bool = True) -> Draft:
    """Full pipeline for one email. `persist=False` computes everything without saving a quote (evaluation)."""
    today = today or date.today()
    analysis, analyzer_model = analyse(email, today)
    analysis["models"] = {"analyzer": analyzer_model}
    draft = Draft(analysis=analysis)
    if not analysis.get("is_hotel_related", True):
        draft.skip = True
        return draft
    settings = settings_map()
    facts, quotes, attachments = build_facts(analysis, today, settings)
    for position, quote in enumerate(quotes):
        if persist:
            public_id, pdf = save_quote(quote["result"]["pricing"], quote["arrival"], quote["departure"],
                                        analysis.get("client_name") or email.sender_name, email.sender_email, request_id)
            draft.quote_id = draft.quote_id or public_id
        else:
            public_id, pdf = f"AZ-APERCU-{position + 1}", b""
        attachments.insert(position, (f"Devis_{public_id}.pdf", pdf))
        quote["option"]["devis_joint"] = f"Devis_{public_id}.pdf"
    names = [name for name, _ in attachments]
    hotel_name = facts["hotel"]["nom"] or "Hôtel Azur"
    location = facts["hotel"]["lieu"] or ""
    reply, writer_model = write(email, analysis, facts, names, hotel_name, location)
    issues = check(reply, facts, names, email)
    if issues:
        reply, writer_model = write(email, analysis, facts, names, hotel_name, location, feedback=issues, previous=reply)
        # After one rewrite, style remarks no longer block: only reliability issues go to the human.
        issues = [i for i in check(reply, facts, names, email) if not i.startswith(STYLE)]
    analysis["models"]["writer"] = writer_model
    draft.reply, draft.attachments, draft.issues, draft.facts = reply, attachments, issues, facts
    return draft


def answer_reception_question(question: str, context: str) -> str:
    text, _ = llm.chat([{"role": "system", "content": prompts.ASSISTANT},
                        {"role": "user", "content": f"Contexte :\n{context}\n\nQuestion : {question}"}], purpose="writer", temperature=0.2)
    return text


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or "").casefold())
    return "".join(c for c in text if not unicodedata.combining(c))
