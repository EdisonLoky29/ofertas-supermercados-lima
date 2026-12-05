"""Unified scraper for Falabella-platform stores in Peru (Tottus, Saga Falabella, Sodimac)."""

from __future__ import annotations

import json
import re
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urljoin

from .http_client import DEFAULT_HEADERS, HttpClient
from .models import Deal, StoreResult
from .vtex import compute_discount_pct


@dataclass(frozen=True, slots=True)
class FalabellaStoreConfig:
    """Configuration for a Falabella-ecosystem store in Peru."""

    name: str
    base_url: str
    store_param: str
    url_prefix: str
    store_type: str  # "supermercado" | "tienda"
    official_tokens: tuple[str, ...]
    search_terms: tuple[tuple[str, str], ...]


FALABELLA_STORES: tuple[FalabellaStoreConfig, ...] = (
    FalabellaStoreConfig(
        name="Tottus",
        base_url="https://tottus.falabella.com.pe",
        store_param="tottus",
        url_prefix="/tottus-pe",
        store_type="supermercado",
        official_tokens=("tottus",),
        search_terms=(
            ("Abarrotes", "abarrotes"),
            ("Arroz y Aceite", "arroz"),
            ("Aceites", "aceite"),
            ("Fideos y Pastas", "fideos"),
            ("Lácteos", "leche"),
            ("Yogurt y Quesos", "yogurt"),
            ("Galletas y Snacks", "galletas"),
            ("Navidad y Panetones", "navidad"),
            ("Chocolates y Dulces", "chocolate"),
            ("Café e Infusiones", "cafe"),
            ("Bebidas", "bebidas"),
            ("Cervezas y Vinos", "cerveza"),
            ("Carnes", "pollo"),
            ("Congelados", "hamburguesa"),
            ("Limpieza", "detergente"),
            ("Papel y Hogar", "papel higienico"),
            ("Cuidado Personal", "shampoo"),
            ("Bebés", "panales"),
        ),
    ),
    FalabellaStoreConfig(
        name="Saga Falabella",
        base_url="https://www.falabella.com.pe",
        store_param="falabella",
        url_prefix="/falabella-pe",
        store_type="tienda",
        official_tokens=("falabella", "saga"),
        search_terms=(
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
        ),
    ),
    FalabellaStoreConfig(
        name="Sodimac",
        base_url="https://sodimac.falabella.com.pe",
        store_param="sodimac",
        url_prefix="/sodimac-pe",
        store_type="tienda",
        official_tokens=("sodimac", "maestro"),
        search_terms=(
            ("Herramientas", "taladro"),
            ("Muebles", "escritorio"),
            ("Organización", "organizador"),
            ("Electrohogar", "ventilador"),
            ("Cocina", "cocina"),
            ("Iluminación", "lampara"),
            ("Baño y Cocina", "griferia"),
            ("Limpieza y Jardín", "manguera"),
            ("Construcción", "cemento"),
            ("Pinturas", "pintura"),
            ("Pisos y Cerámicos", "porcelanato"),
            ("Navidad", "navidad"),
        ),
    ),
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
    """Parse Falabella price values such as 'S/ 12.90', ['12.90'], or floats."""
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


def _is_falabella_item_available(item: dict[str, Any]) -> bool:
    """Return False when Falabella/Tottus/Sodimac metadata marks the item out of stock."""
    if (
        item.get("isOutOfStock") is True
        or item.get("inStock") is False
        or item.get("isAvailable") is False
        or item.get("isPurchaseable") is False
        or item.get("available") is False
    ):
        return False
    stock = item.get("stock")
    if isinstance(stock, (int, float)) and stock <= 0:
        return False
    avail = item.get("availability")
    if isinstance(avail, dict) and avail:
        if not any(bool(v) for v in avail.values()):
            return False
    badges = " ".join(str(b).lower() for b in (item.get("multipurposeIcons") or []))
    if "agotado" in badges or "sin stock" in badges:
        return False
    return True


def parse_falabella_results_list(
    results: list[dict[str, Any]],
    category_name: str,
    config: FalabellaStoreConfig,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Convert Falabella-ecosystem results entries into Deal objects."""
    deals: list[Deal] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        if not _is_falabella_item_available(item):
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
        url = urljoin(config.base_url, raw_url) if raw_url else config.base_url
        media_urls = item.get("mediaUrls") or []
        image_url = str(media_urls[0]) if media_urls else ""

        seller_name = str(item.get("sellerName") or config.name)
        seller_low = seller_name.lower()
        is_official = (
            seller_name == ""
            or any(tok in seller_low for tok in config.official_tokens)
        )

        multipurpose = item.get("multipurposeIcons") or []
        badges_text = " ".join(str(b).lower() for b in multipurpose)
        has_pickup = True if ("retira" in badges_text or "recojo" in badges_text) else None
        has_free_del = True if ("envío gratis" in badges_text or "delivery gratis" in badges_text) else None

        deals.append(
            Deal(
                store=config.name,
                store_type=config.store_type,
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
                logistics_note=f"1P {config.name} (verificar recojo/delivery en carrito)"
                if is_official
                else f"Marketplace ({seller_name})",
            )
        )
    return deals


def parse_falabella_next_data(
    html_doc: str,
    category_name: str,
    config: FalabellaStoreConfig,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Extract discounted products from Falabella __NEXT_DATA__ JSON."""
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
    return parse_falabella_results_list(
        results,
        category_name=category_name,
        config=config,
        min_discount_pct=min_discount_pct,
    )


def _fetch_falabella_category(
    client: HttpClient,
    config: FalabellaStoreConfig,
    category_name: str,
    query: str,
    min_discount_pct: float,
    log: Callable[[str], None],
    max_pages: int = 10,
) -> tuple[bool, list[Deal]]:
    """Try Falabella browse JSON API across pages first, then HTML __NEXT_DATA__."""
    browse_url = f"{config.base_url}/s/browse/v1/listing/pe"
    collected: list[Deal] = []
    api_ok = False
    for page in range(1, max_pages + 1):
        resp = client.get(
            browse_url,
            params={"Ntt": query, "page": str(page), "isPLP": "1", "store": config.store_param},
            headers=DEFAULT_HEADERS,
        )
        if resp.status_code != 200:
            break
        try:
            data = resp.json()
            results = ((data.get("data") or {}).get("results")) or data.get("results") or []
            if not isinstance(results, list) or not results:
                break
            api_ok = True
            page_deals = parse_falabella_results_list(
                results,
                category_name=category_name,
                config=config,
                min_discount_pct=min_discount_pct,
            )
            collected.extend(page_deals)
            if not page_deals:
                break
        except ValueError:
            break
    if api_ok:
        return True, collected

    html_url = f"{config.base_url}{config.url_prefix}/search"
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
    return True, parse_falabella_next_data(
        html_resp.text,
        category_name=category_name,
        config=config,
        min_discount_pct=min_discount_pct,
    )


def scrape_falabella_store(
    config: FalabellaStoreConfig,
    min_discount_pct: float = 10.0,
    include_marketplace: bool = False,
    timeout: float = 10.0,
    progress_cb: Callable[[str], None] | None = None,
) -> StoreResult:
    """Scrape discounted deals from a Falabella-ecosystem store in Peru."""
    result = StoreResult(
        store=config.name,
        base_url=config.base_url,
        status="ok",
        store_type=config.store_type,
    )
    deals_by_key: dict[str, Deal] = {}

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(f"[{config.name}] {msg}")

    try:
        log(f"Consultando {len(config.search_terms)} categorías en {config.base_url}...")
        blocked_count = 0

        def _fetch_one(cat_name: str, q: str) -> tuple[bool, list[Deal]]:
            cat_client = HttpClient(timeout=timeout)
            return _fetch_falabella_category(
                cat_client, config, cat_name, q, min_discount_pct, log, max_pages=10
            )

        with ThreadPoolExecutor(max_workers=5) as cat_pool:
            futures = [cat_pool.submit(_fetch_one, cat_name, q) for cat_name, q in config.search_terms]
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
            result.error_message = f"No se pudieron leer categorías de {config.name}."
        log(f"Finalizado: {len(result.deals)} ofertas calificadas ({result.status}).")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        result.status = "error"
        result.error_message = f"Error de red: {exc}"
        log(result.error_message)

    return result
