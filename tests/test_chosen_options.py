"""Order item options when an add-on's SKU is appended to the item SKU."""
import scripts.order_profit as op


class FakeMC:
    def __init__(self):
        self.calls = []

    def _req(self, method, path):
        self.calls.append(path)
        if path.startswith("/products?") and "entity_id" in path:
            return {"items": [{"sku": "6-letter-name-train"}]}
        if path == "/products/6-letter-name-train/options":
            return [{"option_id": 18, "title": "Name to Spell?", "type": "field"},
                    {"option_id": 68, "title": "Add-ons", "type": "drop_down",
                     "values": [{"option_type_id": 500, "title": "Oval Track Set"}]}]
        raise Exception("404 product not found")


def test_appended_addon_sku_still_finds_options():
    op._OPT_CACHE.clear()
    item = {"sku": "6-letter-name-train-11120", "product_id": 42, "product_option": {"extension_attributes": {
        "custom_options": [{"option_id": "18", "option_value": "KIRSCH"}, {"option_id": "68", "option_value": "500"}]}}}
    out = op.chosen_options(FakeMC(), item["sku"], item, include_text=True)
    assert out == ["Name to Spell?: KIRSCH", "Add-ons: Oval Track Set"]
