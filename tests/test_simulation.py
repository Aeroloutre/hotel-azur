import sqlite3
import unittest

from app.simulation import END, ROOMS, START, generate


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript("""
            CREATE TABLE simulation_clients(id INTEGER PRIMARY KEY, public_id TEXT, name TEXT, segment TEXT, email TEXT);
            CREATE TABLE simulation_reservations(id INTEGER PRIMARY KEY, public_id TEXT, client_id INTEGER, booking_date TEXT, arrival TEXT, departure TEXT, room_type TEXT, rooms INTEGER, adults INTEGER, children INTEGER, status TEXT, room_amount_cents INTEGER, discount_cents INTEGER DEFAULT 0, offer_code TEXT DEFAULT '', source_label TEXT DEFAULT 'SIMULATION_FICTIVE');
            CREATE TABLE simulation_inventory(stay_date TEXT, room_type TEXT, total_rooms INTEGER, occupied_rooms INTEGER, available_rooms INTEGER, occupancy_rate REAL, PRIMARY KEY(stay_date,room_type));
            CREATE TABLE simulation_monthly(month TEXT PRIMARY KEY, room_nights_available INTEGER, room_nights_occupied INTEGER, occupancy_rate REAL, realized_stays INTEGER, cancellations INTEGER, no_shows INTEGER, room_revenue_cents INTEGER);
        """)

    def tearDown(self):
        self.db.close()

    def test_full_year_simulation_respects_capacity_and_stays_fictional(self):
        result = generate(self.db)
        self.assertEqual(result["period_start"], START.isoformat())
        self.assertEqual(result["period_end"], END.isoformat())
        self.assertEqual(result["days"], 365)
        self.assertEqual(result["inventory_rows"], 1095)
        self.assertEqual(result["group_events"], 5)
        self.assertGreater(result["reservations"], 0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM simulation_inventory").fetchone()[0], 1095)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM simulation_monthly").fetchone()[0], 12)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM simulation_reservations r JOIN simulation_clients c ON c.id=r.client_id WHERE c.segment='GROUPE'").fetchone()[0], 5)
        self.assertGreater(self.db.execute("SELECT COUNT(*) FROM simulation_clients WHERE segment='FAMILLE'").fetchone()[0], 0)
        for row in self.db.execute("SELECT stay_date,room_type,total_rooms,occupied_rooms,available_rooms FROM simulation_inventory"):
            self.assertLessEqual(row[3], ROOMS[row[1]]["stock"])
            self.assertEqual(row[2] - row[3], row[4])
            counted = self.db.execute("SELECT COALESCE(SUM(rooms),0) FROM simulation_reservations WHERE status='REALISEE' AND room_type=? AND arrival<=? AND departure>?", (row[1],row[0],row[0])).fetchone()[0]
            self.assertEqual(counted, row[3])
        for row in self.db.execute("SELECT booking_date,arrival,departure,room_type,rooms,adults,children,status,source_label,discount_cents,offer_code FROM simulation_reservations"):
            self.assertLess(row[0], row[1])
            self.assertGreater(row[2], row[1])
            self.assertLessEqual(row[5] + row[6], ROOMS[row[3]]["max_guests"] * row[4])
            self.assertEqual(row[8], "SIMULATION_FICTIVE")
            if row[9]:
                self.assertEqual(row[10],"FOURTH_NIGHT")
                self.assertEqual(row[7],"REALISEE")


if __name__ == "__main__":
    unittest.main()
