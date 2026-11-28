from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import HTTPException, Request, Response

from . import database
from .config import ROOT, env, on_vercel

COOKIE_NAME = "azur_session"
COOKIE_MAX_AGE = 12 * 60 * 60
DATA_DIR = ROOT / "data"
SETUP_PATH = DATA_DIR / "setup.key"
SIGNING_PATH = DATA_DIR / "session.secret"


def _signing_secret() -> bytes:
    if env("AZUR_SESSION_SECRET"):
        return env("AZUR_SESSION_SECRET").encode()
    if on_vercel():
        raise HTTPException(500, "AZUR_SESSION_SECRET doit être défini dans les variables d’environnement Vercel.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not SIGNING_PATH.exists():
        SIGNING_PATH.write_bytes(secrets.token_bytes(48))
    return SIGNING_PATH.read_bytes()


def setup_code() -> str | None:
    with database.connect() as db:
        if db.execute("SELECT 1 FROM local_users LIMIT 1").fetchone():
            if not on_vercel():
                SETUP_PATH.unlink(missing_ok=True)
            return None
    if env("AZUR_SETUP_CODE"):
        return env("AZUR_SETUP_CODE")
    if on_vercel():
        return None
    if not SETUP_PATH.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        code = secrets.token_urlsafe(24)
        SETUP_PATH.write_text(code, encoding="utf-8")
        return code
    return SETUP_PATH.read_text(encoding="utf-8").strip()


def create_account(email: str, password: str, code: str) -> None:
    expected = setup_code()
    if not expected or not hmac.compare_digest(expected, code.strip()):
        raise HTTPException(400, "Code de première configuration incorrect.")
    email = email.strip().lower()
    if "@" not in email or len(email) > 254:
        raise HTTPException(400, "Adresse e-mail invalide.")
    if len(password) < 12:
        raise HTTPException(400, "Le mot de passe doit contenir au moins 12 caractères.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 260_000)
    try:
        with database.connect() as db:
            db.execute(
                "INSERT INTO local_users(email,salt_hex,password_hash) VALUES(?,?,?)",
                (email, salt.hex(), digest.hex()),
            )
    except Exception as exc:
        raise HTTPException(409, "Le compte n’a pas pu être créé.") from exc
    if not on_vercel():
        SETUP_PATH.unlink(missing_ok=True)


def _session_token(user_id: int) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"uid": user_id, "exp": int(time.time()) + COOKIE_MAX_AGE}).encode()).decode().rstrip("=")
    signature = hmac.new(_signing_secret(), payload.encode(), hashlib.sha256).digest()
    return payload + "." + base64.urlsafe_b64encode(signature).decode().rstrip("=")


def login(email: str, password: str, response: Response, secure: bool = False) -> None:
    with database.connect() as db:
        row = db.execute("SELECT id,salt_hex,password_hash FROM local_users WHERE email=?", (email.strip().lower(),)).fetchone()
    if not row:
        raise HTTPException(401, "Identifiants incorrects.")
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(row["salt_hex"]), 260_000).hex()
    if not hmac.compare_digest(candidate, row["password_hash"]):
        raise HTTPException(401, "Identifiants incorrects.")
    response.set_cookie(COOKIE_NAME, _session_token(row["id"]), max_age=COOKIE_MAX_AGE, httponly=True, secure=secure, samesite="strict", path="/")


def logout(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE_NAME, "")
    try:
        payload, signature = token.split(".", 1)
        expected = hmac.new(_signing_secret(), payload.encode(), hashlib.sha256).digest()
        supplied = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
        if not hmac.compare_digest(expected, supplied):
            raise ValueError("signature")
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if int(data["exp"]) < int(time.time()):
            raise ValueError("expired")
        with database.connect() as db:
            user = db.execute("SELECT id,email FROM local_users WHERE id=?", (int(data["uid"]),)).fetchone()
        if not user:
            raise ValueError("user")
        return {"id": user["id"], "email": user["email"]}
    except Exception as exc:
        raise HTTPException(401, "Session expirée. Reconnecte-toi.") from exc
