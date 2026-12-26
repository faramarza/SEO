"""Magento 2 REST client for the SEO loop — deliberately narrow.

This client can read products/categories and write EXACTLY two fields:
meta_title and meta_description. The denylist is enforced in code, not in a
prompt: the payload builders only ever emit the allowed attributes, and
`_assert_safe_payload` re-checks every outgoing body so a future refactor
can't quietly widen the surface. Prices, url_key, status, categories, stock,
and anything Awin-facing are structurally unreachable.

Auth: a Magento INTEGRATION token (Admin → System → Integrations) whose role
is scoped to Catalog only — never an admin login token.

Env:
  MAGENTO_BASE_URL   e.g. https://alphabet-trains.com  (no trailing /rest)
  MAGENTO_TOKEN      the integration access token
"""

import json
import os
import re

try:
    import httpx
    _HTTPX = True
except ImportError:  # pragma: no cover - httpx is in requirements
    _HTTPX = False

# The ONLY attributes this module is allowed to write. Everything else is
# denied structurally.
ALLOWED_WRITE_FIELDS = frozenset({"meta_title", "meta_description"})

_TIMEOUT = 30.0


class MagentoError(Exception):
    pass


def _assert_safe_payload(payload: dict, path_sku: str = None, echoes: dict = None):
    """Refuse any payload that touches a field outside the allowlist.
    Raises instead of filtering: a denylist violation is a bug, not an input.

    Identifier fields are permitted ONLY as echoes of values we just read:
    'sku' must equal the URL path sku (else it's a rename attempt), and
    'attribute_set_id'/'type_id' must equal the value in `echoes` (read from
    the product GET — Magento's REST save needs the product's identity in the
    body, notably for option-bearing products, but a changed value would be a
    re-typing and is refused)."""
    echoes = echoes or {}
    ent = payload.get("product") or payload.get("category") or {}
    for key in ent:
        if key == "custom_attributes":
            continue
        if key == "sku" and "product" in payload:
            if path_sku is None or ent["sku"] != path_sku:
                raise MagentoError("Payload sku must echo the path sku — refused.")
            continue
        if key in ("attribute_set_id", "type_id") and "product" in payload:
            if key not in echoes or ent[key] != echoes[key]:
                raise MagentoError(f"Payload {key} must echo the value read "
                                   "from the product — refused.")
            continue
        raise MagentoError(f"Denylisted top-level field in write payload: {key}")
    for attr in ent.get("custom_attributes", []):
        code = attr.get("attribute_code")
        if code not in ALLOWED_WRITE_FIELDS:
            raise MagentoError(f"Denylisted attribute in write payload: {code}")


def _assert_description_only(payload: dict):
    """The description-write path's guard: the ONLY thing that may be sent is the
    category `description` custom attribute. Anything else is a bug and is
    refused — keeps body writes from ever touching price/status/url_key/etc."""
    ent = payload.get("category") or {}
    for key in ent:
        if key != "custom_attributes":
            raise MagentoError(f"Denylisted top-level field in description write: {key}")
    attrs = ent.get("custom_attributes", [])
    if not attrs:
        raise MagentoError("Description write payload is empty — refused.")
    for a in attrs:
        if a.get("attribute_code") != "description":
            raise MagentoError(f"Denylisted attribute in description write: "
                               f"{a.get('attribute_code')}")


def _assert_product_description_only(payload: dict, path_sku: str, echoes: dict):
    """Product description-write guard: only `description` may change; sku and the
    identity fields (attribute_set_id, type_id) may appear ONLY as exact echoes of
    what we read (Magento's product save needs them in the body). Nothing else."""
    ent = payload.get("product") or {}
    echoes = echoes or {}
    for key in ent:
        if key == "custom_attributes":
            continue
        if key == "sku":
            if path_sku is None or ent["sku"] != path_sku:
                raise MagentoError("Payload sku must echo the path sku — refused.")
            continue
        if key in ("attribute_set_id", "type_id"):
            if key not in echoes or ent[key] != echoes[key]:
                raise MagentoError(f"Payload {key} must echo the read value — refused.")
            continue
        raise MagentoError(f"Denylisted top-level field in product description write: {key}")
    attrs = ent.get("custom_attributes", [])
    if not attrs:
        raise MagentoError("Product description write payload is empty — refused.")
    for a in attrs:
        if a.get("attribute_code") != "description":
            raise MagentoError(f"Denylisted attribute in product description write: "
                               f"{a.get('attribute_code')}")


def _assert_blog_content_only(payload: dict):
    """Mirasvit Blog MX post write guard. The payload is a PARTIAL update that may
    carry ONLY `content` — nothing else is ever sent, so a blog write can't touch
    url_key, status, name, meta, store associations, etc."""
    post = payload.get("post") or {}
    if set(post.keys()) != {"content"}:
        raise MagentoError("Blog write payload may contain only `content` — "
                           f"refused (saw: {sorted(post.keys())}).")


def _slug_of(url: str) -> str:
    """URL → Magento url_key: last path segment, .html stripped."""
    path = re.sub(r"[?#].*$", "", url or "").rstrip("/")
    seg = path.rsplit("/", 1)[-1]
    return seg[:-5] if seg.endswith(".html") else seg


class MagentoClient:
    """Reads and writes run at STORE-VIEW scope (env MAGENTO_STORE_CODE,
    auto-detected otherwise, falling back to 'default'): writing the global
    ('all') scope is invisible on the storefront whenever a product carries a
    store-view-level override for the same attribute — and metas usually do."""

    def __init__(self, base_url=None, token=None, store_code=None):
        self.base_url = (base_url or os.environ.get("MAGENTO_BASE_URL", "")).rstrip("/")
        self.token = token or os.environ.get("MAGENTO_TOKEN", "")
        self._store_code = store_code or os.environ.get("MAGENTO_STORE_CODE") or None

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.token and _HTTPX)

    def write_scopes(self):
        """Candidate scopes for WRITES, in order: explicit env override, then
        detected store-view codes (so the storefront-visible value changes even
        when a store-view override masks the global one), then 'all' as the
        last resort. Reads always use 'all' — it's guaranteed valid and
        url_key lookups are store-agnostic."""
        if self._store_code:
            return [self._store_code, "all"]
        codes = []
        try:
            views = self._req("GET", "/store/storeViews", scope="all") or []
            codes = [v.get("code") for v in views
                     if v.get("code") and v.get("code") != "admin"
                     and v.get("is_active", 1)]
            if "default" in codes:  # prefer the conventional default first
                codes = ["default"] + [c for c in codes if c != "default"]
        except MagentoError:
            pass  # token may be Catalog-only — fall through to 'all'
        return (codes or []) + ["all"]

    def _req(self, method, path, payload=None, scope="all"):
        if not self.configured:
            raise MagentoError("Magento not configured (MAGENTO_BASE_URL / MAGENTO_TOKEN)")
        url = f"{self.base_url}/rest/{scope}/V1{path}"
        headers = {"Authorization": f"Bearer {self.token}",
                   "Content-Type": "application/json"}
        try:
            resp = httpx.request(method, url, headers=headers,
                                 content=json.dumps(payload) if payload is not None else None,
                                 timeout=_TIMEOUT, follow_redirects=False)
        except Exception as e:
            raise MagentoError(f"Magento request failed: {e}") from e
        if resp.status_code >= 400:
            raise MagentoError(f"Magento {method} {path} → {resp.status_code}: "
                               f"{resp.text[:300]}")
        try:
            return resp.json()
        except json.JSONDecodeError as e:
            raise MagentoError(f"Magento returned non-JSON for {path}") from e

    # ------------------------------------------------------------- reads
    @staticmethod
    def _attr(entity, code, default=""):
        for a in entity.get("custom_attributes", []) or []:
            if a.get("attribute_code") == code:
                return a.get("value") or default
        return entity.get(code, default) or default

    def find_product_by_url(self, url: str):
        """Resolve a storefront URL to a product via its url_key. Returns
        {sku, name, meta_title, meta_description} or None."""
        slug = _slug_of(url)
        if not slug:
            return None
        q = (f"/products?searchCriteria[filterGroups][0][filters][0][field]=url_key"
             f"&searchCriteria[filterGroups][0][filters][0][value]={slug}"
             f"&searchCriteria[filterGroups][0][filters][0][conditionType]=eq"
             f"&searchCriteria[pageSize]=2")
        items = (self._req("GET", q) or {}).get("items") or []
        if len(items) != 1:
            return None  # ambiguous or missing — never guess a write target
        p = items[0]
        return {"entity_type": "product", "sku": p.get("sku", ""),
                "name": p.get("name", ""),
                # Identity fields echoed back on writes — REST product saves
                # (especially with customizable options) fail generically
                # without them in the body.
                "attribute_set_id": p.get("attribute_set_id"),
                "type_id": p.get("type_id"),
                # Guardrail datum: buggy Magento builds can DROP customizable
                # options on payloads that omit them — the write path compares
                # this count after every successful save.
                "options_count": len(p.get("options") or []),
                "meta_title": self._attr(p, "meta_title"),
                "meta_description": self._attr(p, "meta_description")}

    def find_category_by_url(self, url: str):
        slug = _slug_of(url)
        if not slug:
            return None
        q = (f"/categories/list?searchCriteria[filterGroups][0][filters][0][field]=url_key"
             f"&searchCriteria[filterGroups][0][filters][0][value]={slug}"
             f"&searchCriteria[filterGroups][0][filters][0][conditionType]=eq"
             f"&searchCriteria[pageSize]=2")
        items = (self._req("GET", q) or {}).get("items") or []
        if len(items) != 1:
            return None
        c = items[0]
        return {"entity_type": "category", "category_id": c.get("id"),
                "name": c.get("name", ""),
                "meta_title": self._attr(c, "meta_title"),
                "meta_description": self._attr(c, "meta_description")}

    def _orders_date_query(self, date_from: str, date_to_exclusive: str,
                           exclude_canceled: bool, page_size: int,
                           current_page: int = 1) -> str:
        """Build an /orders searchCriteria for created_at in
        [date_from, date_to_exclusive). Dates are 'YYYY-MM-DD' (no time, so no
        URL-encoded spaces). Separate filterGroups are AND-ed together."""
        groups = [
            ("created_at", date_from, "gteq"),
            ("created_at", date_to_exclusive, "lt"),
        ]
        if exclude_canceled:
            groups.append(("status", "canceled", "neq"))
        parts = []
        for i, (field, value, cond) in enumerate(groups):
            parts.append(
                f"searchCriteria[filterGroups][{i}][filters][0][field]={field}"
                f"&searchCriteria[filterGroups][{i}][filters][0][value]={value}"
                f"&searchCriteria[filterGroups][{i}][filters][0][conditionType]={cond}")
        parts.append(f"searchCriteria[pageSize]={page_size}")
        parts.append(f"searchCriteria[currentPage]={current_page}")
        return "/orders?" + "&".join(parts)

    def order_count(self, date_from: str, date_to_exclusive: str,
                    exclude_canceled: bool = True) -> int:
        """READ-ONLY. Number of orders created in [date_from, date_to_exclusive).
        Cheap: asks for one row and reads Magento's own total_count. Dates are
        'YYYY-MM-DD'. Canceled orders are excluded by default so the trend tracks
        real sales, not abandoned/voided ones."""
        q = self._orders_date_query(date_from, date_to_exclusive, exclude_canceled,
                                    page_size=1)
        resp = self._req("GET", q) or {}
        return int(resp.get("total_count", 0))

    def order_revenue(self, date_from: str, date_to_exclusive: str,
                      exclude_canceled: bool = True, max_orders: int = 20000) -> dict:
        """READ-ONLY. Sum of order totals in [date_from, date_to_exclusive) by
        paginating /orders. Returns {count, revenue, base_revenue, capped}. Uses
        base_grand_total (store base currency) for revenue so multi-currency sums
        are consistent; 'capped' is True if more orders exist than max_orders."""
        page_size = 100
        page = 1
        count = 0
        revenue = 0.0
        base_revenue = 0.0
        total = None
        while True:
            q = self._orders_date_query(date_from, date_to_exclusive, exclude_canceled,
                                        page_size=page_size, current_page=page)
            resp = self._req("GET", q) or {}
            if total is None:
                total = int(resp.get("total_count", 0))
            items = resp.get("items") or []
            if not items:
                break
            for o in items:
                count += 1
                revenue += float(o.get("grand_total") or 0)
                base_revenue += float(o.get("base_grand_total") or o.get("grand_total") or 0)
            if count >= min(total or 0, max_orders) or len(items) < page_size:
                break
            page += 1
        return {"count": count, "revenue": round(revenue, 2),
                "base_revenue": round(base_revenue, 2),
                "capped": bool(total and count < total)}

    def prices_for_skus(self, skus, batch: int = 50, name_contains: str = None) -> dict:
        """READ-ONLY. Map {sku: price} for the given SKUs, pulling YOUR actual
        store price (the regular 'price' field) in batches via a sku 'in' filter.
        SKUs not found, or with no regular price (some configurable/bundle types),
        are simply absent from the result. Note: this is the regular price, not a
        special/sale price.

        name_contains guards against SKU collisions across vendors (a supplier's
        rug SKU can equal an unrelated catalog SKU): when set, only products whose
        name contains that text (case-insensitive) are returned."""
        out = {}
        skus = [str(s) for s in skus if str(s).strip()]
        nc = name_contains.lower() if name_contains else None
        fields = "items[sku,price,name]" if nc else "items[sku,price]"
        for i in range(0, len(skus), batch):
            chunk = skus[i:i + batch]
            val = ",".join(chunk)
            q = ("/products?searchCriteria[filterGroups][0][filters][0][field]=sku"
                 f"&searchCriteria[filterGroups][0][filters][0][value]={val}"
                 "&searchCriteria[filterGroups][0][filters][0][conditionType]=in"
                 f"&searchCriteria[pageSize]={len(chunk)}"
                 f"&fields={fields}")
            resp = self._req("GET", q) or {}
            for it in resp.get("items", []) or []:
                sku, price = it.get("sku"), it.get("price")
                if sku is None or price is None:
                    continue
                if nc and nc not in str(it.get("name", "")).lower():
                    continue
                out[str(sku)] = float(price)
        return out

    def resolve_url(self, url: str, asset_type: str = ""):
        """Find the editable entity behind a storefront URL. Tries the likely
        type first (by classified asset_type), then the other."""
        order = (["category", "product"] if asset_type == "category"
                 else ["product", "category"])
        for kind in order:
            try:
                found = (self.find_category_by_url(url) if kind == "category"
                         else self.find_product_by_url(url))
            except MagentoError:
                found = None
            if found:
                return found
        return None

    def resolve_diag(self, url: str) -> str:
        """Human-readable reason a URL couldn't be resolved — counts matches
        per entity type so 'wrong url_key' and 'ambiguous' are distinguishable."""
        slug = _slug_of(url)
        parts = [f"url_key '{slug}':"]
        # Products/categories have one route each; the blog route varies by version
        # so we probe both known shapes and report the first that answers.
        checks = [("products", ["/products"]),
                  ("categories", ["/categories/list"]),
                  ("blog posts", [r[0] for r in self._BLOG_ROUTES])]
        for label, paths in checks:
            reported = False
            for path in paths:
                q = (f"{path}?searchCriteria[filterGroups][0][filters][0][field]=url_key"
                     f"&searchCriteria[filterGroups][0][filters][0][value]={slug}"
                     f"&searchCriteria[filterGroups][0][filters][0][conditionType]=eq"
                     f"&searchCriteria[pageSize]=3")
                try:
                    n = len((self._req("GET", q) or {}).get("items") or [])
                    parts.append(f"{n} {label}")
                    reported = True
                    break
                except MagentoError as e:
                    if self._is_no_route(e):
                        continue            # this shape isn't registered — try next
                    parts.append(f"{label} lookup failed (…{str(e)[-160:]})")
                    reported = True
                    break
            if not reported:
                parts.append(f"{label}: REST API not available on this store")
        parts.append("— if 0/0, the Magento url_key differs from the URL slug; "
                     "check the entity's Search Engine Optimization section in admin.")
        return " ".join(parts)

    # ---------------------------------------------------- full catalog reads
    # Read-only. These pull whole product objects (all custom_attributes, media,
    # stock, links) for the Agentic Commerce audit. They never build a write
    # payload, so the two-field write denylist is untouched.
    def iter_all_products(self, page_size=100, max_products=None,
                          only_visible=True, only_sellable=False):
        """Yield raw Magento product dicts across all pages, each SKU once.
        `only_visible` keeps catalog/search-visible sellable products
        (visibility != 1).

        Pages are sorted by entity_id: without a fixed sort order Magento's
        paging is unstable, so some products come back on two pages and others
        on none (seen live: the store's best-selling stool vanished between
        runs while other SKUs appeared twice)."""
        page, seen = 1, 0
        yielded = set()
        while True:
            q = (f"/products?searchCriteria[pageSize]={page_size}"
                 f"&searchCriteria[currentPage]={page}"
                 f"&searchCriteria[sortOrders][0][field]=entity_id"
                 f"&searchCriteria[sortOrders][0][direction]=ASC")
            data = self._req("GET", q) or {}
            items = data.get("items") or []
            if not items:
                break
            for p in items:
                key = p.get("id") or p.get("sku")
                if key in yielded:
                    continue
                yielded.add(key)
                if only_visible and str(self._attr(p, "visibility", "4")) == "1":
                    continue  # "Not Visible Individually" — not agent-sellable
                if only_sellable and not is_sellable(p, discontinued_brands()):
                    continue
                yield p
                seen += 1
                if max_products and seen >= max_products:
                    return
            total = data.get("total_count") or 0
            if page * page_size >= total or len(items) < page_size:
                break
            page += 1

    def product_attributes_meta(self):
        """{attribute_code: {'label','input','options'}} for all product
        attributes — lets the audit map this store's codes to agent concepts
        (age, material, …) instead of hard-coding them."""
        out = {}
        try:
            q = "/products/attributes?searchCriteria[pageSize]=500"
            for a in (self._req("GET", q) or {}).get("items") or []:
                code = a.get("attribute_code")
                if not code:
                    continue
                opts = {str(o.get("value")): o.get("label")
                        for o in (a.get("options") or []) if o.get("value")}
                out[code] = {"label": a.get("default_frontend_label") or code,
                             "input": a.get("frontend_input") or "",
                             "options": opts}
        except MagentoError:
            pass
        return out

    def media_base_url(self):
        return f"{self.base_url}/media/catalog/product"


    @staticmethod
    def _meta_payload(root_key, meta_title=None, meta_description=None):
        attrs = []
        if meta_title is not None:
            attrs.append({"attribute_code": "meta_title", "value": meta_title})
        if meta_description is not None:
            attrs.append({"attribute_code": "meta_description", "value": meta_description})
        if not attrs:
            raise MagentoError("Nothing to write")
        return {root_key: {"custom_attributes": attrs}}

    def _write(self, path, payload):
        """PUT through the write-scope ladder. Falls through to the next scope
        on 'store is not found' (bad store code) AND on Magento's generic
        'unable to be saved' (store-scope product saves hit known core bugs —
        notably on products with customizable options — that the global scope
        sometimes doesn't). Any other error is real and raised as-is. The
        final error names every scope tried."""
        tried = []
        last = None
        for scope in self.write_scopes():
            try:
                return self._req("PUT", path, payload, scope=scope)
            except MagentoError as e:
                msg = str(e).lower()
                retryable = ("store" in msg and "not found" in msg) \
                    or "unable to be saved" in msg
                if retryable:
                    tried.append(scope)
                    last = e
                    continue
                raise
        raise MagentoError(f"{last} (scopes tried: {', '.join(tried) or 'none'})")

    def update_product_meta(self, sku, meta_title=None, meta_description=None,
                            attribute_set_id=None, type_id=None):
        payload = self._meta_payload("product", meta_title, meta_description)
        # Magento's product save rejects partial updates without the product's
        # identity in the body ("The product was unable to be saved") — echo
        # the path sku plus attribute_set_id/type_id exactly as read.
        payload["product"]["sku"] = sku
        echoes = {}
        if attribute_set_id is not None:
            payload["product"]["attribute_set_id"] = attribute_set_id
            echoes["attribute_set_id"] = attribute_set_id
        if type_id:
            payload["product"]["type_id"] = type_id
            echoes["type_id"] = type_id
        _assert_safe_payload(payload, path_sku=sku, echoes=echoes)
        # url-encode the sku path segment minimally
        safe_sku = sku.replace("/", "%2F").replace(" ", "%20")
        return self._write(f"/products/{safe_sku}", payload)

    def update_category_meta(self, category_id, meta_title=None, meta_description=None):
        payload = self._meta_payload("category", meta_title, meta_description)
        _assert_safe_payload(payload)
        return self._write(f"/categories/{int(category_id)}", payload)

    # ---- Category DESCRIPTION (separate, equally-strict write path) --------
    # The meta path above stays locked to meta_title/meta_description. Writing a
    # category's body description (to insert internal links) is its OWN path with
    # its OWN assertion that NOTHING but `description` is ever sent — so the two
    # surfaces can't bleed into each other, and the description write can never
    # touch price/status/url_key/etc.
    # ---- Page content (Governor's Page Content page) ----------------------------
    def category_raw(self, category_id):
        return self._req("GET", f"/categories/{int(category_id)}", scope=self.store_scope()) or {}

    def category_product_skus(self, category_id):
        return [x.get("sku") for x in (self._req("GET", f"/categories/{int(category_id)}/products") or [])
                if x.get("sku")]

    def products_info(self, skus, batch=40):
        """Sellable products only (enabled, visible, in stock): [{sku, name, price, url}]."""
        from urllib.parse import quote
        out = []
        skus = [x for x in dict.fromkeys(skus) if x]
        for i in range(0, len(skus), batch):
            part = skus[i:i + batch]
            q = ("/products?searchCriteria[filterGroups][0][filters][0][field]=sku"
                 f"&searchCriteria[filterGroups][0][filters][0][value]={quote(','.join(part), safe=',')}"
                 "&searchCriteria[filterGroups][0][filters][0][conditionType]=in"
                 f"&searchCriteria[pageSize]={batch}")
            for p in (self._req("GET", q, scope=self.store_scope()) or {}).get("items") or []:
                st = (p.get("extension_attributes") or {}).get("stock_item") or {}
                if int(p.get("status") or 2) != 1 or int(p.get("visibility") or 1) == 1 or not st.get("is_in_stock", True):
                    continue
                price = float(p.get("price") or 0)
                sp = self._attr(p, "special_price")
                try:
                    if sp and 0 < float(sp) < price:
                        price = float(sp)
                except ValueError:
                    pass
                out.append({"sku": p.get("sku"), "name": p.get("name", ""), "price": price,
                            "url": "/" + (self._attr(p, "url_key") or "") + ".html"})
        return out

    def root_category_id(self):
        code = self.store_scope()
        views = self._req("GET", "/store/storeViews") or []
        gid = next((v.get("store_group_id") for v in views if v.get("code") == code), None)
        groups = self._req("GET", "/store/storeGroups") or []
        return next((g.get("root_category_id") for g in groups if g.get("id") == gid), None)

    def create_category(self, name, url_key, description, meta_title, meta_description, parent_id):
        """Create an enabled category (not in the menu) with Governor's guide. Returns its id."""
        body = {"category": {"parent_id": int(parent_id), "name": name, "is_active": True,
                             "include_in_menu": False, "custom_attributes": [
                                 {"attribute_code": "url_key", "value": url_key},
                                 {"attribute_code": "description", "value": description},
                                 {"attribute_code": "meta_title", "value": meta_title},
                                 {"attribute_code": "meta_description", "value": meta_description},
                                 {"attribute_code": "display_mode", "value": "PRODUCTS"},
                                 {"attribute_code": "is_anchor", "value": "1"}]}}
        return int((self._req("POST", "/categories", body) or {}).get("id"))

    def assign_products(self, category_id, skus):
        for i, sku in enumerate(skus):
            self._req("POST", f"/categories/{int(category_id)}/products",
                      {"productLink": {"sku": sku, "category_id": str(int(category_id)), "position": i}})

    def delete_category(self, category_id):
        return self._req("DELETE", f"/categories/{int(category_id)}")

    # ---- Stock (Governor's Stock Update page) --------------------------------
    def get_stock(self, skus, batch=50):
        """{sku: {"qty", "in_stock", "name", "item_id"}} for the SKUs that exist in the
        store (unknown SKUs are simply absent). READ-ONLY.
        Some stores don't include stock in the product list, so when it's missing the
        stock comes from the stock-items list (matched by product id). If stock can't
        be read at all, "qty" is None rather than a made-up 0."""
        from urllib.parse import quote
        out, skus = {}, [s for s in dict.fromkeys(skus) if s]
        missing = {}
        for i in range(0, len(skus), batch):
            part = skus[i:i + batch]
            q = ("/products?searchCriteria[filterGroups][0][filters][0][field]=sku"
                 f"&searchCriteria[filterGroups][0][filters][0][value]={quote(','.join(part), safe=',')}"
                 "&searchCriteria[filterGroups][0][filters][0][conditionType]=in"
                 f"&searchCriteria[pageSize]={batch}")
            for p in (self._req("GET", q) or {}).get("items") or []:
                st = (p.get("extension_attributes") or {}).get("stock_item")
                if st:
                    out[p.get("sku")] = {"qty": float(st.get("qty") or 0), "in_stock": bool(st.get("is_in_stock")),
                                         "name": p.get("name", ""), "item_id": st.get("item_id")}
                else:
                    missing[p.get("id")] = p
                    out[p.get("sku")] = {"qty": None, "in_stock": None, "name": p.get("name", ""), "item_id": None}
        if missing:
            for st in self.stock_items_by_product(set(missing)).values():
                prod = missing.get(st.get("product_id"))
                if prod:
                    out[prod.get("sku")].update(qty=float(st.get("qty") or 0), in_stock=bool(st.get("is_in_stock")),
                                                item_id=st.get("item_id"))
        return out

    # ---- Product on/off (Stock Update: "Disabled products that pay") ----------
    def products_status(self, skus, batch=50):
        """{sku: {"status", "price", "name", "attribute_set_id", "type_id"}} as the
        storefront sees it (store-view scope). price = the lower special price when
        one is active today. READ-ONLY."""
        from datetime import date
        from urllib.parse import quote
        out, skus = {}, [s for s in dict.fromkeys(skus) if s]
        today = date.today().isoformat()
        for i in range(0, len(skus), batch):
            part = skus[i:i + batch]
            q = ("/products?searchCriteria[filterGroups][0][filters][0][field]=sku"
                 f"&searchCriteria[filterGroups][0][filters][0][value]={quote(','.join(part), safe=',')}"
                 "&searchCriteria[filterGroups][0][filters][0][conditionType]=in"
                 f"&searchCriteria[pageSize]={batch}")
            for p in (self._req("GET", q, scope=self.store_scope()) or {}).get("items") or []:
                price = float(p.get("price") or 0)
                sp, frm, to = (self._attr(p, k) for k in ("special_price", "special_from_date", "special_to_date"))
                try:
                    active = (not frm or str(frm)[:10] <= today) and (not to or str(to)[:10] >= today)
                    if sp and active and 0 < float(sp) < price:
                        price = float(sp)
                except ValueError:
                    pass
                out[p.get("sku")] = {"status": int(p.get("status") or 1), "price": price, "name": p.get("name", ""),
                                     "attribute_set_id": p.get("attribute_set_id"), "type_id": p.get("type_id"),
                                     "url_key": self._attr(p, "url_key")}
        return out

    def set_status(self, sku, enabled, attribute_set_id, type_id):
        """Turn ONE product on (1) or off (2) on the storefront. The payload carries
        only sku/attribute_set_id/type_id (echoes of what was read) and status;
        anything else is refused."""
        payload = {"product": {"sku": sku, "attribute_set_id": attribute_set_id, "type_id": type_id,
                               "status": 1 if enabled else 2}}
        if set(payload["product"]) != {"sku", "attribute_set_id", "type_id", "status"} \
                or payload["product"]["status"] not in (1, 2):
            raise MagentoError("Status write may carry only the product's status — refused.")
        safe_sku = str(sku).replace("/", "%2F").replace(" ", "%20")
        return self._write(f"/products/{safe_sku}", payload)

    # ---------------------------------------------------- Hot at the maker (Push / Undo)
    TRENDING_ATTR = "governor_trending"

    def category_by_url_key(self, url_key):
        """{id, name} of the category with this url_key, or None. READ-ONLY."""
        for c in (self._req("GET", "/categories/list?searchCriteria[pageSize]=3000") or {}).get("items") or []:
            if self._attr(c, "url_key") == url_key:
                return {"id": int(c["id"]), "name": c.get("name", "")}
        return None

    def product_category_links(self, sku):
        """[{category_id, position}] for one product, plus its attribute_set_id/type_id. READ-ONLY."""
        p = self._req("GET", "/products/" + str(sku).replace("/", "%2F").replace(" ", "%20")) or {}
        links = ((p.get("extension_attributes") or {}).get("category_links")) or []
        return ([{"category_id": int(l["category_id"]), "position": int(l.get("position") or 0)} for l in links],
                p.get("attribute_set_id"), p.get("type_id"))

    def set_category_position(self, category_id, sku, position):
        """Put ONE product in ONE category at a position (adds it if missing). Writes only the
        category-product link: sku, category_id, position."""
        body = {"productLink": {"sku": str(sku), "category_id": int(category_id), "position": int(position)}}
        if set(body["productLink"]) != {"sku", "category_id", "position"}:
            raise MagentoError("Category link write may carry only sku/category_id/position: refused.")
        return self._req("POST", f"/categories/{int(category_id)}/products", body)

    def remove_from_category(self, category_id, sku):
        """Take ONE product out of ONE category (the product itself is untouched)."""
        return self._req("DELETE", f"/categories/{int(category_id)}/products/"
                         + str(sku).replace("/", "%2F").replace(" ", "%20"))

    def set_trending_flag(self, sku, on, attribute_set_id, type_id):
        """Set the Yes/No ads tag (attribute governor_trending) on ONE product. The payload
        carries only the identity echoes and that one attribute; anything else is refused."""
        payload = {"product": {"sku": sku, "attribute_set_id": attribute_set_id, "type_id": type_id,
                               "custom_attributes": [{"attribute_code": self.TRENDING_ATTR,
                                                      "value": "1" if on else "0"}]}}
        attrs = payload["product"]["custom_attributes"]
        if set(payload["product"]) != {"sku", "attribute_set_id", "type_id", "custom_attributes"} \
                or [a["attribute_code"] for a in attrs] != [self.TRENDING_ATTR]:
            raise MagentoError("Trending write may carry only the governor_trending flag: refused.")
        return self._write("/products/" + str(sku).replace("/", "%2F").replace(" ", "%20"), payload)

    def stock_items_by_product(self, product_ids, page_size=500):
        """{product_id: stock item} via the legacy stock list (every item with qty below a
        huge number = every item). Empty if the store doesn't offer it."""
        out, page = {}, 1
        while True:
            try:
                r = self._req("GET", f"/stockItems/lowStock?scopeId=0&qty=100000000&pageSize={page_size}&currentPage={page}") or {}
            except MagentoError:
                return out
            items = r.get("items") or []
            for st in items:
                if st.get("product_id") in product_ids:
                    out[st["product_id"]] = st
            if not items or page * page_size >= int(r.get("total_count") or 0) or len(out) == len(product_ids):
                return out
            page += 1

    def set_stock(self, items, batch=100, progress=None):
        """Write [{sku, qty, in_stock}] (qty and stock status only, nothing else).
        Uses the inventory source-items API when the store has it, else the legacy
        stock-item API one SKU at a time (Magento finds the item by SKU; the id in
        that URL is ignored). Never stops halfway silently: returns
        {"method", "written": [skus], "failed": {sku: reason}}."""
        items = list(items)
        try:
            for i in range(0, len(items), batch):
                self._req("POST", "/inventory/source-items", {"sourceItems": [
                    {"sku": it["sku"], "source_code": "default", "quantity": float(it["qty"]),
                     "status": 1 if it["in_stock"] else 0} for it in items[i:i + batch]]})
            return {"method": "source-items", "written": [it["sku"] for it in items], "failed": {}}
        except MagentoError as e:
            if not self._is_no_route(e):
                raise                      # nothing was written (the batch is all or nothing)
        written, failed = [], {}
        for n, it in enumerate(items, 1):
            try:
                self._req("PUT", "/products/" + str(it["sku"]).replace("/", "%2F") + f"/stockItems/{it.get('item_id') or 1}",
                          {"stockItem": {"qty": float(it["qty"]), "is_in_stock": bool(it["in_stock"])}})
                written.append(it["sku"])
            except MagentoError as e:
                failed[it["sku"]] = str(e)[:200]
            if progress and (n % 5 == 0 or n == len(items)):
                progress(n, len(items), written, failed)
        return {"method": "stock-items", "written": written, "failed": failed}

    def get_category_description(self, url: str):
        """Resolve a storefront URL to its category and return
        {category_id, name, description} or None (never guesses a write target)."""
        slug = _slug_of(url)
        if not slug:
            return None
        q = (f"/categories/list?searchCriteria[filterGroups][0][filters][0][field]=url_key"
             f"&searchCriteria[filterGroups][0][filters][0][value]={slug}"
             f"&searchCriteria[filterGroups][0][filters][0][conditionType]=eq"
             f"&searchCriteria[pageSize]=2")
        items = (self._req("GET", q) or {}).get("items") or []
        if len(items) != 1:
            return None
        c = items[0]
        sc = self.scoped_description("category", c.get("id"))
        return {"entity_type": "category", "category_id": c.get("id"),
                "name": c.get("name", ""),
                # the text the STORE shows (its own copy if it has one), never the
                # global text by mistake: merging into the wrong one would wipe
                # store-only wording on save.
                "description": sc["store"] if sc else self._attr(c, "description"),
                "has_store_copy": bool(sc and sc["override"])}

    # ---- Scope-aware description writes ------------------------------------
    def store_scope(self):
        """The storefront's store-view code (e.g. alphabettrains)."""
        return next((x for x in self.write_scopes() if x != "all"), "all")

    def _entity_path(self, kind, key):
        if kind == "category":
            return f"/categories/{int(key)}"
        return "/products/" + str(key).replace("/", "%2F").replace(" ", "%20")

    def scoped_description(self, kind, key):
        """{'store': text the storefront shows, 'global': All Store Views text,
        'override': True if the store view has its OWN copy}. None on error."""
        try:
            path = self._entity_path(kind, key)
            store = self._attr(self._req("GET", path, scope=self.store_scope()) or {}, "description") or ""
            glob = self._attr(self._req("GET", path, scope="all") or {}, "description") or ""
        except MagentoError:
            return None
        return {"store": store, "global": glob, "override": store != glob}

    def write_description_scoped(self, kind, key, new_description, payload):
        """Save where it belongs: no store-view copy -> All Store Views (keeps ONE
        version, so later edits at either scope show); store copy exists -> the
        store view (the version the site shows). Then read back what the store
        shows; if the change isn't there, also save at the store view.
        Returns the scope(s) written."""
        sc = self.scoped_description(kind, key)
        path = self._entity_path(kind, key)
        store = self.store_scope()
        if sc and not sc["override"]:
            self._req("PUT", path, payload, scope="all")
            after = self.scoped_description(kind, key)
            if after and after["store"] == new_description:
                return ["all"]
            self._req("PUT", path, payload, scope=store)
            return ["all", store]
        self._req("PUT", path, payload, scope=store)
        return [store]

    def update_category_description(self, category_id, new_description):
        """Write ONLY the category description. Guarded so no other field rides
        along."""
        payload = {"category": {"custom_attributes": [
            {"attribute_code": "description", "value": new_description}]}}
        _assert_description_only(payload)
        return self.write_description_scoped("category", category_id, new_description, payload)

    def get_product_description(self, url: str):
        """Resolve a storefront URL to its PRODUCT and return
        {sku, name, description, attribute_set_id, type_id} or None."""
        slug = _slug_of(url)
        if not slug:
            return None
        q = (f"/products?searchCriteria[filterGroups][0][filters][0][field]=url_key"
             f"&searchCriteria[filterGroups][0][filters][0][value]={slug}"
             f"&searchCriteria[filterGroups][0][filters][0][conditionType]=eq"
             f"&searchCriteria[pageSize]=2")
        items = (self._req("GET", q) or {}).get("items") or []
        if len(items) != 1:
            return None
        p = items[0]
        sc = self.scoped_description("product", p.get("sku", ""))
        return {"entity_type": "product", "sku": p.get("sku", ""),
                "name": p.get("name", ""),
                "description": sc["store"] if sc else self._attr(p, "description"),
                "has_store_copy": bool(sc and sc["override"]),
                "attribute_set_id": p.get("attribute_set_id"),
                "type_id": p.get("type_id")}

    def update_product_description(self, sku, new_description,
                                   attribute_set_id=None, type_id=None):
        """Write ONLY a product's description. Echoes the product's identity (sku,
        attribute_set_id, type_id) as Magento's save requires, guarded so nothing
        but `description` can actually change."""
        payload = {"product": {"sku": sku, "custom_attributes": [
            {"attribute_code": "description", "value": new_description}]}}
        echoes = {}
        if attribute_set_id is not None:
            payload["product"]["attribute_set_id"] = attribute_set_id
            echoes["attribute_set_id"] = attribute_set_id
        if type_id:
            payload["product"]["type_id"] = type_id
            echoes["type_id"] = type_id
        _assert_product_description_only(payload, path_sku=sku, echoes=echoes)
        try:
            return self.write_description_scoped("product", sku, new_description, payload)
        except MagentoError as e:
            # Store-view product saves can hit a Magento core bug ("unable to be
            # saved"). Never fall back to the global copy when the store has its
            # own: that change would be invisible. Say so instead.
            raise MagentoError(f"{e}. The change was NOT saved; add this link by hand at "
                               f"Scope {self.store_scope()}.")

    # ---- Blog POST content (Mirasvit Blog MX) — own strict, reversible path ----
    # Mirasvit's REST routing differs across versions: Blog MX uses
    # /V1/blog/post/:id (matching its documented /V1/blog/category/:id), older
    # module-blog used /V1/blog/:id. So we PROBE the known shapes and use whichever
    # the store actually registers (capability detection, not a guess). Blog MX
    # supports PARTIAL updates, so we send ONLY `content` — nothing else is even in
    # the payload. ACL is Magento_Catalog::products (same as product writes).
    # Route shapes as (LIST path, ITEM path). Confirmed from the installed module:
    # Blog MX (3.4+) lists at GET /V1/blog/posts (plural) and reads/writes a single
    # post at /V1/blog/post/:id — there is NO GET /V1/blog/post, so the lookup MUST
    # use the plural path. The legacy module-blog used /V1/blog for both. Probed in
    # order; the first whose LIST route is registered wins. Blog MX supports PARTIAL
    # updates, so the write sends ONLY `content`.
    _BLOG_ROUTES = (("/blog/posts", "/blog/post"), ("/blog", "/blog"))

    @staticmethod
    def _is_no_route(err) -> bool:
        m = str(err).lower()
        return "does not match any route" in m or "→ 404" in m or ": 404" in m

    def _blog_search(self, list_path: str, slug: str):
        q = (f"{list_path}?searchCriteria[filterGroups][0][filters][0][field]=url_key"
             f"&searchCriteria[filterGroups][0][filters][0][value]={slug}"
             f"&searchCriteria[filterGroups][0][filters][0][conditionType]=eq"
             f"&searchCriteria[pageSize]=2")
        return (self._req("GET", q) or {}).get("items") or []

    def find_blog_post_by_url(self, url: str):
        """Resolve a storefront blog URL to a Mirasvit post via its url_key, probing
        the Blog MX list route then the legacy one. Returns {entity_type:'blog_post',
        entity_id, url_key, name, content, _base, _raw} or None (0/2+ matches →
        None); `_base` is the ITEM path to write to. Raises only if NO blog route
        exists (so the diag can say so)."""
        slug = _slug_of(url)
        if not slug:
            return None
        saw_route = False
        for list_path, item_path in self._BLOG_ROUTES:
            try:
                items = self._blog_search(list_path, slug)
            except MagentoError as e:
                if self._is_no_route(e):
                    continue                 # this shape isn't registered — try next
                raise                        # real error (auth/500) — surface it
            saw_route = True
            if len(items) != 1:
                return None                  # route exists; 0/2+ → refuse to guess
            p = items[0]
            pid = p.get("entity_id") or p.get("post_id") or p.get("id")   # Blog MX lists use post_id
            if pid in (None, ""):
                return None   # can't address the post: never guess a write target
            return {"entity_type": "blog_post", "entity_id": pid,
                    "url_key": p.get("url_key", ""), "name": p.get("name", ""),
                    "content": p.get("content", "") or "", "_base": item_path, "_raw": p}
        if not saw_route:
            raise MagentoError("blog REST API not available (no /blog/posts or /blog "
                               "route on this store)")
        return None

    def get_blog_post_description(self, url: str):
        """Shaped like get_*_description so the resolver treats a blog post
        uniformly: {entity_type, entity_id, name, description, _base, _raw}
        (description == the post content) or None."""
        p = self.find_blog_post_by_url(url)
        if not p:
            return None
        return {"entity_type": "blog_post", "entity_id": p["entity_id"],
                "name": p["name"], "description": p["content"],
                "_base": p["_base"], "_raw": p["_raw"]}

    def update_blog_post_content(self, entity_id, new_content, base="/blog/post"):
        """Write ONLY a blog post's `content` via a PARTIAL update (Blog MX accepts
        a body with just the changed field). The payload contains nothing but
        `content`, and the guard refuses anything else. PUT {base}/:id."""
        payload = {"post": {"content": new_content}}
        _assert_blog_content_only(payload)
        return self._write(f"{base}/{int(entity_id)}", payload)

    def write_meta(self, entity, meta_title=None, meta_description=None):
        """Write to whichever entity resolve_url() returned."""
        if entity.get("entity_type") == "product":
            return self.update_product_meta(
                entity["sku"], meta_title, meta_description,
                attribute_set_id=entity.get("attribute_set_id"),
                type_id=entity.get("type_id"))
        if entity.get("entity_type") == "category":
            return self.update_category_meta(entity["category_id"],
                                             meta_title, meta_description)
        raise MagentoError(f"Unknown entity type: {entity.get('entity_type')}")


# ---------------------------------------------------------------- sellable today
# One rule for every Governor list (demand map, line demand, carousels): only
# products a shopper can buy today. Closed brands (config brand_margins
# "discontinued", e.g. TAG Toys), products renamed "...discontinued", disabled
# or out-of-stock products are left out, so advice never points at them.
def discontinued_brands():
    import json
    from pathlib import Path
    cfg = Path(__file__).resolve().parents[2] / "config" / "defaults.json"
    try:
        bm = json.loads(cfg.read_text()).get("paid_search", {}).get("brand_margins", {})
    except (OSError, ValueError):
        return set()
    return {k.lower() for k, v in bm.items() if isinstance(v, dict) and v.get("discontinued")}


def is_sellable(p, closed_brands=()):
    if int(p.get("status", 1) or 1) != 1:
        return False
    stock = (p.get("extension_attributes") or {}).get("stock_item") or {}
    if stock and not stock.get("is_in_stock", True):
        return False
    name = (p.get("name") or "").lower()
    if "discontinued" in name:
        return False
    brand = ""
    for a in p.get("custom_attributes") or []:
        if a.get("attribute_code") == "brand_google":
            brand = str(a.get("value") or "").lower()
    for b in closed_brands:
        if b and (b in brand or b in name):
            return False
    return True
