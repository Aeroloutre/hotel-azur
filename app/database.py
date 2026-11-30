"""Storage layer: a local SQLite file, or a hosted Turso (libSQL) database.

Both speak the same SQLite dialect, so the rest of the code is identical:
- local / Docker: `AZUR_DB_PATH` (default data/hotel_azur.sqlite3);
- Vercel: `TURSO_DATABASE_URL` + `TURSO_AUTH_TOKEN` (free tier), reached over
  HTTP with the Hrana v2 protocol, so no native dependency is needed.
"""
from __future__ import annotations

import base64
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .config import ROOT

ZONE_C_CALENDAR_DEFAULT = '[{"start":"2026-09-01","end":"2026-10-16","season":"BASSE_SAISON"},{"start":"2026-10-17","end":"2026-11-01","season":"HAUTE_SAISON"},{"start":"2026-11-02","end":"2026-12-18","season":"BASSE_SAISON"},{"start":"2026-12-19","end":"2027-01-03","season":"HAUTE_SAISON"},{"start":"2027-01-04","end":"2027-02-05","season":"BASSE_SAISON"},{"start":"2027-02-06","end":"2027-02-21","season":"HAUTE_SAISON"},{"start":"2027-02-22","end":"2027-04-02","season":"BASSE_SAISON"},{"start":"2027-04-03","end":"2027-04-18","season":"HAUTE_SAISON"},{"start":"2027-04-19","end":"2027-07-02","season":"BASSE_SAISON"},{"start":"2027-07-03","end":"2027-09-01","season":"HAUTE_SAISON"},{"start":"2027-09-02","end":"2027-10-22","season":"BASSE_SAISON"},{"start":"2027-10-23","end":"2027-11-07","season":"HAUTE_SAISON"},{"start":"2027-11-08","end":"2027-12-17","season":"BASSE_SAISON"},{"start":"2027-12-18","end":"2028-01-02","season":"HAUTE_SAISON"},{"start":"2028-01-03","end":"2028-02-11","season":"BASSE_SAISON"},{"start":"2028-02-12","end":"2028-02-27","season":"HAUTE_SAISON"},{"start":"2028-02-28","end":"2028-04-14","season":"BASSE_SAISON"},{"start":"2028-04-15","end":"2028-05-01","season":"HAUTE_SAISON"},{"start":"2028-05-02","end":"2028-07-03","season":"BASSE_SAISON"}]'

HOTEL_FACTS_DEFAULT = {
    "check_in": "À partir de 15:00",
    "check_out": "Avant 11:00",
    "reception_hours": "24 h/24",
    "room_capacities": {"STANDARD": 2, "SUPERIEURE": 2, "SUITE_VUE_MER": 4},
    "room_categories": {
        "STANDARD": {"surface_m2": 20, "bedding": "un lit double de 160 cm", "features": "douche privative, espace bureau, climatisation, Wi-Fi, coffre-fort", "capacity": 2},
        "SUPERIEURE": {"surface_m2": 26, "bedding": "un lit king size de 180 cm", "features": "coin lecture, douche privative, plateau de courtoisie, climatisation, Wi-Fi, coffre-fort", "capacity": 2},
        "SUITE_VUE_MER": {"surface_m2": 40, "bedding": "un lit king size de 180 cm et un canapé-lit double", "features": "chambre séparée, salon distinct, balcon avec vue mer garantie, salle de bain, climatisation, Wi-Fi", "capacity": 4, "sea_view_guaranteed": True},
    },
    "sea_view_policy": {"guaranteed_category": "SUITE_VUE_MER", "other_categories": "confirmation_required"},
    "special_requests": "Les demandes particulières sont étudiées au cas par cas et restent soumises à vérification de faisabilité et de disponibilité.",
    "breakfast_hours": {"weekdays": "07:00–10:00", "weekends": "07:30–10:30", "early_service_on_request": True},
    "spa": {"soins_massages": "Réservation recommandée", "espace_bien_etre": "Accès sur réservation", "annulation_gratuite": "Jusqu’à 24 h avant", "annulation_tardive": "50 % du montant facturé", "age_minimum": 16},
    "restaurant": {"service": "À la carte", "formule_dejeuner_diner": False, "menu_enfant": False},
    "restaurant_table_reservation": "recommended",
    "baby_cot": {"available": True, "fee_eur": 0, "reservation_required": True, "baby_excluded_from_room_capacity": True, "eligible_room_types": ["STANDARD", "SUPERIEURE"]},
    "pets": {"accepted": True, "fee_eur": 0, "max_per_room": 1, "max_weight_kg": 10, "advance_notice": True, "restricted_areas": ["restaurant", "spa"]},
    "airport_transfer": {"available": True, "price_per_trip_eur": 35, "unit": "par trajet et par véhicule"},
    "early_checkin_luggage_storage": {"available": True, "fee_eur": 0},
    "late_checkout": {"until": "14:00", "price_per_room_eur": 30},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'A_CONFIGURER', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS app_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS room_types (code TEXT PRIMARY KEY, label TEXT NOT NULL, stock INTEGER NOT NULL CHECK(stock >= 0), max_guests INTEGER NOT NULL CHECK(max_guests > 0), active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS offers (code TEXT PRIMARY KEY, label TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0, conditions_json TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS clients (id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'MANUEL', source_message_id TEXT UNIQUE, thread_id TEXT,
    client_id INTEGER REFERENCES clients(id), subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'fr', intent TEXT NOT NULL DEFAULT 'A_QUALIFIER', priority TEXT NOT NULL DEFAULT 'NORMALE',
    status TEXT NOT NULL DEFAULT 'A_QUALIFIER', summary TEXT NOT NULL DEFAULT '', analysis_json TEXT NOT NULL DEFAULT '{}',
    missing_json TEXT NOT NULL DEFAULT '[]', reply_text TEXT NOT NULL DEFAULT '', draft_id TEXT, error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY, public_id TEXT NOT NULL UNIQUE, client_id INTEGER REFERENCES clients(id), arrival TEXT NOT NULL,
    departure TEXT NOT NULL, room_type TEXT NOT NULL REFERENCES room_types(code), rooms INTEGER NOT NULL CHECK(rooms > 0),
    adults INTEGER NOT NULL DEFAULT 0, children INTEGER NOT NULL DEFAULT 0, infants INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL, total_cents INTEGER NOT NULL DEFAULT 0, breakfast INTEGER NOT NULL DEFAULT 0,
    parking_spaces INTEGER NOT NULL DEFAULT 0, is_simulation INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS demo_reservation_imports (forecast_reservation_id INTEGER PRIMARY KEY REFERENCES forecast_reservations(id), reservation_id INTEGER NOT NULL UNIQUE REFERENCES reservations(id), imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY, public_id TEXT NOT NULL UNIQUE, request_id INTEGER REFERENCES requests(id), client_id INTEGER REFERENCES clients(id),
    arrival TEXT NOT NULL, departure TEXT NOT NULL, details_json TEXT NOT NULL, total_cents INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR', status TEXT NOT NULL DEFAULT 'INDICATIF', pdf_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY, level TEXT NOT NULL, operation TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', request_id INTEGER REFERENCES requests(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS local_users (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, salt_hex TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS account_invitations (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, token_hash TEXT NOT NULL, created_by INTEGER REFERENCES local_users(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, expires_at INTEGER NOT NULL, used_at TEXT);
CREATE TABLE IF NOT EXISTS password_resets (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES local_users(id), token_hash TEXT NOT NULL UNIQUE, requested_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, used_at INTEGER);
CREATE TABLE IF NOT EXISTS simulation_clients (id INTEGER PRIMARY KEY, public_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, segment TEXT NOT NULL, email TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS simulation_reservations (
    id INTEGER PRIMARY KEY, public_id TEXT NOT NULL UNIQUE, client_id INTEGER NOT NULL REFERENCES simulation_clients(id),
    booking_date TEXT NOT NULL, arrival TEXT NOT NULL, departure TEXT NOT NULL, room_type TEXT NOT NULL, rooms INTEGER NOT NULL CHECK(rooms > 0),
    adults INTEGER NOT NULL, children INTEGER NOT NULL, status TEXT NOT NULL, room_amount_cents INTEGER NOT NULL,
    discount_cents INTEGER NOT NULL DEFAULT 0, offer_code TEXT NOT NULL DEFAULT '', source_label TEXT NOT NULL DEFAULT 'SIMULATION_FICTIVE');
CREATE TABLE IF NOT EXISTS simulation_inventory (stay_date TEXT NOT NULL, room_type TEXT NOT NULL, total_rooms INTEGER NOT NULL, occupied_rooms INTEGER NOT NULL, available_rooms INTEGER NOT NULL, occupancy_rate REAL NOT NULL, PRIMARY KEY(stay_date,room_type));
CREATE TABLE IF NOT EXISTS simulation_monthly (month TEXT PRIMARY KEY, room_nights_available INTEGER NOT NULL, room_nights_occupied INTEGER NOT NULL, occupancy_rate REAL NOT NULL, realized_stays INTEGER NOT NULL, cancellations INTEGER NOT NULL, no_shows INTEGER NOT NULL, room_revenue_cents INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS forecast_runs (id INTEGER PRIMARY KEY CHECK(id=1), source_start TEXT NOT NULL, source_end TEXT NOT NULL, period_start TEXT NOT NULL, period_end TEXT NOT NULL, reservations INTEGER NOT NULL, tax_per_guest_night_cents INTEGER NOT NULL, max_taxable_nights INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS forecast_reservations (
    id INTEGER PRIMARY KEY, public_id TEXT NOT NULL UNIQUE, source_reservation_id INTEGER NOT NULL UNIQUE REFERENCES simulation_reservations(id),
    booking_date TEXT NOT NULL, arrival TEXT NOT NULL, departure TEXT NOT NULL, room_type TEXT NOT NULL, rooms INTEGER NOT NULL CHECK(rooms > 0),
    adults INTEGER NOT NULL, children INTEGER NOT NULL, status TEXT NOT NULL, room_amount_cents INTEGER NOT NULL, tax_amount_cents INTEGER NOT NULL,
    discount_cents INTEGER NOT NULL DEFAULT 0, source_label TEXT NOT NULL DEFAULT 'PREVISION_FICTIVE');
CREATE TABLE IF NOT EXISTS forecast_inventory (stay_date TEXT NOT NULL, room_type TEXT NOT NULL, total_rooms INTEGER NOT NULL, occupied_rooms INTEGER NOT NULL, available_rooms INTEGER NOT NULL, occupancy_rate REAL NOT NULL, PRIMARY KEY(stay_date,room_type));
CREATE TABLE IF NOT EXISTS forecast_monthly (month TEXT PRIMARY KEY, room_nights_available INTEGER NOT NULL, room_nights_occupied INTEGER NOT NULL, occupancy_rate REAL NOT NULL, forecast_stays INTEGER NOT NULL, cancellations INTEGER NOT NULL, no_shows INTEGER NOT NULL, room_revenue_cents INTEGER NOT NULL, tax_revenue_cents INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests(status);
CREATE INDEX IF NOT EXISTS idx_requests_created ON requests(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_reservations_dates ON reservations(arrival, departure);
"""

SEED_SETTINGS = [
    ("hotel_name", "Hôtel Azur", "VALIDEE"),
    ("location", "Carnon, Hérault", "VALIDEE"),
    ("star_rating", "4", "VALIDEE"),
    ("rates_json", '{"STANDARD":{"BASSE_SAISON":12000,"HAUTE_SAISON":18000},"SUPERIEURE":{"BASSE_SAISON":16000,"HAUTE_SAISON":23000},"SUITE_VUE_MER":{"BASSE_SAISON":24000,"HAUTE_SAISON":32000}}', "VALIDEE"),
    ("breakfast_price_eur", "15", "VALIDEE"),
    ("breakfast_children_price_eur", "8", "VALIDEE"),
    ("parking_price_per_night_eur", "15", "SCENARIO_FICTIF"),
    ("season_calendar_json", ZONE_C_CALENDAR_DEFAULT, "VALIDEE"),
    ("taxes_json", '{"per_person_per_night_eur":2.5,"max_taxable_nights":7,"children_exempt":true}', "VALIDEE"),
    ("hotel_facts_json", json.dumps(HOTEL_FACTS_DEFAULT, ensure_ascii=False), "VALIDEE"),
    ("restaurant_prices_json", '[{"service":"Entrées","price_min_eur":12,"price_max_eur":18,"unit":"par plat"},{"service":"Plats","price_min_eur":20,"price_max_eur":32,"unit":"par plat"},{"service":"Desserts","price_min_eur":9,"price_max_eur":12,"unit":"par dessert"}]', "VALIDEE"),
    ("reservation_cancellation_json", '{"free_until_hours":48,"late_cancellation_charge":"first_night","no_show_charge":"first_night","group_rooms_from":10,"group_terms":"custom_quote"}', "SCENARIO_FICTIF"),
    ("restaurant_hours_json", '{"lunch":"12:00–14:00","dinner":"19:00–22:00"}', "SCENARIO_FICTIF"),
    ("accessible_rooms_json", '{"room_type":"STANDARD","rooms":2}', "SCENARIO_FICTIF"),
    ("spa_prices_json", '[{"service":"Accès espace bien-être · 2 h · client hôtel","price_eur":18,"unit":"par personne"},{"service":"Accès espace bien-être · 2 h · client extérieur","price_eur":25,"unit":"par personne"},{"service":"Accès espace bien-être · journée · client hôtel","price_eur":30,"unit":"par personne"},{"service":"Massage relaxant · 30 min","price_eur":45,"unit":"par soin"},{"service":"Massage relaxant · 60 min","price_eur":80,"unit":"par soin"},{"service":"Soin du visage · 60 min","price_eur":75,"unit":"par soin"},{"service":"Gommage corporel · 30 min","price_eur":45,"unit":"par soin"},{"service":"Escapade détente · accès 2 h + massage 30 min","price_eur":55,"unit":"par personne"},{"service":"Parenthèse bien-être · accès 2 h + massage 60 min","price_eur":90,"unit":"par personne"},{"service":"Journée relaxation · accès journée + soin visage","price_eur":95,"unit":"par personne"}]', "VALIDEE"),
]


# --------------------------------------------------------------------------- rows

class Row(dict):
    """dict row that also supports positional access like sqlite3.Row."""

    def __getitem__(self, key):  # type: ignore[override]
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def row_dict(row) -> dict:
    return {key: row[key] for key in row.keys()}


# --------------------------------------------------------------------------- Turso (Hrana over HTTP)

def _arg(value: Any) -> dict:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode().rstrip("=")}
    return {"type": "text", "value": str(value)}


def _value(cell: dict) -> Any:
    kind = cell.get("type")
    if kind == "integer":
        return int(cell["value"])
    if kind == "float":
        return float(cell["value"])
    if kind == "text":
        return cell["value"]
    if kind == "blob":
        data = cell.get("base64", "")
        return base64.b64decode(data + "=" * (-len(data) % 4))
    return None


def _stmt(sql: str, params: Any = ()) -> dict:
    stmt: dict = {"sql": sql}
    if isinstance(params, dict):
        stmt["named_args"] = [{"name": (k if k[:1] in ":@$" else ":" + k), "value": _arg(v)} for k, v in params.items()]
    elif params:
        stmt["args"] = [_arg(v) for v in params]
    return stmt


class _Cursor:
    def __init__(self, rows: list[Row], rowcount: int = -1, lastrowid: int | None = None):
        self._rows, self.rowcount, self.lastrowid = rows, rowcount, lastrowid

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def __iter__(self):
        return iter(self.fetchall())


class TursoConnection:
    """Minimal sqlite3-like connection; one interactive transaction per `connect()` block."""

    def __init__(self, url: str, token: str):
        self.base = url.replace("libsql://", "https://", 1).rstrip("/")
        self.token = token
        self.baton: str | None = None
        self.in_tx = False

    def _pipeline(self, requests: list[dict]) -> list[dict]:
        body = json.dumps({"baton": self.baton, "requests": requests}).encode()
        req = Request(self.base + "/v2/pipeline", data=body, method="POST",
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        try:
            with urlopen(req, timeout=30) as response:
                data = json.loads(response.read())
        except HTTPError as exc:
            raise sqlite3.OperationalError(f"Turso HTTP {exc.code}: {exc.read()[:300]!r}") from exc
        self.baton = data.get("baton")
        if data.get("base_url"):
            self.base = data["base_url"].rstrip("/")
        results = data.get("results", [])
        for result in results:
            if result.get("type") == "error":
                message = result.get("error", {}).get("message", "erreur Turso")
                if "UNIQUE" in message or "constraint" in message.lower():
                    raise sqlite3.IntegrityError(message)
                raise sqlite3.OperationalError(message)
        return results

    def _run(self, steps: list[dict]) -> list[dict]:
        prefix = [] if self.in_tx else [{"type": "execute", "stmt": {"sql": "BEGIN"}}]
        self.in_tx = True
        results = self._pipeline(prefix + steps)
        return results[len(prefix):]

    @staticmethod
    def _cursor(result: dict) -> _Cursor:
        res = result.get("response", {}).get("result", {})
        cols = [c.get("name") or "" for c in res.get("cols", [])]
        rows = [Row(zip(cols, (_value(cell) for cell in row))) for row in res.get("rows", [])]
        last = res.get("last_insert_rowid")
        return _Cursor(rows, int(res.get("affected_row_count", 0)), int(last) if last is not None else None)

    def execute(self, sql: str, params: Any = ()) -> _Cursor:
        if sql.strip().upper().startswith("PRAGMA JOURNAL_MODE") or sql.strip().upper().startswith("PRAGMA FOREIGN_KEYS"):
            return _Cursor([])
        return self._cursor(self._run([{"type": "execute", "stmt": _stmt(sql, params)}])[0])

    def executemany(self, sql: str, seq) -> _Cursor:
        items = list(seq)
        total = 0
        for start in range(0, len(items), 200):
            chunk = items[start:start + 200]
            for result in self._run([{"type": "execute", "stmt": _stmt(sql, p)} for p in chunk]):
                total += self._cursor(result).rowcount
        return _Cursor([], total)

    def executescript(self, script: str) -> None:
        self._run([{"type": "sequence", "sql": script}])

    def commit(self) -> None:
        if self.in_tx:
            self._pipeline([{"type": "execute", "stmt": {"sql": "COMMIT"}}, {"type": "close"}])
        self.in_tx, self.baton = False, None

    def rollback(self) -> None:
        if self.in_tx:
            try:
                self._pipeline([{"type": "execute", "stmt": {"sql": "ROLLBACK"}}, {"type": "close"}])
            except Exception:
                pass
        self.in_tx, self.baton = False, None

    def close(self) -> None:
        self.rollback()


# --------------------------------------------------------------------------- connection

def remote() -> bool:
    return bool(os.getenv("TURSO_DATABASE_URL", "").strip())


def database_path() -> Path:
    path = Path(os.getenv("AZUR_DB_PATH", "data/hotel_azur.sqlite3"))
    if not path.is_absolute():
        path = ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def connect() -> Iterator[Any]:
    if remote():
        connection: Any = TursoConnection(os.environ["TURSO_DATABASE_URL"].strip(), os.getenv("TURSO_AUTH_TOKEN", "").strip())
    else:
        connection = sqlite3.connect(database_path(), timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize() -> None:
    """Create tables and default reference data (idempotent, cheap on an existing base)."""
    with connect() as db:
        db.executescript(SCHEMA)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(reservations)").fetchall()}
        if "breakfast" not in columns:
            db.execute("ALTER TABLE reservations ADD COLUMN breakfast INTEGER NOT NULL DEFAULT 0")
        if "parking_spaces" not in columns:
            db.execute("ALTER TABLE reservations ADD COLUMN parking_spaces INTEGER NOT NULL DEFAULT 0")
        db.executemany(
            "INSERT OR IGNORE INTO room_types(code,label,stock,max_guests) VALUES(?,?,?,?)",
            [("STANDARD", "Standard", 30, 2), ("SUPERIEURE", "Supérieure", 20, 2), ("SUITE_VUE_MER", "Suite Vue Mer", 10, 4)],
        )
        db.executemany(
            "INSERT OR IGNORE INTO offers(code,label,active,conditions_json) VALUES(?,?,1,?)",
            [("FOURTH_NIGHT", "Quatrième nuit offerte", '{"season":"BASSE_SAISON","audience":"INDIVIDUEL","night":4,"minimum_nights":4,"exclusive_with":"UPGRADE"}'),
             ("UPGRADE", "Surclassement dès 4 nuits", '{"minimum_nights":4,"requires_human_availability":true,"exclusive_with":"FOURTH_NIGHT"}')],
        )
        db.executemany("INSERT OR IGNORE INTO settings(key,value,source) VALUES(?,?,?)", SEED_SETTINGS)


def import_forecast_reservations(db) -> int:
    """Copy the fictional upcoming scenario into the operational reservation ledger (once per row)."""
    # A no-show is only known after arrival: in the upcoming period it is a cancellation.
    db.execute("UPDATE forecast_reservations SET status='ANNULEE_SIMULEE' WHERE status='NO_SHOW_SIMULE'")
    db.execute(
        "UPDATE forecast_monthly SET cancellations=(SELECT COUNT(*) FROM forecast_reservations f WHERE f.arrival>=forecast_monthly.month "
        "AND f.arrival<date(forecast_monthly.month,'+1 month') AND f.status='ANNULEE_SIMULEE'), no_shows=0")
    rows = db.execute(
        "SELECT f.*,sc.name client_name,sc.email client_email FROM forecast_reservations f "
        "JOIN simulation_reservations s ON s.id=f.source_reservation_id JOIN simulation_clients sc ON sc.id=s.client_id "
        "WHERE NOT EXISTS (SELECT 1 FROM demo_reservation_imports i WHERE i.forecast_reservation_id=f.id) ORDER BY f.id"
    ).fetchall()
    for source in rows:
        client = db.execute("SELECT id FROM clients WHERE email=? ORDER BY id LIMIT 1", (source["client_email"],)).fetchone()
        client_id = client["id"] if client else db.execute(
            "INSERT INTO clients(name,email) VALUES(?,?)", (source["client_name"], source["client_email"])).lastrowid
        status = "CONFIRMEE" if source["status"] == "PREVISIONNELLE" else "ANNULEE"
        total = max(0, source["room_amount_cents"] + source["tax_amount_cents"] - source["discount_cents"])
        reservation_id = db.execute(
            "INSERT INTO reservations(public_id,client_id,arrival,departure,room_type,rooms,adults,children,status,total_cents,is_simulation,note,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,0,'',?)",
            (f"AZR-{source['arrival'].replace('-', '')}-{source['id']:05d}", client_id, source["arrival"], source["departure"],
             source["room_type"], source["rooms"], source["adults"], source["children"], status, total, source["booking_date"] + " 12:00:00"),
        ).lastrowid
        db.execute("INSERT INTO demo_reservation_imports(forecast_reservation_id,reservation_id) VALUES(?,?)", (source["id"], reservation_id))
    return len(rows)


def log(db, level: str, operation: str, message: str, request_id: int | None = None) -> None:
    db.execute("INSERT INTO journal(level,operation,message,request_id) VALUES(?,?,?,?)", (level, operation, message[:1500], request_id))
