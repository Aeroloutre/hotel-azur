"""Email agent: analyse → facts computed by code → natural reply → quality check.

1. analyse  (LLM, JSON)   what the client wants, stay details, every question asked;
2. facts    (code)        reference data, availability night by night, exact prices, quote PDF;
3. write    (LLM, text)   the reply, constrained to the facts;
4. check    (code)        structured question coverage, fact references, dates, amounts,
                          commercial rules and attachments — one rewrite, then human review.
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
    for key in ("questions", "special_requests", "missing"):
        if not isinstance(data.get(key), list):
            data[key] = []
    questions = []
    for item in data["questions"]:
        question = item.get("question", item.get("text", "")) if isinstance(item, dict) else item
        if isinstance(question, str) and question.strip():
            questions.append(question.strip())
    data["questions"] = questions[:20]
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
        "surclassement_possible": result.get("upgrade_room") if p.get("upgrade_available") else None,
        "offre_appliquee": p.get("offer_choice"),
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
    # Prefer the upgrade when its inventory is available, preserving room revenue;
    # otherwise AUTO applies the fourth-night offer when the stay is eligible.
    result = price_stay(category, arrival, departure, rooms, adults, children, offer_choice="AUTO", **kwargs)
    if not result["available"]:
        return result, rooms
    options = result["pricing"].get("offer_options", {})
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
    if not analysis.get("wants_room_quote"):  # quotes only when the client asks about rooms
        return None, []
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
            options.append(option)
            if len(quotes) < 3:  # rooms asked → a quote PDF for each priced option (3 at most)
                quotes.append({"result": result, "rooms": rooms, "arrival": arrival, "departure": departure, "option": option})
    facts["options"] = options
    if audience == "GROUPE":
        facts["groupe"] = "tarif groupe : pas d'offre « 4e nuit offerte » (réservée aux séjours individuels)"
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
    for mention, base in (("mentions_spa", "Hotel_Azur_Carte_Spa"), ("mentions_restaurant", "Hotel_Azur_Carte_Restaurant")):
        if analysis.get(mention):
            path = DOCUMENTS / f"{base}{'_EN' if english else ''}.pdf"
            if path.is_file():
                attachments.append((path.name, path.read_bytes()))
    if room_choice_unclear(analysis):
        facts["choix_chambre"] = "Catégorie pas claire : joindre le détail des chambres et demander laquelle le client souhaite."
        path = DOCUMENTS / ROOMS_PDF
        if path.is_file():
            attachments.append((path.name, path.read_bytes()))
    return facts, quotes, attachments


ROOMS_PDF = "Hotel_Azur_Categories_Chambres.pdf"


def room_choice_unclear(analysis: dict) -> bool:
    """The client wants a room but has not picked one single category."""
    return bool(analysis.get("wants_room_quote")) and not analysis.get("room_type")


# --------------------------------------------------------------------------- 3. write

def write(email: EmailInput, analysis: dict, facts: dict, attachment_names: list[str], hotel_name: str, location: str,
          feedback: list[str] | None = None, previous: str = "") -> tuple[str, str, dict]:
    public_analysis = {k: v for k, v in analysis.items() if k not in ("models", "summary")}
    history = "\n\n".join(f"[{'Hôtel' if m['from'] == 'hotel' else 'Client'} · {m.get('date', '')}]\n{m['text']}" for m in email.history) or "(premier message)"
    messages = [
        {"role": "system", "content": prompts.WRITER.format(hotel_name=hotel_name, location=location, language=analysis.get("language", "fr"))},
        {"role": "user", "content": prompts.WRITER_USER.format(
            facts=json.dumps(_writer_facts(facts, attachment_names), ensure_ascii=False, separators=(",", ":")),
            history=history, subject=email.subject, sender=email.sender_name or email.sender_email, body=email.body,
            analysis=json.dumps(public_analysis, ensure_ascii=False))},
    ]
    if feedback:
        messages += [{"role": "assistant", "content": previous},
                     {"role": "user", "content": prompts.REVISION.format(issues="\n".join(f"- {i}" for i in feedback))}]
    # A saturated free model can hang: give up after 45 s and let the next provider answer.
    text, used = llm.chat(messages, purpose="writer", json_mode=True, temperature=0.6, timeout=45)
    try:
        envelope = llm.parse_json(text)
    except (llm.LLMUnavailable, ValueError, TypeError):
        fallback = "" if text.lstrip().startswith("{") else clean_reply(text, analysis.get("language", "fr"))
        return fallback, used, {"structured": False, "question_coverage": [], "fact_claims": []}
    reply = envelope.get("reply")
    if not isinstance(reply, str):
        return clean_reply(text, analysis.get("language", "fr")), used, {"structured": False, "question_coverage": [], "fact_claims": []}
    return clean_reply(reply, analysis.get("language", "fr")), used, {
        "structured": True,
        "question_coverage": envelope.get("question_coverage"),
        "fact_claims": envelope.get("fact_claims"),
    }


_PRIVATE_DETAIL_KEYS = re.compile(r"prix|tarif|amount|montant|total|taxe|cents?|remise|discount|devis_joint|attachment|nom_fichier|season|saison", re.I)
_SEASON_LEAK = re.compile(r"\b(?:basse|haute)\s+saison\b|\b(?:low|high)\s+season\b", re.I)


def _writer_facts(facts: dict, attachment_names: list[str]) -> dict:
    """Keep useful qualitative facts while withholding prices and file names from the writer."""
    def safe(value):
        if isinstance(value, dict):
            return {str(k): clean for k, v in value.items()
                    if not _PRIVATE_DETAIL_KEYS.search(str(k)) and (clean := safe(v)) is not None}
        if isinstance(value, list):
            return [clean for v in value if (clean := safe(v)) is not None]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return None
        if isinstance(value, str) and (re.search(r"\d", value) or _SEASON_LEAK.search(value)):
            return None
        return value

    cleaned = safe(facts) or {}
    # Reintroduce only eligible, qualitative offer information. The price breakdown
    # stays in the attached quote; the writer still needs to know which offer applies.
    offer_options = []
    for option in (facts.get("stay_check") or {}).get("options", []):
        if not isinstance(option, dict) or not option.get("disponible"):
            continue
        offers = []
        if option.get("offre_appliquee") == "FOURTH_NIGHT":
            offers.append("quatrième nuit offerte pour un séjour individuel admissible")
        upgrade = option.get("surclassement_possible") if option.get("offre_appliquee") == "UPGRADE" else None
        if upgrade:
            offers.append(f"surclassement proposé vers {upgrade}, sous réserve de confirmation finale par l'équipe")
        offer_options.append({"categorie": option.get("categorie"), "offres_applicables": offers})
    if offer_options:
        cleaned["options_et_offres"] = offer_options
    descriptions = []
    for name in attachment_names:
        lowered = name.casefold()
        if lowered.startswith("devis_"):
            label = "devis indicatif"
        elif "restaurant" in lowered:
            label = "carte du restaurant"
        elif "spa" in lowered:
            label = "carte du spa"
        elif "chambres" in lowered:
            label = "descriptif des chambres"
        else:
            label = "document d'information"
        if label not in descriptions:
            descriptions.append(label)
    cleaned["documents_joints"] = descriptions
    return cleaned


def clean_reply(text: str, language: str = "fr") -> str:
    text = re.sub(r"^\s*(objet|subject)\s*:.*\n+", "", text.strip(), flags=re.I)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if str(language).lower().startswith("fr"):
        text = _format_french_dates(text)
    return text


_FRENCH_MONTH_NAMES = ("Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre")


def _format_french_dates(text: str) -> str:
    def full(day: str, month: int, year: str) -> str:
        if not 1 <= month <= 12:
            return f"{day} {month} {year}"
        return f"{int(day)} {_FRENCH_MONTH_NAMES[month - 1]} {year}"

    text = _ISO_DATE.sub(lambda m: full(m.group(3), int(m.group(2)), m.group(1)), text)
    text = _NUMERIC_DATE.sub(lambda m: full(m.group(1), int(m.group(2)), m.group(3)), text)
    month_numbers = {name: number for number, names in enumerate((
        ("janvier", "janv"), ("février", "fevrier", "fevr"), ("mars",), ("avril", "avr"), ("mai",),
        ("juin",), ("juillet", "juil"), ("août", "aout"), ("septembre", "sept"), ("octobre", "oct"),
        ("novembre", "nov"), ("décembre", "decembre", "déc")), 1) for name in names}
    month_pattern = "|".join(sorted((re.escape(name) for name in month_numbers), key=len, reverse=True))
    range_pattern = re.compile(rf"\b(\d{{1,2}})(?:er)?\s+au\s+(\d{{1,2}})(?:er)?\s+({month_pattern})\s+(20\d{{2}})\b", re.I)
    text = range_pattern.sub(lambda m: f"{full(m.group(1), month_numbers[m.group(3).casefold()], m.group(4))} au {full(m.group(2), month_numbers[m.group(3).casefold()], m.group(4))}", text)
    text = re.sub(rf"\b(\d{{1,2}})(?:er)?\s+({month_pattern})\s+(20\d{{2}})\b",
                  lambda m: full(m.group(1), month_numbers[m.group(2).casefold()], m.group(3)), text, flags=re.I)
    return text


# --------------------------------------------------------------------------- 4. check

_AMOUNT = re.compile(r"(\d{1,3}(?:[   .]\d{3})+|\d+)(?:[,.](\d{1,2}))?\s?(?:€|eur\b|euros?\b)", re.I)
_NUMBER = re.compile(r"\d{1,3}(?:[   ]\d{3})+(?:,\d{1,2})?|\d+(?:[,.]\d{1,2})?")
_CURRENCY = re.compile(r"(?:€|\bEUR\b|\beuros?\b|\bdollars?\b)", re.I)
_CONFIRMATION = re.compile(
    r"(r[ée]servation|chambre|s[ée]jour)\s+(est\s+|a [ée]t[ée]\s+)?(bien\s+)?(confirm[ée]e?|bloqu[ée]e?|garantie?)\b"
    r"|nous avons (bien\s+)?(r[ée]serv[ée]|bloqu[ée])"
    r"|(booking|reservation|room)\s+(is|has been)\s+(now\s+)?(confirmed|secured|blocked|guaranteed)"
    r"|we have (reserved|booked|blocked|secured)", re.I)
_ATTACHMENT = re.compile(r"ci-joint|ci-jointe|en pi[èe]ce jointe|joint à (ce|cet)|attached|enclosed|adjunt|anbei|in allegato|en annexe", re.I)
_PLACEHOLDER = re.compile(r"\[[^\]\n]{2,40}\]|\bX{3,}\b|<[A-Z_ ]{3,}>")
_FOURTH_NIGHT = re.compile(r"(?:quatri[eè]me|4e|4th).{0,40}(?:offert|gratuit|free|complimentary)|(?:offert|gratuit|free|complimentary).{0,25}(?:quatri[eè]me|4e|4th)", re.I)
_UPGRADE_PROMISE = re.compile(r"(?:surclassement|upgrade)\s+(?:est\s+|has been\s+|is\s+)?(?:garanti|confirm[ée]|accord[ée]|r[ée]serv[ée]|guaranteed|confirmed|secured)", re.I)
_SCARCITY = re.compile(r"(?:derni[eè]res? chambres?|plus que\s+\d+\s+chambres?|disponibilit[ée]s? tr[eè]s limit[ée]e?s?|places? restantes?|last (?:few )?rooms?|only \d+ rooms? left|limited availability|selling out)", re.I)
_MONTHS = {"janvier": 1, "janv": 1, "january": 1, "jan": 1, "fevrier": 2, "fevr": 2, "february": 2, "feb": 2,
           "mars": 3, "march": 3, "mar": 3, "avril": 4, "avr": 4, "april": 4, "apr": 4, "mai": 5, "may": 5,
           "juin": 6, "june": 6, "jun": 6, "juillet": 7, "juil": 7, "july": 7, "jul": 7,
           "aout": 8, "august": 8, "aug": 8, "septembre": 9, "sept": 9, "september": 9, "octobre": 10,
           "oct": 10, "october": 10, "novembre": 11, "nov": 11, "november": 11, "decembre": 12,
           "dec": 12, "december": 12}
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO_DATE = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b")
_NUMERIC_DATE = re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](20\d{2})\b")
_TEXT_DATE = re.compile(rf"\b(\d{{1,2}})(?:er)?\s+({_MONTH_PATTERN})\s+(20\d{{2}})?\b", re.I)
_TEXT_RANGE = re.compile(rf"\b(\d{{1,2}})(?:er)?\s+(?:au|to|[-–])\s*(\d{{1,2}})(?:er)?\s+({_MONTH_PATTERN})\s+(20\d{{2}})?\b", re.I)
_TEXT_RANGE_MONTH_FIRST = re.compile(rf"\b({_MONTH_PATTERN})\s+(\d{{1,2}})(?:\s*(?:au|to|[-–])\s*(\d{{1,2}}))?(?:,?\s+(20\d{{2}}))?\b", re.I)
_TIME_CLAIM = re.compile(r"\b(\d{1,2})[:h](\d{2})(?!\s*(?:a\.?m\.?|p\.?m\.?))\b")
_TIME_12H_CLAIM = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b")
_QUANTITY_CLAIM = re.compile(r"\b(\d{1,4}(?:[,.]\d+)?)\s*(adultes?|adults?|enfants?|children?|personnes?|people|guests?|chambres?|rooms?|nuits?|nights?|ans?|years?|heures?|hours?|h|m2|places?|stars?|etoiles?|bebes?|babies)\b")


def _allowed_reply_numbers(*texts: str) -> set[float]:
    """Numbers may appear only when they are dates, times or quantities supplied by the client."""
    contextual = []
    for text in texts:
        contextual.extend(match.group(0) for pattern in
                          (_ISO_DATE, _NUMERIC_DATE, _TEXT_RANGE, _TEXT_DATE, _TEXT_RANGE_MONTH_FIRST,
                           _TIME_CLAIM, _TIME_12H_CLAIM, _QUANTITY_CLAIM)
                          for match in pattern.finditer(normalise(text)))
    return {_norm_amount(token) for value in contextual for token in _NUMBER.findall(value)}


def _norm_amount(integer: str, decimals: str | None = None) -> float:
    return round(float(re.sub(r"[   .]", "", integer) + "." + (decimals or "0")), 2)


def allowed_amounts(*texts: str) -> set[float]:
    found = set()
    for text in texts:
        for match in _AMOUNT.finditer(text):
            found.add(_norm_amount(match.group(1), match.group(2)))
    return found


def _date_mentions(text: str) -> set[tuple[int, int, int | None]]:
    normalized = normalise(text)
    found: set[tuple[int, int, int | None]] = set()
    for year, month, day in _ISO_DATE.findall(normalized):
        found.add((int(month), int(day), int(year)))
    for day, month, year in _NUMERIC_DATE.findall(normalized):
        found.add((int(month), int(day), int(year)))
    for first, last, month, year in _TEXT_RANGE.findall(normalized):
        month_number = _MONTHS[month]
        found.add((month_number, int(first), int(year) if year else None))
        found.add((month_number, int(last), int(year) if year else None))
    for day, month, year in _TEXT_DATE.findall(normalized):
        found.add((_MONTHS[month], int(day), int(year) if year else None))
    for month, first, last, year in _TEXT_RANGE_MONTH_FIRST.findall(normalized):
        month_number = _MONTHS[month]
        found.add((month_number, int(first), int(year) if year else None))
        if last:
            found.add((month_number, int(last), int(year) if year else None))
    return found


def _time_mentions(text: str) -> set[int]:
    normalized = normalise(text)
    found = {int(hour) * 60 + int(minute) for hour, minute in _TIME_CLAIM.findall(normalized)
             if int(hour) < 24 and int(minute) < 60}
    for hour, minute, suffix in _TIME_12H_CLAIM.findall(normalized):
        hour, minute = int(hour), int(minute or 0)
        if 1 <= hour <= 12 and minute < 60:
            found.add((hour % 12 + (12 if suffix.startswith("p") else 0)) * 60 + minute)
    return found


def _quantity_mentions(text: str) -> set[tuple[float, str]]:
    found = set()
    for number, unit in _QUANTITY_CLAIM.findall(normalise(text)):
        canonical_unit = unit.rstrip("s")
        if canonical_unit in {"etoile", "etoiles"}:
            canonical_unit = "star"
        elif canonical_unit in {"people", "guest"}:
            canonical_unit = "person"
        elif canonical_unit in {"adult", "adulte", "enfant", "child", "personne", "chambre", "room", "nuit", "night", "year", "an", "heure", "hour", "place", "baby", "bebe", "babie", "star", "m2", "h"}:
            canonical_unit = {"adulte":"adult", "enfant":"child", "personne":"person", "chambre":"room", "nuit":"night", "an":"year",
                              "heure":"hour", "place":"parking_place", "bebe":"baby", "babie":"baby", "etoile":"star"}.get(canonical_unit, canonical_unit)
        found.add((float(number.replace(",", ".")), canonical_unit))
    return found


def _keyed_quantities(*values) -> set[tuple[float, str]]:
    units = {"adultes":"adult", "adults":"adult", "enfants":"child", "children":"child", "bebes":"baby", "infants":"baby",
             "personnes":"person", "guests":"person", "capacite_max":"person", "capacity":"person", "rooms":"room",
             "chambres":"room", "nuits":"night", "nights":"night", "max_taxable_nights":"night", "parking_spaces":"parking_place",
             "age_minimum":"year", "star_rating":"star", "etoiles":"star", "surface_m2":"m2"}
    found = set()
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                unit = units.get(normalise(str(key)))
                if unit and isinstance(child, (int, float, str)) and not isinstance(child, bool):
                    try:
                        found.add((float(child), unit))
                    except ValueError:
                        pass
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    for value in values:
        visit(value)
    return found


def _fact_path_value(facts: dict, path: str):
    value = facts
    for part in path.split(".") if isinstance(path, str) else ():
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None, False
    return value, not isinstance(value, (dict, list))


def _contains_evidence(reply: str, evidence: str) -> bool:
    cleaned = " ".join(normalise(evidence).split())
    return bool(cleaned) and cleaned in " ".join(normalise(reply).split())


def _eligible_offers(facts: dict) -> tuple[bool, list[str]]:
    fourth = False
    upgrades = []
    for option in (facts.get("stay_check") or {}).get("options", []):
        if not isinstance(option, dict) or not option.get("disponible"):
            continue
        fourth |= option.get("offre_appliquee") == "FOURTH_NIGHT"
        upgrade = option.get("surclassement_possible") if option.get("offre_appliquee") == "UPGRADE" else None
        if upgrade and upgrade not in upgrades:
            upgrades.append(upgrade)
    return fourth, upgrades


def _offer_addendum(facts: dict, reply: str) -> str:
    """Ensure eligible low-season offers are not silently omitted by the model."""
    fourth, upgrades = _eligible_offers(facts)
    normalized = normalise(reply)
    missing = []
    if fourth and not _FOURTH_NIGHT.search(reply):
        missing.append("Le devis inclut la quatrième nuit offerte.")
    if upgrades and not re.search(r"\b(?:surclassement|upgrade)\b", normalized):
        targets = " ou ".join(upgrades)
        missing.append(f"Le devis inclut un surclassement vers {targets}, sous réserve de confirmation finale de disponibilité par notre équipe.")
    return " ".join(missing)


def _structured_issues(reply: str, facts: dict, analysis: dict, metadata: dict | None) -> list[str]:
    questions = analysis.get("questions") or []
    if not metadata or not metadata.get("structured"):
        return (["La réponse ne respecte pas le format structuré de contrôle des questions."] if questions else [])
    issues = []
    coverage = metadata.get("question_coverage")
    if not isinstance(coverage, list):
        coverage = []
        issues.append("Le rapport de couverture des questions est absent ou invalide.")
    if len(coverage) > 20:
        issues.append("Le rapport de couverture dépasse le nombre maximal de questions analysées.")
    seen = set()
    for row in coverage:
        if not isinstance(row, dict):
            issues.append("Une entrée de couverture de question est invalide.")
            continue
        question_id = row.get("question_id")
        if not isinstance(question_id, int) or question_id < 0 or question_id >= len(questions) or question_id in seen:
            issues.append("Le rapport de couverture contient un identifiant de question invalide ou en double.")
            continue
        seen.add(question_id)
        if row.get("status") not in {"answered", "clarification"}:
            issues.append(f"La question {question_id + 1} n’est ni répondue ni clarifiée.")
        if not _contains_evidence(reply, str(row.get("evidence") or "")):
            issues.append(f"La preuve de réponse à la question {question_id + 1} est absente du brouillon.")
    for question_id in sorted(set(range(len(questions))) - seen):
        issues.append(f"La question {question_id + 1} du client n’est pas couverte dans le rapport.")

    claims = metadata.get("fact_claims")
    if not isinstance(claims, list):
        issues.append("Le rapport des affirmations factuelles est absent ou invalide.")
        claims = []
    if len(claims) > 80:
        issues.append("Le rapport des affirmations factuelles est trop volumineux pour être vérifié.")
    for index, claim in enumerate(claims, 1):
        if not isinstance(claim, dict):
            issues.append(f"L’affirmation factuelle {index} est invalide.")
            continue
        evidence = str(claim.get("evidence") or "")
        fact_path = str(claim.get("fact_path") or "")
        if len(evidence) > 500 or len(fact_path) > 180:
            issues.append(f"L’affirmation factuelle {index} dépasse les limites de contrôle.")
        value, is_leaf = _fact_path_value(facts, fact_path)
        if not is_leaf:
            issues.append(f"L’affirmation factuelle {index} ne référence pas un fait précis des FAITS.")
        if not _contains_evidence(reply, evidence):
            issues.append(f"La preuve de l’affirmation factuelle {index} ne figure pas dans le brouillon.")
        if is_leaf and isinstance(value, (int, float)) and not isinstance(value, bool):
            evidence_numbers = set()
            for number in _NUMBER.findall(evidence):
                whole, _, decimals = number.replace(".", ",").partition(",")
                evidence_numbers.add(_norm_amount(whole, decimals or None))
            if round(float(value), 2) not in evidence_numbers:
                issues.append(f"La valeur chiffrée de l’affirmation factuelle {index} ne correspond pas à sa source.")
        if is_leaf and isinstance(value, bool):
            normalized_evidence = normalise(evidence)
            negative = bool(re.search(r"\b(?:non|pas|aucun|aucune|jamais|not|no|never|unavailable|not offered|not available)\b", normalized_evidence))
            if negative == value:
                issues.append(f"La polarité de l’affirmation factuelle {index} contredit sa source.")
    return issues


def check(reply: str, facts: dict, attachment_names: list[str], email: EmailInput,
          analysis: dict | None = None, writer_metadata: dict | None = None) -> list[str]:
    issues = []
    if len(reply) < 40:
        issues.append("La réponse est vide ou trop courte.")
    permitted_numbers = _allowed_reply_numbers(email.body, *(m.get("text", "") for m in email.history),
                                               json.dumps(analysis or {}, ensure_ascii=False))
    if any(_norm_amount(number) not in permitted_numbers for number in _NUMBER.findall(reply)):
        issues.append("Le brouillon contient un chiffre qui n'est ni une date, ni un horaire, ni une quantité fournie par le client.")
    if _CURRENCY.search(reply):
        issues.append("Le brouillon mentionne une devise ou un prix; les tarifs doivent rester hors du mail.")
    if _SEASON_LEAK.search(reply):
        issues.append("Le brouillon révèle une classification de saison réservée à l'équipe.")
    normalized_reply = normalise(reply).casefold()
    if any(name.casefold() in normalized_reply or re.sub(r"\.[^.]+$", "", name).casefold() in normalized_reply
           for name in attachment_names if name):
        issues.append("Le brouillon révèle le nom d'un fichier joint.")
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
    analysis = analysis or {}
    sources = [json.dumps(facts, ensure_ascii=False), json.dumps(analysis, ensure_ascii=False), email.body,
               " ".join(str(m.get("text", "")) for m in email.history)]
    allowed_dates = set().union(*(_date_mentions(source) for source in sources))
    wrong_dates = [mention for mention in _date_mentions(reply)
                   if not any(month == mention[0] and day == mention[1] and (mention[2] is None or year == mention[2])
                              for month, day, year in allowed_dates)]
    if wrong_dates:
        issues.append("Le brouillon contient une date de calendrier absente de la demande et des FAITS.")
    allowed_times = set().union(*(_time_mentions(source) for source in sources))
    if _time_mentions(reply) - allowed_times:
        issues.append("Le brouillon contient un horaire absent de la demande et des FAITS.")
    allowed_quantities = set().union(*(_quantity_mentions(source) for source in sources)) | _keyed_quantities(facts, analysis)
    for source in sources:
        allowed_quantities.update((float(hour), "h") for hour in re.findall(r"\b(\d{1,2})\s*(?:h|:00)\b", normalise(source)))
    if _quantity_mentions(reply) - allowed_quantities:
        issues.append("Le brouillon contient une capacité, une durée ou une quantité absente de la demande et des FAITS.")
    if _FOURTH_NIGHT.search(reply):
        options = (facts.get("stay_check") or {}).get("options", [])
        if options and not any(option.get("remise_quatrieme_nuit") or (option.get("offer_choice_for_client") or {}).get("quatrieme_nuit_offerte")
                               for option in options if isinstance(option, dict)):
            issues.append("La quatrième nuit offerte est annoncée sans être applicable dans les options calculées.")
    fourth_eligible, upgrade_categories = _eligible_offers(facts)
    if fourth_eligible and not _FOURTH_NIGHT.search(reply):
        issues.append("Une quatrième nuit offerte applicable n'est pas présentée au client.")
    if upgrade_categories and not re.search(r"\b(?:surclassement|upgrade)\b", reply, re.I):
        issues.append("Un surclassement applicable n'est pas présenté au client.")
    if re.search(r"\b(?:surclassement|upgrade)\b", reply, re.I) and (facts.get("stay_check") or {}).get("options"):
        options = (facts.get("stay_check") or {}).get("options", [])
        upgrade_supported = any(option.get("surclassement_possible") or (option.get("offer_choice_for_client") or {}).get("surclassement")
                                for option in options if isinstance(option, dict))
        if not upgrade_supported:
            issues.append("Un surclassement est mentionné sans option disponible dans les faits calculés.")
    if _UPGRADE_PROMISE.search(reply):
        issues.append("Le brouillon promet un surclassement qui doit rester soumis à validation humaine.")
    if _SCARCITY.search(reply):
        issues.append("Le brouillon affirme une rareté ou une urgence qui n’est pas étayée par un niveau de stock précis.")
    issues.extend(_structured_issues(reply, facts, analysis, writer_metadata))
    return issues


def _safe_reply(language: str, hotel_name: str) -> str:
    """Fail closed if the model keeps exposing figures or attachment filenames after revision."""
    if str(language or "fr").lower().startswith("fr"):
        return ("Bonjour,\n\nNous avons bien pris note de votre demande. Notre équipe vérifie les éléments nécessaires "
                "et reviendra vers vous avec une réponse adaptée.\n\nBien cordialement,\nL’équipe de réception de "
                f"{hotel_name}")
    return ("Hello,\n\nWe have noted your request. Our team is checking the relevant details and will get back to you "
            "with a tailored reply.\n\nKind regards,\nThe reception team at " + hotel_name)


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
    reply, writer_model, writer_metadata = write(email, analysis, facts, names, hotel_name, location)
    issues = check(reply, facts, names, email, analysis, writer_metadata)
    if issues:
        previous_issues = issues
        reply, writer_model, writer_metadata = write(email, analysis, facts, names, hotel_name, location,
                                                     feedback=issues, previous=reply)
        issues = check(reply, facts, names, email, analysis, writer_metadata)
        analysis["quality_review"] = {"attempts": 2, "first_pass_issues": previous_issues, "final_issues": issues,
                                     "structured_output": writer_metadata.get("structured", False),
                                     "question_coverage": writer_metadata.get("question_coverage") or [],
                                     "fact_claims": writer_metadata.get("fact_claims") or []}
    else:
        analysis["quality_review"] = {"attempts": 1, "first_pass_issues": [], "final_issues": [],
                                      "structured_output": writer_metadata.get("structured", False),
                                      "question_coverage": writer_metadata.get("question_coverage") or [],
                                      "fact_claims": writer_metadata.get("fact_claims") or []}
    offer_addendum = _offer_addendum(facts, reply)
    if offer_addendum:
        reply = reply.rstrip() + "\n\n" + offer_addendum
        issues = check(reply, facts, names, email, analysis, writer_metadata)
        analysis["quality_review"]["offer_completion_used"] = True
        analysis["quality_review"]["final_issues"] = issues
    sensitive_issues = ("contient un chiffre", "mentionne une devise", "révèle le nom d'un fichier", "classification de saison")
    if any(any(marker in issue for marker in sensitive_issues) for issue in issues):
        reply = _safe_reply(analysis.get("language", "fr"), hotel_name)
        issues = check(reply, facts, names, email, analysis, None)
        analysis["quality_review"]["safe_fallback_used"] = True
        analysis["quality_review"]["final_issues"] = issues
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
