"""Unified scraper for NGR Peru fast-food chains (Bembos, Popeyes, Chinawok, Papa Johns, Don Belisario)."""

from __future__ import annotations

import html
import json
import re
import urllib.error
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote, urljoin

from .http_client import DEFAULT_HEADERS, HttpClient
from .models import Deal, StoreResult
from .vtex import compute_discount_pct


@dataclass(frozen=True, slots=True)
class NgrStoreConfig:
    """Configuration for a Magento 2 NGR restaurant chain in Peru."""

    name: str
    base_url: str
    promo_paths: tuple[str, ...]


NGR_STORES: tuple[NgrStoreConfig, ...] = (
    NgrStoreConfig(name="Bembos", base_url="https://www.bembos.com.pe", promo_paths=("/menu/promociones",)),
    NgrStoreConfig(name="Popeyes", base_url="https://www.popeyes.com.pe", promo_paths=("/promociones",)),
    NgrStoreConfig(name="Chinawok", base_url="https://www.chinawok.com.pe", promo_paths=("/promociones",)),
    NgrStoreConfig(
        name="Papa Johns",
        base_url="https://www.papajohns.com.pe",
        promo_paths=("/menu/promociones", "/menu/promos-signature"),
    ),
    NgrStoreConfig(name="Don Belisario", base_url="https://www.donbelisario.com.pe", promo_paths=("/menu/promociones",)),
)

_GTM_RE = re.compile(
    r'<script[^>]*id="gtm-plp-product-data"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_CARD_SPLIT_RE = re.compile(
    r'(?=<div[^>]*class="[^"]*product-item-info[^"]*")',
    re.IGNORECASE,
)
_TOCART_SKU_RE = re.compile(
    r'data-product-sku="([^"]+)"',
    re.IGNORECASE,
)
_LINK_RE = re.compile(
    r'<a[^>]*href="([^"]+)"[^>]*class="[^"]*product-item-link[^"]*"[^>]*>(.*?)</a>',
    re.DOTALL | re.IGNORECASE,
)
_PHOTO_LINK_RE = re.compile(
    r'<a[^>]*href="([^"]+)"[^>]*class="[^"]*product-item-photo[^"]*"',
    re.IGNORECASE,
)
_IMG_RE = re.compile(
    r'<img[^>]*class="[^"]*product-image-photo[^"]*"[^>]*?(?:data-src|src)="([^"]+)"',
    re.IGNORECASE,
)


def _extract_card_data(html_doc: str) -> tuple[set[str], dict[str, tuple[str, str]]]:
    """Extract purchasable SKUs (with `tocart-form`) and map sku/title -> (url, image_url)."""
    purchasable_skus: set[str] = set()
    assets: dict[str, tuple[str, str]] = {}

    for block in _CARD_SPLIT_RE.split(html_doc):
        if 'class="product-item-info' not in block and "product-item-info" not in block[:120]:
            continue
        sku_m = _TOCART_SKU_RE.search(block)
        if not sku_m:
            continue

        sku = html.unescape(sku_m.group(1).strip())
        if not sku:
            continue
        purchasable_skus.add(sku)

        link_m = _LINK_RE.search(block)
        photo_m = _PHOTO_LINK_RE.search(block)
        img_m = _IMG_RE.search(block)
        url = ""
        title = ""
        if link_m:
            url = html.unescape(link_m.group(1).strip())
            title = html.unescape(re.sub(r"<[^>]+>", "", link_m.group(2))).strip()
        if not url and photo_m:
            url = html.unescape(photo_m.group(1).strip())
        img_url = html.unescape(img_m.group(1).strip()) if img_m else ""
        if url:
            assets[sku] = (url, img_url)
            if title:
                assets[title.lower()] = (url, img_url)
    return purchasable_skus, assets


def parse_ngr_html(
    html_doc: str,
    config: NgrStoreConfig,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Parse `<script id="gtm-plp-product-data">` JSON and card links from NGR HTML."""
    gtm_match = _GTM_RE.search(html_doc)
    if not gtm_match:
        return []
    try:
        items = json.loads(gtm_match.group(1).strip())
    except ValueError:
        return []
    if not isinstance(items, list):
        return []

    purchasable_skus, card_assets = _extract_card_data(html_doc)
    deals: list[Deal] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        sku = str(item.get("id") or "").strip()
        if not sku or sku not in purchasable_skus:
            continue

        sale_price = float(item.get("price") or 0)
        list_price = float(item.get("price_regular") or 0)
        discount_pct = compute_discount_pct(list_price, sale_price)
        if discount_pct < min_discount_pct:
            continue

        name = str(item.get("name") or "").strip()
        if not name:
            continue

        brand = str(item.get("brand") or config.name).strip()

        cat_label = "Promociones"
        raw_cats = item.get("categories")
        if isinstance(raw_cats, str):
            try:
                cat_list = json.loads(raw_cats)
                if isinstance(cat_list, list) and cat_list:
                    cat_label = str(cat_list[-1]).strip()
            except ValueError:
                pass
        elif isinstance(raw_cats, list) and raw_cats:
            cat_label = str(raw_cats[-1]).strip()

        url, image_url = card_assets.get(sku) or card_assets.get(name.lower(), ("", ""))
        if not url:
            url = urljoin(config.base_url, f"/catalogsearch/result/?q={quote(name)}")

        deals.append(
            Deal(
                store=config.name,
                store_type="restaurante",
                product_id=sku,
                sku_id=sku,
                name=name,
                brand=brand,
                category=cat_label,
                list_price=round(list_price, 2),
                sale_price=round(sale_price, 2),
                discount_pct=discount_pct,
                savings=round(list_price - sale_price, 2),
                url=url,
                image_url=image_url,
                seller_name=config.name,
                is_official_seller=True,
                availability_verified=True,
                is_available=True,
                pickup_available=True,
                fulfillment_type="gratis",
                logistics_note="Recojo en tienda gratis / Delivery según zona",
            )
        )
    return deals


def scrape_ngr_store(
    config: NgrStoreConfig,
    min_discount_pct: float = 10.0,
    timeout: float = 12.0,
    progress_cb: Callable[[str], None] | None = None,
) -> StoreResult:
    """Scrape active promos from an NGR restaurant storefront."""
    result = StoreResult(
        store=config.name,
        base_url=config.base_url,
        status="ok",
        store_type="restaurante",
    )
    deals_by_key: dict[str, Deal] = {}
    headers = {
        **DEFAULT_HEADERS,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(f"[{config.name}] {msg}")

    try:
        log(f"Consultando promociones en {config.base_url}...")
        client = HttpClient(timeout=timeout)
        blocked_count = 0
        for path in config.promo_paths:
            resp = client.get(urljoin(config.base_url, path), headers=headers)
            if resp.status_code in (403, 429):
                blocked_count += 1
                continue
            if resp.status_code != 200:
                continue

            result.categories_scanned += 1
            parsed = parse_ngr_html(resp.text, config=config, min_discount_pct=min_discount_pct)
            result.raw_products_seen += len(parsed)
            for deal in parsed:
                existing = deals_by_key.get(deal.unique_key)
                if existing is None or deal.discount_pct > existing.discount_pct:
                    deals_by_key[deal.unique_key] = deal

        result.deals = sorted(
            deals_by_key.values(),
            key=lambda d: (d.discount_pct, d.savings),
            reverse=True,
        )
        if not result.deals and result.categories_scanned == 0:
            result.status = "blocked" if blocked_count > 0 else "partial"
            result.error_message = f"No se pudieron leer promociones de {config.name}."
        log(f"Finalizado: {len(result.deals)} ofertas calificadas ({result.status}).")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        result.status = "error"
        result.error_message = f"Error de red: {exc}"
        log(result.error_message)

    return result
