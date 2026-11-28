"""Connect the Gmail account once: creates token.json (read + drafts scopes, never send).

    python scripts/gmail_auth.py              # opens the Google consent page, writes token.json
    python scripts/gmail_auth.py --print-env  # prints GMAIL_* values to paste into Vercel

Needs credentials.json: Google Cloud → APIs & Services → Credentials → OAuth client ID
of type "Desktop app", with the Gmail API enabled.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.gmail import SCOPES  # noqa: E402

token = ROOT / "token.json"
if "--print-env" not in sys.argv or not token.exists():
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(ROOT / "credentials.json"), SCOPES)
    credentials = flow.run_local_server(port=0, open_browser=True, prompt="consent")
    token.write_text(credentials.to_json(), encoding="utf-8")
    print(f"token.json écrit dans {token}")

if "--print-env" in sys.argv:
    info = json.loads(token.read_text(encoding="utf-8"))
    print("\nÀ coller dans Vercel → Settings → Environment Variables (secret, ne pas partager) :")
    print(f"GMAIL_CLIENT_ID={info['client_id']}\nGMAIL_CLIENT_SECRET={info['client_secret']}\nGMAIL_REFRESH_TOKEN={info['refresh_token']}")
