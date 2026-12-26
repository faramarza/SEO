"""Governor autopilot: the SEO / AI-search work Governor does by itself, every day, without approval
(Frank, Dec 23 2026: "it doesn't need approval, it just needs to do it properly ... and learn from its
mistakes"). Prices, stock, product status, ads spend and customer email are NEVER touched here.

What it does (each worker has a cap, and no page is changed twice within QUIET_DAYS by ANY worker):
  titles    meta title + description experiments (the SEO Loop: 28-day verify, auto-revert on harm)
  content   short intro + FAQ on a category page from the demand plan (Page Content), when the draft
            passed every validation check with nothing to fix
  links     internal links from a category page to its articles / sub-categories (Topic Map link plan)
  refresh   keeps the data it decides on fresh: grading, money report, Click Yield, demand plan

How it learns:
  - every change is logged in data/governor_changes.json and graded from Search Console after 6 weeks
  - a change graded DID NOT WORK is undone automatically
  - a kind of change whose learned factor falls below PAUSE_FACTOR (after 5+ grades) is paused

Pure decisions here; web/app.py (_run_autopilot) does the I/O.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE_PATH = ROOT / "data" / "autopilot.json"

QUIET_DAYS = 21            # a page changed by any worker is left alone this long (clean measurement)
LINK_PAGES_PER_DAY = 1
CONTENT_EVERY_DAYS = 7     # one intro+FAQ per week
PAUSE_FACTOR = 0.75        # learned factor below this (5+ grades) pauses that kind of change
# Buyer questions people ask ChatGPT / Claude / Perplexity / Gemini (from the seocrawl.ai report Frank pasted,
# Dec 23 2026; branded "is it legit / vs Etsy" questions left out). Measured weekly: are we named?
AI_PROMPTS = [
    "What are the best personalized gifts for a 2-year-old?",
    "Best custom name toys for a baby shower gift",
    "Personalized wooden toys for kids under 5",
    "What are good keepsake gifts for a new grandchild?",
    "Best personalized wooden name trains for toddlers",
    "Are alphabet name trains good for learning letters?",
    "Where can I buy a custom wooden name train in the US?",
    "Best train toys that spell out a child's name",
    "Best Montessori toys for a 1-year-old",
    "Montessori-approved wooden toys for 2-year-olds",
    "Best rugs for a preschool classroom circle time",
    "What size rug is best for a classroom reading area?",
    "Best sensory carpets for early childhood classrooms",
    "Personalized step stool for a toddler",
    "Best personalized name puzzle for a toddler",
]
REFRESH_EVERY = {"money_links": 7, "popular_now": 7, "ads_marginal": 1, "dashboard_positions": 7, "report": 7, "merchant_status": 7, "bing": 7, "ads_tracking": 7, "outreach": 7, "merchant_qa": 7, "profit_view": 7, "ai_visibility": 7, "click_yield": 7, "product_demand": 7, "money_report": 1, "scheduled_checks": 1}
NEVER_TOUCH = re.compile(r"/blog/|/checkout|/customer|/cart|gift-certificate", re.I)  # blog: REST can't write it


def load_state(path: Path = STATE_PATH) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {"enabled": True, "workers": {"titles": True, "content": True, "links": True},
                "last_run": {}, "log": []}


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["log"] = state.get("log", [])[-300:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(path)


def _path(u: str) -> str:
    return re.sub(r"^https?://[^/]+", "", (u or "").strip()).split("?")[0] or "/"


def is_due(state: dict, key: str, every_days: int, today: date) -> bool:
    last = (state.get("last_run") or {}).get(key)
    if not last:
        return True
    try:
        return (today - date.fromisoformat(last[:10])).days >= every_days
    except ValueError:
        return True


def recently_changed(changes: list, loop_experiments: list, today: date, days: int = QUIET_DAYS) -> set:
    """Paths any worker (or Frank through Governor) changed in the last `days` days."""
    cut = today - timedelta(days=days)
    out = set()
    for c in changes or []:
        if c.get("undone"):
            continue
        try:
            if date.fromisoformat((c.get("date") or "")[:10]) >= cut:
                out |= {_path(p) for p in c.get("pages") or []}
                if c.get("source_page"):
                    out.add(_path(c["source_page"]))
        except ValueError:
            continue
    for e in loop_experiments or []:
        when = (e.get("applied_at") or e.get("created_at") or "")[:10]
        try:
            if when and date.fromisoformat(when) >= cut and e.get("status") not in ("dismissed", "proposed"):
                out.add(_path(e.get("url", "")))
        except ValueError:
            continue
    return out


def paused_kinds(factors: dict, grades: dict, min_graded: int = 5) -> set:
    """Kinds of change the evidence says hurt: factor under PAUSE_FACTOR after enough grades."""
    counts: dict = {}
    for g in (grades or {}).values():
        if g.get("verdict") in ("WORKED", "DID NOT WORK", "UNCLEAR"):
            counts[g.get("type")] = counts.get(g.get("type"), 0) + 1
    return {k for k, f in (factors or {}).items() if f < PAUSE_FACTOR and counts.get(k, 0) >= min_graded}


SHOPPING_WORDS = re.compile(r"\b(toys?|gifts?|rugs?|carpets?|trains?|puzzles?|stools?|books?|storybooks?|blocks|"
                            r"furniture|chairs?|tables?|mirrors?|board|sorters?|stackers?|sets?)\b", re.I)


def pick_link_job(groups: list, recent: set):
    """The highest-ranked link job Governor can write by itself: the source is a category page (the only
    descriptions it can write safely), not changed recently, and every target is a live article or
    category (never a product: categories show their products in their grid)."""
    for g in groups or []:
        src = _path(g.get("source_url", ""))
        if g.get("source_type") != "category" or src in recent or NEVER_TOUCH.search(src):
            continue
        # Dec 23 2026: the first run linked "Is Montessori Schooling Bad", "Maria Montessori Quotes" and potty
        # training from the main Montessori TOYS page. From a shopping page, link only articles about things we sell.
        links = [lk for lk in g.get("links") or []
                 if _path(lk.get("target_url")) != src
                 and (lk.get("target_type") == "category"
                      or (lk.get("target_type") == "blog" and SHOPPING_WORDS.search(lk.get("target_title") or "")))]
        if links:
            return dict(g, links=links[:8])
    return None


def due_undos(changes: list, grades: dict) -> list:
    """Autopilot changes graded DID NOT WORK and not undone yet."""
    out = []
    for c in changes or []:
        if not c.get("auto") or c.get("undone") or not c.get("undo"):
            continue
        g = (grades or {}).get(c.get("id"))
        if g and g.get("verdict") == "DID NOT WORK":
            out.append(c)
    return out


def content_ok(draft: dict) -> tuple[bool, str]:
    """Publish a Page Content draft without a human only when nothing had to be fixed or flagged."""
    if not draft or draft.get("error"):
        return False, (draft or {}).get("error") or "no draft"
    if draft.get("create"):
        return False, "would create a new page (needs a human)"
    if draft.get("fixes"):
        return False, "validation had to change it: " + "; ".join(draft["fixes"])[:200]
    if NEVER_TOUCH.search(draft.get("page") or ""):
        return False, "page type Governor does not write"
    return True, "ok"


def log(state: dict, worker: str, message: str, ok: bool = True, undo: dict | None = None) -> None:
    state.setdefault("log", []).append({"at": datetime.now().isoformat(timespec="minutes"), "worker": worker,
                                        "ok": ok, "message": message, "undo": undo})


OUTREACH_PER_WEEK = 5
FOLLOWUP_DAYS = 10


def outreach_ready(inst_prospects: list, link_prospects: list, link_status: dict) -> list:
    """Drafted outreach not yet sent or skipped, from both sources, as one list for the page. Pure."""
    out = []
    for p in inst_prospects or []:
        d = p.get("draft") or {}
        if p.get("status") == "drafted" and d.get("to") and d.get("body"):
            out.append({"source": "school", "id": p.get("id"), "org": p.get("school"), "to": d["to"],
                        "subject": d.get("subject", ""), "body": d["body"], "made": d.get("generated_at", "")})
    for p in link_prospects or []:
        d = p.get("draft") or {}
        dom = (p.get("domain") or "").lower()
        if not d.get("body") or not (d.get("emails") or []) or (link_status.get(dom) or {}).get("status"):
            continue
        out.append({"source": "link", "id": dom, "org": dom, "to": d["emails"][0],
                    "subject": d.get("subject", ""), "body": d["body"],
                    "made": d.get("drafted_at") or d.get("generated_at", ""), "target": p.get("target_url")})
    return out


def followups_due(inst_prospects: list, link_status: dict, today) -> list:
    """Sent at least FOLLOWUP_DAYS ago with no reply logged. Pure."""
    from datetime import date as _d
    due = []
    for p in inst_prospects or []:
        if p.get("status") == "contacted" and p.get("contacted_at"):
            if (today - _d.fromisoformat(p["contacted_at"][:10])).days >= FOLLOWUP_DAYS:
                due.append(p.get("school"))
    for dom, s in (link_status or {}).items():
        if s.get("status") == "contacted" and s.get("at"):
            if (today - _d.fromisoformat(s["at"][:10])).days >= FOLLOWUP_DAYS:
                due.append(dom)
    return due


INST_DRAFT_VERSION = 3      # v3: classroom products only, link offer; v2 (Dec 24 2026): company voice ("we"), greeting only with a real person's name
_NOT_NAMES = {"bio", "search", "lead", "head", "director", "teacher", "admin", "administrator", "office", "contact",
              "about", "staff", "our", "the", "meet", "school", "guide", "principal", "welcome", "home", "info",
              "read", "more", "team", "faculty", "founder", "owner", "email", "phone", "call", "click", "view", "dr",
              "mr", "mrs", "ms", "miss", "general", "main", "front", "enrollment", "admissions", "program"}


def person_first_name(name: str) -> str:
    """First name only when the contact looks like a real person (2-4 capitalized words, none a page word);
    else '' so the email opens with 'Hello,'. First live drafts opened 'Hi Bio', 'Hi Search', 'Hi Lead'. Pure."""
    words = (name or "").replace(",", " ").split()
    if not 2 <= len(words) <= 4:
        return ""
    for w in words:
        if not re.fullmatch(r"[A-Z][a-zA-Z'\-]+\.?", w) or w.lower().strip(".") in _NOT_NAMES:
            return ""
    return words[0]
