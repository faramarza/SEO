"""Merchant Center supplemental feed with Google's conversational attributes (May 2026) for AI Mode:
question_and_answer (FAQ pairs) and popularity_rank, for every enabled product (Frank, Dec 24 2026: "why limit
to 32?" -> no limit; products with too little information to answer anything are listed, not hidden).

Rules (Google, support.google.com/merchants/answer/17085211): both question and answer; product information only;
no time-related information (prices, dates); no keyword lists; correct answers; up to 30 pairs, 1,000 characters
each, 10,000 per product; don't repeat the title or description.
Governor's own gate (the AI drafts, code decides): every number in an answer must appear in the product's own
facts; no prices, years, shipping or lead times, stock, or unprovable claims (non-toxic, safest, #1...).
Pure functions; scripts/merchant_qa_feed.py does the I/O.
"""
from __future__ import annotations

import hashlib
import html
import json
import re

MAX_PAIRS = 6
MAX_CHARS = 1000
MAX_TOTAL = 10000
SKIP_ATTRS = re.compile(r"(^|_)(id|ids|url|key|image|thumbnail|swatch|meta|price|cost|tax|qty|stock|weight_type|"
                        r"options_container|msrp|gift|news_|custom_design|page_layout|status|visibility|"
                        r"required_options|has_options|category|links_|samples_|tier|special|feed|google|gtin|"
                        r"mpn|amasty|governor|shipping_info|country_of_manufacture_id)", re.I)
TIME_WORDS = re.compile(r"\b(ship|ships|shipping|shipped|deliver\w*|arriv\w*|business days?|weeks?|days?|"
                        r"lead time|in stock|out of stock|sale|discount|coupon|price|\$|usd|today|tomorrow|"
                        r"christmas|holiday|black friday|20\d\d)\b", re.I)
CLAIMS = re.compile(r"(#\s?1\b|number one|guarantee|cheapest|lowest price|award|certified|non-?toxic|safest|"
                    r"best[- ]selling|top[- ]rated|bpa[- ]free|lead[- ]free|organic|eco-?friendly|"
                    r"hypoallergenic|fda|astm|cpsia)", re.I)


def strip_html(s: str) -> str:
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def product_facts(product: dict, attr_labels: dict | None = None) -> dict:
    """Everything the AI may use: name, description text and readable attributes."""
    attrs = {}
    for a in product.get("custom_attributes") or []:
        code, val = a.get("attribute_code", ""), a.get("value")
        if SKIP_ATTRS.search(code) or val in (None, "", "0") or isinstance(val, (list, dict)):
            continue
        val = (attr_labels or {}).get(code, {}).get(str(val), val)
        txt = strip_html(str(val))
        if 1 < len(txt) <= 1500 and code not in ("description", "short_description"):
            attrs[code.replace("_", " ")] = txt
    get = lambda c: next((a.get("value") for a in product.get("custom_attributes") or []
                          if a.get("attribute_code") == c), "") or ""
    return {"name": product.get("name", ""), "description": strip_html(get("description"))[:4000],
            "short": strip_html(get("short_description"))[:1000], "attributes": attrs}


def facts_hash(f: dict) -> str:
    return hashlib.sha256(json.dumps(f, sort_keys=True).encode()).hexdigest()[:16]


def enough_facts(f: dict) -> bool:
    words = len((f["description"] + " " + f["short"]).split()) + sum(len(v.split()) for v in f["attributes"].values())
    return words + len((f.get("maker_page") or "").split()) // 2 >= 40


BRAND_WORDS = re.compile(r"\b(maple landmark'?s?|guidecraft|carpets? for kids|whitney (brothers|plus)|tag toys|"
                         r"kidsoft|kidply|kidplush|iseeme|hollow woodworks|cubby hole|personalized|custom)\b", re.I)


def product_type(name: str) -> str:
    """What kind of thing it is, for looking up the questions shoppers ask: brand, sizes, numbers and colors out.
    'Maple Landmark's 5 Letter Alphabet Name Train' -> 'alphabet name train'."""
    t = BRAND_WORDS.sub(" ", name or "")
    t = re.sub(r"\d+\s*(ft|in|'|\")?|\bx\b|letters?\b|\b(rectangle|oval|round|set of|pieces?|piece)\b", " ", t, flags=re.I)
    t = re.sub(r"\b(red|blue|green|tan|gray|grey|brown|nature|primary|pink|natural|orange|yellow)\b", " ", t, flags=re.I)
    words = re.findall(r"[a-z][a-z\-]+", t.lower())
    return " ".join(words[-4:])


def prompt(f: dict, shopper_questions: list | None = None) -> tuple[str, str]:
    system = ("You write product FAQ pairs for Google Merchant Center's question_and_answer attribute, used by "
              "Google AI Mode. Use ONLY the facts given. Never invent materials, ages, sizes or certifications, and never write about safety at all, "
              "certifications or uses. Never mention prices, discounts, dates, shipping, delivery or lead times, "
              "or stock. No keyword lists, no marketing superlatives. Return ONLY JSON.")
    user = (f"PRODUCT FACTS (the only source you may use):\n{json.dumps(f, ensure_ascii=False)[:7000]}\n\n"
            + (("QUESTIONS SHOPPERS ASK ABOUT THIS KIND OF PRODUCT (from Google's 'People also ask'; use them to choose "
                 "and word your questions, but answer ONLY from the product facts, and skip any the facts can't "
                 "answer):\n- " + "\n- ".join(shopper_questions[:12]) + "\n\n") if shopper_questions else "")
            + f"Write {MAX_PAIRS} or fewer questions a parent or teacher would ask before buying this product, each "
            "answered in 1-2 plain sentences, ONLY where the facts above answer it. Do not just restate the title. "
            'Return JSON: {"pairs": [{"q": "...", "a": "..."}]}. If the facts answer nothing useful, return '
            '{"pairs": []}.')
    return system, user


# Dec 24 2026 (first live run): answers like "Is this toy safe for children? Yes..." and "non-toxic finishes" came
# through because the maker's page uses those words. A Q&A "yes, it's safe" is a safety assurance in our name;
# safety stays on the maker's own wording on the product page, never in AI-written answers.
SAFETY = re.compile(r"\b(safe|safety|safely|non-?toxic|toxic|child-?safe|bpa|lead[- ]free|phthalate|choking|"
                    r"hazard|certified|astm|cpsia|en ?71)\b", re.I)


def safety_ok(p: dict) -> bool:
    return not SAFETY.search((p.get("q") or "") + " " + (p.get("a") or ""))


def _numbers(s: str) -> set:
    return set(re.findall(r"\d+(?:\.\d+)?", s or ""))


def validate(pairs: list, f: dict) -> tuple[list, list]:
    """Keep only pairs that pass Google's rules and Governor's fact gate. Returns (kept, dropped reasons)."""
    source = " ".join([f["name"], f["description"], f["short"], " ".join(f["attributes"].values()),
                       f.get("maker_page") or ""])
    src_nums, kept, dropped, seen = _numbers(source), [], [], set()
    for p in pairs or []:
        q, a = (p.get("q") or "").strip(), (p.get("a") or "").strip()
        why = None
        if not q or not a:
            why = "empty"
        elif len(q) > MAX_CHARS or len(a) > MAX_CHARS:
            why = "too long"
        elif not safety_ok({"q": q, "a": a}):
            why = "safety claim (kept to the maker's own wording on the product page)"
        elif TIME_WORDS.search(q + " " + a):
            why = "time, price, shipping or stock words"
        elif re.search(r"\b(compatible|works with|fits (most|all|standard))\b", a, re.I) and \
                not re.search(r"\bcompatib", source, re.I):
            why = "compatibility claim not in the product facts"
        elif CLAIMS.search(a) and not CLAIMS.search(source):
            why = "claim not in the product facts"
        elif _numbers(a) - src_nums:
            why = "number not in the product facts: " + ", ".join(sorted(_numbers(a) - src_nums))
        elif a.lower().rstrip(".") == f["name"].lower():
            why = "repeats the title"
        elif q.lower() in seen:
            why = "duplicate question"
        if why:
            dropped.append(f"{q[:60]}: {why}")
            continue
        seen.add(q.lower())
        kept.append({"q": q, "a": a})
    out, total = [], 0
    for p in kept[:MAX_PAIRS]:
        total += len(p["q"]) + len(p["a"])
        if total > MAX_TOTAL:
            break
        out.append(p)
    return out, dropped


def _q(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def tsv_cell(pairs: list) -> str:
    """Google's text-feed form: "question":"answer","question":"answer" (quotes doubled inside values)."""
    return ",".join(f"{_q(p['q'])}:{_q(p['a'])}" for p in pairs).replace("\t", " ").replace("\n", " ")


def popularity_ranks(orders_by_sku: dict) -> dict:
    """{sku: percentile 0-100} by 12-month orders among products that sold (top seller = 100.0)."""
    sold = sorted(((s, n) for s, n in orders_by_sku.items() if n > 0), key=lambda x: x[1])
    k = len(sold)
    return {s: round((i + 1) / k * 100, 1) for i, (s, _n) in enumerate(sold)} if k else {}


def feed_tsv(rows: list) -> str:
    """rows: [{id, pairs, popularity_rank?}] -> supplemental feed text (tab-separated)."""
    lines = ["id\tquestion_and_answer\tpopularity_rank"]
    for r in rows:
        if not r.get("pairs") and r.get("popularity_rank") is None:
            continue
        lines.append(f"{r['id']}\t{tsv_cell(r.get('pairs') or [])}\t"
                     f"{'' if r.get('popularity_rank') is None else r['popularity_rank']}")
    return "\n".join(lines) + "\n"


def manual_questions(ptype: str, store: dict) -> list:
    """Questions Frank supplied (from pasted Amazon reviews or questions) for a product type; a key matches when its
    words are all in the type ('name train' matches 'alphabet name train')."""
    words = set((ptype or "").split())
    out = []
    for key, qs in (store or {}).items():
        if set(key.split()) <= words:
            out += qs
    return list(dict.fromkeys(out))


def extract_prompt(text: str, ptype: str) -> tuple[str, str]:
    """Turn pasted reviews / customer questions into shopper questions. Names and opinions are not kept."""
    return ("You read customer reviews and questions and list the QUESTIONS a shopper would want answered before "
            "buying this kind of product. Questions only, general (no reviewer names, no quotes, no prices or shipping "
            "times). Return ONLY JSON.",
            f"Product type: {ptype}\n\nPasted text:\n{text[:20000]}\n\n"
            'Return {"questions": ["...", "..."]} with at most 12 short questions.')


def cached_ok(pair: dict, f: dict) -> bool:
    """Re-check a pair saved by an older version against rules added since (safety Dec 24, compatibility Dec 24).
    Without the maker page in hand, a compatibility claim stays only if our own facts say compatible."""
    if not safety_ok(pair):
        return False
    a = pair.get("a") or ""
    if re.search(r"\b(compatible|works with|fits (most|all|standard))\b", a, re.I):
        src = " ".join([f.get("name", ""), f.get("description", ""), f.get("short", ""), f.get("maker_page", "")])
        return bool(re.search(r"\bcompatib", src, re.I))
    return True
