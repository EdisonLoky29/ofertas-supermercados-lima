"""Inspect NGR Magento 2 gtm-plp-product-data and product card HTML across all 5 chains."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from supermarket_deals.http_client import DEFAULT_HEADERS, HttpClient  # noqa: E402

NGR_URLS = [
    ("Popeyes", "https://www.popeyes.com.pe/promociones"),
    ("Chinawok", "https://www.chinawok.com.pe/promociones"),
    ("Bembos", "https://www.bembos.com.pe/menu/promociones"),
    ("Papa Johns", "https://www.papajohns.com.pe/menu/promos-signature"),
    ("Don Belisario", "https://www.donbelisario.com.pe/menu/promociones"),
]


def main() -> None:
    client = HttpClient(timeout=10.0)
    headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}

    for name, url in NGR_URLS:
        r = client.get(url, headers=headers)
        gtm = re.search(r'<script[^>]*id="gtm-plp-product-data"[^>]*>(.*?)</script>', r.text, re.S)
        cards = len(re.findall(r'class="[^"]*product-item-info[^"]*"', r.text))
        prices = re.findall(r"S/\s*\d+(?:[.,]\d{2})?", r.text)
        print(f"{name:<14} | HTTP {r.status_code} | cards={cards} | prices={len(prices)} | gtm={'YES' if gtm else 'NO'}")
        if name == "Popeyes":
            if gtm:
                print("  GTM sample:", gtm.group(1).strip()[:300])
            m = re.search(r'<li[^>]*class="[^"]*product-item[^"]*"[^>]*>.*?</li>', r.text, re.S)
            if m:
                print("  Card sample:", re.sub(r"\s+", " ", m.group(0))[:450])


if __name__ == "__main__":
    main()
