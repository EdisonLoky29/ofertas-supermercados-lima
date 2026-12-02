"""Compare NGR gtm-plp-product-data discounted items vs rendered cards & tocart-form SKUs."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from supermarket_deals.http_client import DEFAULT_HEADERS, HttpClient  # noqa: E402

NGR_URLS = [
    ("Popeyes", "https://www.popeyes.com.pe/promociones"),
    ("Chinawok", "https://www.chinawok.com.pe/promociones"),
    ("Bembos", "https://www.bembos.com.pe/menu/promociones"),
    ("Papa Johns", "https://www.papajohns.com.pe/menu/promociones"),
    ("Don Belisario", "https://www.donbelisario.com.pe/menu/promociones"),
]


def main() -> None:
    client = HttpClient(timeout=20.0)
    headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}

    for name, url in NGR_URLS:
        try:
            r = client.get(url, headers=headers)
        except Exception as exc:
            print(f"\n=== {name} ERROR: {exc} ===")
            continue

        html_doc = r.text
        gtm_m = re.search(r'<script[^>]*id="gtm-plp-product-data"[^>]*>(.*?)</script>', html_doc, re.S)
        items = json.loads(gtm_m.group(1).strip()) if gtm_m else []

        tocart_skus = set(re.findall(r'data-product-sku="([^"]+)"', html_doc))
        rendered_links = set(
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m)).strip().lower()
            for m in re.findall(r'class="[^"]*product-item-link[^"]*"[^>]*>(.*?)</a>', html_doc, re.S)
        )

        discounted = [
            it
            for it in items
            if float(it.get("price_regular") or 0) > float(it.get("price") or 0) > 0
            and ((float(it["price_regular"]) - float(it["price"])) / float(it["price_regular"]) * 100.0) >= 10.0
        ]

        in_tocart = [it for it in discounted if str(it.get("id")) in tocart_skus]
        not_in_tocart = [it for it in discounted if str(it.get("id")) not in tocart_skus]

        print(
            f"\n=== {name} | gtm={len(items)} | discounted>=10%={len(discounted)} "
            f"| in_tocart={len(in_tocart)} | NOT_in_tocart={len(not_in_tocart)} ==="
        )
        for it in in_tocart[:5]:
            print(f"  [OK tocart] {it.get('id')} | {it.get('name')} | S/{it.get('price')} (reg S/{it.get('price_regular')})")
        for it in not_in_tocart[:8]:
            in_links = str(it.get("name") or "").strip().lower() in rendered_links
            print(f"  [NO tocart | in_card_links={in_links}] {it.get('id')} | {it.get('name')} | S/{it.get('price')} (reg S/{it.get('price_regular')})")


if __name__ == "__main__":
    main()
