"""Inspect Ripley __NEXT_DATA__ product keys and Promart seller=1 simulation."""

from __future__ import annotations

import json
import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from supermarket_deals.http_client import DEFAULT_HEADERS, HttpClient  # noqa: E402


class _ND(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.cap = False
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self.cap = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self.cap = False

    def handle_data(self, data: str) -> None:
        if self.cap:
            self.chunks.append(data)


def _find_lists_with_dicts(node, path="root", out=None):
    if out is None:
        out = []
    if isinstance(node, list) and len(node) >= 3 and isinstance(node[0], dict):
        keys = set(node[0].keys())
        if any(k in keys for k in ("name", "title", "partNumber", "sku", "id", "prices", "offerPrice", "listPrice")):
            out.append((path, len(node), sorted(keys)[:20], node[0]))
    elif isinstance(node, dict):
        for k, v in node.items():
            _find_lists_with_dicts(v, f"{path}.{k}", out)
    return out


def main() -> None:
    client = HttpClient(timeout=12.0)

    print("=== RIPLEY __NEXT_DATA__ KEYS ===")
    html_headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
    r = client.get("https://simple.ripley.com.pe/search/celular?sort=discount_desc", headers=html_headers)
    p = _ND()
    p.feed(r.text)
    raw = "".join(p.chunks)
    if raw:
        data = json.loads(raw)
        lists = _find_lists_with_dicts(data)
        print(f"Found {len(lists)} candidate product lists:")
        for path, length, keys, sample in lists[:5]:
            print(f"  path={path} len={length} keys={keys}")
            slim = {k: sample.get(k) for k in keys if k in ("name", "partNumber", "uniqueID", "sku", "id", "url", "prices", "offerPrice", "listPrice", "cardPrice", "discount", "seller", "isMarketplaceProduct", "brand")}
            print(f"  sample={slim}")
    else:
        print("No __NEXT_DATA__ parsed")

    print("\n=== PROMART SELLER=1 SAMPLE ===")
    sr = client.get(
        "https://www.promart.pe/api/catalog_system/pub/products/search",
        params={"O": "OrderByBestDiscountDESC", "_from": 0, "_to": 19},
    )
    if sr.status_code in (200, 206):
        for prod in sr.json():
            for it in prod.get("items") or []:
                for s in it.get("sellers") or []:
                    off = s.get("commertialOffer") or {}
                    if str(s.get("sellerId")) == "1" and (off.get("AvailableQuantity") or 0) > 0:
                        sku = it.get("itemId")
                        print("Found Promart 1P:", prod.get("productName"), "sku=", sku, "qty=", off.get("AvailableQuantity"), "price=", off.get("Price"))
                        for label, pc, coords in [
                            ("15103_geo", "15103", [-77.0815, -12.0042]),
                            ("15103_nogeo", "15103", None),
                            ("150135_nogeo", "150135", None),
                            ("15001_geo", "15001", [-77.0428, -12.0464]),
                        ]:
                            body = {"items": [{"id": sku, "quantity": 1, "seller": "1"}], "country": "PER", "postalCode": pc}
                            if coords:
                                body["geoCoordinates"] = coords
                            sim = client.post_json("https://www.promart.pe/api/checkout/pub/orderForms/simulation?sc=1", body)
                            if sim.status_code == 200:
                                sd = sim.json()
                                si = (sd.get("items") or [{}])[0]
                                slas = [(x.get("deliveryChannel"), x.get("price")) for inf in (sd.get("logisticsInfo") or []) for x in (inf.get("slas") or [])]
                                print(f"  {label}: avail={si.get('availability')} price={si.get('price')} slas={slas[:4]}")
                            else:
                                print(f"  {label}: HTTP {sim.status_code}")
                        return
        print("No seller=1 in-stock item in first 20 products")


if __name__ == "__main__":
    main()
