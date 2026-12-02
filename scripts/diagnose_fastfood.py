"""Probe Peruvian fast-food chains for open web promos/catalogs without anti-bot blocks."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from supermarket_deals.http_client import DEFAULT_HEADERS, HttpClient  # noqa: E402

TARGETS = [
    ("Bembos", "https://www.bembos.com.pe/promociones"),
    ("Popeyes", "https://www.popeyes.com.pe/promociones"),
    ("Papa Johns", "https://www.papajohns.com.pe/promociones"),
    ("Chinawok", "https://www.chinawok.com.pe/promociones"),
    ("Don Belisario", "https://www.donbelisario.com.pe/promociones"),
    ("KFC", "https://www.kfc.com.pe/promociones"),
    ("Pizza Hut", "https://www.pizzahut.com.pe/promociones"),
    ("Burger King", "https://www.burgerking.pe/promociones"),
    ("Starbucks", "https://www.starbucks.pe/menu"),
]


def main() -> None:
    client = HttpClient(timeout=10.0)
    headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
    for name, url in TARGETS:
        try:
            r = client.get(url, headers=headers)
            title_m = re.search(r"<title>(.*?)</title>", r.text, re.I | re.S)
            title = title_m.group(1).strip()[:50] if title_m else "-"
            markers = [
                m
                for m in ("__NEXT_DATA__", "S/", "precio", "promocion", "cf-chl", "captcha")
                if m.lower() in r.text.lower()
            ]
            print(f"{name:<14} | HTTP {r.status_code} | len={len(r.text):<7} | title={title!r} | markers={markers}")
        except Exception as exc:
            print(f"{name:<14} | ERR {exc}")


if __name__ == "__main__":
    main()
