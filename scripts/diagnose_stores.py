"""Diagnose Metro SKU 1049663 (Reloj de Mesa Toy Story) across catalog & simulation."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from supermarket_deals.http_client import DEFAULT_HEADERS, HttpClient  # noqa: E402
from supermarket_deals.vtex import (  # noqa: E402
    VTEX_STORES,
    _discover_region,
    _resolve_pickup_coords,
    build_vtex_segment_cookie,
)


def main() -> None:
    metro = next(s for s in VTEX_STORES if s.name == "Metro")
    client = HttpClient(timeout=15.0)
    postal = metro.default_postal_code  # 15103
    pickup_name, coords = _resolve_pickup_coords(client, metro, postal, "Metro Angelica Gamarra")
    region_id, sellers = _discover_region(client, metro, postal, coords=coords)
    print(f"Metro pickup={pickup_name!r} coords={coords} region={region_id!r} sellers={sellers}")
    cookie_hdr = {**DEFAULT_HEADERS, "Cookie": f"vtex_segment={build_vtex_segment_cookie(region_id)}"}

    for label, params, hdrs in [
        ("ref_no_cookie", {"fq": "alternateIds_RefId:1049663"}, DEFAULT_HEADERS),
        ("ref_with_cookie", {"fq": "alternateIds_RefId:1049663"}, cookie_hdr),
        ("ft_toy_story", {"ft": "Toy Story"}, cookie_hdr),
        ("ft_1049663", {"ft": "1049663"}, DEFAULT_HEADERS),
    ]:
        resp = client.get(f"{metro.base_url}/api/catalog_system/pub/products/search", params=params, headers=hdrs)
        prods = resp.json() if resp.status_code in (200, 206) else []
        print(f"\n[{label}] HTTP {resp.status_code} | hits={len(prods)}")
        for p in prods[:3]:
            print(f"  Product: {p.get('productName')} | ref={p.get('productReference')} | link={p.get('link')}")
            for it in p.get("items") or []:
                sku = it.get("itemId")
                for s in it.get("sellers") or []:
                    co = s.get("commertialOffer") or {}
                    print(
                        f"    SKU {sku} seller={s.get('sellerId')} avail={co.get('IsAvailable')} "
                        f"qty={co.get('AvailableQuantity')} price={co.get('Price')} list={co.get('ListPrice')}"
                    )
                    if str(s.get("sellerId")) in ("1", *sellers):
                        body = {
                            "items": [{"id": str(sku), "quantity": 1, "seller": str(s.get("sellerId"))}],
                            "country": "PER",
                            "postalCode": postal,
                            "geoCoordinates": coords,
                        }
                        sim = client.post_json(
                            f"{metro.base_url}/api/checkout/pub/orderForms/simulation?sc=1",
                            body,
                            headers=DEFAULT_HEADERS,
                        )
                        data = sim.json() if sim.status_code == 200 else {}
                        s_item = (data.get("items") or [{}])[0]
                        slas = [
                            (sla.get("id"), sla.get("deliveryChannel"), sla.get("price"), (sla.get("pickupStoreInfo") or {}).get("friendlyName"))
                            for li in data.get("logisticsInfo") or []
                            for sla in li.get("slas") or []
                        ]
                        print(
                            f"      SIM(seller={s.get('sellerId')}): avail={s_item.get('availability')} "
                            f"price={s_item.get('price')} selling={s_item.get('sellingPrice')} slas={slas[:4]}"
                        )


if __name__ == "__main__":
    main()
