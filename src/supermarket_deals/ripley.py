"""Scraper for Ripley Peru (simple.ripley.com.pe) deals."""

from __future__ import annotations

import json
import re
import urllib.error
from typing import Any, Callable
from urllib.parse import quote, urljoin

from .http_client import DEFAULT_HEADERS, HttpClient
from .models import Deal, StoreResult
from .vtex import compute_discount_pct

RIPLEY_BASE_URL = "https://simple.ripley.com.pe"
RIPLEY_SEARCH_TERMS: tuple[tuple[str, str], ...] = (
    ("Tecnología", "celular"),
    ("Electrohogar", "licuadora"),
    ("Moda Hombre", "zapatillas"),
    ("Moda Mujer", "casaca"),
    ("Hogar", "colchon"),
    ("Belleza", "perfume"),
)

_PRELOADED_RE = re.compile(
    r"window\.__PRELOADED_STATE__\s*=\s*(\{.*?\})\s*(?:;|</script>)",
    re.DOTALL,
)


def parse_ripley_products_list(
    products: list[dict[str, Any]],
    category_name: str,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Convert Ripley catalog/search product objects into Deal instances."""
    deals: list[Deal] = []
    for item in products:
        if not isinstance(item, dict):
            continue
        if item.get("isOutOfStock") is True:
            continue

        prices = item.get("prices") or {}
        list_price = float(prices.get("listPrice") or 0)
        sale_price = float(
            prices.get("offerPrice")
            or prices.get("cardPrice")
            or prices.get("discountPrice")
            or 0
        )
        # Prefer unconditional offerPrice over Ripley-card-only price when available
        if prices.get("offerPrice") and float(prices["offerPrice"]) > 0:
            sale_price = float(prices["offerPrice"])

        discount_pct = compute_discount_pct(list_price, sale_price)
        if discount_pct < min_discount_pct:
            continue

        part_number = str(item.get("partNumber") or item.get("uniqueID") or "")
        name = str(item.get("name") or "").strip()
        if not name:
            continue

        brand = str(item.get("brand") or "").strip()
        raw_url = str(item.get("url") or "")
        url = urljoin(RIPLEY_BASE_URL, raw_url) if raw_url else RIPLEY_BASE_URL
        raw_img = str(item.get("fullImage") or item.get("thumbnailImage") or "")
        if raw_img.startswith("//"):
            raw_img = f"https:{raw_img}"

        is_marketplace = bool(item.get("isMarketplaceProduct"))
        seller_name = str(item.get("marketplaceName") or ("Marketplace" if is_marketplace else "Ripley"))
        is_official = not is_marketplace or "ripley" in seller_name.lower()

        has_pickup = item.get("isAvailableForPickup")
        if has_pickup is not None:
            has_pickup = bool(has_pickup)

        deals.append(
            Deal(
                store="Ripley",
                store_type="tienda",
                product_id=part_number,
                sku_id=part_number,
                name=name,
                brand=brand,
                category=category_name,
                list_price=round(list_price, 2),
                sale_price=round(sale_price, 2),
                discount_pct=discount_pct,
                savings=round(list_price - sale_price, 2),
                url=url,
                image_url=raw_img,
                seller_name=seller_name,
                is_official_seller=is_official,
                pickup_available=has_pickup,
                logistics_note="1P Ripley (verificar recojo en tienda en carrito)"
                if is_official
                else f"Marketplace ({seller_name})",
            )
        )
    return deals


def parse_ripley_html(
    html_doc: str,
    category_name: str,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Extract products from window.__PRELOADED_STATE__ in Ripley search HTML."""
    match = _PRELOADED_RE.search(html_doc)
    if not match:
        return []
    try:
        state = json.loads(match.group(1))
    except ValueError:
        return []

    products = (
        (state.get("products") or {}).get("items")
        or state.get("products")
        or []
    )
    if not isinstance(products, list):
        return []
    return parse_ripley_products_list(
        products, category_name=category_name, min_discount_pct=min_discount_pct
    )


def _fetch_ripley_category(
    client: HttpClient,
    category_name: str,
    query: str,
    min_discount_pct: float,
    log: Callable[[str], None],
) -> tuple[bool, list[Deal]]:
    """Query Ripley API v2 products first, falling back to search HTML."""
    api_url = f"{RIPLEY_BASE_URL}/api/v2/products"
    resp = client.get(
        api_url,
        params={"q": query, "page": "1", "sort": "discount_desc"},
        headers=DEFAULT_HEADERS,
    )
    if resp.status_code == 200:
        try:
            payload = resp.json()
            products = payload.get("products") if isinstance(payload, dict) else payload
            if isinstance(products, list) and products:
                return True, parse_ripley_products_list(
                    products, category_name=category_name, min_discount_pct=min_discount_pct
                )
        except ValueError:
            pass

    html_url = f"{RIPLEY_BASE_URL}/search/{quote(query)}"
    html_headers = {
        **DEFAULT_HEADERS,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    html_resp = client.get(html_url, params={"sort": "discount_desc"}, headers=html_headers)
    if html_resp.status_code in (403, 429):
        log(f"{category_name}: HTTP {html_resp.status_code} (protección anti-bot)")
        return False, []
    if html_resp.status_code != 200:
        log(f"{category_name}: HTTP {html_resp.status_code}")
        return False, []
    return True, parse_ripley_html(
        html_resp.text, category_name=category_name, min_discount_pct=min_discount_pct
    )


def scrape_ripley(
    min_discount_pct: float = 10.0,
    include_marketplace: bool = False,
    timeout: float = 10.0,
    progress_cb: Callable[[str], None] | None = None,
) -> StoreResult:
    """Scrape discounted deals from Ripley Peru."""
    result = StoreResult(
        store="Ripley",
        base_url=RIPLEY_BASE_URL,
        status="ok",
        store_type="tienda",
    )
    deals_by_key: dict[str, Deal] = {}

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(f"[Ripley] {msg}")

    try:
        log(f"Consultando {len(RIPLEY_SEARCH_TERMS)} categorías en simple.ripley.com.pe...")
        client = HttpClient(timeout=timeout)
        blocked_count = 0
        for category_name, query in RIPLEY_SEARCH_TERMS:
            ok, parsed = _fetch_ripley_category(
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
            result.error_message = "Ripley bloqueó la consulta directa o no devolvió catálogo."
        log(f"Finalizado: {len(result.deals)} ofertas calificadas ({result.status}).")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        result.status = "error"
        result.error_message = f"Error de red: {exc}"
        log(result.error_message)

    return result
