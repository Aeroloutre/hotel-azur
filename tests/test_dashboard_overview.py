from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app import database
from app.main import overview


class DashboardOverviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"AZUR_DB_PATH": str(Path(self.temp.name) / "dashboard.sqlite3")})
        self.env.start()
        database.initialize()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_ignored_threads_and_cancelled_quotes_do_not_pollute_home_metrics(self):
        today = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        with database.connect() as db:
            ignored = db.execute(
                "INSERT INTO requests(source,subject,body,language,intent,priority,status,summary,created_at,updated_at) "
                "VALUES('GMAIL','Alias','Message personnel','fr','AUTRE','NORMALE','IGNORE','Alias exclu',?,?)",
                (today, today),
            ).lastrowid
            active = db.execute(
                "INSERT INTO requests(source,subject,body,language,intent,priority,status,summary,created_at,updated_at) "
                "VALUES('GMAIL','Demande client','Demande hôtel','fr','RESERVATION','NORMALE','A_QUALIFIER','À préciser',?,?)",
                (today, today),
            ).lastrowid
            db.execute(
                "INSERT INTO quotes(public_id,request_id,arrival,departure,details_json,total_cents,status,pdf_path) "
                "VALUES('CANCELLED',?,'2030-01-01','2030-01-02','{}',1000,'ANNULEE','cancelled.pdf')",
                (ignored,),
            )
            db.execute(
                "INSERT INTO quotes(public_id,request_id,arrival,departure,details_json,total_cents,status,pdf_path) "
                "VALUES('ACTIVE',?,'2030-01-01','2030-01-02','{}',1000,'INDICATIF','active.pdf')",
                (active,),
            )
            db.execute("INSERT INTO journal(level,operation,message,request_id) VALUES('INFO','IGNORED','Alias',?)", (ignored,))
            db.execute("INSERT INTO journal(level,operation,message,request_id) VALUES('INFO','ACTIVE','Demande',?)", (active,))

        result = overview()
        self.assertEqual(result["metrics"]["pending"], 1)
        self.assertEqual(result["metrics"]["today"], 1)
        self.assertEqual(result["metrics"]["quotes"], 1)
        self.assertEqual([row["subject"] for row in result["recent_requests"]], ["Demande client"])
        self.assertEqual([row["operation"] for row in result["recent_activity"]], ["ACTIVE"])

    def test_home_inventory_reports_a_consistent_total_room_count(self):
        result = overview()
        metrics = result["metrics"]
        first_day = result["inventory"][0]
        category_total = sum(category["total"] for category in first_day["categories"])
        self.assertEqual(metrics["total_rooms"], category_total)
        self.assertEqual(
            metrics["occupied_rooms_today"] + metrics["available_rooms_today"],
            metrics["total_rooms"],
        )


if __name__ == "__main__":
    unittest.main()
