"""Inbox processing: new Gmail messages → request rows → reply drafts. Never sends an email.

Deduplication lives in the database (unique Gmail message id + status), so it is
safe with several serverless instances or a cron running alongside the button.
"""
from __future__ import annotations

import json
from datetime import date

from . import database, gmail
from .agent import Draft, EmailInput, prepare
from .config import env, flag
from .quoting import quote_pdf

DONE = {"IGNORE", "CLOTURE", "A_VALIDER", "A_QUALIFIER"}
PROCESSING_LEASE_MINUTES = 15


def _claim_request(email: gmail.IncomingEmail) -> dict | None:
    """Atomically reserve a Gmail message for one worker.

    The unique Gmail ID is the durable idempotency key. A recent ANALYSE_EN_COURS
    row belongs to another worker and is left alone; a stale one can be resumed
    after a crashed process. Requests with saved reply text resume draft creation
    without calling the language model again.
    """
    with database.connect() as db:
        inserted = db.execute(
            "INSERT OR IGNORE INTO requests(source,source_message_id,thread_id,subject,body,status) "
            "VALUES('GMAIL',?,?,?,?, 'ANALYSE_EN_COURS')",
            (email.message_id, email.thread_id, email.subject, email.body),
        ).rowcount == 1
        row = db.execute("SELECT * FROM requests WHERE source_message_id=?", (email.message_id,)).fetchone()
        if not row or row["status"] in DONE:
            return None
        if inserted:
            return row
        claimed = db.execute(
            "UPDATE requests SET status='ANALYSE_EN_COURS',error='',updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status NOT IN ('IGNORE','CLOTURE') AND "
            "(status!='ANALYSE_EN_COURS' OR updated_at < datetime('now', ?))",
            (row["id"], f"-{PROCESSING_LEASE_MINUTES} minutes"),
        ).rowcount
        if not claimed:
            return None
        return db.execute("SELECT * FROM requests WHERE id=?", (row["id"],)).fetchone()


def _client_id(db, name: str, address: str) -> int:
    row = db.execute("SELECT id FROM clients WHERE email=? LIMIT 1", (address,)).fetchone()
    if row:
        return row["id"]
    return db.execute("INSERT INTO clients(name,email) VALUES(?,?)", (name or address, address)).lastrowid


def _attachments_for(request) -> list[tuple[str, bytes]]:
    """Rebuild the attachments of an existing request (quote PDF + menus) for a draft update."""
    from .agent import DOCUMENTS
    files = []
    with database.connect() as db:
        quote = db.execute("SELECT public_id FROM quotes WHERE request_id=? ORDER BY id DESC LIMIT 1", (request["id"],)).fetchone()
    if quote:
        pdf = quote_pdf(quote["public_id"])
        if pdf:
            files.append((f"Devis_{quote['public_id']}.pdf", pdf))
    analysis = json.loads(request["analysis_json"] or "{}")
    english = analysis.get("language", "fr") != "fr"
    for mention, base in (("mentions_spa", "Hotel_Azur_Carte_Spa"), ("mentions_restaurant", "Hotel_Azur_Carte_Restaurant")):
        path = DOCUMENTS / f"{base}{'_EN' if english else ''}.pdf"
        if analysis.get(mention) and path.is_file():
            files.append((path.name, path.read_bytes()))
    from .agent import ROOMS_PDF, room_choice_unclear
    if room_choice_unclear(analysis) and (DOCUMENTS / ROOMS_PDF).is_file():
        files.append((ROOMS_PDF, (DOCUMENTS / ROOMS_PDF).read_bytes()))
    return files


def process_inbox(limit: int | None = None) -> dict:
    limit = max(1, min(limit or int(env("AZUR_INBOX_BATCH", "5")), 20))
    test_mode = flag("AZUR_TEST_MODE_ONLY")
    svc = gmail.service()
    me = gmail.my_address(svc).lower()
    result = {"examined": 0, "created": 0, "drafts": 0, "skipped": 0, "errors": [], "test_mode": test_mode,
              "query": gmail.inbox_query(), "more_available": False}
    handled = 0
    for message_id in gmail.list_message_ids(svc, gmail.inbox_query()):
        result["examined"] += 1
        with database.connect() as db:
            existing = db.execute("SELECT * FROM requests WHERE source_message_id=?", (message_id,)).fetchone()
        if existing and existing["status"] in DONE:
            result["skipped"] += 1
            continue
        if existing and existing["draft_id"] and gmail.draft_exists(svc, existing["draft_id"]):
            result["skipped"] += 1
            continue
        if handled >= limit:
            result["more_available"] = True
            break
        try:
            email = gmail.fetch(svc, message_id, me)
            if not gmail.subject_matches(email.subject) or (email.sender_email == me and not test_mode):
                result["skipped"] += 1
                continue
            claimed = _claim_request(email)
            if not claimed:
                result["skipped"] += 1
                continue
            handled += 1
            if handle(svc, email, claimed):
                result["created"] += 1 if not existing else 0
                result["drafts"] += 1
            else:
                result["skipped"] += 1
        except Exception as exc:  # one bad email must not stop the batch
            detail = str(exc)[:500]
            with database.connect() as db:
                row = db.execute("SELECT id FROM requests WHERE source_message_id=?", (message_id,)).fetchone()
                if row:
                    db.execute("UPDATE requests SET status='ERREUR_RECUPERABLE',error=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (detail, row["id"]))
                database.log(db, "ERROR", "TRAITEMENT_EMAIL", detail, row["id"] if row else None)
            result["errors"].append({"message_id": message_id, "error": detail})
    return result


def handle(svc, email: gmail.IncomingEmail, existing=None) -> bool:
    """Analyse one email and leave a draft in its thread. Returns False if it was not a hotel email."""
    with database.connect() as db:
        if existing:
            request_id = existing["id"]
            db.execute("UPDATE requests SET status='ANALYSE_EN_COURS',error='',updated_at=CURRENT_TIMESTAMP WHERE id=?", (request_id,))
        else:
            request_id = db.execute(
                "INSERT INTO requests(source,source_message_id,thread_id,subject,body,status) VALUES('GMAIL',?,?,?,?,'ANALYSE_EN_COURS')",
                (email.message_id, email.thread_id, email.subject, email.body)).lastrowid

    # A reply already written (e.g. Gmail failed last time) is reused: no new AI call.
    if existing and existing["reply_text"]:
        reply, attachments = existing["reply_text"], _attachments_for(existing)
        draft_id = gmail.save_draft(svc, email, reply, attachments, existing["draft_id"])
        status = "A_QUALIFIER" if json.loads(existing["missing_json"] or "[]") else "A_VALIDER"
        with database.connect() as db:
            db.execute("UPDATE requests SET draft_id=?,status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (draft_id, status, request_id))
            database.log(db, "INFO", "BROUILLON_REPRIS", "Brouillon recréé à partir de la réponse déjà rédigée.", request_id)
        return True

    draft: Draft = prepare(EmailInput(email.subject, email.body, email.sender_name, email.sender_email, email.history),
                           date.today(), request_id)
    a = draft.analysis
    with database.connect() as db:
        client_id = _client_id(db, a.get("client_name") or email.sender_name, email.sender_email or email.reply_to)
        db.execute(
            "UPDATE requests SET client_id=?,language=?,intent=?,priority=?,summary=?,missing_json=?,analysis_json=?,reply_text=?,"
            "status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (client_id, a.get("language", "fr"), a.get("intent", "AUTRE"), a.get("priority", "NORMALE"), a.get("summary", ""),
             json.dumps(a.get("missing", []), ensure_ascii=False), json.dumps({**a, "check_issues": draft.issues}, ensure_ascii=False),
             draft.reply, "IGNORE" if draft.skip else "BROUILLON_A_CREER", request_id))
        if draft.skip:
            database.log(db, "INFO", "EMAIL_HORS_SUJET", "Message sans rapport avec l’hôtel : aucun brouillon.", request_id)
            return False

    draft_id = gmail.save_draft(svc, email, draft.reply, draft.attachments)
    needs_review = bool(a.get("missing") or a.get("needs_human") or draft.issues)
    with database.connect() as db:
        db.execute("UPDATE requests SET draft_id=?,status=?,error=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                   (draft_id, "A_QUALIFIER" if needs_review else "A_VALIDER",
                    ("Contrôle qualité : " + " ".join(draft.issues)) if draft.issues else "", request_id))
        models = a.get("models", {})
        database.log(db, "WARN" if draft.issues else "INFO", "BROUILLON_CREE",
                     f"Brouillon créé dans le fil ({models.get('writer', '?')})" + (f" — à vérifier : {'; '.join(draft.issues)}" if draft.issues else ""),
                     request_id)
    return True


def update_reply_draft(request_id: int, text: str) -> str:
    """Save a reply edited in the dashboard back into the Gmail draft."""
    with database.connect() as db:
        request = db.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
    if not request or request["source"] != "GMAIL":
        raise RuntimeError("Cette demande n’est pas reliée à un message Gmail.")
    svc = gmail.service()
    email = gmail.fetch(svc, request["source_message_id"], gmail.my_address(svc))
    draft_id = gmail.save_draft(svc, email, text, _attachments_for(request), request["draft_id"])
    with database.connect() as db:
        db.execute("UPDATE requests SET draft_id=?,reply_text=?,status='A_VALIDER',updated_at=CURRENT_TIMESTAMP WHERE id=?", (draft_id, text, request_id))
        database.log(db, "INFO", "BROUILLON_MODIFIE", "Brouillon Gmail mis à jour depuis le dashboard.", request_id)
    return draft_id
