"""Thin Gmail adapter: read messages/threads and create reply drafts. Never sends.

Credentials come from env vars (Vercel) or from token.json (local, created by
`scripts/gmail_auth.py`). Scopes: gmail.readonly + gmail.compose.
"""
from __future__ import annotations

import base64
import json
import re
import unicodedata
from dataclasses import dataclass, field
from email import policy
from email.header import Header, decode_header
from email.message import EmailMessage
from email.utils import parseaddr
from html import escape as html_escape
from html.parser import HTMLParser
from pathlib import Path

from .config import ROOT, env, flag

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose"]
TOKEN_URI = "https://oauth2.googleapis.com/token"


# --------------------------------------------------------------------------- credentials

def _token_path() -> Path:
    path = Path(env("AZUR_GMAIL_TOKEN", "token.json"))
    return path if path.is_absolute() else ROOT / path


def _credentials_info() -> dict | None:
    if env("GMAIL_REFRESH_TOKEN"):
        return {"client_id": env("GMAIL_CLIENT_ID"), "client_secret": env("GMAIL_CLIENT_SECRET"),
                "refresh_token": env("GMAIL_REFRESH_TOKEN"), "token_uri": TOKEN_URI}
    path = _token_path()
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def configured() -> bool:
    return _credentials_info() is not None


def service():
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    info = _credentials_info()
    if not info:
        raise RuntimeError("Gmail non connecté : lance `python scripts/gmail_auth.py` (ou renseigne GMAIL_* sur Vercel).")
    credentials = Credentials.from_authorized_user_info(info, SCOPES)
    if not credentials.valid:
        credentials.refresh(GoogleRequest())
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


# --------------------------------------------------------------------------- parsing

class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.parts.append(data.strip())


def _decode_header(value: str) -> str:
    return "".join(part.decode(charset or "utf-8", errors="replace") if isinstance(part, bytes) else part
                   for part, charset in decode_header(value or ""))


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode((data + "=" * (-len(data) % 4)).encode("ascii"))


def headers(message: dict) -> dict[str, str]:
    return {h.get("name", "").lower(): _decode_header(h.get("value", "")) for h in (message.get("payload") or {}).get("headers", [])}


def plain_body(payload: dict) -> str:
    plain: list[str] = []
    html: list[str] = []

    def walk(part: dict) -> None:
        if part.get("filename"):
            return
        data = (part.get("body") or {}).get("data")
        if data:
            text = _b64(data).decode("utf-8", errors="replace")
            (plain if part.get("mimeType") == "text/plain" else html if part.get("mimeType") == "text/html" else []).append(text)
        for child in part.get("parts", []) or []:
            walk(child)

    walk(payload)
    if plain:
        return "\n".join(plain).strip()
    parser = _TextExtractor()
    parser.feed("\n".join(html))
    return "\n".join(parser.parts).strip()


def strip_quoted(body: str) -> str:
    """Drop the quoted previous messages that mail clients append below a reply."""
    kept = []
    for line in body.splitlines():
        low = line.strip().lower()
        if line.startswith(">") or (low.startswith(("le ", "on ")) and low.endswith(("a écrit :", "a écrit:", "wrote:"))):
            break
        kept.append(line)
    return "\n".join(kept).strip() or body.strip()


@dataclass
class IncomingEmail:
    message_id: str
    thread_id: str
    rfc_message_id: str
    subject: str
    sender_name: str
    sender_email: str
    reply_to: str
    body: str
    history: list[dict] = field(default_factory=list)  # earlier messages of the thread, oldest first


def fetch(svc, message_id: str, my_address: str = "") -> IncomingEmail:
    message = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
    h = headers(message)
    name, sender = parseaddr(h.get("from", ""))
    reply_to = parseaddr(h.get("reply-to") or h.get("from", ""))[1].strip()
    history = []
    thread_id = message.get("threadId", "")
    try:
        thread = svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
        for item in thread.get("messages", []):
            labels = set(item.get("labelIds", []))
            if item.get("id") == message_id or labels & {"DRAFT", "TRASH", "SPAM"}:
                continue
            if int(item.get("internalDate", 0)) > int(message.get("internalDate", 0)):
                continue
            ih = headers(item)
            text = strip_quoted(plain_body(item.get("payload") or {}))
            if not text:
                continue
            from_hotel = "SENT" in labels or (my_address and parseaddr(ih.get("from", ""))[1].lower() == my_address.lower())
            history.append({"from": "hotel" if from_hotel else "client", "date": ih.get("date", ""), "text": text[:4000],
                            "_ts": int(item.get("internalDate", 0))})
        history.sort(key=lambda m: m.pop("_ts"))
    except Exception:
        history = []
    return IncomingEmail(message_id, thread_id, h.get("message-id", ""), h.get("subject", "(sans objet)"),
                         name, sender.lower(), reply_to.lower(), strip_quoted(plain_body(message.get("payload") or {})), history[-8:])


# --------------------------------------------------------------------------- listing

# Rule: the subject contains "hotel azur", whatever the case, accents or separator
# ("Hôtel Azur", "HOTEL-AZUR", "hotelazur"…). Gmail pre-selects broadly, the code decides.
SUBJECT_SEARCH = "{subject:azur subject:hotelazur subject:hôtelazur}"
_HOTEL_AZUR = re.compile(r"hotel[\W_]*azur")


def subject_matches(subject: str) -> bool:
    text = unicodedata.normalize("NFKD", str(subject or "").casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return bool(_HOTEL_AZUR.search(text))


def inbox_query() -> str:
    custom = env("AZUR_GMAIL_QUERY")
    if custom:
        return custom
    base = f"{SUBJECT_SEARCH} -in:spam -in:trash -in:drafts"
    if flag("AZUR_TEST_MODE_ONLY"):
        markers = [m.strip().replace('"', "") for m in env("AZUR_TEST_BATCH_MARKER", "[TEST AZUR]").split("|") if m.strip()]
        return base + " {" + " ".join(f'subject:"{m}"' for m in markers) + "}"
    return base + " -from:me -in:sent newer_than:30d"


def list_message_ids(svc, query: str, max_results: int = 50) -> list[str]:
    page = svc.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    return [m["id"] for m in page.get("messages", [])]


def my_address(svc) -> str:
    try:
        return svc.users().getProfile(userId="me").execute().get("emailAddress", "")
    except Exception:
        return ""


# --------------------------------------------------------------------------- drafts

def _raw_reply(email: IncomingEmail, text: str, attachments: list[tuple[str, bytes]]) -> str:
    outgoing = EmailMessage(policy=policy.SMTP)
    outgoing["To"] = email.reply_to or email.sender_email
    outgoing["In-Reply-To"] = email.rfc_message_id
    outgoing["References"] = email.rfc_message_id
    outgoing.set_content(text)
    logo_path = ROOT / "web" / "azur-script-mark.png"
    if logo_path.is_file():
        html = html_escape(text).replace("\n", "<br>\n")
        html += '<br><br><img src="cid:hotel-azur-logo" alt="Hôtel Azur" width="110" style="width:110px;height:auto">'
        outgoing.add_alternative(f"<html><body>{html}</body></html>", subtype="html")
        outgoing.get_payload()[-1].add_related(logo_path.read_bytes(), maintype="image", subtype="png",
                                               cid="<hotel-azur-logo>", disposition="inline")
    for filename, data in attachments:
        outgoing.add_attachment(data, maintype="application", subtype="pdf", filename=filename)
    subject = email.subject if email.subject.lower().startswith("re:") else "Re: " + email.subject
    # One unfolded RFC 2047 subject: Gmail otherwise drops spaces between folded encoded words.
    raw = outgoing.as_bytes()
    cut = raw.find(b"\r\n")
    encoded_subject = Header(subject, "utf-8", maxlinelen=900).encode(linesep="").encode("ascii")
    raw = raw[:cut + 2] + b"Subject: " + encoded_subject + b"\r\n" + raw[cut + 2:]
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def send_email(recipient: str, subject: str, text: str, svc=None) -> None:
    """Send an explicit account-security message through the configured Gmail account."""
    outgoing = EmailMessage(policy=policy.SMTP)
    outgoing["To"] = recipient
    outgoing["Subject"] = Header(subject, "utf-8")
    outgoing.set_content(text)
    raw = base64.urlsafe_b64encode(outgoing.as_bytes()).decode("ascii").rstrip("=")
    (svc or service()).users().messages().send(userId="me", body={"raw": raw}).execute()


def _existing_draft(svc, email: IncomingEmail) -> str | None:
    """A draft already replying to this exact message in this thread (avoids duplicates)."""
    page = svc.users().drafts().list(userId="me", maxResults=100).execute()
    for stub in page.get("drafts", []):
        if (stub.get("message") or {}).get("threadId") not in (None, email.thread_id):
            continue
        try:
            draft = svc.users().drafts().get(userId="me", id=stub["id"], format="metadata").execute()
        except Exception:
            continue
        message = draft.get("message") or {}
        if message.get("threadId") == email.thread_id and \
                headers(message).get("in-reply-to", "").strip("<>") == email.rfc_message_id.strip("<>"):
            return stub["id"]
    return None


def draft_exists(svc, draft_id: str) -> bool:
    from googleapiclient.errors import HttpError
    try:
        svc.users().drafts().get(userId="me", id=draft_id, format="minimal").execute()
        return True
    except HttpError as exc:
        if exc.resp.status == 404:
            return False
        raise


def save_draft(svc, email: IncomingEmail, text: str, attachments: list[tuple[str, bytes]], draft_id: str | None = None) -> str:
    if not (email.reply_to or email.sender_email) or not email.rfc_message_id:
        raise RuntimeError("Adresse de réponse ou Message-ID absent : brouillon non créé.")
    body = {"message": {"threadId": email.thread_id, "raw": _raw_reply(email, text, attachments)}}
    drafts = svc.users().drafts()
    target = draft_id if draft_id and draft_exists(svc, draft_id) else _existing_draft(svc, email)
    if target:
        drafts.update(userId="me", id=target, body=body).execute()
        return target
    return drafts.create(userId="me", body=body).execute()["id"]
