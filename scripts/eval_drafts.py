"""Run the email agent on the test scenarios and write a readable report (no Gmail, no quote saved).

    python scripts/eval_drafts.py                 # all scenarios of tests/fixtures/agent_email_eval.json
    python scripts/eval_drafts.py --limit 5       # first five (free-tier quotas are small)
    python scripts/eval_drafts.py --case std_jan  # one scenario

Each scenario lists phrases the reply must / must not contain; the report also shows
the full reply so a human can judge tone and naturalness (the real goal).
"""
import argparse
import json
import sys
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import database  # noqa: E402
from app.agent import EmailInput, normalise, prepare  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("--fixtures", default=str(ROOT / "tests/fixtures/agent_email_eval.json"))
parser.add_argument("--case", help="one id or a comma-separated list")
parser.add_argument("--limit", type=int)
parser.add_argument("--pause", type=float, default=4.0, help="seconds between scenarios (rate limits)")
args = parser.parse_args()

cases = json.loads(Path(args.fixtures).read_text(encoding="utf-8"))
if args.case:
    wanted = args.case.split(",")
    cases = [c for c in cases if c["id"] in wanted]
cases = cases[: args.limit] if args.limit else cases
database.initialize()

lines = [f"# Évaluation de l'agent — {datetime.now():%Y-%m-%d %H:%M}", ""]
summary = []
for index, case in enumerate(cases):
    if index:
        time.sleep(args.pause)
    started = time.time()
    try:
        draft = prepare(EmailInput(case["subject"], case["body"], "Client test", "client@example.com"), date.today(), persist=False)
    except Exception as exc:
        summary.append((case["id"], "ERREUR", str(exc)[:120]))
        lines += [f"## {case['id']} — ERREUR", "", f"`{exc}`", ""]
        continue
    reply = normalise(draft.reply)
    missing = [e for e in case.get("expect", []) if normalise(e) not in reply]
    forbidden = [f for f in case.get("forbid", []) if normalise(f) in reply]
    fields = case.get("fields", {})
    wrong = {k: (draft.analysis.get(k), v) for k, v in fields.items() if (draft.analysis.get(k) or None) != (v or None)}
    ok = not (forbidden or draft.issues or wrong)
    quality = draft.analysis.get("quality_review", {})
    question_count = len(draft.analysis.get("questions") or [])
    covered_count = sum(1 for item in quality.get("question_coverage", [])
                        if isinstance(item, dict) and item.get("status") in {"answered", "clarification"})
    detail = f"{time.time() - started:.0f}s · questions {covered_count}/{question_count} · contrôles restants {len(draft.issues)}"
    summary.append((case["id"], "OK" if ok else "À REVOIR", detail))
    lines += [f"## {case['id']} — {'OK' if ok else 'À REVOIR'}", "",
              f"**Email** ({case['subject']}) : {case['body']}", "",
              f"**Modèles** : {draft.analysis.get('models')} · **Pièces jointes** : {[n for n, _ in draft.attachments] or '—'}", "",
              f"**Couverture** : {covered_count}/{question_count} question(s) · **Tentatives de contrôle** : {quality.get('attempts', 0)}", "",
              "```", draft.reply, "```", ""]
    if case.get("previous_reply"):
        lines += ["<details><summary>Avant (ancienne version)</summary>", "", "```", case["previous_reply"], "```", "</details>", ""]
    if missing:
        lines.append(f"- Formulations attendues non trouvées (indicatif) : {missing}")
    if forbidden:
        lines.append(f"- **Formulations interdites présentes** : {forbidden}")
    if wrong:
        lines.append(f"- **Extraction différente de l'attendu** (obtenu, attendu) : {wrong}")
    if draft.issues:
        lines.append(f"- **Contrôle qualité** : {draft.issues}")
    lines.append("")

table = ["| Cas | Résultat | Détail |", "|---|---|---|"] + [f"| {a} | {b} | {c} |" for a, b, c in summary]
out = ROOT / "data" / "evals" / f"eval_{datetime.now():%Y%m%d_%H%M%S}.md"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text("\n".join(lines[:2] + table + [""] + lines[2:]), encoding="utf-8")
print("\n".join(table))
print(f"\nRapport : {out}")
