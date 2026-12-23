"""Reddit helper: find this week's Reddit threads where someone is ASKING for something
Alphabet Trains sells (a gift for a 3 year old, a classroom rug, a step stool...), and
draft a genuinely helpful reply that names the fitting product. Frank edits and posts it
himself; Governor NEVER posts.

How a thread gets on the page (Dec 13 2026 rebuild; the old version searched for any post
containing "carpet" and showed every thread, fit or not):
  1. Google (Serper, site:reddit.com, past week) with BUYING-QUESTION searches per product
     line, across all of Reddit (r/GiftIdeas, r/Mommit, r/Teachers...), not 7 fixed subs.
  2. looks_like_request(): the title must ask for something (gift ideas, recommendations,
     "what should I get", "looking for") and must not be a vent/rant/news post.
  3. The AI judges each candidate against our real product lines (OFFERS) and returns
     fits + which line. Only fits are shown. Non-fits are remembered so they never come back.
  4. Threads expire after MAX_AGE_DAYS (answers to old threads get no readers).
Rules for drafts (Reddit punishes advertising): answer the question first with honest
general advice, then ONE disclosed line about our product; no fake experiences; the link
is a separate field Frank adds only where the subreddit allows links.
Pure functions here; the web layer does the search, the thread fetch and the AI call.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

SITE = "https://alphabet-trains.com"
UTM = "?utm_source=reddit&utm_medium=social&utm_campaign=reddit_helper"
MAX_AGE_DAYS = 4     # Dec 23 2026: replies to threads older than ~3 days get buried; cards expire after 4 days
MAX_CANDIDATES = 25   # AI calls per run
MAX_SHOWN = 8         # new fitting threads per run
MAX_THREAD_DAYS = 3   # older threads are buried: a new comment lands at the bottom
MAX_COMMENTS = 150    # same: a reply under hundreds of comments gets no readers
RULES_VERSION = 4     # threads judged under older, looser rules are hidden (v4: Dec 23 2026)
DISCLOSURE = "Full disclosure: I run a small toy shop (Alphabet Trains), so I'm biased."

# Our product lines, with ONLY facts we know to be true (CLAUDE.md). Live category URLs
# checked Dec 13 2026 (HTTP 200).
OFFERS = {
    "name_train": {"name": "personalized wooden name train", "url": "/name-trains.html",
                   "facts": "Wooden train with one letter car per letter of the child's name, made by Maple Landmark "
                            "in Vermont, USA. Ages 3+. Engine and caboose are optional add-ons. A keepsake gift."},
    "name_puzzle": {"name": "wooden name puzzle", "url": "/wooden-name-puzzles.html",
                    "facts": "Wooden puzzle with the child's name cut as pieces; helps learn the letters of their name."},
    "step_stool": {"name": "personalized step stool", "url": "/personalized-step-stools.html",
                   "facts": "Wooden step stool with the child's name. Made to order: allow several weeks, so not for "
                            "last-minute gifts."},
    "story_book": {"name": "personalized story book", "url": "/personalized-story-books.html",
                   "facts": "Story book printed with the child's name in the story."},
    "classroom_rug": {"name": "classroom / circle time rug", "url": "/classroom-rugs.html",
                      "facts": "700+ classroom rugs (Carpets for Kids, made in the USA), many sizes, seating rugs with a "
                               "marked spot per child, free shipping, purchase orders welcome."},
    "kids_rug": {"name": "kids / playroom rug", "url": "/playroom-carpets.html",
                 "facts": "Kids and playroom rugs from Carpets for Kids (made in the USA): alphabet, maps, roads, solid colors."},
    "classroom_furniture": {"name": "classroom furniture", "url": "/classroom-furniture.html",
                            "facts": "Whitney Brothers and Guidecraft classroom furniture: shelves, cubbies, tables, chairs."},
    "montessori_toys": {"name": "Montessori wooden toys", "url": "/montessori-toys.html",
                        "facts": "Montessori-style wooden toys (Guidecraft and others)."},
    "sensory_toys": {"name": "sensory toys", "url": "/sensory-toys.html",
                     "facts": "Sensory toys and sensory tables for home and classroom."},
    "wooden_trains": {"name": "wooden train sets and blocks", "url": "/wooden-train-sets.html",
                      "facts": "Wooden train sets and wooden blocks."},
}

# Who each line is for. Checked in CODE after the AI answers (Dec 13: the AI suggested a name train
# for frail elderly parents). ("child", min age, max age) or ("classroom",).
AUDIENCE = {
    "name_train": ("child", 3, 10), "name_puzzle": ("child", 1, 6), "step_stool": ("child", 1, 8),
    "story_book": ("child", 0, 8), "wooden_trains": ("child", 2, 8), "montessori_toys": ("child", 0, 6),
    "sensory_toys": ("child", 0, 10), "kids_rug": ("child", 0, 12),
    "classroom_rug": ("classroom",), "classroom_furniture": ("classroom",),
}


_HOLIDAY = re.compile(r"christmas|xmas|holiday|santa|stocking|hanukkah|chanukah", re.I)


def too_late_for_holiday(text: str, today) -> bool:
    """A Christmas gift question after our Christmas shipping cutoff (Dec 16-25): nothing we ship arrives in
    time, so recommending a product there is a broken promise (Dec 23 2026). Pure."""
    return today.month == 12 and 16 <= today.day <= 25 and bool(_HOLIDAY.search(text or ""))


def audience_ok(offer: str, judged: dict) -> tuple:
    """(ok, reason): is the poster asking, and is the thing FOR the person our line is made for? Pure."""
    if judged.get("asking") is not True:
        return False, "not asking for suggestions"
    if judged.get("wants_to_buy") is not True:   # Dec 23 2026: "how do I clean my set" is not a purchase
        return False, "not asking what to buy"
    aud = AUDIENCE.get(offer)
    if not aud:
        return False, "unknown product line"
    who = str(judged.get("recipient") or "").lower()
    if aud[0] == "classroom":
        return (who == "classroom"), ("" if who == "classroom" else f"for {who or 'unknown'}, not a classroom")
    if who != "child":
        return False, f"for {who or 'unknown'}, not a child"
    try:
        age = float(judged.get("recipient_age_years"))
    except (TypeError, ValueError):
        return True, ""          # "toddler", "my kid": age unknown, the AI already matched the need
    if age < aud[1] or age > aud[2]:
        return False, f"child is {age:g}, line is for ages {aud[1]}-{aud[2]}"
    return True, ""


# How each product line shows up in a reply text (to check a reply names only ONE of our lines).
MARKERS = {
    "name_train": r"name train", "name_puzzle": r"name puzzle", "step_stool": r"step stool",
    "story_book": r"personali[sz]ed (story ?)?book", "classroom_rug": r"(classroom|circle time) (rug|carpet)",
    "kids_rug": r"(playroom|kids'?) (rug|carpet)", "classroom_furniture": r"(cubbies|classroom shelv|classroom furniture)",
    "montessori_toys": r"montessori", "sensory_toys": r"sensory (toy|table|bin)", "wooden_trains": r"(wooden )?train set|wooden blocks",
}

# Buying-question searches across all of Reddit. (google query, offer keys the hits may fit)
SEARCHES = [
    ('site:reddit.com personalized gift toddler', ["name_train", "name_puzzle", "story_book", "step_stool"]),
    ('site:reddit.com gift ideas "3 year old"', ["name_train", "name_puzzle", "wooden_trains", "montessori_toys"]),
    ('site:reddit.com gift ideas "2 year old"', ["name_puzzle", "montessori_toys", "wooden_trains"]),
    ('site:reddit.com gift ideas "4 year old" OR "5 year old"', ["name_train", "wooden_trains", "story_book"]),
    ('site:reddit.com keepsake gift grandchild OR grandson OR granddaughter', ["name_train", "name_puzzle", "step_stool"]),
    ('site:reddit.com first birthday gift keepsake', ["name_puzzle", "step_stool", "story_book"]),
    ('site:reddit.com toddler step stool recommendation', ["step_stool"]),
    ('site:reddit.com classroom rug recommendation OR "where to buy"', ["classroom_rug"]),
    ('site:reddit.com "circle time" rug OR carpet', ["classroom_rug"]),
    ('site:reddit.com playroom rug OR "kids rug" recommendation', ["kids_rug"]),
    ('site:reddit.com preschool classroom furniture OR shelves recommendation', ["classroom_furniture"]),
    ('site:reddit.com montessori toys recommendation toddler', ["montessori_toys", "name_puzzle"]),
    ('site:reddit.com sensory toys recommendation OR ideas', ["sensory_toys"]),
    ('site:reddit.com wooden train set recommendation', ["wooden_trains", "name_train"]),
]

ASK = re.compile(r"\?|\b(ideas?|suggestions?|recommend\w*|recs?|looking for|need (a|some|help)|help me (find|pick|choose)|"
                 r"what (should|to|do|would|can) (i|we|you)|which|where (to|can|do)|best|worth it|anyone (have|tried|use)|gift for|present for|what to get)\b", re.I)
NOT_ASK = re.compile(r"\b(rant|vent|venting|quit|quitting|fired|complain\w*|lawsuit|abuse|ratio|ratios|news|psa|"
                     r"unpopular opinion|aita|wibta|update:)\b", re.I)

BANNED = re.compile(r"(#\s?1\b|best in the world|guarantee|cheapest|award|certified|non-?toxic|"
                    r"use (my|our) code|discount code|click here|link in|my (kids|son|daughter) (love|loved))", re.I)


def queries():
    """[(google query, offer keys)] for the weekly search. Pure."""
    return list(SEARCHES)


def parse_results(serper_json: dict, offers: list) -> list:
    """Serper organic results -> threads [{id, sub, title, url, snippet, offers}]. Pure."""
    out = []
    for r in (serper_json or {}).get("organic") or []:
        url = r.get("link") or ""
        m = re.search(r"reddit\.com/r/([^/]+)/comments/([a-z0-9]+)", url, re.I)
        if not m:
            continue
        title = re.sub(r"\s*:\s*r/\w+\s*$", "", (r.get("title") or "")).strip()
        title = re.sub(r"\s*-\s*Reddit\s*$", "", title).strip()
        out.append({"id": m.group(2).lower(), "sub": m.group(1), "title": title,
                    "url": url.split("?")[0], "snippet": r.get("snippet") or "", "offers": list(offers),
                    "age_days": age_days(r.get("date") or "")})
    return out


def age_days(date_text: str, now: datetime | None = None):
    """Google's result date ("6 days ago", "5 hours ago", "Dec 7, 2026") -> days, or None. Pure."""
    t = (date_text or "").strip().lower()
    if not t:
        return None
    m = re.match(r"(\d+)\s+(minute|hour|day|week|month|year)s?\s+ago", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return {"minute": 0, "hour": 0, "day": n, "week": 7 * n, "month": 30 * n, "year": 365 * n}[unit]
    for fmt in ("%b %d, %Y", "%d %b %Y", "%B %d, %Y"):
        try:
            return max(0, ((now or datetime.now()) - datetime.strptime(date_text.strip(), fmt)).days)
        except ValueError:
            pass
    return None


def truncated(title: str) -> bool:
    """Google cut the title off ("...would love but their ..."): we don't know the real question. Pure."""
    return bool(re.search(r"(\.\.\.|\u2026)\s*$", title or ""))


def worth_judging(t: dict) -> tuple:
    """(ok, reason) after the thread was read. Needs the real question, a fresh thread, few comments. Pure."""
    if not (t.get("body") or "").strip() and truncated(t.get("title", "")):
        return False, "could not read the full question"
    age = t.get("age_days")
    if age is not None and age > MAX_THREAD_DAYS:
        return False, f"{age} days old"
    if (t.get("comments") or 0) > MAX_COMMENTS:
        return False, f"{t['comments']} comments already"
    return True, ""


def ours_named(reply: str) -> list:
    """Which of our product lines a reply names. Pure."""
    return [k for k, rx in MARKERS.items() if re.search(rx, reply or "", re.I)]


def looks_like_request(t: dict) -> bool:
    """Is the poster asking for something (not venting, not news)? Judged on the title. Pure."""
    title = t.get("title") or ""
    return bool(ASK.search(title)) and not NOT_ASK.search(title)


def candidates(found: list, seen: set, limit: int = MAX_CANDIDATES) -> list:
    """Dedupe, merge offer keys of the same thread, drop seen ones and non-requests. Pure."""
    by_id = {}
    for t in found:
        if t["id"] in seen:
            continue
        if t["id"] in by_id:
            by_id[t["id"]]["offers"] = sorted(set(by_id[t["id"]]["offers"]) | set(t["offers"]))
        else:
            by_id[t["id"]] = dict(t)
    keep = [t for t in by_id.values() if looks_like_request(t)
            and (t.get("age_days") is None or t["age_days"] <= MAX_THREAD_DAYS)]
    return keep[:limit]


def system_prompt() -> str:
    return ("You help a small family toy store owner answer Reddit questions. Reddit removes advertising, so a "
            "reply must read like a helpful stranger: answer EXACTLY what the poster asked, with 3 concrete ideas. "
            "Plain and warm, 50 to 120 words, no headings, no links, no prices unless asked. Never claim personal "
            "experiences (no 'my kids loved it'). Use only the product facts given. Return ONLY JSON.")


def user_prompt(thread: dict, mention: bool = False) -> str:
    keys = [k for k in thread.get("offers") or [] if k in OFFERS] or list(OFFERS)
    lines = "\n".join(f"- {k}: {OFFERS[k]['name']}. {OFFERS[k]['facts']}" for k in keys)
    body = (thread.get("body") or "").strip()
    return (f"Subreddit: r/{thread['sub']}\nThread title: {thread['title']}\n"
            f"Post: {body[:2000] if body else thread.get('snippet', '')}\n\n"
            f"Our product lines:\n{lines}\n\n"
            "Step 1. Say in a few words what the poster ACTUALLY wants, including any twist (who it is for, their "
            "age, budget, timing, and the point of the post: e.g. 'a gift the PARENTS would hate' means loud or messy "
            "toys; 'teacher gift' means a present for an adult; 'doesn't take up space' rules out big toys).\n"
            "Also answer: wants_to_buy = true only if the poster asks WHAT PRODUCT OR GIFT TO BUY (false for how-to, "
            "cleaning, age or timing questions, behavior or teaching strategies, discussions like 'how many toys do "
            "you buy'). "
            "Also answer: asking = true only if the poster asks others for suggestions or help choosing (NOT if they "
            "are sharing, showing off, telling a story, thanking, or venting). recipient = who the item is for: "
            "\"child\", \"adult\" (parents, grandparents, partner, friend, teacher as a person), or \"classroom\" "
            "(equipment for a classroom/daycare). recipient_age_years = the child's age as a number (months/12), or null.\n"
            "Step 2. fits=true ONLY if one of our lines is a direct, honest answer to THAT exact want (right person, "
            "right age, right purpose). A personalized keepsake is NOT an answer to everything. If in doubt, "
            "fits=false. Venting, news, staffing or discipline questions: fits=false.\n"
            "Step 3. If fits=true, write the reply: 3 ideas, of which exactly ONE is our line (by product type, never "
            "the store name) and the other two are things we do NOT sell. Do not add any disclosure line.\n\n"
            "Return JSON: {\"wants\": \"...\", \"asking\": true or false, \"wants_to_buy\": true or false, \"recipient\": \"child|adult|classroom\", "
            "\"recipient_age_years\": number or null, \"fits\": true or false, \"offer\": \"<one key from the list, or "
            "empty>\", \"why\": \"<one short sentence>\", \"reply\": \"...\"}")


def clean_reply(text: str, mention: bool) -> str:
    """Strip links, banned phrasing and (in warm-up) any store mention. Pure."""
    t = re.sub(r"https?://\S+|www\.\S+", "", str(text or ""))
    sents = [s for s in re.split(r"(?<=[.!?])\s+", t.strip()) if s and not BANNED.search(s)]
    if not mention:
        sents = [s for s in sents if not re.search(r"alphabet trains|full disclosure|my (shop|store)", s, re.I)]
    out = " ".join(sents).strip().replace("\u2014", ",")
    return (out + "\n\n" + DISCLOSURE) if (out and mention) else out


def link_for(offer_key: str) -> str:
    o = OFFERS.get(offer_key)
    return (SITE + o["url"] + UTM) if o else ""


def visible(threads: list, now: datetime | None = None) -> list:
    """What the page shows: fitting threads still open and fresh, then the posted history. Pure."""
    now = now or datetime.now()
    cut = now - timedelta(days=MAX_AGE_DAYS)
    out = []
    for t in threads:
        if t.get("status") == "posted":
            out.append(t)
            continue
        if t.get("status") != "new" or not t.get("fits") or (t.get("v") or 1) < RULES_VERSION:
            continue
        try:
            if datetime.fromisoformat(t.get("found", "")) < cut:
                continue
        except ValueError:
            continue
        out.append(t)
    return out
