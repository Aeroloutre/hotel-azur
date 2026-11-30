import unittest

from app.pricing import PricingError, calculate_quote


class PricingTests(unittest.TestCase):
    def test_parking_is_included_in_quote_total(self):
        result = calculate_quote(
            "2026-12-11", "2026-12-14", "STANDARD", 1, 2, 0,
            {"HAUTE_SAISON":12000}, ["HAUTE_SAISON"] * 3, 2,
            tax_cents_per_guest_night=250,
            parking_cents_per_vehicle_night=1500,
            parking_spaces=1,
        )
        self.assertEqual(result["parking_cents"], 4500)
        self.assertEqual(result["total_cents"], 42000)

    def test_parking_cannot_be_charged_without_a_rate(self):
        with self.assertRaises(PricingError):
            calculate_quote("2026-12-11", "2026-12-14", "STANDARD", 1, 2, 0,
                            {"HAUTE_SAISON":12000}, ["HAUTE_SAISON"] * 3, 2,
                            parking_spaces=1)

    def quote(self, seasons, audience="INDIVIDUEL", adults=2, children=0, rooms=1):
        return calculate_quote(
            arrival="2026-01-10",
            departure=f"2026-01-{10 + len(seasons):02d}",
            room_type="STANDARD",
            rooms=rooms,
            adults=adults,
            children=children,
            season_rates_cents={"BASSE_SAISON":12000,"HAUTE_SAISON":18000},
            seasons=seasons,
            max_guests_per_room=2,
            audience=audience,
        )

    def test_auto_choice_uses_fourth_night_offer_when_no_upgrade_is_available(self):
        result = self.quote(["BASSE_SAISON"] * 4)
        self.assertEqual(result["discount_cents"], 12000)
        self.assertEqual(result["total_cents_before_taxes"], 36000)
        self.assertEqual(result["offer_applied"], "FOURTH_NIGHT")
        self.assertFalse(result["offer_choice_required"])
        self.assertEqual(result["offer_options"]["FOURTH_NIGHT"]["discount_cents"], 12000)
        self.assertEqual(result["upgrade"], "NON_CUMULABLE_AVEC_NUIT_OFFERTE")

    def test_selected_fourth_night_is_exactly_the_fourth_low_season_night(self):
        result = calculate_quote("2026-01-10","2026-01-14","STANDARD",1,2,0,{"BASSE_SAISON":12000},["BASSE_SAISON"]*4,2,audience="INDIVIDUEL",offer_choice="FOURTH_NIGHT")
        self.assertEqual(result["discount_cents"], 12000)
        self.assertEqual(result["total_cents_before_taxes"], 36000)
        self.assertEqual(result["offer_applied"], "FOURTH_NIGHT")
        self.assertFalse(result["offer_choice_required"])
        self.assertEqual(result["upgrade"], "NON_CUMULABLE_AVEC_NUIT_OFFERTE")

    def test_upgrade_choice_is_never_assumed_available(self):
        result = calculate_quote("2026-01-10","2026-01-14","STANDARD",1,2,0,{"BASSE_SAISON":12000},["BASSE_SAISON"]*4,2,audience="INDIVIDUEL",offer_choice="UPGRADE",upgrade_available=True,upgrade_room_type="SUPERIEURE")
        self.assertEqual(result["discount_cents"], 0)
        self.assertEqual(result["upgrade"], "VALIDATION_HUMAINE_REQUISE")
        self.assertFalse(result["reservation_confirmed"])

    def test_auto_prefers_upgrade_over_free_night_when_both_are_eligible(self):
        result = calculate_quote("2026-01-10", "2026-01-14", "STANDARD", 1, 2, 0,
                                 {"BASSE_SAISON":12000}, ["BASSE_SAISON"] * 4, 2,
                                 audience="INDIVIDUEL", offer_choice="AUTO", upgrade_available=True,
                                 upgrade_room_type="SUPERIEURE")
        self.assertEqual(result["offer_choice"], "UPGRADE")
        self.assertEqual(result["discount_cents"], 0)
        self.assertEqual(result["upgrade_room_type"], "SUPERIEURE")

    def test_no_free_night_when_stay_crosses_season(self):
        result = self.quote(["BASSE_SAISON"] * 3 + ["HAUTE_SAISON"])
        self.assertEqual(result["discount_cents"], 0)

    def test_no_free_night_for_group(self):
        result = self.quote(["BASSE_SAISON"] * 4, audience="GROUPE")
        self.assertEqual(result["discount_cents"], 0)
        self.assertEqual(result["upgrade"], "NON_ELIGIBLE_CLIENTELE")

    def test_room_capacity_is_enforced(self):
        with self.assertRaises(PricingError):
            self.quote(["BASSE_SAISON"] * 2, adults=2, children=1)

    def test_availability_is_never_confirmed_by_quote(self):
        result = self.quote(["BASSE_SAISON"] * 2)
        self.assertFalse(result["reservation_confirmed"])
        self.assertEqual(result["availability"], "A_CONFIRMER_PAR_L_EQUIPE")

    def test_demo_tax_is_per_adult_night_children_exempt_and_applies_to_quote_total(self):
        result = calculate_quote("2027-01-15","2027-01-18","SUITE_VUE_MER",1,2,1,{"BASSE_SAISON":24000},["BASSE_SAISON"]*3,4,tax_cents_per_guest_night=250,tax_max_nights=7)
        self.assertEqual(result["room_subtotal_cents"], 72000)
        self.assertEqual(result["taxes_cents"], 1500)
        self.assertEqual(result["taxable_adults"], 2)
        self.assertEqual(result["tax_exempt_children"], 1)
        self.assertEqual(result["total_cents"], 73500)

    def test_demo_tax_is_capped_at_seven_nights(self):
        result = calculate_quote("2027-01-10","2027-01-20","SUITE_VUE_MER",1,2,1,{"BASSE_SAISON":24000},["BASSE_SAISON"]*10,4,tax_cents_per_guest_night=250,tax_max_nights=7)
        self.assertEqual(result["taxes_cents"], 3500)


if __name__ == "__main__":
    unittest.main()
