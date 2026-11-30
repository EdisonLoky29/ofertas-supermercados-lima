"""Scraper for Tottus Peru (Falabella platform) deals using Python stdlib."""

from __future__ import annotations

import json
import re
import urllib.error
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urljoin

from .http_client import DEFAULT_HEADERS, HttpClient
from .models import Deal, StoreResult
from .vtex import compute_discount_pct

TOTTUS_BASE_URL = "https://tottus.falabella.com.pe"
TOTTUS_SEARCH_TERMS: tuple[tuple[str, str], ...] = (
    ("Abarrotes", "abarrotes"),
    ("Lácteos", "leche"),
    ("Bebidas", "bebidas"),
    ("Carnes", "pollo"),
    ("Limpieza", "detergente"),
    ("Cuidado Personal", "shampoo"),
)


class _NextDataParser(HTMLParser):
    """Extract inner text of `<script id="__NEXT_DATA__">` without external deps."""

    def __init__(self) -> None:
        super().__init__()
        self._capture = False
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self._capture = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._capture:
            self._capture = False

    def handle_data(self, data: str) -> None:
        if self._capture:
            self.chunks.append(data)


def _clean_price(value: Any) -> float:
    """Parse Falabella/Tottus price values such as 'S/ 12.90', ['12.90'], or floats."""
    if isinstance(value, list):
        value = value[0] if value else 0
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return 0.0
    digits = re.sub(r"[^\d.,]", "", value).replace(",", "")
    try:
        return float(digits) if digits else 0.0
    except ValueError:
        return 0.0


def _extract_price_from_list(prices: list[dict[str, Any]], target_types: tuple[str, ...]) -> float:
    """Find matching price entry from a Falabella product prices list."""
    for entry in prices:
        ptype = str(entry.get("type") or "").lower()
        if any(t in ptype for t in target_types):
            parsed = _clean_price(entry.get("price"))
            if parsed > 0:
                return parsed
    return 0.0


def parse_tottus_results_list(
    results: list[dict[str, Any]],
    category_name: str,
    min_discount_pct: float = 30.0,
) -> list[Deal]:
    """Convert Falabella/Tottus results entries into Deal objects."""
    deals: list[Deal] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        prices = item.get("prices") or []
        sale_price = _extract_price_from_list(prices, ("eventprice", "internetprice", "offerprice"))
        if sale_price <= 0 and prices:
            sale_price = _clean_price(prices[0].get("price"))
        list_price = _extract_price_from_list(prices, ("normalprice", "listprice"))

        discount_pct = compute_discount_pct(list_price, sale_price)
        if discount_pct < min_discount_pct:
            continue

        product_id = str(item.get("productId") or item.get("skuId") or "")
        sku_id = str(item.get("skuId") or product_id)
        name = str(item.get("displayName") or item.get("title") or "").strip()
        if not name:
            continue

        brand = str(item.get("brand") or "").strip()
        raw_url = str(item.get("url") or "")
        url = urljoin(TOTTUS_BASE_URL, raw_url) if raw_url else TOTTUS_BASE_URL
        media_urls = item.get("mediaUrls") or []
        image_url = str(media_urls[0]) if media_urls else ""

        seller_name = str(item.get("sellerName") or "Tottus")
        is_official = "tottus" in seller_name.lower() or seller_name == ""

        multipurpose = item.get("multipurposeIcons") or []
        badges_text = " ".join(str(b).lower() for b in multipurpose)
        has_pickup = True if ("retira" in badges_text or "recojo" in badges_text) else None
        has_free_del = True if ("envío gratis" in badges_text or "delivery gratis" in badges_text) else None

        deals.append(
            Deal(
                store="Tottus",
                product_id=product_id,
                sku_id=sku_id,
                name=name,
                brand=brand,
                category=category_name,
                list_price=round(list_price, 2),
                sale_price=round(sale_price, 2),
                discount_pct=discount_pct,
                savings=round(list_price - sale_price, 2),
                url=url,
                image_url=image_url,
                seller_name=seller_name,
                is_official_seller=is_official,
                pickup_available=has_pickup,
                free_delivery=has_free_del,
                logistics_note="1P Tottus (verificar recojo/delivery en carrito)"
                if is_official
                else f"Marketplace ({seller_name})",
            )
        )
    return deals


def parse_tottus_next_data(
    html_doc: str,
    category_name: str,
    min_discount_pct: float = 30.0,
) -> list[Deal]:
    """Extract discounted products from Tottus/Falabella __NEXT_DATA__ JSON."""
    parser = _NextDataParser()
    parser.feed(html_doc)
    raw_json = "".join(parser.chunks).strip()
    if not raw_json:
        return []

    try:
        payload = json.loads(raw_json)
    except ValueError:
        return []

    page_props = (payload.get("props") or {}).get("pageProps") or {}
    results = page_props.get("results") or []
    if not isinstance(results, list):
        return []
    return parse_tottus_results_list(
        results, category_name=category_name, min_discount_pct=min_discount_pct
    )


def _fetch_tottus_category(
    client: HttpClient,
    category_name: str,
    query: str,
    min_discount_pct: float,
    log: Callable[[str], None],
) -> tuple[bool, list[Deal]]:
    """Try Falabella browse JSON API first, then HTML __NEXT_DATA__ on tottus.falabella.com.pe."""
    browse_url = f"{TOTTUS_BASE_URL}/s/browse/v1/listing/pe"
    resp = client.get(
        browse_url,
        params={"Ntt": query, "page": "1", "isPLP": "1", "store": "tottus"},
        headers=DEFAULT_HEADERS,
    )
    if resp.status_code == 200:
        try:
            data = resp.json()
            results = ((data.get("data") or {}).get("results")) or data.get("results") or []
            if isinstance(results, list) and results:
                return True, parse_tottus_results_list(
                    results, category_name=category_name, min_discount_pct=min_discount_pct
                )
        except ValueError:
            pass

    html_url = f"{TOTTUS_BASE_URL}/tottus-pe/search"
    html_headers = {
        **DEFAULT_HEADERS,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    html_resp = client.get(html_url, params={"Ntt": query}, headers=html_headers)
    if html_resp.status_code in (403, 429):
        log(f"{category_name}: HTTP {html_resp.status_code} (protección anti-bot)")
        return False, []
    if html_resp.status_code != 200:
        log(f"{category_name}: HTTP {html_resp.status_code}")
        return False, []
    return True, parse_tottus_next_data(
        html_resp.text, category_name=category_name, min_discount_pct=min_discount_pct
    )


def scrape_tottus(
    min_discount_pct: float = 30.0,
    include_marketplace: bool = False,
    timeout: float = 10.0,
    progress_cb: Callable[[str], None] | None = None,
) -> StoreResult:
    """Scrape discounted deals from Tottus Peru search/category endpoints."""
    result = StoreResult(store="Tottus", base_url=TOTTUS_BASE_URL, status="ok")
    deals_by_key: dict[str, Deal] = {}

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(f"[Tottus] {msg}")

    try:
        log(f"Consultando {len(TOTTUS_SEARCH_TERMS)} categorías en tottus.falabella.com.pe...")
        client = HttpClient(timeout=timeout)
        blocked_count = 0
        for category_name, query in TOTTUS_SEARCH_TERMS:
            ok, parsed = _fetch_tottus_category(
                client, category_name, query, min_discount_pct, log
            )
            if not ok:
                blocked_count += 1
                continue

            result.categories_scanned += 1
            result.raw_products_seen += len(parsed)
            for deal in parsed:
                if not include_marketplace and not deal.is_official_seller:
                    continue
                existing = deals_by_key.get(deal.unique_key)
                if existing is None or deal.discount_pct > existing.discount_pct:
                    deals_by_key[deal.unique_key] = deal

        result.deals = sorted(
            (d for d in deals_by_key.values() if d.qualifies_fulfillment),
            key=lambda d: (d.discount_pct, d.savings),
            reverse=True,
        )
        if not result.deals and result.categories_scanned == 0:
            result.status = "blocked" if blocked_count > 0 else "partial"
            result.error_message = "No se pudieron leer categorías de Tottus."
        log(f"Finalizado: {len(result.deals)} ofertas calificadas ({result.status}).")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        result.status = "error"
        result.error_message = f"Error de red: {exc}"
        log(result.error_message)

    return result
