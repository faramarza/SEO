"""
Google Analytics 4 client.

Stub implementation - requires credentials configuration.
"""

from datetime import date, timedelta
from typing import Any, Optional

from ..models.page_asset import GA4Metrics



# GA4 numbers before this date are NOT usable (CLAUDE.md: the opt-in cookie banner from Oct 26 2026 hid most
# visitors until it was removed Dec 11 2026). Every GA4 window here starts no earlier than this, so pages show
# fewer days instead of broken ones. Once 28+ days have passed it has no effect. Override: GA4_CLEAN_FROM.
def clean_start(start):
    import os
    try:
        floor = date.fromisoformat(os.environ.get("GA4_CLEAN_FROM", "2026-12-11"))
    except ValueError:
        floor = date(2026, 12, 11)
    return max(start, floor)

class GA4Client:
    """
    Client for Google Analytics 4 Data API.

    Pulls:
    - Sessions/users by landing page
    - Engagement (engaged sessions, engagement time)
    - Ecommerce: purchases, revenue, add_to_cart, begin_checkout

    Metrics (per landing page):
    - sessions, engaged_sessions, engagement_rate
    - purchases, revenue, purchase_rate
    """

    def __init__(
        self,
        property_id: str,
        credentials_path: Optional[str] = None,
    ):
        self.last_window = None
        """
        Initialize GA4 client.

        Args:
            property_id: The GA4 property ID (e.g., '123456789')
            credentials_path: Path to service account JSON credentials
        """
        self.property_id = property_id
        self.credentials_path = credentials_path
        self._client = None

    def _get_client(self) -> Any:
        """
        Initialize the GA4 Data API client.

        Returns None if credentials are not configured.
        """
        if self._client is not None:
            return self._client

        if self.credentials_path is None:
            return None

        try:
            from google.analytics.data_v1beta import BetaAnalyticsDataClient
            from google.oauth2 import service_account

            credentials = service_account.Credentials.from_service_account_file(
                self.credentials_path,
                scopes=['https://www.googleapis.com/auth/analytics.readonly']
            )

            self._client = BetaAnalyticsDataClient(credentials=credentials)
            return self._client
        except Exception:
            return None

    def test_connection(self) -> bool:
        """Test if the GA4 API connection works."""
        client = self._get_client()
        if client is None:
            return False

        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest,
                DateRange,
                Metric,
            )

            # Simple test query
            request = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
                metrics=[Metric(name="sessions")],
                limit=1,
            )

            client.run_report(request)
            return True
        except Exception:
            return False

    def get_page_metrics(
        self,
        page_path: str,
        days: int = 28,
    ) -> GA4Metrics:
        """
        Get GA4 metrics for a specific landing page.

        Args:
            page_path: The page path to get metrics for (e.g., '/products/widget')
            days: Number of days to look back (default: 28)

        Returns:
            GA4Metrics object with aggregated data
        """
        client = self._get_client()
        if client is None:
            return GA4Metrics()

        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest,
                DateRange,
                Dimension,
                Metric,
                Filter,
                FilterExpression,
            )

            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)

            request = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(
                    start_date=start_date.isoformat(),
                    end_date=end_date.isoformat(),
                )],
                dimensions=[Dimension(name="landingPage")],
                metrics=[
                    Metric(name="sessions"),
                    Metric(name="engagedSessions"),
                    Metric(name="engagementRate"),
                    Metric(name="ecommercePurchases"),
                    Metric(name="purchaseRevenue"),
                    Metric(name="totalUsers"),
                    Metric(name="addToCarts"),
                    Metric(name="bounceRate"),
                ],
                dimension_filter=FilterExpression(
                    filter=Filter(
                        field_name="landingPage",
                        string_filter=Filter.StringFilter(
                            value=page_path,
                            match_type=Filter.StringFilter.MatchType.EXACT,
                        ),
                    ),
                ),
                limit=1,
            )

            response = client.run_report(request)

            if not response.rows:
                return GA4Metrics()

            row = response.rows[0]
            metrics = {
                m.name: float(row.metric_values[i].value)
                for i, m in enumerate(response.metric_headers)
            }

            sessions = int(metrics.get('sessions', 0))
            purchases = int(metrics.get('ecommercePurchases', 0))
            engaged_sessions = int(metrics.get('engagedSessions', 0))

            return GA4Metrics(
                sessions_28d=sessions,
                users_28d=int(metrics.get('totalUsers', 0)),
                engaged_sessions_28d=engaged_sessions,
                engagement_rate_28d=float(metrics.get('engagementRate', 0.0)) or (engaged_sessions / sessions if sessions > 0 else 0.0),
                purchases_28d=purchases,
                conversions_28d=purchases,
                revenue_28d=float(metrics.get('purchaseRevenue', 0.0)),
                purchase_rate_28d=(purchases / sessions if sessions > 0 else 0.0),
                add_to_carts_28d=int(metrics.get('addToCarts', 0)),
                bounce_rate_28d=float(metrics.get('bounceRate', 0.0)),
            )

        except Exception:
            return GA4Metrics()

    def get_landing_page_report(
        self,
        days: int = 28,
        min_sessions: int = 10,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """
        Get metrics for all landing pages with minimum traffic.

        Returns a list of dicts with page_path and GA4Metrics.
        """
        client = self._get_client()
        if client is None:
            return []

        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest,
                DateRange,
                Dimension,
                Metric,
                OrderBy,
            )

            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)

            request = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(
                    start_date=start_date.isoformat(),
                    end_date=end_date.isoformat(),
                )],
                dimensions=[Dimension(name="landingPage")],
                metrics=[
                    Metric(name="sessions"),
                    Metric(name="engagedSessions"),
                    Metric(name="engagementRate"),
                    Metric(name="ecommercePurchases"),
                    Metric(name="purchaseRevenue"),
                    Metric(name="totalUsers"),
                    Metric(name="addToCarts"),
                    Metric(name="bounceRate"),
                ],
                order_bys=[OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                    desc=True,
                )],
                limit=limit,
            )

            response = client.run_report(request)
            results = []

            for row in response.rows:
                page_path = row.dimension_values[0].value
                metrics = {
                    m.name: float(row.metric_values[i].value)
                    for i, m in enumerate(response.metric_headers)
                }

                sessions = int(metrics.get('sessions', 0))
                if sessions < min_sessions:
                    continue

                purchases = int(metrics.get('ecommercePurchases', 0))
                engaged_sessions = int(metrics.get('engagedSessions', 0))

                results.append({
                    'page_path': page_path,
                    'ga4_metrics': GA4Metrics(
                        sessions_28d=sessions,
                        users_28d=int(metrics.get('totalUsers', 0)),
                        engaged_sessions_28d=engaged_sessions,
                        engagement_rate_28d=float(metrics.get('engagementRate', 0.0)) or (engaged_sessions / sessions if sessions > 0 else 0.0),
                        purchases_28d=purchases,
                        conversions_28d=purchases,
                        revenue_28d=float(metrics.get('purchaseRevenue', 0.0)),
                        purchase_rate_28d=(purchases / sessions if sessions > 0 else 0.0),
                        add_to_carts_28d=int(metrics.get('addToCarts', 0)),
                        bounce_rate_28d=float(metrics.get('bounceRate', 0.0)),
                    ),
                })

            return results

        except Exception:
            return []

    def get_item_data(self, days: int = 28) -> dict:
        """Item-scoped ecommerce data (which PRODUCTS actually sell), across all
        channels, by item name. The landing-page pull can't tell you a product's
        real sales; this can — so review/CRO priority can rank by what makes money.
        Returns {item_name: {purchased, revenue, added_to_cart, viewed}}."""
        client = self._get_client()
        if client is None:
            return {}
        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest, DateRange, Dimension, Metric, OrderBy,
            )
            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)
            request = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date=start_date.isoformat(),
                                       end_date=end_date.isoformat())],
                dimensions=[Dimension(name="itemName")],
                metrics=[
                    Metric(name="itemsViewed"),
                    Metric(name="itemsAddedToCart"),
                    Metric(name="itemsPurchased"),
                    Metric(name="itemRevenue"),
                ],
                order_bys=[OrderBy(metric=OrderBy.MetricOrderBy(metric_name="itemRevenue"),
                                   desc=True)],
                limit=10000,
            )
            response = client.run_report(request)
            out = {}
            for row in response.rows:
                name = row.dimension_values[0].value
                m = {h.name: row.metric_values[i].value
                     for i, h in enumerate(response.metric_headers)}
                out[name] = {
                    "viewed": int(float(m.get("itemsViewed", 0))),
                    "added_to_cart": int(float(m.get("itemsAddedToCart", 0))),
                    "purchased": int(float(m.get("itemsPurchased", 0))),
                    "revenue": round(float(m.get("itemRevenue", 0)), 2),
                }
            return out
        except Exception as e:
            print(f"GA4 item-data error: {e}")
            return {}

    def get_account_totals(self, days: int = 28) -> dict:
        """Account-wide ecommerce totals across ALL channels (no landing-page
        breakdown, no organic filter). Average Order Value is a BUSINESS constant
        — it must come from all sales, not the organic sliver — so revenue-based
        features have a reliable AOV even when organic conversions are sparse.
        Returns {sessions, purchases, revenue, add_to_carts, aov}."""
        client = self._get_client()
        if client is None:
            return {}
        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest, DateRange, Metric,
            )
            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)
            request = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date=start_date.isoformat(),
                                       end_date=end_date.isoformat())],
                metrics=[
                    Metric(name="sessions"),
                    Metric(name="ecommercePurchases"),
                    Metric(name="purchaseRevenue"),
                    Metric(name="addToCarts"),
                ],
            )
            response = client.run_report(request)
            if not response.rows:
                return {"sessions": 0, "purchases": 0, "revenue": 0.0,
                        "add_to_carts": 0, "aov": None}
            m = {h.name: response.rows[0].metric_values[i].value
                 for i, h in enumerate(response.metric_headers)}
            purchases = int(float(m.get("ecommercePurchases", 0)))
            revenue = float(m.get("purchaseRevenue", 0))
            return {
                "sessions": int(float(m.get("sessions", 0))),
                "purchases": purchases,
                "revenue": round(revenue, 2),
                "add_to_carts": int(float(m.get("addToCarts", 0))),
                "aov": round(revenue / purchases, 2) if purchases > 0 and revenue > 0 else None,
            }
        except Exception as e:
            print(f"GA4 account-totals error: {e}")
            return {}

    def get_paid_cpc_totals(self, days: int = 30) -> dict:
        """Purchases, pre-tax revenue and sales tax for Google Ads traffic only
        (sessionSourceMedium == 'google / cpc'). Used by the Paid Search agent to
        reconcile Google Ads conversions against GA4, and to check whether Ads'
        conversion value includes tax (margins are on PRE-TAX revenue). Returns
        {purchases, revenue, tax, sessions}; empty on failure or no GA4."""
        client = self._get_client()
        if client is None:
            return {}
        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest, DateRange, Metric, Filter, FilterExpression,
            )
            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)
            req = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date=start_date.isoformat(),
                                       end_date=end_date.isoformat())],
                metrics=[Metric(name="ecommercePurchases"),
                         Metric(name="purchaseRevenue"),
                         Metric(name="taxAmount"),
                         Metric(name="sessions")],
                dimension_filter=FilterExpression(
                    filter=Filter(field_name="sessionSourceMedium",
                                  string_filter=Filter.StringFilter(
                                      value="google / cpc",
                                      match_type=Filter.StringFilter.MatchType.EXACT))),
            )
            resp = client.run_report(req)
            if not resp.rows:
                return {"purchases": 0, "revenue": 0.0, "tax": 0.0, "sessions": 0}
            m = {h.name: resp.rows[0].metric_values[i].value
                 for i, h in enumerate(resp.metric_headers)}
            return {
                "purchases": int(float(m.get("ecommercePurchases", 0))),
                "revenue": round(float(m.get("purchaseRevenue", 0)), 2),
                "tax": round(float(m.get("taxAmount", 0)), 2),
                "sessions": int(float(m.get("sessions", 0))),
            }
        except Exception as e:
            print(f"GA4 paid-cpc-totals error: {e}")
            return {}

    def get_paid_cpc_by_device(self, days: int = 30) -> dict:
        """Google Ads (google / cpc) sessions and purchases split by device, so the
        Paid Search agent can compare paid conversion rate mobile vs desktop vs
        tablet. Returns {device: {sessions, purchases}}; empty on failure."""
        client = self._get_client()
        if client is None:
            return {}
        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest, DateRange, Dimension, Metric, Filter, FilterExpression,
            )
            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)
            req = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date=start_date.isoformat(),
                                       end_date=end_date.isoformat())],
                dimensions=[Dimension(name="deviceCategory")],
                metrics=[Metric(name="sessions"), Metric(name="ecommercePurchases")],
                dimension_filter=FilterExpression(
                    filter=Filter(field_name="sessionSourceMedium",
                                  string_filter=Filter.StringFilter(
                                      value="google / cpc",
                                      match_type=Filter.StringFilter.MatchType.EXACT))),
            )
            resp = client.run_report(req)
            out = {}
            for row in resp.rows:
                dev = row.dimension_values[0].value or "(unknown)"
                m = {h.name: row.metric_values[i].value
                     for i, h in enumerate(resp.metric_headers)}
                out[dev] = {"sessions": int(float(m.get("sessions", 0))),
                            "purchases": int(float(m.get("ecommercePurchases", 0)))}
            return out
        except Exception as e:
            print(f"GA4 paid-cpc-by-device error: {e}")
            return {}

    def get_funnel_by_channel(self, days: int = 28) -> dict:
        """The funnel split by acquisition channel (sessionDefaultChannelGroup): per
        channel, total users, users who REACHED a product (view_item / select_item /
        add_to_cart), and buyers. Turns the blended 'X% reach a product' into
        per-channel reality — paid vs organic vs direct. Returns
        {channel: {users, reached, buyers}}; empty on failure or no GA4."""
        client = self._get_client()
        if client is None:
            return {}
        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest, DateRange, Dimension, Metric, Filter, FilterExpression,
            )
            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)
            dr = [DateRange(start_date=start_date.isoformat(), end_date=end_date.isoformat())]
            chan = Dimension(name="sessionDefaultChannelGroup")
            prop = f"properties/{self.property_id}"

            def _by_channel(dimension_filter):
                req = RunReportRequest(property=prop, date_ranges=dr, dimensions=[chan],
                                       metrics=[Metric(name="totalUsers")],
                                       dimension_filter=dimension_filter, limit=50)
                resp = client.run_report(req)
                return {row.dimension_values[0].value or "(other)":
                        int(float(row.metric_values[0].value)) for row in resp.rows}

            totals = _by_channel(None)
            reached = _by_channel(FilterExpression(filter=Filter(
                field_name="eventName", in_list_filter=Filter.InListFilter(
                    values=["view_item", "select_item", "add_to_cart"]))))
            buyers = _by_channel(FilterExpression(filter=Filter(
                field_name="eventName", string_filter=Filter.StringFilter(
                    value="purchase", match_type=Filter.StringFilter.MatchType.EXACT))))
            return {ch: {"users": u, "reached": reached.get(ch, 0), "buyers": buyers.get(ch, 0)}
                    for ch, u in totals.items()}
        except Exception as e:
            print(f"GA4 funnel-by-channel error: {e}")
            return {}

    def get_funnel_counts(self, days: int = 28) -> dict:
        """The real site funnel, by USERS (not events) — the only reliable way to
        measure a drop-off. Pulls distinct users (and raw event counts) for the key
        ecommerce events, plus account-wide totals. This is what tells you where
        the funnel actually leaks: land -> view a product -> add to cart -> buy.

        Returns {event: {users, events}, "_totals": {users, sessions}}. Empty on
        any failure or when GA4 isn't configured — callers must treat empty as
        'unknown' and never fabricate a funnel."""
        client = self._get_client()
        if client is None:
            return {}
        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest, DateRange, Dimension, Metric, Filter, FilterExpression,
            )
            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)
            events = ["view_item", "view_item_list", "select_item",
                      "add_to_cart", "begin_checkout", "purchase"]
            req = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date=start_date.isoformat(),
                                       end_date=end_date.isoformat())],
                dimensions=[Dimension(name="eventName")],
                metrics=[Metric(name="eventCount"), Metric(name="totalUsers")],
                dimension_filter=FilterExpression(
                    filter=Filter(field_name="eventName",
                                  in_list_filter=Filter.InListFilter(values=events))),
                limit=50,
            )
            resp = client.run_report(req)
            out = {}
            for row in resp.rows:
                name = row.dimension_values[0].value
                m = {h.name: row.metric_values[i].value
                     for i, h in enumerate(resp.metric_headers)}
                out[name] = {"events": int(float(m.get("eventCount", 0))),
                             "users": int(float(m.get("totalUsers", 0)))}
            # Distinct users who reached a product in ANY way: viewed a product
            # detail page, clicked a product in a list/carousel, or added to cart.
            # Per-event user counts overlap and can't be summed, so this needs its
            # own single query with an in_list filter and totalUsers. This is the
            # real "reached a product" number for a storefront whose homepage uses
            # JS product carousels (where people add to cart without a detail view).
            engaged_events = ["view_item", "select_item", "add_to_cart"]
            ereq = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date=start_date.isoformat(),
                                       end_date=end_date.isoformat())],
                metrics=[Metric(name="totalUsers")],
                dimension_filter=FilterExpression(
                    filter=Filter(field_name="eventName",
                                  in_list_filter=Filter.InListFilter(values=engaged_events))),
            )
            er = client.run_report(ereq)
            if er.rows:
                out["_engaged"] = {"users": int(float(er.rows[0].metric_values[0].value))}
            # Account-wide totals (all users/sessions) for the top of the funnel.
            treq = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(start_date=start_date.isoformat(),
                                       end_date=end_date.isoformat())],
                metrics=[Metric(name="totalUsers"), Metric(name="sessions")],
            )
            tr = client.run_report(treq)
            if tr.rows:
                tm = {h.name: tr.rows[0].metric_values[i].value
                      for i, h in enumerate(tr.metric_headers)}
                out["_totals"] = {"users": int(float(tm.get("totalUsers", 0))),
                                  "sessions": int(float(tm.get("sessions", 0)))}
            return out
        except Exception as e:
            print(f"GA4 funnel-counts error: {e}")
            return {}

    def get_landing_page_funnel(self, days: int = 28, limit: int = 1000) -> dict:
        """Per landing page: total sessions, and sessions that went on to view a
        product. The gap finds the pages that pull traffic which never reaches a
        product to buy — the top-of-funnel leak, page by page. Returns
        {landing_page: {sessions, product_view_sessions}}; empty on failure."""
        client = self._get_client()
        if client is None:
            return {}
        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest, DateRange, Dimension, Metric, Filter,
                FilterExpression, OrderBy,
            )
            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)
            # "Reached a product" = viewed a detail page, clicked a product in a
            # list/carousel, or added to cart — the same engagement set as the
            # headline funnel, so carousel-driven stores aren't undercounted.
            engaged_events = ["view_item", "select_item", "add_to_cart"]

            def _query(view_only: bool) -> dict:
                req = RunReportRequest(
                    property=f"properties/{self.property_id}",
                    date_ranges=[DateRange(start_date=start_date.isoformat(),
                                           end_date=end_date.isoformat())],
                    dimensions=[Dimension(name="landingPage")],
                    metrics=[Metric(name="sessions")],
                    dimension_filter=(FilterExpression(filter=Filter(
                        field_name="eventName",
                        in_list_filter=Filter.InListFilter(values=engaged_events)))
                        if view_only else None),
                    order_bys=[OrderBy(metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                                       desc=True)],
                    limit=limit,
                )
                resp = client.run_report(req)
                return {row.dimension_values[0].value: int(float(row.metric_values[0].value))
                        for row in resp.rows}

            totals = _query(False)
            viewed = _query(True)
            return {lp: {"sessions": s, "product_view_sessions": viewed.get(lp, 0)}
                    for lp, s in totals.items()}
        except Exception as e:
            print(f"GA4 landing-funnel error: {e}")
            return {}

    def get_page_data(self, days: int = 28, organic_only: bool = True) -> dict[str, dict]:
        """
        Get page-level data for all landing pages.

        Args:
            days: Number of days to look back
            organic_only: Filter to organic search traffic only

        Returns:
            Dict mapping URL -> page data dict
        """
        client = self._get_client()
        if client is None:
            return {}

        try:
            from google.analytics.data_v1beta.types import (
                RunReportRequest,
                DateRange,
                Dimension,
                Metric,
                Filter,
                FilterExpression,
                OrderBy,
            )

            end_date = date.today() - timedelta(days=1)
            start_date = clean_start(end_date - timedelta(days=days))
            self.last_window = (start_date, end_date)

            dimensions = [Dimension(name="landingPage")]

            # Add channel filter for organic only
            dimension_filter = None
            if organic_only:
                dimension_filter = FilterExpression(
                    filter=Filter(
                        field_name="sessionDefaultChannelGroup",
                        string_filter=Filter.StringFilter(
                            value="Organic Search",
                            match_type=Filter.StringFilter.MatchType.EXACT,
                        ),
                    ),
                )

            request = RunReportRequest(
                property=f"properties/{self.property_id}",
                date_ranges=[DateRange(
                    start_date=start_date.isoformat(),
                    end_date=end_date.isoformat(),
                )],
                dimensions=dimensions,
                metrics=[
                    Metric(name="sessions"),
                    Metric(name="totalUsers"),
                    Metric(name="engagedSessions"),
                    Metric(name="ecommercePurchases"),
                    Metric(name="purchaseRevenue"),
                    Metric(name="addToCarts"),
                    Metric(name="bounceRate"),
                ],
                dimension_filter=dimension_filter,
                order_bys=[OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                    desc=True,
                )],
                limit=25000,
            )

            response = client.run_report(request)
            result = {}

            for row in response.rows:
                url = row.dimension_values[0].value
                metrics = {
                    m.name: row.metric_values[i].value
                    for i, m in enumerate(response.metric_headers)
                }

                result[url] = {
                    'sessions': int(float(metrics.get('sessions', 0))),
                    'users': int(float(metrics.get('totalUsers', 0))),
                    'engaged_sessions': int(float(metrics.get('engagedSessions', 0))),
                    'conversions': int(float(metrics.get('ecommercePurchases', 0))),
                    'revenue': float(metrics.get('purchaseRevenue', 0)),
                    'add_to_carts': int(float(metrics.get('addToCarts', 0))),
                    'bounce_rate': float(metrics.get('bounceRate', 0)),
                }

            return result

        except Exception as e:
            print(f"GA4 API error: {e}")
            return {}
