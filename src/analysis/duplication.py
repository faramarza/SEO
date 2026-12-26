"""Near-duplicate / thin-variation detector — the CORRECT way.

Measures shared PASSAGES between pages via word n-gram shingling (Broder
shingling, the technique search engines actually use for near-duplicate
detection), NOT single-word vocabulary overlap. Two distinct pages on the
same topic share ~0-3% of their 8-word sequences; templated pages that repeat
sentences with a variable swapped ("montessori toys for 3-year-olds" vs
"…4-year-olds") share far more. This finds clusters of such pages so they can
be consolidated.

This is a legitimate, standard method and close to how Google's near-dup
detection historically works — it is NOT Google's exact (proprietary,
semantic-ML) system, and the threshold is a calibrated heuristic, not an
official cutoff. Reported honestly as such in the UI.

Data comes from fetching the live pages (full body text, nav/header/footer
stripped) — never a 200-word preview, so the numbers are real.
"""

import fcntl
import json
import re
from datetime import datetime
from pathlib import Path

STORE_PATH = Path(__file__).parent.parent.parent / "data" / "duplication.json"

SHINGLE_N = 8              # words per passage-shingle
# % of 8-word passages two pages must share to count as templated. Distinct
# same-topic pages sit near 0-3%; this catches real repeated boilerplate.
DUP_THRESHOLD = 12.0
MIN_WORDS = 120           # ignore pages too short to judge


def load_store(path: Path = STORE_PATH) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"clusters": [], "settings": {"threshold": DUP_THRESHOLD}}


def save_store(store: dict, path: Path = STORE_PATH):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    with open(lock, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(store, indent=2))
        tmp.replace(path)


# ----------------------------------------------------------------- shingles
def page_words(html: str) -> list:
    """Visible body words, lowercased — nav/header/footer/script/style removed
    so shared chrome doesn't masquerade as duplicate content."""
    html = re.sub(r"(?is)<(script|style|nav|header|footer|noscript)[^>]*>.*?</\1>",
                  " ", html or "")
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    return re.findall(r"[a-z]+", text.lower())


def shingles(words, n: int = SHINGLE_N) -> set:
    if len(words) < n:
        return set()
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def overlap_pct(s1: set, s2: set) -> float:
    """Jaccard % over the two shingle sets."""
    if not s1 or not s2:
        return 0.0
    union = len(s1 | s2)
    return (len(s1 & s2) / union * 100) if union else 0.0


# ----------------------------------------------------------------- clustering
class _UnionFind:
    def __init__(self, items):
        self.parent = {i: i for i in items}

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


def canonical_path(html: str) -> str:
    """Path of <link rel="canonical">, '' if none. A page whose canonical is another page (or that redirected to
    one) is not a duplicate: it IS that page (Dec 26 2026: /montessori-spellmaster-toy.html redirects to
    /name-trains.html and was reported as 100% duplicate)."""
    m = re.search(r'<link[^>]+rel=["\']canonical["\'][^>]*>', html or "", re.I)
    if not m:
        return ""
    h = re.search(r'href=["\']([^"\']+)', m.group(0))
    return _path(h.group(1)) if h else ""


def _path(u: str) -> str:
    u = (u or "").split("?")[0].split("#")[0]
    if "://" in u:
        rest = u.split("://", 1)[1]
        u = "/" + rest.split("/", 1)[1] if "/" in rest else "/"
    return u.rstrip("/").lower() or "/"


def find_clusters(pages, threshold: float = DUP_THRESHOLD):
    """pages: [{"url","shingles"(set),"impressions","title","asset_type"}]. Returns clusters of pages that each
    share > threshold passages WITH THE PILLAR itself.

    Dec 26 2026: this used single-linkage (A~B and B~C put A and C together), which chained 315 unrelated pages
    (rug variants, track brackets, redirected old products) into one cluster with name puzzles as 'pillar' and
    told Frank to 301-redirect /name-trains.html. Now star clusters: the highest-impression unassigned page is the
    pillar and only pages that overlap IT directly join. Pages of a different type (category vs product vs blog)
    never join each other's cluster.
    """
    index = {}
    for i, p in enumerate(pages):
        for sh in p["shingles"]:
            index.setdefault(sh, []).append(i)
    neighbours = {}
    for plist in index.values():
        if 1 < len(plist) <= 50:          # a passage on 50+ pages is site chrome, not content
            for a in plist:
                neighbours.setdefault(a, set()).update(x for x in plist if x != a)
    order = sorted(range(len(pages)), key=lambda i: -(pages[i].get("impressions") or 0))
    assigned, clusters = set(), []
    for i in order:
        if i in assigned:
            continue
        members = []
        for j in sorted(neighbours.get(i, ()), key=lambda j: -(pages[j].get("impressions") or 0)):
            if j in assigned or (pages[j].get("asset_type") or "") != (pages[i].get("asset_type") or ""):
                continue
            pct = overlap_pct(pages[i]["shingles"], pages[j]["shingles"])
            if pct >= threshold:
                members.append((j, pct))
        if not members:
            continue
        assigned.add(i)
        assigned.update(j for j, _ in members)
        pillar = pages[i]
        kind = pillar.get("asset_type") or ""
        clusters.append({
            "pillar": {"url": pillar["url"], "title": pillar.get("title", ""),
                       "impressions": pillar.get("impressions", 0), "asset_type": kind},
            "consolidate": [{"url": pages[j]["url"], "title": pages[j].get("title", ""),
                             "impressions": pages[j].get("impressions", 0), "overlap": round(pct, 1)}
                            for j, pct in members],
            "max_overlap": round(max(p for _, p in members), 1),
            "pair_overlaps": [{"a": pillar["url"], "b": pages[j]["url"], "pct": round(pct, 1)}
                              for j, pct in members][:20],
            "page_count": len(members) + 1,
            # Advice by page type: never 'redirect' categories (they are shop pages with their own products).
            "advice": ("Same text on several category pages: make each intro specific to its own products. "
                       "Do NOT redirect category pages." if kind == "category" else
                       "Product variants share the maker's description: fine for sizes/colors of one item; "
                       "if they are separate products, give each its own first paragraph." if kind == "product" else
                       "Same article at two addresses: keep one and redirect the other."),
        })
    clusters.sort(key=lambda c: (-c["max_overlap"], -(c["pillar"]["impressions"] or 0)))
    return clusters


def run_report(store, scanned, fetched, cluster_count):
    store["last_scan"] = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "pages_scanned": scanned, "pages_fetched": fetched,
        "clusters_found": cluster_count,
    }
    return store
