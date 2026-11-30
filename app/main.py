from __future__ import annotations

import re
import unicodedata
from contextlib import asynccontextmanager
from datetime import date
from io import BytesIO

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, Response as RawResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, database, gmail
from .config import ROOT, env, on_vercel

DASHBOARD_BUILD = "7.2.0"


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.initialize()
    code = auth.setup_code()
    if code and not on_vercel():
        print("\nHÔTEL AZUR — code de première configuration (à saisir dans le dashboard) :\n" + code + "\n")
    yield


app = FastAPI(title="Hôtel Azur", version=DASHBOARD_BUILD, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")


@app.get("/api/version")
def version():
    return {"application": "hotel-azur", "dashboard_build": DASHBOARD_BUILD,
            "test_mode": env("AZUR_TEST_MODE_ONLY", "FALSE").upper() == "TRUE"}


@app.middleware("http")
async def no_cache_dashboard(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response


class SetupInput(BaseModel):
    email: str
    password: str
    code: str


class LoginInput(BaseModel):
    email: str
    password: str


class PasswordResetRequestInput(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class PasswordResetInput(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=12, max_length=256)


class InvitationInput(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class StatusInput(BaseModel):
    status: str


class AssistantInput(BaseModel):
    question: str = Field(min_length=2, max_length=3000)


class DraftInput(BaseModel):
    text: str = Field(min_length=1, max_length=15000)


class SettingsInput(BaseModel):
    values: dict[str, str]


class QuoteInput(BaseModel):
    client_name: str = Field(default="", max_length=200)
    client_email: str = Field(default="", max_length=254)
    arrival: str
    departure: str
    room_type: str
    rooms: int = Field(ge=1, le=30)
    adults: int = Field(ge=0, le=120)
    children: int = Field(ge=0, le=120)
    infants: int = Field(default=0, ge=0, le=30)
    audience: str = "INDIVIDUEL"
    include_breakfast: bool = False
    include_parking: bool = False
    offer_choice: str = ""


class ReservationPriceInput(BaseModel):
    arrival: str
    departure: str
    room_type: str
    rooms: int = Field(ge=1, le=30)
    adults: int = Field(ge=0, le=120)
    children: int = Field(ge=0, le=120)
    infants: int = Field(default=0, ge=0, le=30)
    include_breakfast: bool = False
    parking_spaces: int = Field(default=0, ge=0, le=30)


class ReservationInput(ReservationPriceInput):
    client_name: str = Field(min_length=1, max_length=200)
    client_email: str = Field(default="", max_length=254)
    client_phone: str = Field(default="", max_length=40)
    status: str = "A_CONFIRMER"
    note: str = Field(default="", max_length=2000)


def _validate_reservation_timeline(status: str, arrival: date, departure: date, today: date | None = None) -> None:
    as_of = today or date.today()
    if status == "NO_SHOW" and arrival > as_of:
        raise HTTPException(400, "Un no-show ne peut être enregistré qu’à partir de la date d’arrivée.")
    if status == "SEJOUR_REALISE" and departure > as_of:
        raise HTTPException(400, "Un séjour ne peut être marqué comme réalisé qu’après sa date de départ.")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


@app.get("/api/auth/status")
def auth_status():
    with database.connect() as db:
        has_user = bool(db.execute("SELECT 1 FROM local_users LIMIT 1").fetchone())
    return {"setup_required": not has_user, "invite_signup_available": has_user}


@app.post("/api/auth/setup")
def setup_account(data: SetupInput):
    auth.create_account(data.email, data.password, data.code)
    return {"ok": True}


@app.post("/api/auth/register")
def register_account(data: SetupInput):
    auth.register_invited_account(data.email, data.password, data.code)
    return {"ok": True}


@app.post("/api/auth/invitations")
def create_account_invitation(data: InvitationInput, user: dict = Depends(auth.current_user)):
    code = auth.create_invitation(data.email, user["id"])
    with database.connect() as db:
        database.log(db, "INFO", "INVITATION_COMPTE", "Code d’invitation généré.")
    return {"email": data.email.strip().lower(), "code": code, "expires_in_hours": 48}


@app.post("/api/auth/login")
def login(data: LoginInput, request: Request, response: Response):
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    auth.login(data.email, data.password, response, secure=secure)
    return {"ok": True}


@app.post("/api/auth/password-reset/request")
def request_password_reset(data: PasswordResetRequestInput):
    # Resolve Gmail before checking whether the address belongs to an account so that
    # missing mail configuration does not reveal account existence.
    try:
        mail_service = gmail.service()
    except Exception as exc:
        raise HTTPException(503, "La récupération par e-mail n’est pas disponible actuellement.") from exc
    reset = auth.request_password_reset(data.email)
    if reset:
        recipient, token = reset
        base_url = env("AZUR_PUBLIC_URL", "https://hotel-azur.vercel.app").rstrip("/")
        link = f"{base_url}/#reset={token}"
        try:
            gmail.send_email(recipient, "Réinitialisation du mot de passe — Hôtel Azur",
                             "Une demande de réinitialisation a été faite pour votre compte Hôtel Azur.\n\n"
                             f"Choisissez un nouveau mot de passe en ouvrant ce lien (valable {auth.PASSWORD_RESET_TTL // 60} minutes) :\n{link}\n\n"
                             "Si vous n’êtes pas à l’origine de cette demande, ignorez ce message.", svc=mail_service)
        except Exception:
            with database.connect() as db:
                database.log(db, "WARN", "ECHEC_ENVOI_RESET_MDP", "L’e-mail de réinitialisation n’a pas pu être envoyé.")
    return {"ok": True, "message": "Si un compte correspond à cette adresse, un lien de réinitialisation vient d’être envoyé."}


@app.post("/api/auth/password-reset/confirm")
def confirm_password_reset(data: PasswordResetInput):
    auth.reset_password(data.token, data.password)
    return {"ok": True}


@app.post("/api/auth/logout")
def logout(response: Response, _: dict = Depends(auth.current_user)):
    auth.logout(response)
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: dict = Depends(auth.current_user)):
    return user


@app.get("/api/health")
def health(_: dict = Depends(auth.current_user)):
    from . import gmail, llm
    ai = llm.status()
    return {
        "application": "ready",
        "model": {"provider": "api", "name": ai["providers"][0]["model"] if ai["providers"] else "", "ready": ai["ready"], "detail": ai["detail"]},
        "reply_polish": {"enabled": False, "available": False, "detail": "contrôle qualité automatique actif"},
        "gmail": {"credentials": gmail.configured(), "token_file_present": gmail.configured()},
        "database": "turso" if database.remote() else "sqlite",
        "mode": "VERCEL" if on_vercel() else "LOCAL",
        "test_mode": env("AZUR_TEST_MODE_ONLY", "FALSE").upper() == "TRUE",
    }


@app.get("/api/overview")
def overview(_: dict = Depends(auth.current_user)):
    from .inventory import dashboard_inventory
    today = date.today()
    inventory = dashboard_inventory(today, 7)
    with database.connect() as db:
        pending = db.execute("SELECT COUNT(*) n FROM requests WHERE status IN ('A_VALIDER','BROUILLON_A_CREER','ERREUR_RECUPERABLE','A_QUALIFIER')").fetchone()["n"]
        today_count = db.execute("SELECT COUNT(*) n FROM requests WHERE date(created_at)=date('now','localtime') AND status<>'IGNORE'").fetchone()["n"]
        quotes = db.execute("SELECT COUNT(*) n FROM quotes WHERE status NOT IN ('ANNULEE','REFUSE')").fetchone()["n"]
        confirmed_bookings = db.execute("SELECT COUNT(*) n FROM reservations WHERE status='CONFIRMEE'").fetchone()["n"]
        recent = db.execute(
            "SELECT r.id,r.subject,r.intent,r.priority,r.status,r.summary,r.created_at,c.name client_name,c.email "
            "FROM requests r LEFT JOIN clients c ON c.id=r.client_id WHERE r.status<>'IGNORE' ORDER BY r.created_at DESC LIMIT 6"
        ).fetchall()
        recent_activity = db.execute(
            "SELECT j.operation,j.message,j.created_at FROM journal j "
            "WHERE j.request_id IS NULL OR EXISTS (SELECT 1 FROM requests r WHERE r.id=j.request_id AND r.status<>'IGNORE') "
            "ORDER BY j.created_at DESC,j.id DESC LIMIT 5"
        ).fetchall()
        arrivals = db.execute(
            "SELECT r.public_id,r.room_type,r.rooms,c.id client_id,c.name client_name FROM reservations r LEFT JOIN clients c ON c.id=r.client_id "
            "WHERE r.arrival=? AND r.status IN ('CONFIRMEE','SEJOUR_REALISE') ORDER BY r.room_type,r.public_id LIMIT 60", (today.isoformat(),)
        ).fetchall()
        departures = db.execute(
            "SELECT r.public_id,r.room_type,r.rooms,c.id client_id,c.name client_name FROM reservations r LEFT JOIN clients c ON c.id=r.client_id "
            "WHERE r.departure=? AND r.status IN ('CONFIRMEE','SEJOUR_REALISE') ORDER BY r.room_type,r.public_id LIMIT 60", (today.isoformat(),)
        ).fetchall()
        arrival_total = db.execute("SELECT COUNT(*) n FROM reservations WHERE arrival=? AND status IN ('CONFIRMEE','SEJOUR_REALISE')", (today.isoformat(),)).fetchone()["n"]
        departure_total = db.execute("SELECT COUNT(*) n FROM reservations WHERE departure=? AND status IN ('CONFIRMEE','SEJOUR_REALISE')", (today.isoformat(),)).fetchone()["n"]
    return {
        "metrics": {"pending": pending, "today": today_count, "quotes": quotes, "confirmed_bookings": confirmed_bookings,
                    "occupied_rooms_today": inventory[0]["booked_rooms"], "available_rooms_today": inventory[0]["available_rooms"],
                    "total_rooms": inventory[0]["total_rooms"],
                    "occupancy_rate_today": round(inventory[0]["booked_rooms"] / inventory[0]["total_rooms"] * 100, 1) if inventory[0]["total_rooms"] else 0,
                    "arrivals_today": arrival_total, "departures_today": departure_total},
        "inventory": inventory,
        "movements": {"arrivals": [database.row_dict(x) for x in arrivals], "departures": [database.row_dict(x) for x in departures]},
        "recent_requests": [database.row_dict(x) for x in recent],
        "recent_activity": [database.row_dict(x) for x in recent_activity],
    }


@app.get("/api/settings")
def get_settings(_: dict = Depends(auth.current_user)):
    with database.connect() as db:
        rows = db.execute("SELECT key,value,source FROM settings ORDER BY key").fetchall()
    return {r["key"]:{"value":r["value"],"source":r["source"]} for r in rows}


@app.get("/api/inventory/details")
def inventory_details(stay_date: str, kind: str, _: dict = Depends(auth.current_user)):
    try:
        day = date.fromisoformat(stay_date)
    except ValueError as exc:
        raise HTTPException(400, "Date de planning invalide.") from exc
    if kind not in {"available", "reserved", "occupied", "arrivals", "departures"}:
        raise HTTPException(400, "Type de détail de planning invalide.")

    with database.connect() as db:
        categories = db.execute("SELECT code,label,stock FROM room_types WHERE active=1 ORDER BY code").fetchall()
        category_details = []
        for category in categories:
            booked = db.execute(
                "SELECT COALESCE(SUM(rooms),0) n FROM reservations WHERE room_type=? "
                "AND status IN ('CONFIRMEE','SEJOUR_REALISE') AND arrival<=? AND departure>?",
                (category["code"], day.isoformat(), day.isoformat()),
            ).fetchone()["n"]
            category_details.append({
                "room_type": category["code"], "label": category["label"],
                "total": category["stock"], "booked": booked,
                "available": max(0, category["stock"] - booked),
            })

        if kind == "arrivals":
            predicate = "r.arrival=?"
        elif kind == "departures":
            predicate = "r.departure=?"
        else:
            predicate = "r.arrival<=? AND r.departure>?"
        params = (day.isoformat(),) if kind in {"arrivals", "departures"} else (day.isoformat(), day.isoformat())
        rows = db.execute(
            "SELECT r.public_id,r.client_id,r.arrival,r.departure,r.room_type,r.rooms,r.adults,r.children,r.status,r.total_cents,"
            "c.name client_name,c.email client_email,"
            "(SELECT q.public_id FROM quotes q WHERE q.client_id=r.client_id AND q.arrival=r.arrival "
            "AND q.departure=r.departure AND q.total_cents=r.total_cents "
            "AND q.status NOT IN ('ANNULEE','REFUSE') ORDER BY q.id DESC LIMIT 1) quote_public_id "
            "FROM reservations r LEFT JOIN clients c ON c.id=r.client_id "
            "WHERE " + predicate + " AND r.status IN ('CONFIRMEE','SEJOUR_REALISE') "
            "ORDER BY r.room_type,c.name,r.public_id",
            params,
        ).fetchall()

    return {
        "date": day.isoformat(), "kind": kind,
        "categories": category_details,
        "reservations": [database.row_dict(row) for row in rows],
        "totals": {
            "rooms": sum(item["total"] for item in category_details),
            "booked": sum(item["booked"] for item in category_details),
            "available": sum(item["available"] for item in category_details),
            "reservations": len(rows),
            "movement_rooms": sum(row["rooms"] for row in rows),
        },
    }


@app.put("/api/settings")
def save_settings(data: SettingsInput, user: dict = Depends(auth.current_user)):
    from decimal import Decimal, InvalidOperation
    import json
    allowed = {"hotel_name","location","star_rating","rates_json","breakfast_price_eur","breakfast_children_price_eur","parking_price_per_night_eur","taxes_json","hotel_facts_json","restaurant_prices_json","spa_prices_json","restaurant_hours_json","accessible_rooms_json"}
    if set(data.values) - allowed:
        raise HTTPException(400,"Une ou plusieurs clés de configuration ne sont pas autorisées.")
    for key, value in data.values.items():
        if len(value) > 15000:
            raise HTTPException(413,"Une valeur de configuration est trop longue.")
        if key == "parking_price_per_night_eur":
            try:
                parking_price=Decimal(value)
            except (InvalidOperation,TypeError,ValueError) as exc:
                raise HTTPException(400,"Le tarif du parking doit être un montant valide en euros.") from exc
            if not parking_price.is_finite() or parking_price<0 or parking_price>1000000:
                raise HTTPException(400,"Le tarif du parking doit être compris entre 0 et 1 000 000 €.")
            data.values[key]=str(parking_price.quantize(Decimal('0.01')))
        if key.endswith("_json"):
            try:
                parsed = json.loads(value)
            except ValueError as exc:
                raise HTTPException(400,f"Le champ {key} doit contenir un JSON valide.") from exc
            if not isinstance(parsed,(dict,list)):
                raise HTTPException(400,f"Le champ {key} doit être un objet ou une liste JSON.")
            if key in {"restaurant_prices_json", "spa_prices_json"}:
                if not isinstance(parsed, list) or len(parsed) > 100:
                    raise HTTPException(400,"La liste des tarifs de services est invalide.")
                clean_prices=[]
                for item in parsed:
                    if not isinstance(item,dict):
                        raise HTTPException(400,"Chaque tarif doit préciser un service, un montant et une unité.")
                    service=str(item.get("service","")).strip()
                    unit=str(item.get("unit","")).strip() or "par personne"
                    if key == "restaurant_prices_json":
                        try:
                            minimum=Decimal(str(item.get("price_min_eur")))
                            maximum=Decimal(str(item.get("price_max_eur")))
                        except (InvalidOperation,TypeError,ValueError) as exc:
                            raise HTTPException(400,"Chaque catégorie du restaurant doit avoir une fourchette de prix valide.") from exc
                        if not minimum.is_finite() or not maximum.is_finite() or minimum<0 or maximum<minimum or maximum>1000000:
                            raise HTTPException(400,"Vérifie la fourchette de prix du restaurant (0 à 1 000 000 €).")
                        clean_prices.append({"service":service,"price_min_eur":str(minimum.quantize(Decimal('0.01'))),
                                             "price_max_eur":str(maximum.quantize(Decimal('0.01'))),"unit":unit})
                    else:
                        try:
                            price=Decimal(str(item.get("price_eur")))
                        except (InvalidOperation,TypeError,ValueError) as exc:
                            raise HTTPException(400,"Chaque tarif doit être un montant valide en euros.") from exc
                        if not price.is_finite() or price<0 or price>1000000:
                            raise HTTPException(400,"Vérifie le nom du service, son unité et son prix (0 à 1 000 000 €).")
                        clean_prices.append({"service":service,"price_eur":str(price.quantize(Decimal('0.01'))),"unit":unit})
                    if not service or len(service)>100 or not unit or len(unit)>60:
                        raise HTTPException(400,"Vérifie le nom du service et son unité.")
                data.values[key]=json.dumps(clean_prices,ensure_ascii=False)
            if key == "taxes_json":
                if not isinstance(parsed, dict):
                    raise HTTPException(400,"Les règles de taxe sont invalides.")
                try:
                    tax_rate=Decimal(str(parsed.get("per_person_per_night_eur")))
                    max_nights=int(parsed.get("max_taxable_nights"))
                except (InvalidOperation,TypeError,ValueError) as exc:
                    raise HTTPException(400,"Renseigne un tarif adulte et un plafond de nuitées valides.") from exc
                if not tax_rate.is_finite() or tax_rate < 0 or max_nights < 1 or max_nights > 30:
                    raise HTTPException(400,"Le tarif doit être positif ou nul et le plafond compris entre 1 et 30 nuitées.")
                parsed["per_person_per_night_eur"]=float(tax_rate)
                parsed["max_taxable_nights"]=max_nights
                parsed["children_exempt"]=True
                data.values[key]=json.dumps(parsed,ensure_ascii=False)
    with database.connect() as db:
        for key,value in data.values.items():
            current = db.execute("SELECT value,source FROM settings WHERE key=?", (key,)).fetchone()
            if key.endswith("_json"):
                parsed = json.loads(value)
                if not parsed:
                    source = "A_CONFIGURER"
                elif current and current["value"] == value:
                    # Saving the form must not silently promote seeded assumptions to official facts.
                    source = current["source"]
                else:
                    source = "VALIDEE"
            elif not value.strip():
                source = "A_CONFIGURER"
            elif current and current["value"] == value:
                # Saving the form must not silently promote seeded assumptions to official facts.
                source = current["source"]
            else:
                source = "VALIDEE"
            db.execute("INSERT INTO settings(key,value,source,updated_at) VALUES(?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(key) DO UPDATE SET value=excluded.value,source=excluded.source,updated_at=CURRENT_TIMESTAMP",(key,value,source))
        db.execute("INSERT INTO journal(level,operation,message) VALUES('INFO','REFERENTIEL_MODIFIE',?)",(f"Référentiel mis à jour par {user['email']}.",))
    return {"ok":True}


@app.get("/api/requests")
def requests(_: dict = Depends(auth.current_user)):
    with database.connect() as db:
        rows = db.execute(
            "SELECT r.*,c.name client_name,c.email FROM requests r LEFT JOIN clients c ON c.id=r.client_id ORDER BY r.created_at DESC LIMIT 300"
        ).fetchall()
    return [database.row_dict(r) for r in rows]


@app.get("/api/quotes")
def get_quotes(_: dict = Depends(auth.current_user)):
    with database.connect() as db:
        rows = db.execute("SELECT q.public_id,q.arrival,q.departure,q.total_cents,q.currency,q.status,q.pdf_path,q.created_at,c.name client_name,c.email client_email FROM quotes q LEFT JOIN clients c ON c.id=q.client_id ORDER BY q.created_at DESC LIMIT 200").fetchall()
    return [database.row_dict(r) for r in rows]


@app.post("/api/quotes")
def create_quote(data: QuoteInput, _: dict = Depends(auth.current_user)):
    from .pricing import PricingError
    from .quoting import QuoteError, price_stay, save_quote
    if data.audience.upper() not in {"INDIVIDUEL", "GROUPE"}:
        raise HTTPException(400, "Type de clientèle invalide.")
    if data.offer_choice.upper() not in {"", "AUTO", "NONE", "FOURTH_NIGHT", "UPGRADE"}:
        raise HTTPException(400, "Avantage commercial invalide.")
    try:
        result = price_stay(data.room_type, data.arrival, data.departure, data.rooms, data.adults, data.children,
                            infants=data.infants, breakfast=data.include_breakfast, parking_spaces=1 if data.include_parking else 0,
                            audience=data.audience, offer_choice=data.offer_choice)
    except QuoteError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except PricingError as exc:
        raise HTTPException(400, f"Le devis ne peut pas être calculé : {exc}") from exc
    if not result["available"]:
        suggestion = "; ".join(f"{o['room_label']} du {o['arrival']} au {o['departure']}" for o in result["alternatives"])
        raise HTTPException(409, "Aucune disponibilité pour toute la durée demandée." + (f" Alternatives actuellement disponibles : {suggestion}." if suggestion else ""))
    quote_id, _pdf = save_quote(result["pricing"], data.arrival, data.departure, data.client_name or "Client de démonstration", data.client_email)
    return {"public_id": quote_id, "pricing": result["pricing"], "pdf_url": f"/api/quotes/{quote_id}/pdf"}


@app.get("/api/quotes/{quote_id}/pdf")
def get_quote_pdf(quote_id: str, _: dict = Depends(auth.current_user)):
    from .quoting import quote_pdf
    pdf = quote_pdf(quote_id)
    if not pdf:
        raise HTTPException(404, "PDF indisponible.")
    return RawResponse(pdf, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{quote_id}.pdf"'})


@app.get("/api/hotel-documents/{document_id}")
def hotel_document_pdf(document_id: str, _: dict = Depends(auth.current_user)):
    # Fixed allowlist: never accept a user supplied filesystem path here.
    documents = {
        "restaurant-fr": ROOT / "app" / "documents" / "Hotel_Azur_Carte_Restaurant.pdf",
        "restaurant-en": ROOT / "app" / "documents" / "Hotel_Azur_Carte_Restaurant_EN.pdf",
        "spa-fr": ROOT / "app" / "documents" / "Hotel_Azur_Carte_Spa.pdf",
        "spa-en": ROOT / "app" / "documents" / "Hotel_Azur_Carte_Spa_EN.pdf",
        "room-categories": ROOT / "app" / "documents" / "Hotel_Azur_Categories_Chambres.pdf",
    }
    path = documents.get(document_id)
    if not path or not path.is_file():
        raise HTTPException(404, "Carte PDF introuvable.")
    if document_id == "room-categories":
        from pypdf import PdfReader, PdfWriter
        reader = PdfReader(str(path))
        if not reader.pages:
            raise HTTPException(404, "Aucune page disponible dans le PDF des chambres.")
        writer = PdfWriter()
        writer.add_page(reader.pages[0])
        output = BytesIO()
        writer.write(output)
        return RawResponse(output.getvalue(), media_type="application/pdf",
                           headers={"Content-Disposition": 'inline; filename="Hotel_Azur_Categories_Chambres_page1.pdf"'})
    return FileResponse(path, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{path.name}"'})


@app.post("/api/inbox/process")
def process_inbox(_: dict = Depends(auth.current_user)):
    try:
        from .inbox import process_inbox as run
        return run()
    except Exception as exc:
        raise HTTPException(503, str(exc)) from exc


@app.post("/api/assistant/chat")
def assistant_chat(data: AssistantInput, _: dict = Depends(auth.current_user)):
    try:
        from .agent import answer_reception_question
        from .llm import LLMUnavailable as AgentUnavailable
        today_answer = _today_reservations_answer(data.question, date.today())
        if today_answer:
            return today_answer
        with database.connect() as db:
            pending = db.execute("SELECT COUNT(*) n FROM requests WHERE status IN ('A_VALIDER','BROUILLON_A_CREER','ERREUR_RECUPERABLE','A_QUALIFIER')").fetchone()["n"]
            latest = db.execute("SELECT subject,status,summary FROM requests WHERE status<>'IGNORE' ORDER BY created_at DESC LIMIT 8").fetchall()
            settings = db.execute("SELECT key,value,source FROM settings ORDER BY key").fetchall()
        from .inventory import dashboard_inventory
        context = "Demandes à suivre : " + str(pending) + "\n"
        context += "Dernières demandes : " + "; ".join(f"{r['subject']} [{r['status']}] {r['summary']}" for r in latest) + "\n"
        context += "État opérationnel des réservations et du stock pour les 30 prochains jours (nuit de départ exclue) : "
        context += "; ".join(f"{d['date']}: " + ", ".join(f"{c['label']} {c['booked']}/{c['total']} réservées, {c['available']} libres" for c in d["categories"]) for d in dashboard_inventory(date.today(),30)) + "\n"
        context += "Référentiel de l’hôtel : " + "; ".join(f"{r['key']}={r['value']}" for r in settings)
        return {"answer":answer_reception_question(data.question,context)}
    except AgentUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


def _today_reservations_answer(question: str, today: date) -> dict | None:
    normalized = unicodedata.normalize("NFKD", question.casefold())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized).strip()
    asks_today = bool(re.search(r"\b(?:aujourd hui|today|ce jour)\b", normalized))
    asks_reservations = bool(re.search(r"\b(?:reservation\w*|booking\w*|arrivee\w*|arriver\w*|check in)\b", normalized))
    asks_rooms = bool(re.search(r"\b(?:chambre\w*|room\w*)\b", normalized))
    asks_availability = bool(re.search(r"\b(?:libre\w*|disponible\w*|disponibilite|dispo|rest\w*|remaining|available|free|left)\b", normalized))
    if asks_today and asks_rooms and (asks_availability or asks_reservations):
        from .inventory import dashboard_inventory
        day_data=dashboard_inventory(today,1)[0]
        available=day_data["available_rooms"]
        occupied_rooms=day_data["booked_rooms"]
        capacity=day_data["total_rooms"]
        weekdays = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
        months = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")
        date_label = f"{weekdays[today.weekday()]} {today.day} {months[today.month - 1]} {today.year}"
        answer=f"Il reste **{available} chambres disponibles sur {capacity}** aujourd’hui, {date_label}. **{occupied_rooms} chambres sont réservées.**"
        return {
            "answer":answer,
            "visualization":{
                "type":"daily_inventory","date_label":date_label,"available":available,"occupied":occupied_rooms,
                "capacity":capacity,
                "categories":[{"label":category["label"],"available":category["available"],
                                "booked":category["booked"],"total":category["total"]}
                               for category in sorted(day_data["categories"],key=lambda c:{"STANDARD":0,"SUPERIEURE":1,"SUITE_VUE_MER":2}.get(c["room_type"],9))],
            },
        }
    if not (asks_today and asks_reservations):
        return None

    day = today.isoformat()
    active = ("CONFIRMEE", "SEJOUR_REALISE")
    with database.connect() as db:
        arrivals = db.execute(
            "SELECT rt.label,COUNT(*) reservations,SUM(r.rooms) rooms "
            "FROM reservations r JOIN room_types rt ON rt.code=r.room_type "
            "WHERE r.arrival=? AND r.status IN (?,?) GROUP BY r.room_type "
            "ORDER BY CASE r.room_type WHEN 'STANDARD' THEN 1 WHEN 'SUPERIEURE' THEN 2 ELSE 3 END",
            (day, *active),
        ).fetchall()
        pending = db.execute(
            "SELECT COUNT(*) reservations,COALESCE(SUM(rooms),0) rooms FROM reservations "
            "WHERE arrival=? AND status='A_CONFIRMER'", (day,),
        ).fetchone()
        occupied = db.execute(
            "SELECT rt.label,SUM(r.rooms) rooms FROM reservations r JOIN room_types rt ON rt.code=r.room_type "
            "WHERE r.arrival<=? AND r.departure>? AND r.status IN (?,?) "
            "GROUP BY r.room_type "
            "ORDER BY CASE r.room_type WHEN 'STANDARD' THEN 1 WHEN 'SUPERIEURE' THEN 2 ELSE 3 END",
            (day, day, *active),
        ).fetchall()
        capacity = db.execute("SELECT COALESCE(SUM(stock),0) n FROM room_types WHERE active=1").fetchone()["n"]

    arrival_reservations = sum(int(row["reservations"] or 0) for row in arrivals)
    arrival_rooms = sum(int(row["rooms"] or 0) for row in arrivals)
    occupied_rooms = sum(int(row["rooms"] or 0) for row in occupied)
    weekdays = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
    months = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre")
    date_label = f"{weekdays[today.weekday()]} {today.day} {months[today.month - 1]} {today.year}"

    if arrival_reservations:
        answer = f"Oui : **{arrival_reservations} arrivées confirmées aujourd’hui, {date_label}**, pour **{arrival_rooms} chambres**."
    else:
        answer = f"Aucune arrivée confirmée aujourd’hui, {date_label}."
    if pending["reservations"]:
        answer += f"\n\nÀ confirmer : **{pending['reservations']} dossier(s)** pour {pending['rooms']} chambre(s); ils ne sont pas comptés comme confirmés."
    answer += f"\n\nAu total, **{occupied_rooms} chambres sont occupées cette nuit** sur {capacity}. Cette occupation comprend les séjours déjà commencés et les arrivées du jour."
    return {
        "answer": answer,
        "visualization": {
            "type": "daily_reservations",
            "date_label": date_label,
            "arrivals": {
                "reservations": arrival_reservations,
                "rooms": arrival_rooms,
                "categories": [
                    {"label": row["label"], "reservations": int(row["reservations"] or 0), "rooms": int(row["rooms"] or 0)}
                    for row in arrivals
                ],
            },
            "pending": {"reservations": int(pending["reservations"] or 0), "rooms": int(pending["rooms"] or 0)},
            "occupancy": {
                "rooms": occupied_rooms,
                "capacity": int(capacity),
                "categories": [{"label": row["label"], "rooms": int(row["rooms"] or 0)} for row in occupied],
            },
        },
    }


@app.patch("/api/requests/{request_id}/status")
def update_request_status(request_id: int, data: StatusInput, _: dict = Depends(auth.current_user)):
    allowed = {"A_VALIDER", "A_QUALIFIER", "CLOTURE", "IGNORE"}
    if data.status not in allowed:
        raise HTTPException(400, "Statut non autorisé.")
    with database.connect() as db:
        cursor = db.execute("UPDATE requests SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (data.status, request_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, "Demande introuvable.")
        db.execute("INSERT INTO journal(level,operation,message,request_id) VALUES('INFO','STATUT_DEMANDE',?,?)", (data.status, request_id))
    return {"ok": True, "status": data.status}


@app.put("/api/requests/{request_id}/draft")
def update_request_draft(request_id: int, data: DraftInput, _: dict = Depends(auth.current_user)):
    try:
        from .inbox import update_reply_draft
        draft_id = update_reply_draft(request_id, data.text.strip())
        return {"ok":True,"draft_id":draft_id}
    except Exception as exc:
        raise HTTPException(503, f"Le brouillon n’a pas pu être enregistré : {exc}") from exc


@app.get("/api/journal")
def journal(_: dict = Depends(auth.current_user)):
    with database.connect() as db:
        rows = db.execute("SELECT * FROM journal ORDER BY id DESC LIMIT 500").fetchall()
    return [database.row_dict(r) for r in rows]


@app.get("/api/reservations")
def reservations(simulation: bool = False, _: dict = Depends(auth.current_user)):
    with database.connect() as db:
        rows = db.execute(
            "SELECT r.*,c.name client_name FROM simulation_reservations r JOIN simulation_clients c ON c.id=r.client_id ORDER BY arrival LIMIT 1000"
            if simulation else
            "SELECT r.*,c.name client_name FROM reservations r LEFT JOIN clients c ON c.id=r.client_id WHERE is_simulation=0 ORDER BY arrival LIMIT 6000"
        ).fetchall()
    return [database.row_dict(r) for r in rows]


@app.get("/api/clients/{client_id}")
def client_profile(client_id: int, _: dict = Depends(auth.current_user)):
    with database.connect() as db:
        client=db.execute("SELECT id,name,email,phone,created_at FROM clients WHERE id=?",(client_id,)).fetchone()
        if not client:
            raise HTTPException(404,"Fiche client introuvable.")
        stays=db.execute(
            "SELECT r.public_id,r.arrival,r.departure,r.room_type,rt.label room_label,r.rooms,r.adults,r.children,r.status,r.total_cents "
            "FROM reservations r LEFT JOIN room_types rt ON rt.code=r.room_type WHERE r.client_id=? ORDER BY r.arrival DESC LIMIT 100",
            (client_id,),
        ).fetchall()
        quotes=db.execute("SELECT public_id,arrival,departure,total_cents,currency,status FROM quotes WHERE client_id=? ORDER BY created_at DESC LIMIT 30",(client_id,)).fetchall()
        requests=db.execute("SELECT subject,intent,status,created_at,summary FROM requests WHERE client_id=? ORDER BY created_at DESC LIMIT 30",(client_id,)).fetchall()
    return {"client":database.row_dict(client),"reservations":[database.row_dict(row) for row in stays],
            "quotes":[database.row_dict(row) for row in quotes],"requests":[database.row_dict(row) for row in requests],
            "reservation_count":len(stays)}


@app.get("/api/reservations/upcoming")
def upcoming_reservations(page: int = 1, page_size: int = 40, query: str = "", status: str = "",
                         arrival_from: str = "", arrival_to: str = "", departure_from: str = "", departure_to: str = "",
                         _: dict = Depends(auth.current_user)):
    from datetime import date, timedelta
    page = max(1, page)
    page_size = min(max(10, page_size), 100)
    start = date.today().isoformat()
    end = (date.today() + timedelta(days=365)).isoformat()
    clauses = ["r.is_simulation=0", "r.arrival>=?", "r.arrival<?"]
    params: list[object] = [start, end]
    date_filters = (("arrival_from", arrival_from, "r.arrival>=?"), ("arrival_to", arrival_to, "r.arrival<=?"),
                    ("departure_from", departure_from, "r.departure>=?"), ("departure_to", departure_to, "r.departure<=?"))
    for name, value, clause in date_filters:
        if value:
            try:
                date.fromisoformat(value)
            except ValueError as exc:
                raise HTTPException(400, f"Le filtre {name} doit être une date valide.") from exc
            clauses.append(clause)
            params.append(value)
    if status in {"A_CONFIRMER", "CONFIRMEE", "SEJOUR_REALISE", "ANNULEE", "NO_SHOW"}:
        clauses.append("r.status=?")
        params.append(status)
    if query.strip():
        clauses.append("(r.public_id LIKE ? OR c.name LIKE ? OR r.room_type LIKE ?)")
        pattern = f"%{query.strip()[:120]}%"
        params.extend([pattern, pattern, pattern])
    where = " AND ".join(clauses)
    with database.connect() as db:
        total = db.execute(
            f"SELECT COUNT(*) n FROM reservations r LEFT JOIN clients c ON c.id=r.client_id WHERE {where}", params
        ).fetchone()["n"]
        rows = db.execute(
            f"SELECT r.*,c.name client_name FROM reservations r LEFT JOIN clients c ON c.id=r.client_id WHERE {where} "
            "ORDER BY r.arrival,r.public_id LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
    return {"items": [database.row_dict(row) for row in rows], "page": page, "page_size": page_size, "total": total}


def _reservation_price(data: ReservationPriceInput) -> dict:
    from datetime import date
    from .quoting import QuoteError, price_stay
    try:
        arrival = date.fromisoformat(data.arrival)
        departure = date.fromisoformat(data.departure)
    except ValueError as exc:
        raise HTTPException(400, "Dates de séjour invalides.") from exc
    if departure <= arrival:
        raise HTTPException(400, "Le départ doit être postérieur à l’arrivée.")
    if data.adults + data.children < 1:
        raise HTTPException(400, "Renseigne au moins un voyageur pour calculer le séjour.")
    room_type = data.room_type.strip().upper()
    try:
        result = price_stay(
            room_type, data.arrival, data.departure, data.rooms, data.adults, data.children,
            infants=data.infants, breakfast=data.include_breakfast, parking_spaces=data.parking_spaces,
            offer_choice="NONE", check_stock=False,
        )
    except QuoteError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    pricing = result["pricing"]
    tax_included = pricing.get("total_cents") is not None
    return {
        "nights": pricing["nights"], "room_subtotal_cents": pricing["room_subtotal_cents"],
        "breakfast_cents": pricing["breakfast_cents"], "parking_cents": pricing["parking_cents"],
        "taxes_cents": pricing["taxes_cents"],
        "total_cents": pricing["total_cents"] if tax_included else pricing["total_cents_before_taxes"],
        "tax_included": tax_included, "seasons": pricing["seasons"],
    }


@app.post("/api/reservations/price")
def preview_reservation_price(data: ReservationPriceInput, _: dict = Depends(auth.current_user)):
    return _reservation_price(data)


@app.post("/api/reservations")
def create_reservation(data: ReservationInput, user: dict = Depends(auth.current_user)):
    from datetime import date
    from uuid import uuid4
    try:
        arrival = date.fromisoformat(data.arrival)
        departure = date.fromisoformat(data.departure)
    except ValueError as exc:
        raise HTTPException(400, "Dates de séjour invalides.") from exc
    if departure <= arrival:
        raise HTTPException(400, "Le départ doit être postérieur à l’arrivée.")
    room_type = data.room_type.strip().upper()
    if data.status not in {"A_CONFIRMER","CONFIRMEE","SEJOUR_REALISE"}:
        raise HTTPException(400, "Statut initial non autorisé.")
    _validate_reservation_timeline(data.status, arrival, departure)
    pricing = _reservation_price(data)
    public_id = "AZR-" + date.today().strftime("%Y%m%d") + "-" + uuid4().hex[:6].upper()
    try:
        with database.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            category=db.execute("SELECT stock,max_guests FROM room_types WHERE code=? AND active=1",(room_type,)).fetchone()
            if not category:
                raise HTTPException(400,"Catégorie de chambre inconnue.")
            if data.adults+data.children>category["max_guests"]*data.rooms:
                raise HTTPException(400,"Le nombre de voyageurs dépasse la capacité des chambres.")
            if data.status in {"CONFIRMEE","SEJOUR_REALISE"}:
                day=arrival
                while day<departure:
                    occupied=db.execute("SELECT COALESCE(SUM(rooms),0) n FROM reservations WHERE room_type=? AND status IN ('CONFIRMEE','SEJOUR_REALISE') AND arrival<=? AND departure>?",(room_type,day.isoformat(),day.isoformat())).fetchone()["n"]
                    if occupied+data.rooms>category["stock"]:
                        raise HTTPException(409,f"Capacité dépassée en {room_type} pour la nuit du {day.isoformat()}.")
                    from datetime import timedelta
                    day+=timedelta(days=1)
            client=db.execute("SELECT id FROM clients WHERE email=? LIMIT 1",(data.client_email.strip().lower(),)).fetchone() if data.client_email.strip() else None
            if client:
                client_id=client["id"]
                db.execute("UPDATE clients SET name=?,phone=CASE WHEN ?<>'' THEN ? ELSE phone END WHERE id=?",
                           (data.client_name.strip(),data.client_phone.strip(),data.client_phone.strip(),client_id))
            else:
                client_id=db.execute("INSERT INTO clients(name,email,phone) VALUES(?,?,?)",
                                     (data.client_name.strip(),data.client_email.strip().lower(),data.client_phone.strip())).lastrowid
            db.execute("INSERT INTO reservations(public_id,client_id,arrival,departure,room_type,rooms,adults,children,infants,status,total_cents,breakfast,parking_spaces,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(public_id,client_id,data.arrival,data.departure,room_type,data.rooms,data.adults,data.children,data.infants,data.status,pricing["total_cents"],int(data.include_breakfast),data.parking_spaces,data.note.strip()))
            db.execute("INSERT INTO journal(level,operation,message) VALUES('INFO','RESERVATION_MANUELLE',?)",(f"Séjour {public_id} créé par {user['email']} · statut {data.status}.",))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500,f"La réservation n’a pas été enregistrée : {exc}") from exc
    return {"ok":True,"public_id":public_id,"total_cents":pricing["total_cents"],"tax_included":pricing["tax_included"]}


@app.patch("/api/reservations/{public_id}/status")
def update_reservation_status(public_id: str, data: StatusInput, user: dict = Depends(auth.current_user)):
    allowed={"A_CONFIRMER","CONFIRMEE","SEJOUR_REALISE","ANNULEE","NO_SHOW"}
    if data.status not in allowed:
        raise HTTPException(400,"Statut de séjour non autorisé.")
    with database.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        reservation=db.execute("SELECT * FROM reservations WHERE public_id=? AND is_simulation=0",(public_id,)).fetchone()
        if not reservation:
            raise HTTPException(404,"Réservation introuvable.")
        _validate_reservation_timeline(data.status, date.fromisoformat(reservation["arrival"]), date.fromisoformat(reservation["departure"]))
        if data.status in {"CONFIRMEE","SEJOUR_REALISE"}:
            category=db.execute("SELECT stock FROM room_types WHERE code=?",(reservation["room_type"],)).fetchone()
            day=date.fromisoformat(reservation["arrival"]); end=date.fromisoformat(reservation["departure"])
            from datetime import timedelta
            while day<end:
                occupied=db.execute("SELECT COALESCE(SUM(rooms),0) n FROM reservations WHERE room_type=? AND status IN ('CONFIRMEE','SEJOUR_REALISE') AND public_id<>? AND arrival<=? AND departure>?",(reservation["room_type"],public_id,day.isoformat(),day.isoformat())).fetchone()["n"]
                if occupied+reservation["rooms"]>category["stock"]:
                    raise HTTPException(409,f"Capacité dépassée pour la nuit du {day.isoformat()}.")
                day+=timedelta(days=1)
        db.execute("UPDATE reservations SET status=? WHERE public_id=?",(data.status,public_id))
        db.execute("INSERT INTO journal(level,operation,message) VALUES('INFO','STATUT_RESERVATION',?)",(f"{public_id} → {data.status} par {user['email']}.",))
    return {"ok":True,"status":data.status}


@app.post("/api/simulation/generate")
def generate_simulation(_: dict = Depends(auth.current_user)):
    try:
        from .simulation import run_once
        return run_once()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, f"La simulation n’a pas été générée : {exc}") from exc


@app.get("/api/simulation/summary")
def simulation_summary(_: dict = Depends(auth.current_user)):
    with database.connect() as db:
        months = db.execute("SELECT * FROM simulation_monthly ORDER BY month").fetchall()
        inventory = db.execute(
            "SELECT room_type,ROUND(AVG(occupancy_rate)*100,1) occupancy_percent,MAX(occupied_rooms) peak_occupied "
            "FROM simulation_inventory GROUP BY room_type ORDER BY room_type"
        ).fetchall()
        reservations_count = db.execute("SELECT COUNT(*) n FROM simulation_reservations").fetchone()["n"]
        realized = db.execute("SELECT COUNT(*) n FROM simulation_reservations WHERE status='REALISEE'").fetchone()["n"]
        cancelled = db.execute("SELECT COUNT(*) n FROM simulation_reservations WHERE status='ANNULEE'").fetchone()["n"]
        no_shows = db.execute("SELECT COUNT(*) n FROM simulation_reservations WHERE status='NO_SHOW'").fetchone()["n"]
        revenue = db.execute("SELECT COALESCE(SUM(room_revenue_cents),0) n FROM simulation_monthly").fetchone()["n"]
    return {"reservations":reservations_count,"realized":realized,"cancelled":cancelled,"no_shows":no_shows,"room_revenue_cents":revenue,"months":[database.row_dict(x) for x in months],"categories":[database.row_dict(x) for x in inventory]}


@app.post("/api/simulation/forecast/generate")
def generate_forecast(_: dict = Depends(auth.current_user)):
    try:
        from .forecast import generate_once
        return generate_once()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, f"Les réservations du scénario n’ont pas été générées : {exc}") from exc


@app.get("/api/simulation/forecast")
def forecast_summary(_: dict = Depends(auth.current_user)):
    from .forecast import summary
    return summary()
