#!/usr/bin/env python3
"""Read-only: which products Google Merchant Center refuses or demotes (Merchant API). Weekly in Autopilot.

Setup (once, Frank): config merchant_center.account_id = your Merchant Center ID, credentials_path = a service-account
JSON key, and add that service account's email as a user in Merchant Center (Settings > People and access).
Until then this prints BLOCKED and writes that to data/merchant_status.json."""
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src.analysis import blind_spots as bs  # noqa: E402

OUT = ROOT / "data" / "merchant_status.json"


def main():
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text()).get("merchant_center") or {}
    res = {"built": datetime.now().isoformat(timespec="minutes")}
    acct, cred = str(cfg.get("account_id") or "").strip(), (cfg.get("credentials_path") or "").strip()
    if not acct or not cred:
        res.update(status="blocked", reason="Merchant Center ID or service-account key not set in config.")
        OUT.write_text(json.dumps(res, indent=1))
        print("BLOCKED: " + res["reason"])
        return
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account
    path = Path(cred) if Path(cred).is_absolute() else ROOT / cred
    sess = AuthorizedSession(service_account.Credentials.from_service_account_file(
        str(path), scopes=["https://www.googleapis.com/auth/content"]))
    url = f"https://merchantapi.googleapis.com/products/{cfg.get('api_version') or 'v1'}/accounts/{acct}/products"
    products, token = [], None
    while True:
        r = sess.get(url, params={"pageSize": 1000, **({"pageToken": token} if token else {})}, timeout=60)
        if r.status_code != 200:
            res.update(status="error", reason=f"Merchant API answered {r.status_code}: {r.text[:300]}")
            OUT.write_text(json.dumps(res, indent=1))
            print("FAIL: " + res["reason"])
            sys.exit(1)
        d = r.json()
        products += d.get("products") or []
        token = d.get("nextPageToken")
        if not token:
            break
    res.update(status="ok", **bs.merchant_issues(products))
    OUT.write_text(json.dumps(res, indent=1))
    print(f"{res['products']} products: {res['ok']} fine, {len(res['disapproved'])} disapproved, "
          f"{len(res['demoted'])} demoted")
    for p in res["disapproved"][:20]:
        print(f"  DISAPPROVED {p['offer_id']} {p['title']}: {'; '.join(p['issues'])}")
    if res["disapproved"]:
        from scripts.scheduled_checks import notify
        notify("merchant_disapproved", ",".join(sorted(p["offer_id"] or "" for p in res["disapproved"])),
               f"Google Merchant Center refuses {len(res['disapproved'])} product(s), so they cannot show in Shopping "
               f"ads or free listings. First: {res['disapproved'][0]['title']} ({'; '.join(res['disapproved'][0]['issues'][:1])}).",
               severity="warning")


if __name__ == "__main__":
    main()
