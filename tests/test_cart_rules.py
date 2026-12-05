"""Cart rule listing: running rules first, lowest priority first, discard flag shown."""
from datetime import date

from scripts.cart_rules import rows

RULES = [
    {"rule_id": 1, "name": "UCLA 15%", "is_active": True, "from_date": "2025-01-01", "to_date": None,
     "sort_order": 5, "stop_rules_processing": False, "simple_action": "by_percent", "discount_amount": 15,
     "coupon_type": "SPECIFIC_COUPON"},
    {"rule_id": 2, "name": "2+ name trains 10%", "is_active": True, "from_date": "2026-11-20", "to_date": "2026-12-15",
     "sort_order": 1, "stop_rules_processing": True, "simple_action": "by_percent", "discount_amount": 10,
     "coupon_type": "NO_COUPON"},
    {"rule_id": 3, "name": "BFCM", "is_active": True, "from_date": "2026-11-27", "to_date": "2026-11-30",
     "sort_order": 0, "stop_rules_processing": True, "simple_action": "by_percent", "discount_amount": 15,
     "coupon_type": "NO_COUPON"},
]
COUPONS = [{"rule_id": 1, "code": "UCLA15", "times_used": 4}]


def test_order_and_flags():
    rs = rows(RULES, COUPONS, today=date(2026, 12, 5))
    assert [x["name"] for x in rs] == ["2+ name trains 10%", "UCLA 15%", "BFCM"]
    assert rs[0]["status"] == "RUNNING" and rs[0]["discard"] == "Yes"
    assert rs[1]["discard"] == "NO" and rs[1]["coupon"] == "UCLA15" and rs[1]["used"] == 4
    assert rs[2]["status"] == "on, not in date range"
