from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from app import database
from app.main import _validate_reservation_timeline
from app.inventory import alternatives, check_accessible_availability, check_availability


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"AZUR_DB_PATH": str(Path(self.temp.name) / "test.sqlite3")})
        self.env.start()
        database.initialize()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_confirmed_reservations_remove_stock_and_return_available_alternative(self):
        with database.connect() as db:
            db.executemany(
                "INSERT INTO reservations(public_id,arrival,departure,room_type,rooms,status) VALUES(?,?,?,?,1,'CONFIRMEE')",
                [(f"FULL-{n}", "2030-06-01", "2030-06-03", "STANDARD") for n in range(30)],
            )
        result = check_availability("STANDARD", date(2030, 6, 1), date(2030, 6, 3), 1)
        self.assertFalse(result["available"])
        self.assertTrue(all(night["available"] == 0 for night in result["unavailable_nights"]))
        choices = alternatives("STANDARD", date(2030, 6, 1), date(2030, 6, 3), 1, 2)
        self.assertTrue(any(choice["arrival"] == "2030-06-01" and choice["room_type"] == "SUPERIEURE" for choice in choices))

    def test_cancelled_stays_do_not_block_stock(self):
        with database.connect() as db:
            db.execute(
                "INSERT INTO reservations(public_id,arrival,departure,room_type,rooms,status) VALUES('CANCELLED','2030-06-01','2030-06-03','STANDARD',30,'ANNULEE')"
            )
        result = check_availability("STANDARD", date(2030, 6, 1), date(2030, 6, 3), 1)
        self.assertTrue(result["available"])

    def test_accessible_room_inventory_counts_only_confirmed_pmr_allocations(self):
        start,end=date(2030,6,1),date(2030,6,3)
        self.assertTrue(check_accessible_availability(start,end,1)["available"])
        with database.connect() as db:
            db.executemany("INSERT INTO reservations(public_id,arrival,departure,room_type,rooms,status,note) VALUES(?,?,?,?,?,'CONFIRMEE',?)",[
                ("PMR-1","2030-06-01","2030-06-03","STANDARD",1,"PMR"),
                ("PMR-2","2030-06-01","2030-06-03","STANDARD",1,"PMR"),
            ])
        result=check_accessible_availability(start,end,1)
        self.assertFalse(result["available"])
        self.assertEqual(result["nights"][0]["booked_accessible"],2)

    def test_forecast_import_is_idempotent_and_maps_stays_to_operational_status(self):
        with database.connect() as db:
            db.execute("INSERT INTO simulation_clients(id,public_id,name,segment,email) VALUES(1,'SIM-C','Client fictif','INDIVIDUEL','scenario@example.invalid')")
            db.execute("INSERT INTO simulation_reservations(id,public_id,client_id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents) VALUES(1,'SIM-R',1,'2029-10-01','2030-06-01','2030-06-03','STANDARD',1,2,0,'REALISEE',20000)")
            db.execute("INSERT INTO forecast_reservations(id,public_id,source_reservation_id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents,tax_amount_cents) VALUES(1,'FCT-R',1,'2029-10-01','2030-06-01','2030-06-03','STANDARD',1,2,0,'PREVISIONNELLE',20000,1000)")
            db.execute("INSERT INTO simulation_reservations(id,public_id,client_id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents) VALUES(2,'SIM-N',1,'2029-10-02','2030-06-04','2030-06-06','STANDARD',1,2,0,'NO_SHOW',0)")
            db.execute("INSERT INTO forecast_reservations(id,public_id,source_reservation_id,booking_date,arrival,departure,room_type,rooms,adults,children,status,room_amount_cents,tax_amount_cents) VALUES(2,'FCT-N',2,'2029-10-02','2030-06-04','2030-06-06','STANDARD',1,2,0,'NO_SHOW_SIMULE',0,0)")
        for _ in range(2):  # idempotent
            with database.connect() as db:
                database.import_forecast_reservations(db)
        with database.connect() as db:
            rows = db.execute("SELECT r.public_id,r.status,r.total_cents,r.is_simulation,c.email FROM reservations r JOIN demo_reservation_imports i ON i.reservation_id=r.id JOIN clients c ON c.id=r.client_id ORDER BY r.public_id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual((rows[0]["status"],rows[0]["total_cents"],rows[0]["is_simulation"]), ("CONFIRMEE",21000,0))
            self.assertEqual((rows[1]["status"],rows[1]["is_simulation"]), ("ANNULEE",0))
            self.assertEqual(rows[0]["email"], "scenario@example.invalid")
            self.assertEqual(db.execute("SELECT status FROM forecast_reservations WHERE id=2").fetchone()["status"], "ANNULEE_SIMULEE")

    def test_future_stays_cannot_be_marked_as_no_show_or_already_realized(self):
        as_of=date(2026,11,26)
        with self.assertRaises(HTTPException):
            _validate_reservation_timeline("NO_SHOW",date(2026,12,8),date(2026,12,10),as_of)
        with self.assertRaises(HTTPException):
            _validate_reservation_timeline("SEJOUR_REALISE",date(2026,12,8),date(2026,12,10),as_of)
        _validate_reservation_timeline("NO_SHOW",as_of,as_of.replace(day=27),as_of)
        _validate_reservation_timeline("SEJOUR_REALISE",date(2026,11,24),as_of,as_of)

    def test_manual_standard_reservation_allows_two_adults_and_a_cot_baby(self):
        from app.main import ReservationInput, create_reservation
        data=ReservationInput(client_name="Sarah Petit",arrival="2030-06-01",departure="2030-06-03",room_type="STANDARD",rooms=1,adults=2,children=0,infants=1,status="A_CONFIRMER",note="Lit bébé gratuit")
        result=create_reservation(data,{"email":"reception@example.invalid"})
        with database.connect() as db:
            row=db.execute("SELECT adults,children,infants,note FROM reservations WHERE public_id=?",(result["public_id"],)).fetchone()
        self.assertEqual((row["adults"],row["children"],row["infants"]),(2,0,1))
        self.assertIn("Lit bébé",row["note"])


if __name__ == "__main__":
    unittest.main()
