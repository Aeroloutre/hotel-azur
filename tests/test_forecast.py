import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from app import database, forecast


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "forecast.sqlite3"
        self.path.touch()
        self.path_setting = patch("app.database.database_path", return_value=self.path)
        self.path_setting.start()
        database.initialize()
        with database.connect() as db:
            db.execute("UPDATE settings SET value=?,source='VALIDEE' WHERE key='taxes_json'", (json.dumps({"per_person_per_night_eur":2.5,"max_taxable_nights":2}),))
            client = db.execute("INSERT INTO simulation_clients(public_id,name,segment,email) VALUES('SIM-CLT-00001','Client fictif','INDIVIDUEL','demo@example-fictif.invalid')").lastrowid
            start = date(2025, 11, 24)
            end = start + timedelta(days=365)
            day = start
            while day < end:
                for code, stock in (("STANDARD",30),("SUPERIEURE",20),("SUITE_VUE_MER",10)):
                    db.execute("INSERT INTO simulation_inventory(stay_date,room_type,total_rooms,occupied_rooms,available_rooms,occupancy_rate) VALUES(?,?,?,?,?,?)", (day.isoformat(),code,stock,0,stock,0))
                day += timedelta(days=1)
            db.executemany(
                "INSERT INTO simulation_reservations(public_id,client_id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents,discount_cents,offer_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    ("SIM-RES-000001",client,"2025-11-01","2025-11-24","2025-11-27","SUITE_VUE_MER",1,2,1,"REALISEE",72000,0,""),
                    ("SIM-RES-000002",client,"2025-11-02","2025-11-25","2025-11-27","STANDARD",1,2,0,"ANNULEE",0,0,""),
                    ("SIM-RES-000003",client,"2025-11-03","2025-11-26","2025-11-27","SUITE_VUE_MER",1,2,1,"NO_SHOW",0,0,""),
                ],
            )

    def tearDown(self):
        self.path_setting.stop()
        self.temp.cleanup()

    def test_forecast_replays_previous_year_separately_and_applies_capped_tax(self):
        result = forecast.generate_once(date(2026, 11, 25))
        self.assertEqual((result["period_start"], result["period_end"]), ("2026-11-25", "2027-11-24"))
        self.assertEqual(result["source_start"], "2025-11-24")
        self.assertEqual((result["reservations"], result["forecast_stays"], result["cancellations"], result["no_shows"]), (3, 1, 2, 0))
        with database.connect() as db:
            rows = {r["public_id"]: dict(r) for r in db.execute("SELECT * FROM forecast_reservations")}
            self.assertEqual(rows["FCT-000001"]["tax_amount_cents"], 1000)  # 2 adults × 2 nights × €2.50; child exempt
            self.assertEqual(rows["FCT-000002"]["tax_amount_cents"], 0)
            self.assertEqual(rows["FCT-000003"]["status"], "ANNULEE_SIMULEE")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM forecast_inventory").fetchone()[0], 1095)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM simulation_reservations").fetchone()[0], 3)
        with self.assertRaises(ValueError):
            forecast.generate_once(date(2026, 11, 25))


if __name__ == "__main__":
    unittest.main()
