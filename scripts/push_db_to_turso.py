"""Copy the local SQLite database (account, reservations, history, requests) into Turso.

    python scripts/push_db_to_turso.py      # reads TURSO_DATABASE_URL / TURSO_AUTH_TOKEN from turso.env

Rows with the same primary key are replaced, so it can be run again safely.
"""
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Credentials live in turso.env (gitignored) so the local app keeps using its SQLite file.
turso_env = ROOT / "turso.env"
if turso_env.exists():
    for line in turso_env.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            if value.strip():
                os.environ[key.strip()] = value.strip().strip('"').strip("'")
local_path = Path(os.getenv("AZUR_DB_PATH", "data/hotel_azur.sqlite3"))
local_path = local_path if local_path.is_absolute() else ROOT / local_path

if not os.getenv("TURSO_DATABASE_URL"):
    sys.exit("Colle TURSO_DATABASE_URL et TURSO_AUTH_TOKEN dans turso.env.")

from app import database  # noqa: E402  (remote mode because TURSO_DATABASE_URL is set)

ORDER = ["settings", "app_migrations", "room_types", "offers", "clients", "local_users", "requests",
         "simulation_clients", "simulation_reservations", "simulation_inventory", "simulation_monthly",
         "forecast_runs", "forecast_reservations", "forecast_inventory", "forecast_monthly",
         "reservations", "demo_reservation_imports", "quotes", "journal"]

database.initialize()
source = sqlite3.connect(local_path)
for table in ORDER:
    columns = [row[1] for row in source.execute(f"PRAGMA table_info({table})")]
    if not columns:
        continue
    rows = source.execute(f"SELECT {','.join(columns)} FROM {table}").fetchall()
    sql = f"INSERT OR REPLACE INTO {table}({','.join(columns)}) VALUES({','.join('?' * len(columns))})"
    with database.connect() as db:
        db.execute("PRAGMA defer_foreign_keys = ON")
        db.executemany(sql, rows)
    print(f"{table:28} {len(rows):6} lignes")
print("Base copiée dans Turso.")
