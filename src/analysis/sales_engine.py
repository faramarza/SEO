"""Sales engine — turn the data Governor already has into money.

This module answers two questions for a non-technical operator:

  1. "Where am I losing sales right now?"  -> build_sales_leaks()
  2. "What do I do TODAY to get some back?" -> build_daily_plan()

Everything is computed from numbers the evaluation already persists in
`latest_evaluation.json`:

  * eval_data["ga4_account"]  -> site-wide {sessions, add_to_carts, purchases,
    revenue, aov} across all channels (the real funnel + a reliable AOV).
  * eval_data["results"][*]   -> per page: ga4_sessions (ORGANIC), ga4_purchases,
    ga4_add_to_carts, ga4_revenue, and for matched products item_purchases /
    item_added_to_cart / item_revenue (all channels).

Hard rule: NEVER invent a number. If the data to size a leak isn't present, the
leak is either omitted or shown without a dollar figure — and sales_readiness()
tells the operator exactly what to connect so it CAN be sized. Dollar figures are
estimates over the evaluation window (≈ a month) and are labelled as such.

No third-party imports — pure stdlib so it is trivially testable.
"""

from __future__ import annotations

import html
import re
from datetime import date, timedelta
from typing import Any, Optional

# ── Tunables (conservative on purpose) ──────────────────────────────────────
# A healthy cart→purchase ("close") rate. Below this is a real, recoverable leak.
TARGET_CLOSE = 0.30
# Don't flag a product as leaky on a handful of carts — too noisy to act on.
MIN_CARTS = 5
# A product/category page needs this many organic visitors before "no sales"
# means something rather than just being quiet.
MIN_SESSIONS = 30
# Cap the assumed conversion rate we credit dead traffic with, so leak #3 can
# never over-promise even if the site CVR is freakishly high.
MAX_ASSUMED_CVR = 0.05
# A product "converts well" (worth sending more traffic to) at this multiple of
# the site's own average conversion rate.
WINNER_CVR_MULT = 1.5
# Per-product funnel: a product needs this many item views before a low
# add-to-cart rate is a signal rather than noise.
MIN_VIEWS = 50
# A healthy view→add-to-cart rate. Below this, people see the product but don't
# want it enough to add it — the real leak is BEFORE the cart.
TARGET_ATC = 0.05

_BOOK_RE = re.compile(
    r"\b(book|storybook|story ?book|i ?see ?me|iseeme|goodnight|bedtime|"
    r"personalized (?:book|story))\b", re.I)

# A store that sells personalized / custom goods has a DIFFERENT leak profile:
# generic "add a returns guarantee" is wrong (personalized items can't be
# returned), and the real friction is the personalization form + the anxiety of
# buying something you can't preview and can't send back.
_PERSONALIZED_RE = re.compile(
    r"personaliz|personalis|\bname train|\bcustom|monogram|engrav", re.I)


def _store_profile(config: dict = None) -> dict:
    """Infer the store's sales model from config so advice fits the business.
    `business_context.product_families` drives it; explicit `sells_personalized`
    / `no_returns` flags override. Personalized goods are treated as
    non-returnable unless config says otherwise."""
    bc = (config or {}).get("business_context", {}) or {}
    fams = " ".join(str(x) for x in (bc.get("product_families") or []))
    personalized = bool(_PERSONALIZED_RE.search(fams))
    if "sells_personalized" in bc:
        personalized = bool(bc["sells_personalized"])
    no_returns = bool(bc.get("no_returns", personalized))
    return {"personalized": personalized, "no_returns": no_returns}


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _aov(account: dict) -> Optional[float]:
    """Average order value from account totals (all channels). None if unknown —
    callers must treat None as 'can't put a dollar figure on it yet'."""
    aov = account.get("aov")
    if aov:
        return float(aov)
    rev, orders = _num(account.get("revenue")), _num(account.get("purchases"))
    return round(rev / orders, 2) if rev > 0 and orders > 0 else None


def _site_cvr(account: dict) -> Optional[float]:
    sess, orders = _num(account.get("sessions")), _num(account.get("purchases"))
    return (orders / sess) if sess > 0 and orders > 0 else None


def _junk_url(url: str) -> bool:
    """GA4 sometimes reports '(not set)' / empty paths. Never build a leak on one."""
    u = (url or "").strip()
    return (not u) or "(not set)" in u or u.endswith("/(not%20set)")


def _looks_encoded(url: str) -> bool:
    """True for the garbled base64 blog slugs GA4 sometimes reports (e.g.
    /blog/c2NyZWVuLW, /blog/ZnVuLXdheX) — a no-hyphen, mixed-case, base64-alphabet
    token. Real slugs are hyphenated lowercase words, so these are almost always
    phantom/encoded URLs, not pages worth a 'fix this' card."""
    seg = (url or "").split("?", 1)[0].split("#", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    if not seg or "-" in seg or "_" in seg or "." in seg or len(seg) < 6:
        return False
    has_upper = any(c.isupper() for c in seg)
    has_lower = any(c.islower() for c in seg)
    only_b64 = re.fullmatch(r"[A-Za-z0-9+/=]+", seg) is not None
    return has_upper and has_lower and only_b64


def _is_product(r: dict) -> bool:
    return (r.get("asset_type") or "").lower() in ("product", "category")


def _label(r: dict) -> str:
    return (r.get("title") or r.get("url") or "").strip() or r.get("url", "")


# A store can quietly contain two businesses with different sales motions. Here,
# classroom rugs / carpets are institutional (schools buy by quote/PO after long
# research) — they get big traffic but ~never impulse add-to-cart, so blending
# them into the consumer funnel wrecks the numbers. Classify + set aside.
_B2B_RE = re.compile(
    r"carpets?\s*for\s*kids|classroom|\brug\b|\bcarpet\b|institutional|"
    r"\d+\s*ft[\s-]*x[\s-]*\d+\s*ft", re.I)


def _is_b2b(label: str, config: dict = None) -> bool:
    """True if this product belongs to a B2B/institutional line (configurable via
    business_context.b2b_product_patterns; defaults to classroom rugs/carpets)."""
    pats = ((config or {}).get("business_context", {}) or {}).get("b2b_product_patterns")
    if pats:
        try:
            return any(re.search(p, label or "", re.I) for p in pats)
        except re.error:
            return False
    return bool(_B2B_RE.search(label or ""))


# ── Leak builders ────────────────────────────────────────────────────────────

def _leak_checkout(account: dict, profile: dict = None, funnel: dict = None) -> Optional[dict]:
    """Cart→purchase abandonment. Uses the by-USERS funnel when available (the only
    honest cart→buy rate — account add_to_carts is an EVENT count and makes the
    close rate look fake-low). Steps adapt to the store model."""
    profile = profile or {}
    if funnel and funnel.get("available") and funnel.get("_cart_users"):
        carts, orders = _num(funnel["_cart_users"]), _num(funnel["_buy_users"])
    else:
        carts, orders = _num(account.get("add_to_carts")), _num(account.get("purchases"))
    if carts < MIN_CARTS or orders <= 0:
        return None
    close = orders / carts
    if close >= TARGET_CLOSE:
        return None  # cart→purchase is healthy — there's no checkout leak to show
    aov = _aov(account)
    dollars = round((TARGET_CLOSE - close) * carts * aov) if aov else None
    sev = "high" if (dollars or 0) >= 500 else "medium"

    if profile.get("personalized"):
        why = ("Pure lost money — these shoppers already wanted it enough to add it. "
               "On a personalized, non-returnable store the usual culprit is NOT the "
               "generic checkout basics: it's the personalization form asking for too "
               "much, and the anxiety of paying for something they can't preview and "
               "can't send back. Fix those two and this number moves.")
        steps = [
            "On your phone, buy one of your own personalized items start to finish. Count "
            "every field you're FORCED to fill — your custom-option form is the likeliest "
            "friction.",
            "Cut required personalization fields to the minimum; give the rest smart "
            "defaults; validate inline so no one hits 'go back and fix it' at the end.",
            "If you don't already offer them, add Apple Pay / Google Pay / Shop Pay — on "
            "mobile they skip the address/form slog. (Already have them? Tick this off.)",
            "Show exactly what they'll get: a clear photo of a finished item with a real "
            "name, right next to the name field.",
            "Only promise what you actually do. If you really check names before the order "
            "goes to the maker, or fix your own mistakes free, say so by the Pay button. "
            "If you don't, don't claim it.",
            "Quick checks (most stores already have these): free-shipping shown up front, "
            "guest checkout on, one-page checkout, abandoned-cart email live.",
        ]
    else:
        why = ("This is pure lost money — these shoppers already wanted the product "
               "enough to add it. Something between the cart and the thank-you page "
               "is stopping them: surprise shipping cost, a forced account, too many "
               "form fields, or no trust/returns reassurance.")
        steps = [
            "Buy one of your own products on your phone, start to finish. Time it and "
            "note every moment you hesitate — that's your list.",
            "Show the shipping cost (or 'free shipping over $X') BEFORE checkout, not as "
            "a surprise at the end.",
            "Allow guest checkout — never force account creation to buy.",
            "Cut the checkout to the fewest fields possible; enable address autofill.",
            "Put returns/guarantee + a security badge right next to the Pay button.",
            "Turn on an abandoned-cart email (recover ~10% of these for near-zero cost).",
        ]
    return {
        "id": "checkout_abandonment",
        "category": "conversion",
        "severity": sev,
        "dollars": dollars,
        "title": "People add to cart and don't buy",
        "what": (f"{int(carts)} add-to-carts turned into only {int(orders)} orders "
                 f"({close*100:.0f}% close rate). A healthy store closes ~{int(TARGET_CLOSE*100)}%."),
        "why": why,
        "steps": steps,
        "evidence": {"add_to_carts": int(carts), "orders": int(orders),
                     "close_rate_pct": round(close * 100, 1),
                     "target_pct": int(TARGET_CLOSE * 100), "aov": aov},
        "where": [],
    }


_CHECKOUT_STEP_OK = 0.60   # begin_checkout -> purchase: healthy completion band


def _leak_checkout_step(account: dict, funnel: dict = None,
                        profile: dict = None) -> Optional[dict]:
    """The checkout STEP itself: people who START checkout (begin_checkout) and never
    finish. This is distinct from cart→order and is otherwise INVISIBLE — a store can
    have a healthy cart→order yet still bleed committed buyers at the payment step
    (surprise shipping, forced account, hidden wallet buttons). Only fires when
    cart→order is healthy (so it doesn't double-count the broader cart leak)."""
    if not (funnel and funnel.get("available")):
        return None
    checkouts = _num(funnel.get("_checkout_users"))
    carts = _num(funnel.get("_cart_users"))
    buys = _num(funnel.get("_buy_users"))
    if checkouts < MIN_CARTS or buys <= 0:
        return None
    # If cart→order itself is weak, _leak_checkout already covers it — don't stack.
    if carts and (buys / carts) < TARGET_CLOSE:
        return None
    rate = buys / checkouts
    if rate >= _CHECKOUT_STEP_OK:
        return None  # checkout completion is healthy
    aov = _aov(account)
    lost = (_CHECKOUT_STEP_OK - rate) * checkouts   # recoverable orders at a healthy rate
    dollars = round(lost * aov) if aov else None
    sev = "high" if (dollars or 0) >= 400 else "medium"
    return {
        "id": "checkout_step_abandonment",
        "category": "conversion",
        "severity": sev,
        "dollars": dollars,
        "title": "Buyers abandon AT checkout",
        "what": (f"{int(checkouts)} people started checkout but only {int(buys)} finished "
                 f"({rate*100:.0f}% completion). That's {int(checkouts - buys)} committed "
                 f"buyers lost at the payment step (healthy is ~{int(_CHECKOUT_STEP_OK*100)}%)."),
        "why": ("These shoppers made it all the way TO checkout — they wanted to buy. "
                "Losing them here is the most expensive leak on the site, and it's usually "
                "friction you can't see from the cart: a shipping cost that appears only at "
                "the end, a forced account, too many form fields, or your Apple/Google Pay "
                "buttons being buried. Your overall cart→order looks fine, which is exactly "
                "why this step hides."),
        "steps": [
            "On your phone, buy one of your own products from cart to confirmation — note "
            "every screen where you'd hesitate. That's the fix list.",
            "Show the full price (shipping + tax) BEFORE the final step — surprise cost is "
            "the #1 checkout killer.",
            "Put Apple Pay / Google Pay / Shop Pay at the TOP of checkout (you have them — "
            "make them the first thing, so mobile buyers skip the forms).",
            "Allow guest checkout; never force account creation to buy.",
            "Turn on an abandoned-checkout email — recovers ~10% of these for near-zero cost.",
        ],
        "evidence": {"checkouts": int(checkouts), "orders": int(buys),
                     "completion_pct": round(rate * 100, 1),
                     "target_pct": int(_CHECKOUT_STEP_OK * 100), "aov": aov},
        "where": [],
    }


def _leak_leaky_products(results: list, account: dict, profile: dict = None,
                         config: dict = None) -> list:
    """Product pages where lots of people add to cart but few buy — your worst
    offenders, ranked by estimated lost dollars. B2B/institutional lines are
    excluded (different sales motion)."""
    aov = _aov(account)
    out = []
    for r in results:
        if not _is_product(r) or _is_b2b(_label(r), config) or _junk_url(r.get("url")):
            continue
        carts = _num(r.get("item_added_to_cart")) or _num(r.get("ga4_add_to_carts"))
        buys = _num(r.get("item_purchases")) or _num(r.get("ga4_purchases"))
        if carts < MIN_CARTS:
            continue
        # A product with carts but ZERO attributed purchases is almost always a
        # GA4 item-attribution gap (the order didn't get tagged to this item), not
        # a real 0% close — and a "0% close, $thousands" card contradicts the
        # trustworthy by-users funnel. Require at least one attributed purchase so
        # the close rate is measurable; otherwise we simply can't judge this page.
        if buys < 1:
            continue
        close = buys / carts
        if close >= TARGET_CLOSE:
            continue
        lost_orders = (TARGET_CLOSE - close) * carts
        unit = (_num(r.get("item_revenue")) / buys) if buys and _num(r.get("item_revenue")) else aov
        dollars = round(lost_orders * unit) if unit else None
        if (profile or {}).get("personalized"):
            steps = [
                f"Open {r.get('url','the page')} on a phone and buy it yourself — watch the "
                "personalization step for friction.",
                "Show exactly what they'll get: a clear photo of a finished item with a real "
                "name, right next to the name field.",
                "Make the price, free shipping and the Christmas order-by date impossible to "
                "miss above the fold. Only state promises you actually keep.",
                "Add 3–5 real customer reviews near the Add-to-Cart button — social proof "
                "closes personalized carts.",
            ]
        else:
            steps = [
                f"Open {r.get('url','the page')} and look at it as a first-time buyer on a phone.",
                "Make the price, shipping and 'in stock' status impossible to miss above the fold.",
                "Add 3–5 real customer reviews near the Add-to-Cart button (social proof closes carts).",
                "State the returns / satisfaction guarantee on the page, not buried in a footer link.",
            ]
            if _BOOK_RE.search(_label(r)):
                steps.insert(1, "BOOKS: show a sample page with a real child's name; "
                                "the missing preview is your known book leak.")
        out.append({
            "id": "leaky_product:" + (r.get("url") or _label(r)),
            "category": "conversion",
            "severity": "high" if (dollars or 0) >= 300 else "medium",
            "dollars": dollars,
            "title": f"Cart abandoned: {_label(r)}",
            "what": (f"{int(carts)} added to cart, only {int(buys)} bought "
                     f"({close*100:.0f}% close)."),
            "why": ("People want this product — they added it — but the page or checkout "
                    "loses them. Fixing one high-traffic product page is the fastest money "
                    "on the site."),
            "steps": steps,
            "evidence": {"add_to_carts": int(carts), "orders": int(buys),
                         "close_rate_pct": round(close * 100, 1)},
            "where": [r.get("url")] if r.get("url") else [],
        })
    out.sort(key=lambda x: (x["dollars"] is None, -(x["dollars"] or 0)))
    return out


def _leak_dead_traffic(results: list, account: dict, config: dict = None,
                       exclude_urls: set = None) -> list:
    """Product/category pages that get real organic visitors and sell NOTHING —
    not even an add-to-cart. Buyers landing and leaving. B2B lines and anything
    already covered by the per-product add-to-cart leak are excluded."""
    aov = _aov(account)
    cvr = _site_cvr(account)
    assumed = min(cvr, MAX_ASSUMED_CVR) if cvr else None
    exclude_urls = exclude_urls or set()
    out = []
    for r in results:
        if not _is_product(r) or _is_b2b(_label(r), config) or _junk_url(r.get("url")):
            continue
        if r.get("url") in exclude_urls:
            continue
        sess = _num(r.get("ga4_sessions"))
        buys = _num(r.get("item_purchases")) or _num(r.get("ga4_purchases"))
        carts = _num(r.get("item_added_to_cart")) or _num(r.get("ga4_add_to_carts"))
        if sess < MIN_SESSIONS or buys > 0 or carts > 0:
            continue
        dollars = round(sess * assumed * aov) if (assumed and aov) else None
        out.append({
            "id": "dead_traffic:" + (r.get("url") or _label(r)),
            "category": "conversion",
            "severity": "medium" if (dollars or 0) >= 150 else "low",
            "dollars": dollars,
            "title": f"Traffic but zero sales: {_label(r)}",
            "what": (f"{int(sess)} organic visits in the window, 0 add-to-carts, 0 orders."),
            "why": ("Visitors arrive and leave without even trying to buy. Either the page "
                    "doesn't match what they searched for, the offer/price isn't clear, or "
                    "there's no reason to trust you yet."),
            "steps": [
                f"Check the search terms bringing people to {r.get('url','this page')} "
                "(GSC) — does the page actually answer them?",
                "Make the main offer + a clear call-to-action visible without scrolling.",
                "Add reviews / photos / a guarantee so a stranger has a reason to buy.",
                "If the page is informational (a guide), link it to the matching product "
                "page — a reader is not a buyer until you point them at the thing to buy.",
            ],
            "evidence": {"organic_sessions": int(sess), "add_to_carts": 0, "orders": 0},
            "where": [r.get("url")] if r.get("url") else [],
        })
    out.sort(key=lambda x: (x["dollars"] is None, -(x["dollars"] or 0)))
    return out


def _winners_starved(results: list, account: dict, config: dict = None) -> list:
    """The happy opposite: products that CONVERT well but barely get traffic.
    Tells the operator where to point ad spend / internal links for fast wins.
    Consumer products only — B2B rugs aren't an ad-spend target."""
    cvr = _site_cvr(account)
    if not cvr:
        return []
    aov = _aov(account)
    out = []
    for r in results:
        if not _is_product(r) or _is_b2b(_label(r), config):
            continue
        sess = _num(r.get("ga4_sessions"))
        buys = _num(r.get("item_purchases")) or _num(r.get("ga4_purchases"))
        if buys <= 0 or sess < 10:
            continue
        pcvr = buys / sess
        if pcvr < cvr * WINNER_CVR_MULT:
            continue
        per_100 = round(pcvr * 100 * aov) if aov else None
        out.append({
            "id": "winner:" + (r.get("url") or _label(r)),
            "category": "growth",
            "severity": "opportunity",
            "dollars": None,  # upside, not a leak — don't book it as recovered money
            "title": f"Proven converter, starved: {_label(r)}",
            "what": (f"Converts at {pcvr*100:.1f}% (vs site {cvr*100:.1f}%) on only "
                     f"{int(sess)} organic visits."
                     + (f" ~${per_100} per 100 visitors." if per_100 else "")),
            "why": ("This product already sells when people see it. The cheapest growth "
                    "you have is sending it MORE of the traffic you're already paying for."),
            "steps": [
                "Point your ad budget at this product first — it has the best proven close.",
                "Link to it from your homepage and your most-visited pages.",
                "Feature it in any roundup pitch / gift guide — lead with a proven winner.",
            ],
            "evidence": {"organic_sessions": int(sess), "orders": int(buys),
                         "product_cvr_pct": round(pcvr * 100, 2),
                         "site_cvr_pct": round(cvr * 100, 2)},
            "where": [r.get("url")] if r.get("url") else [],
        })
    out.sort(key=lambda x: -(x["evidence"]["product_cvr_pct"]))
    return out


def _leak_no_reviews(results: list, reviews: dict, config: dict = None) -> list:
    """Products with real traffic but no stored reviews — a social-proof leak we
    can actually fix with the review engine. Only emitted when we KNOW the review
    store is wired (reviews is a dict); never fabricates a count. B2B lines are
    excluded — reviews aren't the lever for a quote/PO purchase."""
    if reviews is None:
        return []
    have = set()
    for url in (reviews or {}):
        have.add(url)
    out = []
    for r in results:
        if (r.get("asset_type") or "").lower() != "product" or _is_b2b(_label(r), config) \
                or _junk_url(r.get("url")):
            continue
        sess = _num(r.get("ga4_sessions"))
        url = r.get("url", "")
        if sess < MIN_SESSIONS or url in have:
            continue
        out.append({
            "id": "no_reviews:" + (url or _label(r)),
            "category": "discovery",
            "severity": "low",
            "dollars": None,
            "title": f"No reviews yet: {_label(r)}",
            "what": f"{int(sess)} organic visits, no customer reviews on file.",
            "why": ("Reviews are the #1 thing that converts a hesitant shopper, and they're "
                    "exactly what Google and AI engines quote. Free to collect, high payoff."),
            "steps": [
                "Email the last 10 buyers of this product and ask for a one-line review.",
                "Paste what they say into Governor's Content Studio review box so it's reused.",
                "Add review schema so the stars show in Google and AI answers.",
            ],
            "evidence": {"organic_sessions": int(sess), "reviews_on_file": 0},
            "where": [url] if url else [],
        })
    out.sort(key=lambda x: -x["evidence"]["organic_sessions"])
    return out


def _leak_low_add_to_cart(results: list, account: dict, profile: dict = None,
                          config: dict = None) -> list:
    """THE top-of-funnel leak: consumer products that get real views but few
    add-to-carts. This is where the money usually hides — the problem is BEFORE
    the cart, not at checkout. Needs item_viewed (re-run the evaluation to get
    it). B2B lines are excluded; they're a different sales motion."""
    aov = _aov(account)
    carts_acct, orders_acct = _num(account.get("add_to_carts")), _num(account.get("purchases"))
    site_close = (orders_acct / carts_acct) if carts_acct > 0 and orders_acct > 0 else None
    out = []
    for r in results:
        if (r.get("asset_type") or "").lower() != "product" or _is_b2b(_label(r), config) \
                or _junk_url(r.get("url")):
            continue
        views = _num(r.get("item_viewed"))
        if views < MIN_VIEWS:
            continue
        carts = _num(r.get("item_added_to_cart"))
        buys = _num(r.get("item_purchases"))
        atc = carts / views if views else 0
        if atc >= TARGET_ATC:
            continue  # healthy top of funnel — not a leak
        close = (buys / carts) if carts > 0 and buys > 0 else (site_close or TARGET_CLOSE)
        unit = (_num(r.get("item_revenue")) / buys) if buys and _num(r.get("item_revenue")) else aov
        lost_orders = (TARGET_ATC - atc) * views * close
        dollars = round(lost_orders * unit) if unit else None
        if (profile or {}).get("personalized"):
            steps = [
                f"Watch 5 recordings of visitors on {r.get('url','this page')} who didn't add "
                "to cart — do they start personalizing and give up, or leave in seconds?",
                "If they bail at personalization: don't force the full custom form before "
                "add-to-cart. Let them add first and personalize after, or cut required fields.",
                "Make the price, FREE shipping and the Add-to-Cart button visible without "
                "scrolling — on mobile especially.",
                "Show a photo of a finished item with a real name, plus 2–3 reviews, so a hesitant parent trusts it enough to add.",
            ]
        else:
            steps = [
                f"Watch 5 recordings of visitors on {r.get('url','this page')} who didn't add "
                "to cart — where do they lose interest?",
                "Make the price, shipping and Add-to-Cart button visible without scrolling.",
                "Lead with the benefit + a photo that matches what they searched for.",
                "Add reviews / a guarantee so a stranger has a reason to commit.",
            ]
        out.append({
            "id": "low_atc:" + (r.get("url") or _label(r)),
            "category": "conversion",
            "severity": "high" if (dollars or 0) >= 300 else "medium" if (dollars or 0) >= 100 else "low",
            "dollars": dollars,
            "title": f"Views but few add-to-carts: {_label(r)}",
            "what": (f"{int(views)} product views, only {int(carts)} added to cart "
                     f"({atc*100:.1f}%). Healthy is ~{int(TARGET_ATC*100)}%+."),
            "why": ("People SEE this product but don't want it enough to add it — the leak is "
                    "before the cart, not at checkout. Either the traffic isn't a fit, or the "
                    "page/personalization isn't convincing them to commit."),
            "steps": steps,
            "evidence": {"views": int(views), "add_to_carts": int(carts),
                         "atc_rate_pct": round(atc * 100, 2),
                         "target_atc_pct": int(TARGET_ATC * 100), "orders": int(buys)},
            "where": [r.get("url")] if r.get("url") else [],
        })
    out.sort(key=lambda x: (x["dollars"] is None, -(x["dollars"] or 0)))
    return out


def _b2b_products(results: list, account: dict, config: dict = None) -> list:
    """Your institutional line (classroom rugs etc.) shown on its own — big
    traffic, considered/quote purchase, NOT an impulse-cart failure. Informational
    so the operator stops judging it by the consumer funnel and sells it right."""
    out = []
    for r in results:
        if (r.get("asset_type") or "").lower() != "product" or not _is_b2b(_label(r), config) \
                or _junk_url(r.get("url")):
            continue
        views = _num(r.get("item_viewed"))
        sess = _num(r.get("ga4_sessions"))
        carts = _num(r.get("item_added_to_cart"))
        buys = _num(r.get("item_purchases"))
        if views < MIN_VIEWS and sess < MIN_SESSIONS and not carts and not buys:
            continue
        out.append({
            "id": "b2b:" + (r.get("url") or _label(r)),
            "title": _label(r),
            "views": int(views), "organic_sessions": int(sess),
            "add_to_carts": int(carts), "orders": int(buys),
            "url": r.get("url", ""),
        })
    out.sort(key=lambda x: -(x["views"] or x["organic_sessions"]))
    return out


def b2b_opportunity(b2b_products: list) -> Optional[dict]:
    """Turn the B2B/rug list into a FIRST-CLASS finding instead of a footnote:
    schools are adding high-ticket classroom rugs to the cart but not ordering,
    because there's no quote/PO path. One rug can outweigh dozens of name trains,
    so this may be the biggest untapped sale on the site. Returns None when there's
    no real interest signal (no add-to-carts) — never invents an opportunity.

    No dollar figure: rug prices aren't reliably in the data, and a fabricated
    number here is exactly the kind of guess we don't make. The honest signal is
    the demand (carts) with no conversion path.

    CREDIBLE carts only: a product with add-to-carts but ZERO product-page views is
    almost certainly a GA4 item-attribution artifact (you can't add a cart to a page
    nobody viewed), so those carts are excluded from the headline and reported
    separately as 'unverified'. Without this guard a handful of phantom 0-view carts
    can more than double the number and oversell the opportunity."""
    prods = b2b_products or []

    def _c(p): return int(p.get("add_to_carts") or 0)
    def _o(p): return int(p.get("orders") or 0)
    def _v(p): return int(p.get("views") or 0)

    # Credible = added to cart, never ordered, AND the product page was actually
    # viewed (so the cart is real demand, not an attribution ghost).
    credible = [p for p in prods if _c(p) >= 1 and _o(p) == 0 and _v(p) >= 1]
    # Unverified = carts on a product with no recorded views — flagged, not counted.
    unverified = [p for p in prods if _c(p) >= 1 and _o(p) == 0 and _v(p) == 0]
    credible.sort(key=lambda p: -_c(p))

    credible_carts = sum(_c(p) for p in credible)
    unverified_carts = sum(_c(p) for p in unverified)
    total_orders = sum(_o(p) for p in prods)
    if credible_carts < 1:
        return None  # no trustworthy demand signal -> no opportunity (never invent one)

    caveat = ""
    if unverified:
        caveat = (f" (Ignored {unverified_carts} more add-to-cart(s) on "
                  f"{len(unverified)} rug(s) that had NO recorded product-page views — "
                  "almost certainly GA4 attribution noise, not real demand.)")
    return {
        "id": "b2b_opportunity",
        "add_to_carts": credible_carts,
        "orders": total_orders,
        "stuck_count": len(credible),
        "unverified_carts": unverified_carts,
        "unverified_count": len(unverified),
        "title": "Schools are trying to buy rugs — give them a quote path",
        "what": (f"{credible_carts} credible add-to-cart(s) across {len(credible)} "
                 f"classroom rug(s), but {total_orders} order(s) — people with real "
                 "interest who never got a way to buy." + caveat),
        "why": ("These are institutions (schools/daycares), not impulse shoppers: they "
                "add a high-ticket rug to price it, then need a quote or purchase order — "
                "not a self-serve checkout. One classroom-rug order can be worth more than "
                "dozens of name trains, so a simple quote path here may be the biggest "
                "untapped sale on your site."),
        "steps": [
            "Add a 'Request a quote / bulk pricing' button on every classroom-rug page "
            "and on the rug category — next to (or instead of) Add-to-Cart.",
            "Capture school name, email, quantity and the rug + size; send it to your inbox.",
            "Offer purchase-order / net-30 terms and bulk pricing — schools buy on POs.",
            "List the rugs people added but didn't order, and chase those first.",
        ],
        "top": [{"title": p.get("title"), "url": p.get("url"),
                 "add_to_carts": _c(p)} for p in credible[:6]],
    }


# ── The real site funnel (by USERS) ─────────────────────────────────────────
# Healthy bands per step, used only to say which step is the leak — never to
# fabricate a dollar figure.
_VIEW_RATE_OK = 50.0   # % of visitors who reach a product (below = traffic leak)
_ATC_OK = 5.0          # % of product-reachers who add to cart
_CLOSE_OK = 20.0       # % of carts that purchase


def site_funnel(eval_data: dict) -> Optional[dict]:
    """The trustworthy funnel from GA4 event counts, by USERS: visited -> reached a
    product -> added to cart -> (started checkout) -> purchased. Returns None when
    the event data isn't present (old evaluation) — never guesses. Identifies the
    single leaking step by comparing each rate to a healthy band.

    "Reached a product" counts distinct users who viewed a product page, clicked a
    product in a list/carousel (select_item), OR added to cart — because a storefront
    whose homepage uses JS product carousels lets people engage with and buy products
    without ever opening a product-detail page. Counting view_item alone would
    badly undercount how many people actually reach a product."""
    f = (eval_data or {}).get("ga4_funnel") or {}
    tot = (f.get("_totals") or {}).get("users") or 0

    def u(ev):
        return int((f.get(ev) or {}).get("users") or 0)

    carts, checkouts, buys = u("add_to_cart"), u("begin_checkout"), u("purchase")
    # Distinct users who reached a product in any way. Prefer the combined
    # _engaged count (a single GA4 query — the only correct way, since per-event
    # user counts overlap and can't be summed); fall back to view_item for old
    # evaluations that predate _engaged.
    engaged = int((f.get("_engaged") or {}).get("users") or 0)
    if not engaged:
        engaged = u("view_item")
    # add_to_cart users are part of the engaged set by definition, so engaged is
    # never below carts; guard anyway so a stale/partial pull can't invert the funnel.
    engaged = max(engaged, carts)
    viewers = engaged
    if not tot or not viewers:
        return None

    view_rate = viewers / tot * 100
    atc_rate = (carts / viewers * 100) if viewers else 0
    close_rate = (buys / carts * 100) if carts else 0

    steps = [
        {"label": "Visited the site", "users": tot, "pct_of_all": 100.0, "pct_of_prev": None},
        {"label": "Reached a product", "users": viewers,
         "pct_of_all": round(view_rate, 1), "pct_of_prev": round(view_rate, 1)},
        {"label": "Added to cart", "users": carts,
         "pct_of_all": round(carts / tot * 100, 1), "pct_of_prev": round(atc_rate, 1)},
    ]
    if checkouts:
        steps.append({"label": "Started checkout", "users": checkouts,
                      "pct_of_all": round(checkouts / tot * 100, 1),
                      "pct_of_prev": round(checkouts / carts * 100, 1) if carts else None})
    # "% of previous" is relative to the step immediately above (checkout if we
    # have it, else cart). The cart→order tile uses close_rate (buys/carts).
    prev_for_buy = checkouts if checkouts else carts
    steps.append({"label": "Purchased", "users": buys,
                  "pct_of_all": round(buys / tot * 100, 1),
                  "pct_of_prev": round(buys / prev_for_buy * 100, 1) if prev_for_buy else None})

    # Which step is the leak? The FIRST rate that falls below its healthy band.
    # (Low view-rate is the common one: healthy cart/close with few people ever
    # reaching a product = a traffic problem, not a conversion problem.)
    leak = None
    if view_rate < _VIEW_RATE_OK:
        leak = {
            "key": "view", "category": "traffic", "severity": "high",
            "title": "Most visitors never reach a product",
            "what": (f"Only {view_rate:.0f}% of visitors engage with a single product "
                     f"({viewers:,} of {tot:,}) — viewing it, clicking it in a carousel, "
                     f"or adding to cart. The rest land on blogs/info/other pages and leave."),
            "why": ("Your add-to-cart and checkout are healthy — the real leak is at the TOP: "
                    "most of your traffic never reaches a product to buy. That's a traffic-"
                    "quality + internal-linking problem, not a conversion one."),
            "steps": [
                "Point ad budget at product / buyer-intent keywords, not broad or "
                "informational clicks.",
                "Add prominent links from your blog, info pages and classroom-rug pages into "
                "the gift products they relate to.",
                "Make your highest-traffic landing pages lead somewhere to buy — a clear path "
                "to products above the fold.",
                "In GA4's landing-page report, find the pages that pull traffic which never "
                "reaches a product, and fix or de-prioritise them.",
            ],
            "evidence": {"product_view_rate_pct": round(view_rate, 1),
                         "viewers": viewers, "visitors": tot},
        }
    elif atc_rate < _ATC_OK:
        leak = {
            "key": "cart", "category": "conversion", "severity": "high",
            "title": "Product viewers aren't adding to cart",
            "what": (f"{view_rate:.0f}% reach a product, but only {atc_rate:.1f}% of them add "
                     f"to cart (healthy ~{int(_ATC_OK)}%+)."),
            "why": ("People reach your products but the page or personalization isn't "
                    "convincing them to commit."),
            "steps": [
                "Watch 5 recordings of product-page visitors who didn't add to cart.",
                "Don't force the full personalization form before add-to-cart.",
                "Make price, FREE shipping and the Add-to-Cart button visible without scrolling.",
                "Show a photo of a finished item with a real name, and reviews, near the button.",
            ],
            "evidence": {"product_view_rate_pct": round(view_rate, 1),
                         "add_to_cart_rate_pct": round(atc_rate, 1)},
        }
    elif carts and close_rate < _CLOSE_OK:
        leak = {
            "key": "close", "category": "conversion", "severity": "high",
            "title": "Carts aren't closing",
            "what": f"Only {close_rate:.0f}% of carts become orders (healthy ~{int(_CLOSE_OK)}%+).",
            "why": "Something between the cart and the thank-you page is stopping committed buyers.",
            "steps": [
                "Buy one of your own products on your phone; note every point of friction.",
                "Show shipping/total before the final step; allow guest checkout.",
                "For personalized goods, add a preview/proof + 'we remake errors free' near Pay.",
            ],
            "evidence": {"close_rate_pct": round(close_rate, 1)},
        }

    return {
        "available": True,
        "steps": steps,
        "product_view_rate_pct": round(view_rate, 1),
        "add_to_cart_rate_pct": round(atc_rate, 1),
        "close_rate_pct": round(close_rate, 1),
        "leak_step": leak,
        "_view_users": viewers, "_cart_users": carts,
        "_checkout_users": checkouts, "_buy_users": buys,
    }


# GA4 channel groups that are PAID advertising — revenue from these only exists
# while the campaigns run and are funded. "Cross-network" = Performance Max /
# Demand Gen; "Display" and any "Paid *" group are ads too.
def _is_paid_channel(name: str) -> bool:
    n = (name or "").strip().lower()
    return ("paid" in n) or n in ("cross-network", "display")


def channel_breakdown(ga4_channels: dict, min_users: int = 30) -> Optional[dict]:
    """Turn the blended funnel into per-channel reality: for each acquisition channel
    (Organic Search, Paid Search, Direct, …), how many visitors, what share reach a
    product, and what share buy. This is what makes the top-of-funnel diagnosis
    actionable — 'your paid traffic reaches products at 80%, your organic at 3%' tells
    you to fix the traffic mix, not the site. Returns None without data (never guesses).

    ga4_channels: {channel: {users, reached, buyers}}."""
    rows = []
    for ch, d in (ga4_channels or {}).items():
        users = int((d or {}).get("users") or 0)
        if users < min_users:
            continue
        reached = int(d.get("reached") or 0)
        buyers = int(d.get("buyers") or 0)
        rows.append({
            "channel": ch or "(other)",
            "users": users,
            "reached": reached,
            "reach_rate_pct": round(reached / users * 100, 1) if users else 0.0,
            "buyers": buyers,
            "buy_rate_pct": round(buyers / users * 100, 2) if users else 0.0,
        })
    if not rows:
        return None
    rows.sort(key=lambda r: -r["users"])
    # The honest, data-driven read: which channel actually produces buyers, and the
    # spread between the best and worst at reaching a product.
    by_buyers = sorted(rows, key=lambda r: -r["buyers"])
    best_reach = max(rows, key=lambda r: r["reach_rate_pct"])
    worst_reach = min(rows, key=lambda r: r["reach_rate_pct"])
    top_buyer_ch = by_buyers[0]
    insight = (f"{top_buyer_ch['channel']} brings most of your buyers "
               f"({top_buyer_ch['buyers']} of {sum(r['buyers'] for r in rows)}). ")
    if best_reach["channel"] != worst_reach["channel"] and worst_reach["reach_rate_pct"] >= 0:
        insight += (f"{best_reach['channel']} visitors reach a product "
                    f"{best_reach['reach_rate_pct']:.0f}% of the time, but "
                    f"{worst_reach['channel']} only {worst_reach['reach_rate_pct']:.0f}% — "
                    "so your blended 'reach a product' rate is an average of very different "
                    "traffic. Send more of what converts; stop judging the low-intent "
                    "channels by the same bar.")

    # Paid-dependency warning: when PAID advertising is a top buyer source, flag that
    # the revenue vanishes the moment the ads pause — the exact trap where a store
    # turns off Performance Max and silently loses half its sales.
    total_buyers = sum(r["buyers"] for r in rows)
    paid_rows = [r for r in rows if _is_paid_channel(r["channel"])]
    paid_buyers = sum(r["buyers"] for r in paid_rows)
    paid_warning = None
    if total_buyers > 0 and paid_buyers >= 1:
        share = paid_buyers / total_buyers * 100
        top_paid = max(paid_rows, key=lambda r: r["buyers"])
        # Fire when ads are the single biggest buyer source OR a big share overall.
        if _is_paid_channel(top_buyer_ch["channel"]) or share >= 30:
            pmax = "cross-network" in top_paid["channel"].lower()
            paid_warning = {
                "share_pct": round(share),
                "channel": top_paid["channel"],
                "buyers": paid_buyers,
                "total_buyers": total_buyers,
                "message": (
                    f"{round(share)}% of your buyers come from PAID advertising"
                    + (f" — {top_paid['channel']} alone is {top_paid['buyers']} of "
                       f"{total_buyers} buyers" if len(paid_rows) == 1 or
                       top_paid["buyers"] else "")
                    + ". This cuts both ways, so decide on PROFIT, not buyer count: "
                    "those sales vanish if you pause the ads — but they're only worth keeping "
                    "if the ads clear your break-even ROAS. Check ROAS vs break-even in Paid "
                    "Search first. If it clears, protect this (don't pause into peak season); "
                    "if it's below break-even, these are loss-making sales and pausing can be "
                    "the right call."
                    + (" (Cross-network = Google Performance Max / Demand Gen.)" if pmax else "")
                ),
            }
    return {"rows": rows, "insight": insight, "paid_warning": paid_warning}


_INFO_RE = re.compile(
    r"/blog|/article|/news|/guide|/ideas?|/tips|/how-to|/learn|/resources?|/faq", re.I)
# Functional pages that aren't landing pages to optimise — a leak here is
# meaningless ("add product links to the cart page" is nonsense).
_SYSTEM_RE = re.compile(
    r"/(checkout|cart|customer|account|login|logout|wishlist|catalogsearch|onestepcheckout|"
    r"sales|paypal|newsletter)(/|$|\.)", re.I)


def _page_kind(path: str, config: dict = None) -> str:
    if _is_b2b(path, config):
        return "rug/B2B"
    if _INFO_RE.search(path or ""):
        return "blog/info"
    if (path or "").rstrip("/") in ("", "/"):
        return "home"
    return "page"


def landing_leaks(landing_funnel: dict, config: dict = None,
                  min_sessions: int = 30, target_view_rate: float = 0.25,
                  limit: int = 25, site_purchase_rate: float = None,
                  aov: float = None, margin: float = None,
                  window_days: int = 28, min_monthly_value: float = None) -> list:
    """Landing pages whose visitors land and never reach a product. Each page's
    wasted traffic is translated into an honest CEILING — orders/month and
    profit/month IF those wasted visitors converted at your site average (a best
    case, not a promise) — and the list is ranked by that money, not by raw session
    count, so product/category pages with real upside beat a tail of 40-click blogs.

    When site_purchase_rate/aov/margin are given, each page gets ceiling_orders_mo /
    ceiling_profit_mo and a below_floor flag (true when even the ceiling is under
    min_monthly_value); callers bucket those away. Without them it falls back to the
    old behaviour (rank by wasted sessions, nothing flagged). Needs the GA4 landing
    funnel; returns [] without it (never guesses)."""
    have_money = (site_purchase_rate is not None and aov is not None and margin is not None)
    floor = (min_monthly_value if min_monthly_value is not None else 0.0)
    month_factor = (30.4 / window_days) if window_days else 1.0
    out = []
    for lp, d in (landing_funnel or {}).items():
        if _junk_url(lp) or _SYSTEM_RE.search(lp or "") or _looks_encoded(lp):
            continue  # skip junk, system pages, and phantom base64 slugs
        sess = int(d.get("sessions") or 0)
        pv = int(d.get("product_view_sessions") or 0)
        if sess < min_sessions:
            continue
        vr = pv / sess if sess else 0.0
        if vr >= target_view_rate:
            continue  # enough of this page's visitors already reach a product
        wasted = round(sess * (1 - vr))
        # Honest ceiling: wasted visitors converting at the site-average rate.
        ceiling_orders_mo = (wasted * site_purchase_rate * month_factor) if have_money else None
        ceiling_profit_mo = (ceiling_orders_mo * aov * margin) if have_money else None
        below_floor = bool(have_money and ceiling_profit_mo < floor)
        kind = _page_kind(lp, config)
        if kind == "blog/info":
            rec = ("Visitors read this and almost none reach a product. First look at the page: "
                   "(1) If it has NO product links, add a 'Shop related products' block. "
                   "(2) If it ALREADY links out (many posts do), the links probably point to "
                   "CATEGORY pages — which don't count as reaching a product — so swap them for "
                   "links to specific PRODUCT pages. "
                   "(3) If it's a long how-to pulling activity-seekers, accept it may just be "
                   "low-intent traffic that won't convert no matter how many links you add.")
        elif kind == "rug/B2B":
            rec = ("Classroom-rug / B2B traffic — it won't behave like gift shoppers. Give it a "
                   "'Request a quote / bulk pricing' path instead of chasing add-to-cart.")
        elif kind == "home":
            rec = ("Visitors land on the homepage and leave without reaching a product. Put your "
                   "best-selling gift products above the fold with a clear 'Shop' path.")
        else:
            rec = ("Make this page lead to products — a clear 'Shop' call-to-action above the "
                   "fold. If it's low buyer-intent (e.g. you're buying this traffic via ads), "
                   "trim the spend here.")
        out.append({
            "landing_page": lp,
            "sessions": sess,
            "product_view_sessions": pv,
            "view_rate_pct": round(vr * 100, 1),
            "wasted_sessions": wasted,
            "ceiling_orders_mo": round(ceiling_orders_mo, 2) if ceiling_orders_mo is not None else None,
            "ceiling_profit_mo": round(ceiling_profit_mo, 2) if ceiling_profit_mo is not None else None,
            "below_floor": below_floor,
            "kind": kind,
            "recommendation": rec,
        })
    # Rank by money when we have it (so real upside beats a long tail of tiny blog
    # pages); fall back to wasted sessions when no rates were passed.
    if have_money:
        out.sort(key=lambda x: -(x["ceiling_profit_mo"] or 0.0))
    else:
        out.sort(key=lambda x: -x["wasted_sessions"])
    return out[:limit]


# ── Product-link block: turn a leaking page into a path-to-buy ──────────────
_LINK_STOP = {"the", "a", "an", "and", "for", "with", "of", "to", "in", "on", "your",
              "our", "kids", "kid", "best", "how", "what", "why", "guide", "guides",
              "tips", "ideas", "idea", "blog", "html", "set", "new", "top", "vs",
              "review", "reviews", "buy", "shop", "gift", "gifts"}


def _link_tokens(text: str) -> set:
    toks = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {t for t in toks if len(t) > 2 and t not in _LINK_STOP}


def _slug_name(url: str) -> str:
    """A human product name from a URL slug, for link text when the product has no
    title: '/motor-shapes.html' -> 'Motor Shapes'. Returns '' if nothing usable."""
    slug = (url or "").split("?", 1)[0].split("#", 1)[0].rstrip("/")
    slug = slug.rsplit("/", 1)[-1]                       # last path segment
    slug = re.sub(r"\.(html?|php|aspx?)$", "", slug, flags=re.I)
    slug = re.sub(r"[-_]+", " ", slug).strip()
    return slug.title() if slug else ""


def _display_name(item: dict) -> str:
    """Readable product name: the real title, unless it's missing or is just the
    URL (common when the catalog pull had no titles) — then derive from the slug."""
    title = (item.get("title") or "").strip()
    url = (item.get("url") or "").strip()
    if title and title != url:
        return title
    return _slug_name(url) or title or url


def product_links_for(page: dict, products: list, config: dict = None,
                      limit: int = 4) -> list:
    """Rank a store's products by relevance to a (leaking) page — token overlap of
    the page path/title against product titles. Excludes B2B and junk. Returns up
    to `limit` {title, url} dicts, best match first. Empty when nothing matches —
    never links a random product."""
    page_tokens = _link_tokens((page or {}).get("landing_page", "")) | \
        _link_tokens((page or {}).get("title", ""))
    if not page_tokens:
        return []
    scored = []
    for p in products or []:
        if (p.get("asset_type") or "").lower() != "product":
            continue
        if _is_b2b(_label(p), config) or _junk_url(p.get("url")):
            continue
        url = p.get("url")
        if not url:
            continue
        overlap = len(page_tokens & _link_tokens(_label(p)))
        if overlap >= 1:
            # Match on the raw label (slug tokens still work), but carry a clean
            # human name for the link text.
            scored.append((overlap, {"title": _display_name({"title": p.get("title"),
                                                              "url": url}), "url": url}))
    scored.sort(key=lambda x: -x[0])
    seen, out = set(), []
    for _, d in scored:
        if d["url"] in seen:
            continue
        seen.add(d["url"])
        out.append(d)
        if len(out) >= limit:
            break
    return out


def product_shop_block(matches: list, heading: str = "Shop these products") -> str:
    """A Magento-safe 'Shop these products' HTML block linking to the matched
    products — paste near the top of a leaking page to give readers a path to buy.
    Inline styles only (no external CSS); empty string when there's nothing to link."""
    if not matches:
        return ""
    # Responsive card grid, inline styles only (no <script>/<style>/external CSS),
    # so it survives Magento's content filters and reflows on mobile: flex-wrap
    # makes the cards sit side by side on desktop and stack on a phone. Each card
    # is a tappable block with the product name and a clear call-to-action, and a
    # real product thumbnail when one is available (m["image"], from the sitemap's
    # image entries — never guessed). Cards without an image stay name-only.
    cards = "".join(_shop_card(m) for m in matches)
    # Every visual property is marked !important because a store theme's own CSS
    # (which CAN carry !important) otherwise hijacks these plain <a>/<img>/<span>
    # tags inside blog content — turning the cards into circles, repainting the
    # text area, and clipping the label. !important on the inline style is the only
    # thing a pasted block can use to win, the way marketing-email HTML does.
    return (
        '<div style="margin:24px 0 !important;padding:16px 18px !important;'
        'border:1px solid #e5e7eb !important;border-radius:10px !important;'
        'background:#f9fafb !important;box-sizing:border-box !important;">'
        # Emoji as a numeric HTML entity (&#128722; = 🛒), not a raw 4-byte char:
        # Magento's editor/filters mangle inline emoji but render entities fine.
        '<p style="font-weight:700 !important;margin:0 0 12px !important;'
        'font-size:16px !important;color:#111827 !important;'
        f'background:transparent !important;padding:0 !important;">&#128722; {html.escape(heading)}</p>'
        '<div style="display:flex !important;flex-wrap:wrap !important;gap:12px !important;'
        f'align-items:stretch !important;list-style:none !important;">{cards}</div></div>')


def _shop_card(m: dict) -> str:
    """One product card for product_shop_block. Inline-styled, Magento-safe, with
    every visual property !important so a hostile store theme can't restyle it.
    Renders a thumbnail only when m carries a real image URL."""
    url = html.escape(m["url"], quote=True)
    name = html.escape(_display_name(m))
    img = (m.get("image") or "").strip()
    # object-fit:contain shows the WHOLE product (never crops); white fills any
    # letterbox gap so it blends into the card. loading="lazy" keeps the block from
    # slowing the page when it sits below the fold. padding insets the image a little.
    thumb = (
        f'<img src="{html.escape(img, quote=True)}" alt="{name}" loading="lazy" '
        'style="display:block !important;width:100% !important;height:150px !important;'
        'object-fit:contain !important;background:#ffffff !important;border:0 !important;'
        'border-radius:0 !important;margin:0 !important;padding:10px !important;'
        'box-sizing:border-box !important;max-width:100% !important;">'
        if img else "")
    # With a thumbnail the text sits in its own padded block; without one the
    # anchor itself carries the padding (no empty image area).
    pad = "10px 12px 12px" if img else "12px 14px"
    text = (
        f'<span style="display:block !important;padding:{pad} !important;'
        'background:#ffffff !important;margin:0 !important;">'
        f'<span style="display:block !important;font-weight:600 !important;'
        'font-size:14px !important;line-height:1.35 !important;color:#111827 !important;'
        'background:transparent !important;text-decoration:none !important;'
        f'margin:0 !important;padding:0 !important;">{name}</span>'
        '<span style="display:block !important;margin:6px 0 0 !important;'
        'font-size:13px !important;font-weight:600 !important;color:#4f46e5 !important;'
        'background:transparent !important;text-decoration:none !important;'
        'padding:0 !important;">View product &#8594;</span></span>')
    return (
        f'<a href="{url}" style="display:block !important;flex:1 1 180px !important;'
        'min-width:150px !important;max-width:230px !important;box-sizing:border-box !important;'
        'border:1px solid #e5e7eb !important;border-radius:10px !important;'
        'overflow:hidden !important;text-decoration:none !important;color:#111827 !important;'
        'background:#ffffff !important;margin:0 !important;padding:0 !important;'
        f'box-shadow:none !important;">{thumb}{text}</a>')


# ── Reading the page itself: does it ALREADY link to products? ───────────────
_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.I)


def _url_path(url: str) -> str:
    u = (url or "").split("#", 1)[0].split("?", 1)[0]
    u = re.sub(r"^https?://[^/]+", "", u, flags=re.I)
    return (u.rstrip("/").lower() or "/")


def _page_link_paths(html: str) -> set:
    """All distinct link paths on a page."""
    return {_url_path(h) for h in _HREF_RE.findall(html or "") if _url_path(h)}


# Remove the page's structural CHROME (header / nav / footer / sidebar) so we count
# links in the actual article body — NOT by name (the store's nav links to the same
# categories its articles do, so name-based stripping wrongly zeroes real content
# links). Prefers bs4 (on the server); regex fallback handles semantic tags.
_CHROME_BLOCK_RE = re.compile(r"<(header|footer|nav|aside)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_CHROME_CLASS_RE = re.compile(
    r"(^|[\s_-])(header|footer|nav|navbar|menu|sidebar|breadcrumb|cookie|subfooter)", re.I)


def _strip_chrome(html: str) -> str:
    if not html:
        return ""
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        for t in soup.find_all(["header", "footer", "nav", "aside"]):
            t.decompose()
        for t in list(soup.find_all(True)):
            try:
                ident = " ".join((t.get("class") or []) + [t.get("id") or ""])
            except Exception:
                continue
            if ident.strip() and _CHROME_CLASS_RE.search(ident):
                t.decompose()
        return str(soup)
    except Exception:
        cur = html
        for _ in range(3):
            new = _CHROME_BLOCK_RE.sub(" ", cur)
            if new == cur:
                break
            cur = new
        return cur


def classify_page_links(html: str, product_urls: list, category_urls: list,
                        exclude_paths: set = None) -> dict:
    """Count DISTINCT links to the store's product vs category pages that appear in
    the page's ARTICLE BODY (header/nav/footer stripped first). This is what makes
    'already links to products' vs 'no path to buy' actually correct — the menu no
    longer counts as content."""
    prod = {_url_path(u) for u in (product_urls or []) if u}
    cat = {_url_path(u) for u in (category_urls or []) if u}
    excl = exclude_paths or set()
    body = _strip_chrome(html)
    p, c, seen = 0, 0, set()
    for href in _HREF_RE.findall(body):
        path = _url_path(href)
        if not path or path in seen or path in excl:
            continue
        seen.add(path)
        if path in prod:
            p += 1
        elif path in cat:
            c += 1
    return {"product_links": p, "category_links": c,
            "has_product_links": p > 0, "has_category_links": c > 0}


def recommend_for_links(kind: str, link_info: dict) -> str:
    """The honest, page-specific recommendation once we've actually READ the page
    (in-content links, nav excluded) — no 'add links' to a page that has them, no
    contradictions."""
    p = int((link_info or {}).get("product_links", 0))
    c = int((link_info or {}).get("category_links", 0))
    if kind in ("home", "category"):
        # A category HUB (super-category) links to OTHER categories, not products —
        # its job is to funnel visitors to its sub-categories (e.g. by age), so
        # "add a product list" is the wrong fix. Detect it from the in-content
        # links (links to ≥2 categories, no individual products) and advise about
        # the sub-category tiles instead of pasting products onto it.
        if kind == "category" and c >= 2 and p == 0:
            return (f"This is a category hub — it funnels visitors to its {c} sub-categories "
                    "(e.g. by age), which is the right structure, so DON'T paste a flat product "
                    "list here. Most visitors still don't go deeper, so the fix is to make those "
                    "sub-category tiles prominent above the fold (clear image + label each, not "
                    "buried under a long intro), and optionally feature 2–3 best-sellers. Also "
                    "check the page isn't slow to load.")
        return ("This is a storefront/listing page — its whole job is to push visitors into "
                "products, and most aren't clicking through. That's a merchandising/layout "
                "problem, NOT missing links (the links are already its content). Put best-sellers "
                "above the fold, cut the number of competing choices, make the path to a product "
                "obvious, and check the page isn't slow to load.")
    if kind == "blog/info":
        if p >= 2:
            return (f"This page already links to {p} of your products in its content, yet "
                    "almost no one reaches one — so the problem is NOT missing links, it's the "
                    "audience (readers here for the content, not to shop). Don't over-invest: "
                    "make sure a link points at a best-seller, then move on.")
        if p == 1:
            return ("This page links to just 1 product in its content and almost no one reaches "
                    "it. Add 2–3 more links to the specific products its topic matches (use the "
                    "button) and make them prominent — but if it stays near 0, it's low-intent "
                    "traffic that won't convert much.")
        if c >= 1:
            return (f"This page links to {c} CATEGORY page(s) in its content but no individual "
                    "products. Category views don't count as reaching a product and add a step — "
                    "swap them for links to specific PRODUCT pages (use the button).")
        return ("This page has no in-content links to your products — add a 'Shop related "
                "products' block (use the button below) pointing at the products its topic matches.")
    # product / category / home / other pages
    if p == 0 and c == 0:
        return ("No in-content links to your products here — give it a clear path to buy "
                "(a 'Shop' block or inline product links above the fold).")
    if p == 0 and c >= 1:
        return (f"Links to {c} category page(s) but no individual products — point at least one "
                "link at a specific PRODUCT page so a click lands on something buyable.")
    return (f"Already links to {p} product(s) in its content. If it still sends almost no one to "
            "buy, the traffic is likely low-intent — this page may just not convert well.")


def _funnel_leak(funnel: dict) -> dict:
    """Turn the funnel's leaking step into a first-class leak card (unsized — it's
    a share problem, not a benchmark-dollar one) so it leads 'Do these today'."""
    ls = funnel["leak_step"]
    return {
        "id": "funnel:" + ls["key"],
        "category": ls["category"],
        "severity": ls["severity"],
        "dollars": None,
        "title": ls["title"],
        "what": ls["what"],
        "why": ls["why"],
        "steps": ls["steps"],
        "evidence": ls["evidence"],
        "where": [],
    }


def build_sales_leaks(eval_data: dict, config: dict = None,
                      reviews: dict = None) -> dict:
    """Top-level: every money leak + growth opening, from real persisted data.

    Returns {leaks, winners, totals, generated_from}. `leaks` is sorted by
    estimated monthly dollars (sized leaks first, then unsized). Nothing is
    invented — an empty list means the data to see leaks isn't there yet (see
    sales_readiness)."""
    eval_data = eval_data or {}
    account = eval_data.get("ga4_account") or {}
    results = eval_data.get("results") or []
    profile = _store_profile(config)

    # The real by-users funnel — the trustworthy drop-off measure.
    funnel = site_funnel(eval_data)

    # The per-product add-to-cart leak is a headline — it's where the money
    # often hides. Build it first so dead-traffic can dedupe against it.
    atc_leaks = _leak_low_add_to_cart(results, account, profile, config)
    atc_urls = {u for l in atc_leaks for u in l.get("where", [])}

    leaks = list(atc_leaks)
    co = _leak_checkout(account, profile, funnel)
    if co:
        leaks.append(co)
    cs = _leak_checkout_step(account, funnel, profile)
    if cs:
        leaks.append(cs)
    leaks += _leak_leaky_products(results, account, profile, config)
    leaks += _leak_dead_traffic(results, account, config, exclude_urls=atc_urls)
    leaks += _leak_no_reviews(results, reviews, config)

    # Sized leaks first (by $), then unsized, with a stable severity tiebreak.
    sev_rank = {"high": 0, "medium": 1, "low": 2, "opportunity": 3}
    leaks.sort(key=lambda x: (x["dollars"] is None, -(x["dollars"] or 0),
                              sev_rank.get(x["severity"], 9)))

    # The funnel's leaking step is the most reliable, highest-level diagnosis —
    # put it FIRST so it leads 'Do these today', ahead of the $-sized leaks.
    if funnel and funnel.get("leak_step"):
        leaks.insert(0, _funnel_leak(funnel))

    # A product flagged as a leak shouldn't also be sold as a "winner, send more
    # traffic" — that's a mixed message. Fix the page first.
    leak_urls = {u for l in leaks for u in l.get("where", [])}
    winners = [w for w in _winners_starved(results, account, config)
               if not (set(w.get("where", [])) & leak_urls)]
    b2b = _b2b_products(results, account, config)

    # Give every step a stable id so the UI can let the operator tick off what
    # they've already done / what doesn't apply, and we can remember it. The id is
    # the leak id + the step's position in ITS OWN list, so it's stable across
    # re-ranking and re-runs.
    for item in leaks + winners:
        item["steps"] = [{"id": f"{item['id']}#{i}", "text": t}
                         for i, t in enumerate(item.get("steps", []))]

    recoverable = sum(l["dollars"] for l in leaks if l.get("dollars"))

    # Headline add-to-cart rate. PREFER the per-product (item-level) consumer rate
    # — GA4 item views → add-to-cart is the most reliable signal and matches the
    # leaks above. Only fall back to the blended GA4 account ratio
    # (add_to_carts/sessions, which counts events and can overstate) when item
    # views haven't been captured yet — i.e. the evaluation predates item_viewed.
    def _consumer(r):
        return (r.get("asset_type") or "").lower() == "product" and not _is_b2b(_label(r), config)
    cons_views = sum(_num(r.get("item_viewed")) for r in results if _consumer(r))
    cons_carts = sum(_num(r.get("item_added_to_cart")) for r in results if _consumer(r))
    if funnel and funnel.get("available"):
        # Most reliable: by-users view→add-to-cart from GA4 event counts.
        atc_rate = funnel["add_to_cart_rate_pct"] / 100
        atc_basis = "funnel"
    elif cons_views >= MIN_VIEWS:
        atc_rate = cons_carts / cons_views
        atc_basis = "item"   # per-product consumer view→cart (name-match; can be noisy)
    else:
        sessions = _num(account.get("sessions"))
        carts = _num(account.get("add_to_carts"))
        atc_rate = (carts / sessions) if sessions > 0 and carts > 0 else None
        atc_basis = "blended"  # re-run the evaluation for the real funnel
    return {
        "leaks": leaks,
        "winners": winners,
        "b2b": b2b,
        "b2b_opportunity": b2b_opportunity(b2b),
        "funnel": funnel,
        "totals": {
            "recoverable_monthly": round(recoverable) if recoverable else None,
            "leak_count": len(leaks),
            "aov": _aov(account),
            "site_cvr_pct": round(_site_cvr(account) * 100, 2) if _site_cvr(account) else None,
            "add_to_cart_rate_pct": round(atc_rate * 100, 2) if atc_rate is not None else None,
            "add_to_cart_target_pct": int(TARGET_ATC * 100),
            "add_to_cart_basis": atc_basis,
            "b2b_count": len(b2b),
        },
        "generated_from": eval_data.get("timestamp", ""),
    }


# ── Readiness: exactly what the module needs to work ─────────────────────────

def sales_readiness(eval_data: dict, reviews: dict = None) -> dict:
    """Plain-English checklist of what Governor needs to find sales leaks. Each
    item: {key, ok, label, fix}. `ready` is true when the essentials are met."""
    eval_data = eval_data or {}
    account = eval_data.get("ga4_account") or {}
    results = eval_data.get("results") or []

    has_eval = bool(results)
    has_funnel = _num(account.get("add_to_carts")) > 0 and _num(account.get("purchases")) > 0
    has_aov = _aov(account) is not None
    has_items = any(r.get("item_purchases") is not None for r in results)
    has_reviews = bool(reviews)

    checks = [
        {"key": "evaluation", "ok": has_eval,
         "label": "A recent site evaluation (with crawl)",
         "fix": "Run an evaluation with crawl on the Setup page — it's the page list "
                "everything else reads from."},
        {"key": "ga4_ecommerce", "ok": has_funnel,
         "label": "GA4 ecommerce events (add_to_cart + purchase)",
         "fix": "This is the big one. Your Magento store must send GA4 ecommerce events — "
                "at least add_to_cart and purchase (view_item helps too). Without them "
                "Governor can SEE visits but is blind to the cart→buy leak. Set this up in "
                "Google Tag Manager / your GA4 ecommerce tagging, then re-run the evaluation."},
        {"key": "aov", "ok": has_aov,
         "label": "Average order value (for dollar figures)",
         "fix": "Comes automatically once GA4 purchase events carry revenue. Until then, "
                "leaks still rank by size but can't show a dollar amount."},
        {"key": "item_sales", "ok": has_items,
         "label": "Per-product sales matching (sharper product leaks)",
         "fix": "Optional. Enabled by GA4 item-scoped ecommerce (item_name on purchase "
                "events). Improves which exact product pages are flagged; without it "
                "Governor falls back to page-level GA4 numbers."},
        {"key": "reviews", "ok": has_reviews,
         "label": "Review store (social-proof leaks)",
         "fix": "Optional. Paste customer reviews into Content Studio; Governor then knows "
                "which products lack social proof."},
    ]
    essentials = ("evaluation", "ga4_ecommerce")
    ready = all(c["ok"] for c in checks if c["key"] in essentials)
    return {"ready": ready, "checks": checks}


# ── Daily plan: "just tell me what to do today" ──────────────────────────────

# Rotating second slot — one pillar per weekday so all three (conversion /
# discovery / content) get worked over a week, not just the top leak forever.
_WEEKLY = {
    0: {"category": "discovery", "title": "Ask for reviews",
        "minutes": 15,
        "why": "Reviews convert hesitant shoppers and are what Google & AI engines quote.",
        "how": ["Email your last ~10 buyers and ask for one line about what they liked.",
                "Paste each reply into Content Studio's review box so it gets reused.",
                "Aim for 3 new reviews on your best-selling product this week."]},
    1: {"category": "discovery", "title": "Advance one roundup placement",
        "minutes": 20,
        "why": "Roundups are what LLMs cite — and you're already on AWIN, so the rail exists.",
        "how": ["Pick ONE 'best personalized gift / Montessori toy' article you want to be in.",
                "Find the writer's name on the byline; note the site.",
                "In AWIN: check that site is a publisher you can recruit, or add it to your "
                "hit-list; if they're not on AWIN, plan to gift them the product instead."]},
    2: {"category": "content", "title": "Point the writer at a money page",
        "minutes": 20,
        "why": "Commercial pages (products / buying guides) make money; blog filler doesn't.",
        "how": ["Pick one product family that converts.",
                "In Content Studio, draft a buying-guide / comparison page for it (not a "
                "generic blog post).",
                "Link it to the product pages it talks about."]},
    3: {"category": "growth", "title": "Feed your proven winners",
        "minutes": 15,
        "why": "Sending traffic to products that already convert is the cheapest growth there is.",
        "how": ["Open the 'Proven converters' list on this page.",
                "Move some ad budget toward the top one.",
                "Add a homepage / top-page link to it."]},
    4: {"category": "conversion", "title": "Polish one product page",
        "minutes": 20,
        "why": "Small trust/clarity fixes on a high-traffic page pay off immediately.",
        "how": ["Pick your highest-traffic product page.",
                "Add or refresh reviews; make price + shipping + guarantee obvious.",
                "View it on a phone and fix whatever looks cramped."]},
    5: {"category": "discovery", "title": "One inbound pitch",
        "minutes": 15,
        "why": "Writers who ASK for products feature them far more than cold outreach.",
        "how": ["Check Featured.com / Qwoted / SourceBottle for a relevant request.",
                "Respond with a product photo + one-line pitch.",
                "Log it so you can track if it lands."]},
    6: {"category": "conversion", "title": "Rest / review the week",
        "minutes": 10,
        "why": "Check the leak numbers moved; pick what matters tomorrow.",
        "how": ["Glance at the top leak's close rate vs last week.",
                "Mark any fix you shipped as done so a new one surfaces."]},
}

# Small 10-minute momentum tasks (slot 3), rotated by day-of-month parity.
_MOMENTUM = [
    {"title": "Reply to one customer review", "minutes": 10,
     "why": "Public replies build trust and show the store is alive.",
     "how": ["Find one recent review (good or bad) and reply briefly and warmly."]},
    {"title": "Add one trust line to a product page", "minutes": 10,
     "why": "A single true reassurance ('Free shipping to the USA') lifts conversion.",
     "how": ["Add a short trust line right under the Add-to-Cart button on one page. "
             "Use only something that is true for that product."]},
    {"title": "Screenshot your checkout on a phone", "minutes": 10,
     "why": "You can't fix a leak you haven't watched happen.",
     "how": ["Start a real purchase on your phone; screenshot every step; note friction."]},
]


def _parse_date(s: str) -> Optional[date]:
    try:
        return date.fromisoformat((s or "")[:10])
    except (ValueError, TypeError):
        return None


def _streak(state: dict, today: date) -> int:
    """Consecutive days (ending today or yesterday) with at least one item done."""
    days = state.get("days") or {}
    done_dates = {d for d, v in days.items() if (v or {}).get("done")}
    n, cur = 0, today
    if today.isoformat() not in done_dates:
        cur = today - timedelta(days=1)  # today not done yet; count the run up to yesterday
    while cur.isoformat() in done_dates:
        n += 1
        cur -= timedelta(days=1)
    return n


MIN_LEAK_DOLLARS = 150   # below this a page leak is noise; never headline it


def build_daily_plan(leaks_bundle: dict, state: dict = None,
                     today: date = None) -> dict:
    """The ordered, max-3-item 'do today' list. Idiot-proof: item 1 is always the
    biggest unfixed money leak, item 2 rotates through the three growth pillars by
    weekday, item 3 is a 10-minute momentum task.

    `state` is the persisted sales_plan store: {"fixed": {leak_id: true},
    "days": {"YYYY-MM-DD": {"done": [item_id, ...]}}}. Marking items done lives in
    the API; this function only reads state to compute status + streak."""
    state = state or {}
    today = today or date.today()
    tkey = today.isoformat()
    fixed = state.get("fixed") or {}
    done_today = set(((state.get("days") or {}).get(tkey) or {}).get("done") or [])

    leaks = (leaks_bundle or {}).get("leaks") or []
    items = []

    # Slot 1 — the biggest DOLLAR-SIZED leak that isn't marked fixed, so "do today"
    # leads with a concrete money action, not the unsized funnel banner. Only when
    # nothing is $-sized does it fall back to the top (funnel) leak.
    unfixed = [l for l in leaks if not fixed.get(l["id"])]
    sized = [l for l in unfixed if l.get("dollars")]
    top = (max(sized, key=lambda x: x["dollars"]) if sized
           else (unfixed[0] if unfixed else None))
    if top and top.get("dollars") and top["dollars"] < MIN_LEAK_DOLLARS:
        # A $26/month "leak" is noise next to a store's weekly sales: don't headline
        # it. Say plainly that the limit is how many buyers arrive, not the page.
        items.append({
            "id": "leak:none-worth-it",
            "slot": 1,
            "category": "growth",
            "title": "No leak worth your time: your limit is buyers, not the page",
            "minutes": 0,
            "why": (f"The biggest page leak found is only about ${top['dollars']:,}/month, too small to chase. "
                    "Your pages already convert; sales grow by bringing more buyers and bigger orders "
                    "(ads that pay, repeat buyers, school orders), not by fixing pages."),
            "how": ["Skip page fixes this week.",
                    "Work the growth plan instead: ads only where they pay (Money This Week), "
                    "past buyers in January, and school and daycare rug orders."],
            "dollars": None,
            "done": "leak:none-worth-it" in done_today,
        })
        top = None
    if top:
        d = top.get("dollars")
        items.append({
            "id": f"leak:{top['id']}",
            "slot": 1,
            "category": top["category"],
            "title": top["title"],
            "minutes": 30,
            "why": (f"Your biggest fixable leak — about ${d:,}/month on the line. "
                    if d else "Your top money leak right now. ") + top["why"],
            "how": [s["text"] if isinstance(s, dict) else s for s in top["steps"]],
            "dollars": d,
            "leak_id": top["id"],
            "done": f"leak:{top['id']}" in done_today,
        })

    # Slot 2 — rotating pillar by weekday.
    wk = dict(_WEEKLY[today.weekday()])
    items.append({
        "id": f"weekly:{today.weekday()}",
        "slot": 2,
        "category": wk["category"],
        "title": wk["title"],
        "minutes": wk["minutes"],
        "why": wk["why"],
        "how": wk["how"],
        "dollars": None,
        "done": f"weekly:{today.weekday()}" in done_today,
    })

    # Slot 3 — 10-minute momentum task.
    mo = _MOMENTUM[today.toordinal() % len(_MOMENTUM)]
    items.append({
        "id": f"momentum:{today.toordinal() % len(_MOMENTUM)}",
        "slot": 3,
        "category": "momentum",
        "title": mo["title"],
        "minutes": mo["minutes"],
        "why": mo["why"],
        "how": mo["how"],
        "dollars": None,
        "done": f"momentum:{today.toordinal() % len(_MOMENTUM)}" in done_today,
    })

    done_count = sum(1 for i in items if i["done"])
    return {
        "date": tkey,
        "items": items,
        "done_count": done_count,
        "total": len(items),
        "all_done": done_count == len(items) and len(items) > 0,
        "streak": _streak(state, today),
    }
