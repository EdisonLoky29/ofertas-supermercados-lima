"""Test Promart simulation across sales channels sc=1..5 and without sc."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from supermarket_deals.http_client import HttpClient  # noqa: E402


def main() -> None:
    client = HttpClient(timeout=10.0)
    rex_coords = [-77.0619011, -12.0089445]
    body = {
        "items": [{"id": "162136", "quantity": 1, "seller": "1"}],
        "country": "PER",
        "postalCode": "150135",
        "geoCoordinates": rex_coords,
    }
    for sc in ("", "1", "2", "3", "4", "5"):
        url = "https://www.promart.pe/api/checkout/pub/orderForms/simulation" + (f"?sc={sc}" if sc else "")
        r = client.post_json(url, body)
        if r.status_code == 200:
            d = r.json()
            si = (d.get("items") or [{}])[0]
            slas = [
                (x.get("id"), x.get("deliveryChannel"), x.get("price"), (x.get("pickupStoreInfo") or {}).get("friendlyName"))
                for inf in (d.get("logisticsInfo") or [])
                for x in (inf.get("slas") or [])
            ]
            print(f"sc={sc or 'none'}: avail={si.get('availability')} price={si.get('price')} slas={slas[:4]}")
        else:
            print(f"sc={sc or 'none'}: HTTP {r.status_code}")


if __name__ == "__main__":
    main()
