"""Close the self-annealing loop instead of asking politely for it.

The read half already works: `cr_filter.py` parses `disqualifiers.md` live, so a
term added there is enforced on the next run. The write half was prose — a step
at the end of a long run saying "append what you learned" — and prose at the end
of a derailed run is exactly what does not happen. The proof is in the repo:
`unresolved-incidents.md` holds one entry about a single geo-restricted campaign,
while the file_upload blocker that stopped 100% of posting for the project's
whole life was never logged there at all.

So this module does three things:

  audit            — detects an open loop and exits non-zero. A run is not done
                     while this fails. It also catches the failure nobody
                     noticed: clips sitting unposted for days with no incident
                     logged against them.
  add-disqualifier — one command to grow the living list, changelog included,
                     then re-parses to prove the write actually took effect.
  log-incident     — append to unresolved-incidents.md in its own schema.

CLI:
    python execution/cr_retro.py audit
    python execution/cr_retro.py add-disqualifier "green screen" --why "..."
    python execution/cr_retro.py log-incident --title "..." --what "..." --error "..."
"""

import argparse
import re
import sys
from datetime import date, datetime
from pathlib import Path

import cr_tracker
from config import get
from cr_niches import skills_dir

STALE_DAYS = 2  # a clip unposted longer than this is a stalled run, not a backlog


def _refs() -> dict[str, Path]:
    base = skills_dir()
    return {
        "disqualifiers": base / "content-rewards-clipper" / "references" / "disqualifiers.md",
        "troubleshooting": base / "content-rewards-clipper" / "references" / "troubleshooting.md",
        "incidents": base / "_shared" / "references" / "unresolved-incidents.md",
    }


def _mtime(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).date().isoformat() if path.exists() else ""


# --- audit ------------------------------------------------------------------


def stalled_rows(stale_days: int = STALE_DAYS, today: str | None = None) -> list[dict]:
    """Tracker rows that never reached 'live' and are older than the window."""
    today_date = date.fromisoformat(today) if today else date.today()
    out = []
    for row in cr_tracker.rows():
        if row["live_link"].strip():
            continue
        if row["upload_status"].strip().lower().startswith("dropped"):
            continue  # deliberately dropped in QA, not stalled
        try:
            age = (today_date - date.fromisoformat(row["date"])).days
        except ValueError:
            continue
        if age > stale_days:
            out.append({**row, "age_days": age})
    return out


def audit(stale_days: int = STALE_DAYS, today: str | None = None) -> dict:
    """Report whether the learning loop is open. Non-zero exit if it is."""
    today_str = today or date.today().isoformat()
    refs = _refs()
    findings: list[str] = []
    notes: list[str] = []

    # 1. The failure nobody noticed for eight days.
    stalled = stalled_rows(stale_days, today)
    if stalled:
        oldest = max(r["age_days"] for r in stalled)
        clips = len({r["clip_filename"] + r["campaign"] for r in stalled})
        incidents = refs["incidents"].read_text().lower() if refs["incidents"].exists() else ""
        # Does the incident log say anything about posting being blocked?
        acknowledged = any(
            term in incidents for term in ("upload", "file_upload", "posting", "not_posted")
        )
        message = (
            f"{len(stalled)} tracker rows ({clips} clips) never went live — oldest is "
            f"{oldest} days old"
        )
        if acknowledged:
            notes.append(f"{message}; an incident IS logged for it")
        else:
            findings.append(
                f"{message}, and NOTHING in unresolved-incidents.md explains why. "
                f"A stall this size is the system's top unresolved incident — log it: "
                f"cr_retro.py log-incident --title '...'"
            )

    # 2. Did a run happen today without recording anything?
    todays_rows = [r for r in cr_tracker.rows() if r["date"] == today_str]
    if todays_rows:
        touched = [name for name, path in refs.items() if _mtime(path) == today_str]
        if not touched:
            findings.append(
                f"{len(todays_rows)} tracker rows written today but no reference file was "
                f"updated. Either nothing was learned (rare) or the retro was skipped."
            )
        else:
            notes.append(f"reference files updated today: {', '.join(touched)}")

    # 3. Are the parsers still aligned with the files they read?
    try:
        from cr_filter import load_rules
        rules = load_rules()
        notes.append(
            f"disqualifiers.md parses: {len(rules['hard_terms'])} terms, "
            f"{len(rules['blocked_agencies'])} blocked agencies"
        )
    except Exception as error:
        findings.append(f"cr_filter can no longer parse disqualifiers.md: {error}")

    for name, path in refs.items():
        if not path.exists():
            findings.append(f"missing reference file: {path}")
        else:
            notes.append(f"{name}: last updated {_mtime(path)}")

    return {"date": today_str, "loop_closed": not findings,
            "findings": findings, "notes": notes,
            "stalled_rows": len(stalled), "stalled_detail": stalled[:5]}


# --- writes -----------------------------------------------------------------


def add_disqualifier(term: str, why: str = "", section: str = "## Keyword scan") -> dict:
    """Append a term to the living list, changelog it, then prove it parses.

    The re-parse at the end is the point: it is the 'test the tool' step of the
    self-annealing loop, so a write that silently lands in the wrong section
    fails here instead of on the next run's campaign.
    """
    path = _refs()["disqualifiers"]
    text = path.read_text()
    clean = term.strip().strip("`")

    from cr_filter import load_rules
    if clean.lower() in load_rules()["hard_terms"]:
        return {"ok": True, "already_present": True,
                "message": f"{clean!r} is already on the list — nothing to do"}

    index = text.find(section)
    if index == -1:
        raise ValueError(f"Section {section!r} not found in {path}")
    end = text.find("\n## ", index + len(section))
    end = len(text) if end == -1 else end

    body = text[index:end].rstrip()
    suffix = f" — {why.strip()}" if why.strip() else ""
    body += f"\n- `{clean}`{suffix}\n"

    today = date.today().isoformat()
    changelog = f"\n- {today}: added `{clean}`{suffix or ' (found during a run)'}"
    text = text[:index] + body + text[end:]
    if "## Change log" in text:
        text = text.rstrip() + changelog + "\n"
    path.write_text(text)

    # Prove the write took effect, or undo the illusion of having recorded it.
    reparsed = load_rules()["hard_terms"]
    if clean.lower() not in reparsed:
        raise RuntimeError(
            f"Wrote {clean!r} to {path} but cr_filter still does not see it. "
            f"The write landed somewhere the parser does not read — fix before relying on it."
        )
    return {"ok": True, "term": clean, "file": str(path), "now_parsed": len(reparsed)}


def log_incident(*, title: str, what: str, error: str = "", skill: str = "content-rewards-clipper",
                 impact: str = "", hypothesis: str = "", alert: str = "n/a",
                 responded: str = "n/a") -> dict:
    """Append an entry in unresolved-incidents.md's own documented schema."""
    path = _refs()["incidents"]
    stamp = datetime.now().strftime("%Y-%m-%d ~%H:%M IST")
    entry = (
        f"\n## {title.strip()} — {stamp}\n"
        f"Skill: {skill}\n"
        f"What was happening: {what.strip()}\n"
        f"Error: {error.strip() or '(no error text — see run notes)'}\n"
        f"Alert sent: {alert}\n"
        f"User response within 10 min: {responded}\n"
        f"Run impact: {impact.strip() or '(not recorded)'}\n"
        f"Hypothesis: {hypothesis.strip()}\n"
    )
    path.write_text(path.read_text().rstrip() + "\n" + entry)
    return {"ok": True, "file": str(path), "title": title.strip()}


def _print_audit(result: dict) -> None:
    state = "CLOSED" if result["loop_closed"] else "OPEN"
    print(f"Self-annealing loop: {state}  ({result['date']})\n")
    for finding in result["findings"]:
        print(f"  OPEN   {finding}\n")
    for note in result["notes"]:
        print(f"  ok     {note}")
    if not result["loop_closed"]:
        print("\nThe run is not done while the loop is open. Record what happened, "
              "then re-run this audit.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("audit")
    p.add_argument("--stale-days", type=int, default=STALE_DAYS)
    p.add_argument("--date")

    p = sub.add_parser("add-disqualifier")
    p.add_argument("term"); p.add_argument("--why", default="")

    p = sub.add_parser("log-incident")
    p.add_argument("--title", required=True); p.add_argument("--what", required=True)
    p.add_argument("--error", default=""); p.add_argument("--impact", default="")
    p.add_argument("--hypothesis", default="")
    p.add_argument("--skill", default="content-rewards-clipper")

    args = parser.parse_args()
    try:
        if args.cmd == "audit":
            result = audit(args.stale_days, args.date)
            _print_audit(result)
            sys.exit(0 if result["loop_closed"] else 4)
        elif args.cmd == "add-disqualifier":
            print(add_disqualifier(args.term, args.why))
        elif args.cmd == "log-incident":
            print(log_incident(title=args.title, what=args.what, error=args.error,
                               impact=args.impact, hypothesis=args.hypothesis,
                               skill=args.skill))
    except (ValueError, RuntimeError) as error:
        sys.exit(f"{type(error).__name__}: {error}")
