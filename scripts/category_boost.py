#!/usr/bin/env python3
"""Point your strongest blog posts at the categories we want on page 1.

Your blog posts are the pages Google already sends the most visitors to. A link from a
related, well-visited post to a category tells Google that category matters. For each
target category this picks the 4 related posts with the most Google impressions (last
90 days) that don't link to it yet, and adds one sentence with the link at the end.

    cd /var/www/seo && venv/bin/python scripts/category_boost.py           # preview only
    cd /var/www/seo && venv/bin/python scripts/category_boost.py --apply   # write it
    cd /var/www/seo && venv/bin/python scripts/category_boost.py --undo    # put it all back

Writes only blog post content (Blog MX REST); originals saved in
data/category_boost_backup.json for --undo. At most 2 new links per post.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

BACKUP = ROOT / "data" / "category_boost_backup.json"
PER_TARGET, PER_POST = 4, 2
TARGETS = [  # (url key, topic words in the post title/url, sentence with {a} = the link)
    ("classroom-rugs", ["classroom rug", "classroom carpet", "circle time", "seating rug", "rug"],
     "Setting up your room? Browse our {a}, from small reading rugs to seating rugs for 30 children."),
    ("montessori-toys", ["montessori"],
     "Looking for toys that fit this approach? Shop our {a} by age, all wood and battery-free."),
    ("sensory-toys", ["sensory"],
     "For hands-on ideas you can buy, see our {a} for babies, toddlers and preschoolers."),
    ("alphabet-themed-carpets", ["alphabet", "letter", "abc", "phonics", "literacy", "name recognition"],
     "Want letters on the floor too? Our {a} make the ABCs part of every circle time."),
    ("playroom-carpets", ["playroom", "play room", "nursery", "play space"],
     "To finish the space, browse our {a} in soft, easy-to-clean styles."),
    ("montessori-mirrors", ["mirror", "tummy time", "newborn", "month old", "infant"],
     "A safe floor mirror is a simple start: see our {a}."),
]
# Reviewed with Frank Dec 11: these pairs don't fit, skip them (and don't refill the slot).
EXCLUDE = [("sensory-toys", "sensory carpets and rugs"), ("alphabet-themed-carpets", "storybook")]
ANCHOR = {"classroom-rugs": "classroom rugs", "montessori-toys": "Montessori toys", "sensory-toys": "sensory toys",
          "alphabet-themed-carpets": "alphabet rugs", "playroom-carpets": "playroom rugs",
          "montessori-mirrors": "Montessori mirrors"}


def impressions_by_slug():
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    g = load_config().get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    end = date.today() - timedelta(days=3)
    out = defaultdict(int)
    for r in cl._query_all_rows(cl._get_service(), {"startDate": (end - timedelta(days=90)).isoformat(),
                                                    "endDate": end.isoformat(), "dimensions": ["page"]}):
        p = r["keys"][0]
        if "/blog/" in p:
            out[re.sub(r"[?#].*$", "", p).rstrip("/").rsplit("/", 1)[-1].lower()] += r.get("impressions", 0)
    return out


def plan(posts, impr):
    picks, per_post = [], defaultdict(int)
    for key, words, sentence in TARGETS:
        url = f"/{key}.html"
        cands = []
        for p in posts:
            title, slug = (p.get("name") or "").lower(), (p.get("url_key") or "").lower()
            content = p.get("content") or ""
            if not content or url in content or f"{key}.html" in content:
                continue
            if any(w in title or w.replace(" ", "-") in slug for w in words):
                cands.append((impr.get(slug, 0), p))
        for n, p in sorted(cands, key=lambda x: -x[0])[:PER_TARGET]:
            pid = p.get("entity_id") or p.get("post_id") or p.get("id")
            if not n or per_post[pid] >= PER_POST:
                continue
            if any(t == key and w in (p.get("name") or "").lower() for t, w in EXCLUDE):
                continue
            per_post[pid] += 1
            a = f'<a href="{url}">{ANCHOR[key]}</a>'
            picks.append({"post_id": pid, "post": p.get("name"), "slug": p.get("url_key"), "impressions": n,
                          "target": key, "html": f"<p>{sentence.format(a=a)}</p>"})
    return picks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", action="store_true")
    args = ap.parse_args()
    from src.data_sources.magento_client import MagentoClient
    from scripts.link_sources import list_posts
    mc = MagentoClient()
    if args.undo:
        if not BACKUP.exists():
            sys.exit("Nothing to undo.")
        saved = json.loads(BACKUP.read_text())
        for pid, content in saved.items():
            mc.update_blog_post_content(pid, content)
        BACKUP.unlink()
        print(f"Restored {len(saved)} posts.")
        return
    posts = list_posts(mc)
    picks = plan(posts, impressions_by_slug())
    by_post = defaultdict(list)
    for x in picks:
        by_post[x["post_id"]].append(x)
    for x in picks:
        print(f"{x['target']:24} <- {x['post'][:60]:60} ({x['impressions']:,} impressions/90d)")
    print(f"\n{len(picks)} links in {len(by_post)} posts.")
    if not args.apply:
        print("Preview only. Run again with --apply to add them (--undo puts everything back).")
        return
    content = {(p.get("entity_id") or p.get("post_id") or p.get("id")): p.get("content") or "" for p in posts}
    saved = json.loads(BACKUP.read_text()) if BACKUP.exists() else {}
    done, skipped, failed = 0, [], []
    for pid, xs in by_post.items():
        old = content[pid]
        name = xs[0]["post"]
        if old.lstrip()[:1] in ("{", "["):     # Blog MX block format, not plain HTML: don't touch
            skipped.append((pid, name, old[:300]))
            continue
        saved.setdefault(str(pid), old)
        BACKUP.write_text(json.dumps(saved))
        try:
            mc.update_blog_post_content(pid, old + "\n" + "\n".join(x["html"] for x in xs))
            done += 1
            print(f"  added: {name[:70]}")
        except Exception as e:
            failed.append((pid, name, str(e)[:200], old[:300]))
    print(f"\nAdded links to {done} posts. Flush the Magento cache to see them.")
    for pid, name, sample in skipped:
        print(f"\nSKIPPED (block format) post {pid}: {name[:70]}\n  starts with: {sample}")
    for pid, name, err, sample in failed:
        print(f"\nFAILED post {pid}: {name[:70]}\n  error: {err}\n  starts with: {sample}")


if __name__ == "__main__":
    main()
