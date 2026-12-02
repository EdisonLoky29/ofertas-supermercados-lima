"""Print full keys/values of one Ripley findabilityProps product."""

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


def main() -> None:
    client = HttpClient(timeout=12.0)
    html_headers = {**DEFAULT_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
    r = client.get("https://simple.ripley.com.pe/search/celular?sort=discount_desc", headers=html_headers)
    p = _ND()
    p.feed(r.text)
    data = json.loads("".join(p.chunks))
    prods = data["props"]["pageProps"]["findabilityProps"]["data"]["products"]
    print("Count:", len(prods))
    for i, item in enumerate(prods[:2]):
        print(f"\n--- Product {i} ---")
        for k in sorted(item.keys()):
            v = item[k]
            s = repr(v)
            if len(s) > 120:
                s = s[:120] + "..."
            print(f"  {k}: {s}")


if __name__ == "__main__":
    main()
