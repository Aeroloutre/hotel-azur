from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, Response

from app import auth, database


class InvitationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "AZUR_DB_PATH": str(Path(self.temp.name) / "invites.sqlite3"),
            "AZUR_SETUP_CODE": "first-account-test-code",
        })
        self.env.start()
        database.initialize()
        auth.create_account("owner@example.com", "owner-password-123", "first-account-test-code")

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_invitation_is_email_bound_and_single_use(self):
        with database.connect() as db:
            owner_id = db.execute("SELECT id FROM local_users WHERE email='owner@example.com'").fetchone()["id"]
        code = auth.create_invitation("esteban@example.com", owner_id)
        with self.assertRaises(HTTPException):
            auth.register_invited_account("other@example.com", "valid-password-123", code)

        auth.register_invited_account("esteban@example.com", "valid-password-123", code)
        with database.connect() as db:
            self.assertIsNotNone(db.execute("SELECT 1 FROM local_users WHERE email='esteban@example.com'").fetchone())
            self.assertIsNotNone(db.execute("SELECT used_at FROM account_invitations WHERE email='esteban@example.com'").fetchone()["used_at"])
        with self.assertRaises(HTTPException):
            auth.register_invited_account("esteban@example.com", "another-password-123", code)

    def test_expired_invitation_cannot_create_account(self):
        with database.connect() as db:
            owner_id = db.execute("SELECT id FROM local_users WHERE email='owner@example.com'").fetchone()["id"]
        code = auth.create_invitation("esteban@example.com", owner_id)
        with database.connect() as db:
            db.execute("UPDATE account_invitations SET expires_at=0 WHERE email='esteban@example.com'")
        with self.assertRaises(HTTPException):
            auth.register_invited_account("esteban@example.com", "valid-password-123", code)

    def test_password_reset_token_is_single_use_and_changes_password(self):
        result = auth.request_password_reset("owner@example.com")
        self.assertIsNotNone(result)
        email, token = result
        self.assertEqual(email, "owner@example.com")
        auth.reset_password(token, "replacement-password-456")
        with self.assertRaises(HTTPException):
            auth.reset_password(token, "another-replacement-789")
        with self.assertRaises(HTTPException):
            auth.login("owner@example.com", "owner-password-123", Response())
        auth.login("owner@example.com", "replacement-password-456", Response())

    def test_password_reset_request_does_not_disclose_unknown_accounts(self):
        self.assertIsNone(auth.request_password_reset("unknown@example.com"))


if __name__ == "__main__":
    unittest.main()
