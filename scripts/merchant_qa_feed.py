"""Build the Merchant Center supplemental feed (question_and_answer + popularity_rank) for every enabled,
visible product, and serve it at Governor's /feeds/merchant_qa.tsv. Run weekly by the Autopilot, or by hand:

    cd /var/www/seo && runuser -u www-data -- venv/bin/python scripts/merchant_qa_feed.py [--max-new 150]

Facts come from our own product data, plus (Frank, Dec 24 2026) the MAKER's own product page when it can be found
by the exact item number. Never Amazon or other resellers (seller-written, often wrong sizes or variants). A maker
page that disagrees with our size is flagged and not used. Q&A is cached per product: only new or changed products
call the AI, at most --max-new per run.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()
import httpx  # noqa: E402

from src.analysis import merchant_qa as mq  # noqa: E402

CACHE = ROOT / "data" / "merchant_qa.json"
FEED = ROOT / "data" / "feeds" / "merchant_qa.tsv"
MAKER_SITES = {"guidecraft": "guidecraft.com", "maple landmark": "maplelandmark.com",
               "carpets for kids": "carpetsforkids.com"}
SIZE_RX = re.compile(r"(\d+)\s*(?:ft|')\s*(?:(\d+)\s*(?:in|\"))?\s*x\s*(\d+)\s*(?:ft|')", re.I)


def llm(system, user, cfg):
    model = (cfg.get("ai") or {}).get("model") or "claude-opus-4-8"
    if model.startswith("claude-"):
        r = httpx.post("https://api.anthropic.com/v1/messages", timeout=120,
                       headers={"x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""), "anthropic-version": "2023-06-01",
                                "content-type": "application/json"},
                       json={"model": model, "max_tokens": 1500, "system": system,
                             "messages": [{"role": "user", "content": user}]})
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    r = httpx.post("https://api.openai.com/v1/chat/completions", timeout=120,
                   headers={"Authorization": f"Bearer {os.environ.get((cfg.get('ai') or {}).get('api_key_env', 'OPENAI_API_KEY'), '')}"},
                   json={"model": model, "messages": [{"role": "system", "content": system},
                                                       {"role": "user", "content": user}], "max_tokens": 1500})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def parse_pairs(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return (json.loads(m.group(0)) if m else {}).get("pairs") or []
    except ValueError:
        return []


def maker_page(brand, sku, name):
    """Text of the maker's own page for this exact item, or (None, reason)."""
    site = next((d for b, d in MAKER_SITES.items() if b in (brand or "").lower()), None)
    key = os.environ.get("SERPER_API_KEY")
    if not site or not key or not sku:
        return None, None, "no maker site" if not site else "no search key"
    try:
        r = httpx.post("https://google.serper.dev/search", timeout=30, headers={"X-API-KEY": key},
                       json={"q": f'site:{site} "{sku}"', "num": 3})
        url = next((o["link"] for o in r.json().get("organic", []) if site in o.get("link", "")), None)
        if not url:
            return None, None, "item number not found on the maker's site"
        page = httpx.get(url, timeout=30, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}).text
    except Exception as e:
        return None, None, f"maker lookup failed: {str(e)[:80]}"
    text = mq.strip_html(page)
    if sku.lower() not in text.lower():
        return None, url, "maker page does not name this item number"
    ours = {tuple(x) for x in SIZE_RX.findall(name or "")}
    theirs = {tuple(x) for x in SIZE_RX.findall(text)}
    if ours and theirs and not (ours & theirs):
        return None, url, f"SIZE DISAGREES: ours {sorted(ours)} vs maker {sorted(theirs)[:3]}"
    i = text.lower().find(sku.lower())
    return text[max(0, i - 1500): i + 2500], url, None


PAA_CACHE = ROOT / "data" / "shopper_questions.json"


def shopper_questions(ptype, cache):
    """Google 'People also ask' questions for a product type, cached 30 days (one search per type)."""
    from datetime import date as _d
    c = cache.get(ptype)
    if c and (_d.today() - _d.fromisoformat(c["at"])).days < 30:
        return c["questions"]
    key = os.environ.get("SERPER_API_KEY")
    if not key or not ptype:
        return []
    qs = []
    try:
        for q in (ptype, f"best {ptype}"):
            r = httpx.post("https://google.serper.dev/search", timeout=30, headers={"X-API-KEY": key},
                           json={"q": q, "gl": "us"})
            qs += [x.get("question", "") for x in r.json().get("peopleAlsoAsk", []) if x.get("question")]
    except Exception:
        return c["questions"] if c else []
    qs = list(dict.fromkeys(qs))[:12]
    cache[ptype] = {"at": _d.today().isoformat(), "questions": qs}
    return qs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-new", type=int, default=150, help="AI calls per run (new or changed products)")
    ap.add_argument("--no-maker", action="store_true", help="skip the makers' sites")
    args = ap.parse_args()
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    id_field = ((cfg.get("merchant_feed") or {}).get("id_field") or "sku")
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    man = (mc.product_attributes_meta().get("manufacturer") or {}).get("options", {})
    try:
        cache = json.loads(CACHE.read_text())
    except Exception:
        cache = {}
    try:
        pv = json.loads((ROOT / "data" / "profit_view.json").read_text())
        orders = {p["sku"]: p.get("orders", 0) for p in pv["pareto"]["products"]}
    except Exception:
        orders = {}
    ranks = mq.popularity_ranks(orders)
    manual = {}
    for fp in (ROOT / "config" / "shopper_questions_seed.json",          # seed: Frank's Dec 24 Amazon paste
               ROOT / "data" / "shopper_questions_manual.json"):       # added on the Autopilot page
        try:
            for k, v in json.loads(fp.read_text()).items():
                manual[k] = list(dict.fromkeys((manual.get(k) or []) + v))
        except Exception:
            pass
    try:
        paa = json.loads(PAA_CACHE.read_text())
    except Exception:
        paa = {}
    products = [p for p in mc.iter_all_products(page_size=200, only_visible=True)
                if p.get("sku") and int(p.get("status") or 0) == 1]
    # ADR 0012: products selling well at the maker that qualify for SEO priority get their Q&A first.
    try:
        from web.app import _hot_seo_priority
        hot = {r["sku"] for r in _hot_seo_priority().get("priority") or []}
    except Exception as e:
        print(f"hot priority unavailable: {e}")
        hot = set()
    products.sort(key=lambda p: (p["sku"] not in hot, -orders.get(p["sku"], 0)))
    new, rows, stats = 0, [], {"products": len(products), "with_qa": 0, "too_little_info": 0, "maker_used": 0,
                                "maker_flags": [], "dropped": 0, "waiting": 0}
    for p in products:
        sku = p["sku"]
        f = mq.product_facts(p)
        brand = man.get(str(mc._attr(p, "manufacturer")), "") or (mc._attr(p, "brand_google") or "")
        c = cache.get(sku) or {}
        h = mq.facts_hash(f)
        if c.get("hash") != h or "pairs" not in c:
            if new >= args.max_new:
                stats["waiting"] += 1
                rows.append({"id": p.get("id") if id_field == "entity_id" else sku, "pairs": [x for x in (c.get("pairs") or []) if mq.cached_ok(x, f)],
                             "popularity_rank": ranks.get(sku)})
                continue
            maker_txt, maker_url, flag = (None, None, None) if args.no_maker else maker_page(brand, sku, f["name"])
            if maker_txt:
                f["maker_page"] = maker_txt
            if not mq.enough_facts(f):
                c = {"hash": h, "pairs": [], "status": "too little information", "at": datetime.now().isoformat()[:16]}
            else:
                try:
                    pt = mq.product_type(f["name"])
                    s, u = mq.prompt(f, mq.manual_questions(pt, manual) + shopper_questions(pt, paa))
                    pairs, dropped = mq.validate(parse_pairs(llm(s, u, cfg)), f)
                except Exception as e:
                    pairs, dropped = c.get("pairs") or [], [f"AI failed: {str(e)[:80]}"]
                c = {"hash": h, "pairs": pairs, "dropped": dropped, "maker_url": maker_url if maker_txt else None,
                     "maker_note": flag, "maker_checked": maker_url, "status": "ok" if pairs else "nothing passed the checks",
                     "name": f["name"], "at": datetime.now().isoformat()[:16]}
            new += 1
            cache[sku] = c
        if (c.get("maker_note") or "").startswith("SIZE"):        # every flagged product, not only this run's
            stats["maker_flags"].append(f"{sku} {f['name'][:50]}: {c['maker_note']} ({c.get('maker_checked') or ''})")
        stats["with_qa"] += bool(c.get("pairs"))
        stats["too_little_info"] += c.get("status") == "too little information"
        stats["maker_used"] += bool(c.get("maker_url"))
        stats["dropped"] += len(c.get("dropped") or [])
        rows.append({"id": p.get("id") if id_field == "entity_id" else sku, "pairs": [x for x in (c.get("pairs") or []) if mq.cached_ok(x, f)],
                     "popularity_rank": ranks.get(sku)})
    CACHE.write_text(json.dumps(cache, indent=1))
    PAA_CACHE.write_text(json.dumps(paa, indent=1))
    FEED.parent.mkdir(parents=True, exist_ok=True)
    tmp = FEED.with_suffix(".tmp")
    tmp.write_text(mq.feed_tsv(rows))
    tmp.replace(FEED)
    stats.update(built=datetime.now().isoformat(timespec="minutes"), id_field=id_field, ai_calls=new)
    (ROOT / "data" / "merchant_qa_stats.json").write_text(json.dumps(stats, indent=1))
    print(f"Q&A feed built: {stats['with_qa']} of {stats['products']} products have Q&A, {stats['too_little_info']} "
          f"have too little information, maker pages used for {stats['maker_used']}, {len(stats['maker_flags'])} size "
          f"conflicts flagged, {stats['waiting']} waiting for the next run (AI calls this run: {new}).")


if __name__ == "__main__":
    main()
