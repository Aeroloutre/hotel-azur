"""Email agent pipeline with a scripted LLM (no network, no Gmail)."""
from __future__ import annotations

import io
import base64
import json
import os
import tempfile
import unittest
from datetime import date
from email import policy as email_policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from app import agent, database, inbox, llm, gmail
from app.agent import EmailInput

TODAY = date(2026, 11, 28)


def analysis(**overrides) -> dict:
    base = {"is_hotel_related": True, "language": "fr", "client_name": "Camille", "intent": "DEVIS",
            "summary": "Demande de séjour", "priority": "NORMALE", "arrival": "2027-01-10",
            "departure": "2027-01-13", "adults": 2, "children": 0, "infants": 0, "rooms": 1,
            "room_type": "STANDARD", "breakfast": None, "parking_spaces": 0, "group_or_event": False,
            "questions": [], "special_requests": [], "mentions_spa": False, "mentions_restaurant": False,
            "missing": [], "needs_human": False, "wants_room_quote": True}
    base.update(overrides)
    return base


class ScriptedLLM:
    """Returns the analysis for JSON calls and the queued replies for writer calls."""

    def __init__(self, data: dict, replies: list[str]):
        self.data, self.replies, self.writer_calls, self.analysis_calls = data, list(replies), [], 0

    def chat_json(self, messages, purpose="analyzer", timeout=90):
        self.analysis_calls += 1
        return dict(self.data), "fake/analyzer"

    def chat(self, messages, purpose="writer", json_mode=False, temperature=0.4, timeout=90):
        self.writer_calls.append(messages)
        return self.replies.pop(0), "fake/writer"


class DbCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"AZUR_DB_PATH": str(Path(self.temp.name) / "t.sqlite3")})
        self.env.start()
        database.initialize()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def run_agent(self, data: dict, replies: list[str], body: str = "Bonjour, une Standard du 10 au 13 janvier pour 2 adultes ?", persist: bool = True):
        fake = ScriptedLLM(data, replies)
        with patch.object(llm, "chat_json", fake.chat_json), patch.object(llm, "chat", fake.chat):
            draft = agent.prepare(EmailInput("Séjour janvier", body, "Camille", "camille@example.com"), TODAY, persist=persist)
        return draft, fake


class AgentTests(DbCase):
    def test_complete_request_gets_exact_quote_and_pdf(self):
        draft, fake = self.run_agent(analysis(), ["Bonjour Camille,\n\nVotre séjour en Standard est disponible. Le devis indicatif est joint.\n\nL’équipe de réception"])
        option = draft.facts["stay_check"]["options"][0]
        self.assertEqual(option["total"], "375 €")  # 3 × 120 € + 2 adults × 3 nights × 2,50 €
        self.assertEqual(option["taxe_de_sejour"], "15 €")
        self.assertTrue(draft.quote_id)
        self.assertTrue(draft.attachments[0][0].startswith("Devis_AZ-") and draft.attachments[0][1].startswith(b"%PDF"))
        self.assertEqual(draft.issues, [])
        self.assertEqual(len(fake.writer_calls), 1)
        with database.connect() as db:
            self.assertEqual(db.execute("SELECT total_cents FROM quotes").fetchone()["total_cents"], 37500)

    def test_any_price_in_email_triggers_rewrite_and_fails_closed_if_repeated(self):
        draft, fake = self.run_agent(analysis(), [
            "Bonjour,\n\nLe séjour vous coûtera 340 € et le devis est ci-joint.\n\nBien à vous",
            "Bonjour,\n\nLe séjour revient à 375 € ; le devis est ci-joint.\n\nBien à vous"], persist=False)
        self.assertEqual(len(fake.writer_calls), 2)
        self.assertEqual(draft.issues, [])
        self.assertNotRegex(draft.reply, r"\d|€|euros?")
        self.assertTrue(draft.analysis["quality_review"]["safe_fallback_used"])

    def test_booking_confirmation_and_fake_attachment_are_flagged(self):
        reply = "Bonjour,\n\nVotre réservation est confirmée, vous trouverez le récapitulatif ci-joint.\n\nCordialement"
        draft, _ = self.run_agent(analysis(arrival=None, departure=None, intent="INFORMATION"), [reply, reply])
        joined = " ".join(draft.issues)
        self.assertIn("confirmer une réservation", joined)
        self.assertIn("pièce jointe", joined)

    def test_off_topic_email_gets_no_draft(self):
        draft, fake = self.run_agent(analysis(is_hotel_related=False), [])
        self.assertTrue(draft.skip)
        self.assertEqual(fake.writer_calls, [])

    def test_without_category_every_fitting_category_is_priced_with_its_quote(self):
        draft, _ = self.run_agent(analysis(room_type=None, rooms=None), ["Bonjour,\n\nPlusieurs options s'offrent à vous, de 375 € à 735 €.\n\nÀ bientôt"])
        options = draft.facts["stay_check"]["options"]
        self.assertEqual([o["categorie"] for o in options], ["Standard", "Supérieure", "Suite Vue Mer"])
        self.assertEqual(len([n for n, _ in draft.attachments if n.startswith("Devis_")]), 3)  # one quote per option
        self.assertEqual(draft.issues, [])

    def test_family_of_four_is_offered_two_rooms_or_a_suite(self):
        draft, _ = self.run_agent(analysis(room_type=None, rooms=None, adults=2, children=2), ["Bonjour,\n\nVoici nos options pour votre famille.\n\nÀ bientôt"])
        rooms = {o["categorie"]: o["chambres"] for o in draft.facts["stay_check"]["options"]}
        self.assertEqual(rooms, {"Standard": 2, "Supérieure": 2, "Suite Vue Mer": 1})

    def test_full_category_returns_alternatives_and_no_quote(self):
        with database.connect() as db:
            db.execute("INSERT INTO reservations(public_id,arrival,departure,room_type,rooms,status) VALUES('FULL','2027-01-09','2027-01-15','STANDARD',30,'CONFIRMEE')")
        draft, _ = self.run_agent(analysis(), ["Bonjour,\n\nLa catégorie Standard est complète ; je vous propose une Supérieure.\n\nCordialement"])
        option = draft.facts["stay_check"]["options"][0]
        self.assertFalse(option["disponible"])
        self.assertTrue(option["alternatives"])
        self.assertIsNone(draft.quote_id)

    def test_group_request_goes_to_a_human_without_automatic_quote(self):
        draft, _ = self.run_agent(analysis(rooms=12, adults=24, group_or_event=True), ["Bonjour,\n\nNotre équipe prépare une proposition sur mesure pour votre séminaire.\n\nCordialement"])
        self.assertIn("groupe", draft.facts["stay_check"])
        self.assertTrue(draft.analysis["needs_human"])
        self.assertIsNone(draft.quote_id)

    def test_fourth_night_is_offered_in_low_season_for_individuals(self):
        draft, _ = self.run_agent(analysis(room_type="SUITE_VUE_MER", departure="2027-01-14", adults=2),
                                  ["Bonjour,\n\nPour quatre nuits, la quatrième vous est offerte.\n\nCordialement"], persist=False)
        option = draft.facts["stay_check"]["options"][0]
        self.assertEqual(option["remise_quatrieme_nuit"], "240 €")

    def test_date_style_and_hotel_favorable_low_season_offer_are_used(self):
        body = "Je souhaite une chambre Supérieure du 10 janvier 2027 au 14 janvier 2027 pour 2 personnes."
        draft, fake = self.run_agent(
            analysis(room_type="SUPERIEURE", departure="2027-01-14", adults=2),
            ["Bonjour, votre séjour du 10 janvier 2027 au 14 janvier 2027 est disponible. Le devis indicatif est joint.",
             "Bonjour, votre séjour du 10 janvier 2027 au 14 janvier 2027 est disponible. Le devis indicatif est joint."],
            body, persist=False)
        self.assertEqual(draft.issues, [])
        self.assertIn("10 Janvier 2027 au 14 Janvier 2027", draft.reply)
        self.assertNotIn("quatrième nuit est offerte", draft.reply)
        self.assertIn("surclassement vers Suite Vue Mer", draft.reply)
        option = draft.facts["stay_check"]["options"][0]
        self.assertEqual(option["offre_appliquee"], "UPGRADE")
        self.assertTrue(draft.analysis["quality_review"]["offer_completion_used"])
        writer_facts = json.loads(fake.writer_calls[0][1]["content"].split("FAITS (seule source autorisée) :\n", 1)[1].split("\n\nHISTORIQUE", 1)[0])
        self.assertIn("options_et_offres", writer_facts)
        offers = writer_facts["options_et_offres"][0]["offres_applicables"]
        self.assertFalse(any("quatrième nuit offerte" in offer for offer in offers))
        self.assertTrue(any("surclassement proposé" in offer for offer in offers))

    def test_two_possible_periods_are_both_priced_with_one_quote_each(self):
        data = analysis(arrival="2027-07-04", departure="2027-07-07", other_date_options=[{"arrival": "2027-07-11", "departure": "2027-07-14"}])
        draft, _ = self.run_agent(data, ["Bonjour,\n\nLes deux périodes sont disponibles, à 555 € chacune ; les deux devis sont en pièce jointe.\n\nBien à vous"])
        options = draft.facts["stay_check"]["options"]
        self.assertEqual([(o["arrivee"], o["total"]) for o in options], [("2027-07-04", "555 €"), ("2027-07-11", "555 €")])
        self.assertEqual(len([n for n, _ in draft.attachments if n.startswith("Devis_")]), 2)

    def test_small_group_is_priced_without_the_individual_fourth_night(self):
        data = analysis(rooms=8, adults=16, group_or_event=True, departure="2027-01-14", breakfast=True)
        draft, _ = self.run_agent(data, ["Bonjour,\n\nVoici la proposition pour vos huit chambres.\n\nCordialement"])
        option = draft.facts["stay_check"]["options"][0]
        self.assertEqual(option["chambres"], 8)
        self.assertNotIn("remise_quatrieme_nuit", option)
        self.assertTrue(draft.quote_id)

    def test_no_quote_when_the_client_does_not_ask_about_rooms(self):
        draft, _ = self.run_agent(analysis(wants_room_quote=False, mentions_spa=True), ["Bonjour,\n\nVoici la carte du spa, en pièce jointe.\n\nL'équipe de réception"])
        self.assertNotIn("stay_check", draft.facts)
        self.assertEqual([n for n, _ in draft.attachments], ["Hotel_Azur_Carte_Spa.pdf"])

    def test_restaurant_mention_attaches_the_restaurant_menu(self):
        draft, _ = self.run_agent(analysis(arrival=None, departure=None, intent="INFORMATION", mentions_restaurant=True),
                                  ["Bonjour,\n\nLe restaurant vous accueille le soir, la carte est jointe.\n\nL'équipe de réception"])
        self.assertEqual([name for name, _ in draft.attachments], ["Hotel_Azur_Carte_Restaurant.pdf"])

    def test_spa_menu_is_attached_in_the_client_language(self):
        draft, _ = self.run_agent(analysis(arrival=None, departure=None, intent="SPA", language="en", mentions_spa=True),
                                  ["Hello,\n\nPlease find our spa menu attached; treatments are open from age 16.\n\nKind regards"])
        self.assertEqual([name for name, _ in draft.attachments], ["Hotel_Azur_Carte_Spa_EN.pdf"])
        self.assertEqual(draft.issues, [])


class CheckTests(unittest.TestCase):
    def test_numeric_dates_are_allowed_but_amounts_are_not(self):
        email = EmailInput("s", "Du 10 janvier 2027 au 14 janvier 2027 pour 2 personnes.")
        facts = {"total": "1 234,50 €"}
        self.assertEqual(agent.check("Bonjour, votre séjour du 10 janvier 2027 au 14 janvier 2027 pour 2 personnes est noté. Merci !", facts, [], email), [])
        self.assertTrue(agent.check("Bonjour, le séjour est proposé à 1 300 € pour vous. Merci beaucoup !", facts, [], email))

    def test_season_classification_is_internal_and_never_allowed_in_reply(self):
        email = EmailInput("s", "Je souhaite séjourner à l'hôtel.")
        self.assertTrue(agent.check("Votre séjour a lieu en basse saison, le devis est joint. Merci beaucoup.", {}, [], email))
        visible_facts = agent._writer_facts({"hotel": {"saisons": ["haute saison"],
                                                         "offres": "quatrième nuit offerte en basse saison"}}, [])
        self.assertNotIn("saison", json.dumps(visible_facts, ensure_ascii=False).casefold())

    def test_promise_to_confirm_later_is_not_a_confirmation(self):
        email = EmailInput("s", "b")
        self.assertEqual(agent.check("Notre équipe vous confirmera la réservation dès réception de votre accord, avec plaisir.", {}, [], email), [])


class GmailSignatureTests(unittest.TestCase):
    def test_reply_contains_the_hotel_logo_as_an_inline_signature_image(self):
        email = gmail.IncomingEmail("m1", "t1", "<m1@example.com>", "Demande", "Client",
                                    "client@example.com", "client@example.com", "Bonjour")
        raw = gmail._raw_reply(email, "Bonjour,\n\nVotre demande est notée.\n\nL'équipe de réception", [])
        message = BytesParser(policy=email_policy.default).parsebytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        html = message.get_body(preferencelist=("html",)).get_content()
        images = [part for part in message.walk() if part.get_content_type() == "image/png"]
        self.assertIn("cid:hotel-azur-logo", html)
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["Content-ID"], "<hotel-azur-logo>")

class ProviderFallbackTests(unittest.TestCase):
    def test_quota_error_falls_back_to_next_provider(self):
        calls = []

        def fake_post(provider, payload, timeout):
            calls.append(provider.name)
            if provider.name == "gemini":
                raise HTTPError("u", 429, "quota", {}, io.BytesIO(b"RESOURCE_EXHAUSTED"))
            return {"choices": [{"message": {"content": "Bonjour !"}}]}

        with patch.dict(os.environ, {"GEMINI_API_KEY": "k", "GROQ_API_KEY": "k", "AZUR_LLM_PROVIDERS": "gemini,groq"}), \
                patch.object(llm, "_post", fake_post):
            text, used = llm.chat([{"role": "user", "content": "x"}])
        self.assertEqual((text, calls), ("Bonjour !", ["gemini", "groq"]))
        self.assertTrue(used.startswith("groq/"))

    def test_no_key_gives_a_clear_message(self):
        with patch.dict(os.environ, {"AZUR_LLM_PROVIDERS": "gemini,groq", "GEMINI_API_KEY": "", "GROQ_API_KEY": ""}):
            with self.assertRaisesRegex(llm.LLMUnavailable, "GEMINI_API_KEY"):
                llm.chat([{"role": "user", "content": "x"}])

    def test_json_is_extracted_from_fenced_output(self):
        self.assertEqual(llm.parse_json('```json\n{"a": 1}\n```'), {"a": 1})


class FakeGmail:
    """In-memory stand-in for the gmail module used by inbox.process_inbox."""

    def __init__(self, email):
        self.email, self.drafts = email, {}

    def service(self):
        return self

    def my_address(self, svc):
        return "hotel@example.com"

    def inbox_query(self):
        return "label:test"

    @staticmethod
    def subject_matches(subject):
        from app.gmail import subject_matches
        return subject_matches(subject)

    def list_message_ids(self, svc, query):
        return [self.email.message_id]

    def fetch(self, svc, message_id, me=""):
        return self.email

    def draft_exists(self, svc, draft_id):
        return draft_id in self.drafts

    def save_draft(self, svc, email, text, attachments, draft_id=None):
        draft_id = draft_id or f"d{len(self.drafts) + 1}"
        self.drafts[draft_id] = (text, [name for name, _ in attachments])
        return draft_id


class InboxTests(DbCase):
    def test_draft_is_created_once_and_request_is_recorded(self):
        from app.gmail import IncomingEmail
        email = IncomingEmail("m1", "t1", "<m1@x>", "Hôtel Azur — séjour", "Camille", "camille@example.com",
                              "camille@example.com", "Une Standard du 10 au 13 janvier pour 2 adultes ?")
        fake_gmail = FakeGmail(email)
        fake_llm = ScriptedLLM(analysis(), ["Bonjour Camille,\n\nLe devis indicatif est joint pour votre séjour.\n\nL’équipe"])
        with patch.object(inbox, "gmail", fake_gmail), patch.object(llm, "chat_json", fake_llm.chat_json), \
                patch.object(llm, "chat", fake_llm.chat):
            first = inbox.process_inbox()
            second = inbox.process_inbox()
        self.assertEqual((first["created"], first["drafts"], first["errors"]), (1, 1, []))
        self.assertEqual((second["drafts"], second["skipped"]), (0, 1))
        self.assertEqual(len(fake_gmail.drafts), 1)
        text, names = fake_gmail.drafts["d1"]
        self.assertNotRegex(text, r"\d|€|euros?")
        self.assertTrue(names[0].startswith("Devis_AZ-"))
        with database.connect() as db:
            row = db.execute("SELECT status,client_id,analysis_json FROM requests").fetchone()
        self.assertEqual(row["status"], "A_VALIDER")
        self.assertEqual(json.loads(row["analysis_json"])["models"]["writer"], "fake/writer")

    def test_persisted_processed_email_is_skipped_after_restart(self):
        from app.gmail import IncomingEmail
        email = IncomingEmail("m1", "t1", "<m1@x>", "Hôtel Azur — séjour", "Camille", "camille@example.com",
                              "camille@example.com", "Une Standard du 10 au 13 janvier pour 2 adultes ?")
        gmail_before_restart = FakeGmail(email)
        llm_before_restart = ScriptedLLM(analysis(), ["Bonjour Camille,\n\nLe devis indicatif est joint pour votre séjour.\n\nL’équipe"])
        with patch.object(inbox, "gmail", gmail_before_restart), patch.object(llm, "chat_json", llm_before_restart.chat_json), \
                patch.object(llm, "chat", llm_before_restart.chat):
            first = inbox.process_inbox()
        self.assertEqual(first["drafts"], 1)
        self.assertEqual(llm_before_restart.analysis_calls, 1)
        self.assertEqual(len(llm_before_restart.writer_calls), 1)

        # A new service object represents a restarted app. Even a deleted Gmail draft
        # does not make the already-processed source email eligible again.
        gmail_after_restart = FakeGmail(email)
        llm_after_restart = ScriptedLLM(analysis(), [])
        with patch.object(inbox, "gmail", gmail_after_restart), patch.object(llm, "chat_json", llm_after_restart.chat_json), \
                patch.object(llm, "chat", llm_after_restart.chat):
            second = inbox.process_inbox()
        self.assertEqual((second["drafts"], second["created"], second["skipped"]), (0, 0, 1))
        self.assertEqual(llm_after_restart.analysis_calls, 0)
        self.assertEqual(llm_after_restart.writer_calls, [])
        self.assertEqual(len(gmail_after_restart.drafts), 0)

    def test_concurrent_claims_reserve_message_for_one_worker(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from app.gmail import IncomingEmail
        email = IncomingEmail("m-race", "t-race", "<race@x>", "Hôtel Azur — séjour", "Camille", "camille@example.com",
                              "camille@example.com", "Une question")
        barrier = Barrier(2)

        def claim():
            barrier.wait()
            return inbox._claim_request(email)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda _: claim(), range(2)))
        self.assertEqual(sum(row is not None for row in claims), 1)
        with database.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS n FROM requests WHERE source_message_id='m-race'").fetchone()["n"], 1)

    def test_stale_in_progress_email_can_resume_after_crash(self):
        from app.gmail import IncomingEmail
        email = IncomingEmail("m-stale", "t-stale", "<stale@x>", "Hôtel Azur — séjour", "Camille", "camille@example.com",
                              "camille@example.com", "Une Standard du 10 au 13 janvier pour 2 adultes ?")
        with database.connect() as db:
            db.execute(
                "INSERT INTO requests(source,source_message_id,thread_id,subject,body,status,updated_at) "
                "VALUES('GMAIL','m-stale','t-stale',?,?, 'ANALYSE_EN_COURS',datetime('now','-16 minutes'))",
                (email.subject, email.body),
            )
        fake_gmail = FakeGmail(email)
        fake_llm = ScriptedLLM(analysis(), ["Bonjour Camille,\n\nLe devis indicatif est joint pour votre séjour.\n\nL’équipe"])
        with patch.object(inbox, "gmail", fake_gmail), patch.object(llm, "chat_json", fake_llm.chat_json), \
                patch.object(llm, "chat", fake_llm.chat):
            result = inbox.process_inbox()
        self.assertEqual((result["drafts"], result["errors"]), (1, []))
        self.assertEqual((fake_llm.analysis_calls, len(fake_llm.writer_calls)), (1, 1))


if __name__ == "__main__":
    unittest.main()


class SubjectRuleTests(unittest.TestCase):
    def test_every_variant_of_hotel_azur_is_accepted(self):
        from app.gmail import subject_matches
        for subject in ["Hôtel Azur", "HOTEL AZUR", "hotel azur — séjour", "Re: [7A] Hôtel Azur : devis", "HÔTEL-AZUR",
                        "hotelazur", "Hotel  Azur", "Fwd: Hôtel_Azur", "Réservation à l'hôtel azur pour mai", "hÔtEl AzUr"]:
            self.assertTrue(subject_matches(subject), subject)

    def test_subjects_without_hotel_azur_are_rejected(self):
        from app.gmail import subject_matches
        for subject in ["Hôtel Bellevue", "Azur Voyages", "Côte d'Azur hotel", "Newsletter", "", "Azur hôtel"]:
            self.assertFalse(subject_matches(subject), subject)
