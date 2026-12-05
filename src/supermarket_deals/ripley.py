"""Scraper for Ripley Peru (simple.ripley.com.pe) deals."""

from __future__ import annotations

import json
import re
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import quote, urljoin

from .http_client import DEFAULT_HEADERS, HttpClient
from .models import Deal, StoreResult
from .vtex import compute_discount_pct

RIPLEY_BASE_URL = "https://simple.ripley.com.pe"
RIPLEY_SEARCH_TERMS: tuple[tuple[str, str], ...] = (
    ("Tecnología", "celular"),
    ("Televisores", "televisor"),
    ("Cómputo", "laptop"),
    ("Audio", "audifonos"),
    ("Electrohogar", "licuadora"),
    ("Cocina Electro", "freidora"),
    ("Moda Hombre", "zapatillas"),
    ("Moda Mujer", "casaca"),
    ("Hogar", "colchon"),
    ("Belleza", "perfume"),
    ("Juguetería", "juguetes"),
    ("Navidad", "navidad"),
)

_STATE_MARKERS = (
    "window.__PRELOADED_STATE__",
    "__PRELOADED_STATE__",
)


class _NextDataParser(HTMLParser):
    """Extract inner text of `<script id="__NEXT_DATA__">`."""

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


def _extract_balanced_json(html_doc: str, marker: str) -> Any | None:
    """Decode the JSON object immediately following `<marker> =` using JSONDecoder.raw_decode."""
    idx = html_doc.find(marker)
    if idx == -1:
        return None
    brace_idx = html_doc.find("{", idx + len(marker))
    if brace_idx == -1:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(html_doc, brace_idx)
        return obj
    except ValueError:
        return None


def _collect_ripley_product_dicts(node: Any, found: list[dict[str, Any]]) -> None:
    """Recursively locate Ripley product dicts (legacy partNumber+prices or findabilityProps)."""
    if isinstance(node, list):
        for elem in node:
            _collect_ripley_product_dicts(elem, found)
    elif isinstance(node, dict):
        has_legacy = ("partNumber" in node or "uniqueID" in node) and isinstance(node.get("prices"), dict)
        has_findability = ("sku" in node or "parentProductID" in node) and (
            "priceNumber" in node or "masterPriceNumber" in node or "oldPrice" in node
        )
        if has_legacy or has_findability:
            found.append(node)
            return
        for val in node.values():
            if isinstance(val, (dict, list)):
                _collect_ripley_product_dicts(val, found)


def _to_float(value: Any) -> float:
    """Parse numeric or 'S/ 1,299.00' price strings safely."""
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return 0.0
    cleaned = re.sub(r"[^\d.,]", "", value).replace(",", "")
    try:
        return float(cleaned) if cleaned else 0.0
    except ValueError:
        return 0.0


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
        if (
            item.get("isOutOfStock") is True
            or item.get("inStock") is False
            or item.get("isAvailable") is False
            or item.get("available") is False
            or str(item.get("status") or "").upper() in ("UNAVAILABLE", "OUT_OF_STOCK")
        ):
            continue
        stock_val = item.get("stock")
        if isinstance(stock_val, (int, float)) and stock_val <= 0:
            continue

        prices = item.get("prices") if isinstance(item.get("prices"), dict) else None
        ripley_card_price = 0.0
        if prices is not None:
            list_price = _to_float(prices.get("listPrice"))
            sale_price = _to_float(
                prices.get("offerPrice")
                or prices.get("cardPrice")
                or prices.get("discountPrice")
            )
            if prices.get("offerPrice") and _to_float(prices["offerPrice"]) > 0:
                sale_price = _to_float(prices["offerPrice"])
        else:
            list_price = _to_float(item.get("masterPriceNumber") or item.get("oldPrice"))
            sale_price = _to_float(item.get("priceNumber") or item.get("price"))
            ripley_card_price = _to_float(item.get("ripleyPriceNumber") or item.get("ripleyPrice"))

        discount_pct = compute_discount_pct(list_price, sale_price)
        if discount_pct < min_discount_pct:
            continue

        sku = str(item.get("sku") or item.get("partNumber") or item.get("parentProductID") or item.get("uniqueID") or "")
        name = str(item.get("name") or "").strip()
        if not name:
            continue

        brand = str(item.get("brand") or "").strip()
        raw_url = str(item.get("url") or item.get("link") or "")
        if not raw_url and item.get("slug"):
            raw_url = f"/{str(item['slug']).lstrip('/')}"
        if not raw_url and sku:
            raw_url = f"/search/{quote(sku)}"
        url = urljoin(RIPLEY_BASE_URL, raw_url) if raw_url else RIPLEY_BASE_URL

        raw_img = str(item.get("primaryImage") or item.get("fullImage") or item.get("thumbnailImage") or "")
        if not raw_img:
            images = item.get("images")
            if isinstance(images, list) and images:
                first_img = images[0]
                raw_img = str(first_img.get("url") if isinstance(first_img, dict) else first_img)
        if raw_img.startswith("//"):
            raw_img = f"https:{raw_img}"

        seller_raw = str(item.get("seller") or item.get("marketplaceName") or item.get("sellerName") or "")
        is_marketplace = bool(item.get("isMarketplaceProduct") or item.get("isMarketplace")) or (
            bool(seller_raw) and "ripley" not in seller_raw.lower()
        )
        seller_name = seller_raw or ("Marketplace" if is_marketplace else "Ripley")
        is_official = not is_marketplace or "ripley" in seller_name.lower()

        badges_all: list[str] = []
        for bkey in ("badgesTop", "badgesMiddle", "badgesBottom"):
            for b in item.get(bkey) or []:
                if isinstance(b, dict):
                    badges_all.append(f"{b.get('tag', '')} {b.get('label', '')}".lower())
        badges_text = " ".join(badges_all)

        has_pickup = item.get("isAvailableForPickup")
        if has_pickup is not None:
            has_pickup = bool(has_pickup)
        elif "retiro" in badges_text or "recojo" in badges_text:
            has_pickup = True

        has_free_del: bool | None = True if ("envio_gratis" in badges_text or "envío gratis" in badges_text) else None

        notes: list[str] = []
        if has_free_del:
            notes.append("Envío gratis")
        if ripley_card_price > 0 and ripley_card_price < sale_price:
            notes.append(f"Con T. Ripley: S/ {ripley_card_price:.2f}")
        if not notes:
            notes.append("1P Ripley (verificar recojo/envío en carrito)" if is_official else f"Marketplace ({seller_name})")

        deals.append(
            Deal(
                store="Ripley",
                store_type="tienda",
                product_id=sku,
                sku_id=sku,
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
                free_delivery=has_free_del,
                logistics_note=" | ".join(notes),
            )
        )
    return deals


def parse_ripley_html(
    html_doc: str,
    category_name: str,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Extract products from __PRELOADED_STATE__ or __NEXT_DATA__ in Ripley search HTML."""
    state: Any | None = None
    for marker in _STATE_MARKERS:
        state = _extract_balanced_json(html_doc, marker)
        if state is not None:
            break

    if state is None:
        parser = _NextDataParser()
        parser.feed(html_doc)
        raw_next = "".join(parser.chunks).strip()
        if raw_next:
            try:
                state = json.loads(raw_next)
            except ValueError:
                state = None

    if state is None:
        return []

    found: list[dict[str, Any]] = []
    _collect_ripley_product_dicts(state, found)
    return parse_ripley_products_list(
        found, category_name=category_name, min_discount_pct=min_discount_pct
    )


def _fetch_ripley_category(
    client: HttpClient,
    category_name: str,
    query: str,
    min_discount_pct: float,
    log: Callable[[str], None],
) -> tuple[bool, list[Deal]]:
    """Query Ripley API v2 products across pages first, falling back to search HTML."""
    api_url = f"{RIPLEY_BASE_URL}/api/v2/products"
    api_collected: list[Deal] = []
    api_ok = False
    for page in range(1, 9):
        resp = client.get(
            api_url,
            params={"q": query, "page": str(page), "sort": "discount_desc"},
            headers=DEFAULT_HEADERS,
        )
        if resp.status_code != 200:
            break
        try:
            payload = resp.json()
            found: list[dict[str, Any]] = []
            _collect_ripley_product_dicts(payload, found)
            if not found:
                break
            api_ok = True
            parsed = parse_ripley_products_list(
                found, category_name=category_name, min_discount_pct=min_discount_pct
            )
            api_collected.extend(parsed)
            if not parsed:
                break
        except ValueError:
            break
    if api_ok:
        return True, api_collected

    html_url = f"{RIPLEY_BASE_URL}/search/{quote(query)}"
    html_headers = {
        **DEFAULT_HEADERS,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    collected: list[Deal] = []
    for page in range(1, 6):
        html_resp = client.get(
            html_url,
            params={"sort": "discount_desc", "page": str(page)},
            headers=html_headers,
        )
        if html_resp.status_code in (403, 429):
            if page == 1:
                log(f"{category_name}: HTTP {html_resp.status_code} (protección anti-bot)")
                return False, []
            break
        if html_resp.status_code != 200:
            if page == 1:
                log(f"{category_name}: HTTP {html_resp.status_code}")
                return False, []
            break

        parsed = parse_ripley_html(
            html_resp.text, category_name=category_name, min_discount_pct=min_discount_pct
        )
        if page == 1 and not parsed and not re.search(r"__PRELOADED_STATE__|__NEXT_DATA__", html_resp.text):
            log(f"{category_name}: HTML sin estado embebido (posible renderizado JS o desafío bot).")
        if not parsed:
            break
        collected.extend(parsed)
    return True, collected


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
        blocked_count = 0

        def _fetch_one(cat_name: str, q: str) -> tuple[bool, list[Deal]]:
            cat_client = HttpClient(timeout=timeout)
            return _fetch_ripley_category(cat_client, cat_name, q, min_discount_pct, log)

        with ThreadPoolExecutor(max_workers=4) as cat_pool:
            futures = [cat_pool.submit(_fetch_one, cat_name, q) for cat_name, q in RIPLEY_SEARCH_TERMS]
            for fut in as_completed(futures):
                ok, parsed = fut.result()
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
        elif not result.deals:
            result.status = "partial"
            result.error_message = "Ripley devolvió HTML sin productos extraíbles (renderizado cliente / protección)."
        log(f"Finalizado: {len(result.deals)} ofertas calificadas ({result.status}).")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        result.status = "error"
        result.error_message = f"Error de red: {exc}"
        log(result.error_message)

    return result
