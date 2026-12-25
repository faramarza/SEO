"""Is rewriting product descriptions worth it? (Frank, Dec 25 2026: "yeah, do that" = the read-only check.)
Pure helpers; scripts/product_desc_check.py fetches Search Console, Magento and a few searches."""
import re
from collections import Counter


def text(html: str) -> str:
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html or "", flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def probe_sentence(desc: str) -> str | None:
    """A distinctive sentence (8-25 words, no link phrases) to search for word for word on other sites."""
    for s in re.split(r"(?<=[.!?])\s+", text(desc)):
        w = s.split()
        if 8 <= len(w) <= 25 and not re.search(r"browse|click|our full collection|alphabet trains|shipping|\$", s, re.I):
            return " ".join(w[:14])
    return None


def same_text_in_store(products: list) -> dict:
    """{sku: number of OTHER store products with exactly the same description text}."""
    keys = {p["sku"]: re.sub(r"\W+", " ", text(p.get("description")).lower())[:400] for p in products}
    c = Counter(v for v in keys.values() if len(v) > 80)
    return {s: c[k] - 1 for s, k in keys.items() if c.get(k, 0) > 1}


def candidates(pages: list, min_impr: int = 100, pos_min: float = 8, pos_max: float = 20) -> list:
    """Product pages Google already shows on pages 1-2 but below the top 7: where better copy could matter."""
    return sorted([p for p in pages if p["impressions"] >= min_impr and pos_min <= p["position"] <= pos_max],
                  key=lambda p: -p["impressions"])


def summary(all_pages: list, cands: list, rows: list) -> dict:
    prod_impr = sum(p["impressions"] for p in all_pages)
    prod_clicks = sum(p.get("clicks", 0) for p in all_pages)
    stock = [r for r in rows if (r.get("other_sites") or 0) >= 2]
    return {"product_pages_seen": len(all_pages), "product_impressions": prod_impr, "product_clicks": prod_clicks,
            "candidates": len(cands), "candidate_impressions": sum(p["impressions"] for p in cands),
            "candidates_with_copied_text": len(stock),
            "copied_text_impressions": sum(r["impressions"] for r in stock)}
