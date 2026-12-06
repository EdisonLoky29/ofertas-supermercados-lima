"""VTEX catalog and checkout simulation scraper for Peruvian supermarkets."""

from __future__ import annotations

import base64
import json
import unicodedata
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urljoin

from .http_client import DEFAULT_HEADERS, HttpClient
from .models import Deal, StoreResult


@dataclass(frozen=True, slots=True)
class VtexStoreConfig:
    """Configuration for a VTEX-powered supermarket or department store."""

    name: str
    base_url: str
    store_type: str = "supermercado"  # "supermercado" | "tienda"
    official_seller_ids: tuple[str, ...] = ("1",)
    default_postal_code: str = "15001"  # Lima Metropolitana
    enabled_by_default: bool = True


VTEX_STORES: tuple[VtexStoreConfig, ...] = (
    VtexStoreConfig(name="Metro", base_url="https://www.metro.pe", store_type="supermercado"),
    VtexStoreConfig(name="Wong", base_url="https://www.wong.pe", store_type="supermercado"),
    VtexStoreConfig(name="Plaza Vea", base_url="https://www.plazavea.com.pe", store_type="supermercado"),
    VtexStoreConfig(name="Vivanda", base_url="https://www.vivanda.com.pe", store_type="supermercado", enabled_by_default=False),
    VtexStoreConfig(name="Makro", base_url="https://www.makro.plazavea.com.pe", store_type="supermercado"),
    VtexStoreConfig(name="Flora & Fauna", base_url="https://www.florayfauna.pe", store_type="supermercado", enabled_by_default=False),
    VtexStoreConfig(name="Vega", base_url="https://www.vega.pe", store_type="supermercado"),
    VtexStoreConfig(name="Oechsle", base_url="https://www.oechsle.pe", store_type="tienda"),
    VtexStoreConfig(
        name="Promart",
        base_url="https://www.promart.pe",
        store_type="tienda",
        official_seller_ids=("1", "oechsle"),
    ),
    VtexStoreConfig(name="Cassinelli", base_url="https://www.cassinelli.com", store_type="tienda"),
)

POSTAL_COORDINATES: dict[str, list[float]] = {
    "07001": [-77.1181, -12.0566],  # Callao
    "15001": [-77.0428, -12.0464],  # Lima Centro
    "15023": [-76.9912, -12.1416],  # Santiago de Surco
    "15024": [-76.9422, -12.0789],  # La Molina
    "15036": [-77.0365, -12.0972],  # San Isidro
    "15037": [-76.9994, -12.0975],  # San Borja
    "15047": [-77.0228, -12.1391],  # Barranco
    "15063": [-77.0156, -12.1558],  # Chorrillos
    "15072": [-77.0497, -12.0736],  # Jesús María
    "15073": [-77.0358, -12.0833],  # Lince
    "15074": [-77.0282, -12.1111],  # Miraflores
    "15084": [-77.0695, -12.0894],  # Magdalena del Mar
    "15086": [-77.0628, -12.0772],  # Pueblo Libre
    "15088": [-77.0822, -12.0772],  # San Miguel
    "15103": [-77.0815, -12.0042],  # San Martín de Porres / Angélica Gamarra
    "15301": [-77.0715, -11.9910],  # Los Olivos
    "15311": [-77.0542, -11.9911],  # Independencia
}


def compute_discount_pct(list_price: float, sale_price: float) -> float:
    """Return rounded discount percentage when list_price exceeds sale_price."""
    if list_price <= 0 or sale_price <= 0 or sale_price >= list_price:
        return 0.0
    return round(((list_price - sale_price) / list_price) * 100.0, 2)


def _is_offer_expired(offer: dict[str, Any], now_utc: datetime | None = None) -> bool:
    """Return True if VTEX PriceValidUntil timestamp is in the past."""
    raw_valid_until = str(offer.get("PriceValidUntil") or "").strip()
    if not raw_valid_until:
        return False
    normalized = raw_valid_until.replace("Z", "+00:00")
    try:
        valid_until = datetime.fromisoformat(normalized)
    except ValueError:
        return False
    if valid_until.tzinfo is None:
        valid_until = valid_until.replace(tzinfo=timezone.utc)
    ref = now_utc or datetime.now(timezone.utc)
    return valid_until < ref


def _is_official_seller(
    seller: dict[str, Any],
    store: VtexStoreConfig,
    allowed_ids: tuple[str, ...],
) -> bool:
    """Return True if seller belongs to the supermarket (1P) rather than 3P marketplace."""
    seller_id = str(seller.get("sellerId") or "")
    if seller_id in allowed_ids:
        return True
    seller_name = str(seller.get("sellerName") or "").lower().replace(" ", "")
    store_token = store.name.lower().replace(" ", "")
    return bool(seller_name and store_token in seller_name)


def _select_best_seller(
    sellers: list[dict[str, Any]],
    official_ids: tuple[str, ...],
    regional_ids: tuple[str, ...] = (),
    now_utc: datetime | None = None,
    min_stock: int = 4,
    store: VtexStoreConfig | None = None,
) -> dict[str, Any] | None:
    """Pick an in-stock, non-expired seller, preferring regional and official sellers."""
    in_stock: list[dict[str, Any]] = []
    for seller in sellers:
        offer = seller.get("commertialOffer") or {}
        if offer.get("IsAvailable") is False:
            continue
        qty = offer.get("AvailableQuantity") or 0
        price = float(offer.get("Price") or 0)
        if qty >= min_stock and price > 0 and not _is_offer_expired(offer, now_utc=now_utc):
            in_stock.append(seller)
    if not in_stock:
        return None

    in_stock.sort(
        key=lambda s: (
            str(s.get("sellerId", "")) in regional_ids,
            _is_official_seller(s, store, official_ids)
            if store is not None
            else str(s.get("sellerId", "")) in official_ids,
            bool(s.get("sellerDefault")),
        ),
        reverse=True,
    )
    return in_stock[0]


def _normalize_url(base_url: str, raw_link: str) -> str:
    """Convert relative or protocol-relative VTEX links into absolute URLs."""
    if not raw_link:
        return base_url
    if raw_link.startswith("//"):
        return f"https:{raw_link}"
    return urljoin(base_url.rstrip("/") + "/", raw_link)


def regional_tuple_for_item(regional_seller_ids: tuple[str, ...]) -> tuple[str, ...]:
    """Return regional seller IDs tuple cleanly."""
    return regional_seller_ids


def parse_vtex_product(
    raw: dict[str, Any],
    store: VtexStoreConfig,
    min_discount_pct: float = 10.0,
    official_seller_ids: tuple[str, ...] | None = None,
    regional_seller_ids: tuple[str, ...] = (),
    now_utc: datetime | None = None,
    min_stock: int = 4,
) -> Deal | None:
    """Extract the highest-discount in-stock, non-expired SKU from a VTEX product payload."""
    items = raw.get("items") or []
    if not items:
        return None

    allowed_ids = official_seller_ids or store.official_seller_ids
    categories = raw.get("categories") or []
    category_label = categories[0].strip("/").split("/")[0] if categories else "General"
    product_id = str(raw.get("productId") or "")
    product_name = str(raw.get("productName") or "").strip()
    brand = str(raw.get("brand") or "").strip()
    product_url = _normalize_url(store.base_url, str(raw.get("link") or ""))

    best_deal: Deal | None = None
    for item in items:
        seller = _select_best_seller(
            item.get("sellers") or [],
            allowed_ids,
            regional_ids=regional_tuple_for_item(regional_seller_ids),
            now_utc=now_utc,
            min_stock=min_stock,
            store=store,
        )
        if not seller:
            continue

        offer = seller.get("commertialOffer") or {}
        sale_price = float(offer.get("Price") or 0)
        list_price = float(offer.get("ListPrice") or 0)
        qty = int(offer.get("AvailableQuantity") or 0)
        discount_pct = compute_discount_pct(list_price, sale_price)
        if discount_pct < min_discount_pct:
            continue

        seller_id = str(seller.get("sellerId") or "")
        seller_name = str(seller.get("sellerName") or store.name)
        is_official = _is_official_seller(seller, store, allowed_ids)
        images = item.get("images") or []
        image_url = str(images[0].get("imageUrl") or "") if images else ""
        sku_name = str(item.get("name") or "").strip()
        display_name = product_name or sku_name
        raw_mult = item.get("unitMultiplier")
        unit_mult = float(raw_mult) if raw_mult is not None and float(raw_mult) > 0 else 1.0

        candidate = Deal(
            store=store.name,
            store_type=store.store_type,
            product_id=product_id,
            sku_id=str(item.get("itemId") or ""),
            name=display_name,
            brand=brand,
            category=category_label,
            list_price=round(list_price, 2),
            sale_price=round(sale_price, 2),
            discount_pct=discount_pct,
            savings=round(list_price - sale_price, 2),
            url=product_url,
            image_url=image_url,
            seller_name=seller_name,
            is_official_seller=is_official,
            unit_multiplier=unit_mult,
            stock=qty,
            logistics_note="Pendiente verificar stock/recojo" if is_official else f"Marketplace ({seller_name})",
        )
        if best_deal is None or candidate.discount_pct > best_deal.discount_pct:
            best_deal = candidate

    return best_deal


def parse_simulation_result(
    payload: dict[str, Any],
    fallback_list_price: float = 0.0,
    unit_multiplier: float = 1.0,
) -> dict[str, Any]:
    """Parse VTEX checkout simulation for live availability, price, and SLAs."""
    sim_items = payload.get("items") or []
    if not sim_items:
        return {
            "is_available": False,
            "pickup_available": False,
            "free_delivery": False,
            "sale_price": None,
            "list_price": None,
            "logistics_note": "Sin información de stock",
        }

    first_item = sim_items[0]
    availability = str(first_item.get("availability") or "").lower()
    raw_qty = first_item.get("quantity")
    has_qty = raw_qty is None or float(raw_qty) > 0
    is_available = availability == "available" and has_qty

    raw_mult = first_item.get("unitMultiplier")
    mult = (
        float(raw_mult)
        if raw_mult is not None and float(raw_mult) > 0
        else (unit_multiplier if unit_multiplier > 0 else 1.0)
    )

    raw_selling = first_item.get("sellingPrice")
    raw_price = first_item.get("price")
    cents_sale = raw_selling if (raw_selling is not None and float(raw_selling) > 0) else raw_price
    # VTEX returns simulation prices scaled by unitMultiplier (e.g. 0.1 kg), whereas catalog ListPrice is per 1 unit/kg.
    sale_price = (
        round((float(cents_sale) / 100.0) / mult, 2)
        if (cents_sale is not None and float(cents_sale) > 0)
        else None
    )
    if sale_price is None or sale_price <= 0:
        is_available = False

    raw_list = first_item.get("listPrice")
    if raw_list is not None and float(raw_list) > 0:
        unscaled_list = round(float(raw_list) / 100.0, 2)
        if mult < 1.0 and fallback_list_price > 0 and unscaled_list < fallback_list_price * 0.5:
            list_price = round(unscaled_list / mult, 2)
        else:
            list_price = unscaled_list
    else:
        list_price = fallback_list_price if fallback_list_price > 0 else None

    logistics_info = payload.get("logisticsInfo") or []
    pickup_available = False
    has_any_pickup_sla = False
    min_pickup_cost: float | None = None
    free_delivery = False
    has_delivery_sla = False
    min_delivery_cost: float | None = None
    pickup_label = ""

    for info in logistics_info:
        for sla in info.get("slas") or []:
            channel = str(sla.get("deliveryChannel") or "").lower()
            price_cents = sla.get("price")
            price_soles = (float(price_cents) / 100.0) if price_cents is not None else None
            if channel == "pickup-in-point":
                has_any_pickup_sla = True
                if price_soles is None or price_soles == 0.0:
                    pickup_available = True
                if price_soles is not None and (min_pickup_cost is None or price_soles < min_pickup_cost):
                    min_pickup_cost = price_soles
                store_info = sla.get("pickupStoreInfo") or {}
                friendly = str(store_info.get("friendlyName") or "").strip()
                if friendly and not pickup_label:
                    pickup_label = friendly
            elif channel == "delivery":
                has_delivery_sla = True
                if price_soles is not None:
                    if min_delivery_cost is None or price_soles < min_delivery_cost:
                        min_delivery_cost = price_soles
                    if price_soles == 0.0:
                        free_delivery = True

    if not is_available or (not has_any_pickup_sla and not has_delivery_sla):
        return {
            "is_available": False,
            "pickup_available": False,
            "free_delivery": False,
            "sale_price": sale_price,
            "list_price": list_price,
            "logistics_note": "Sin stock o sin cobertura en la zona",
        }

    notes: list[str] = []
    if pickup_available:
        notes.append(f"Recojo ({pickup_label})" if pickup_label else "Recojo en tienda")
    elif has_any_pickup_sla and min_pickup_cost is not None:
        notes.append(f"Recojo/Locker desde S/ {min_pickup_cost:.2f}")
    if free_delivery:
        notes.append("Delivery gratis")
    elif has_delivery_sla and min_delivery_cost is not None:
        notes.append(f"Delivery desde S/ {min_delivery_cost:.2f}")

    return {
        "is_available": True,
        "pickup_available": pickup_available,
        "free_delivery": free_delivery if has_delivery_sla else False,
        "sale_price": sale_price,
        "list_price": list_price,
        "logistics_note": " | ".join(notes),
    }


def parse_simulation_logistics(payload: dict[str, Any]) -> tuple[bool | None, bool | None, str]:
    """Backwards-compatible wrapper returning (pickup, free_delivery, logistics_note)."""
    parsed = parse_simulation_result(payload)
    if not parsed["is_available"]:
        return False, False, parsed["logistics_note"]
    return parsed["pickup_available"], parsed["free_delivery"], parsed["logistics_note"]


def _fetch_json(
    client: HttpClient,
    url: str,
    params: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """Execute GET request and return (status_code, decoded_json_or_none)."""
    headers = {**DEFAULT_HEADERS, **(extra_headers or {})}
    resp = client.get(url, params=params, headers=headers)
    if resp.status_code not in (200, 206):
        return resp.status_code, None
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


def build_vtex_segment_cookie(region_id: str) -> str:
    """Encode a VTEX vtex_segment cookie pinning catalog search to region_id."""
    segment = {
        "campaigns": None,
        "channel": "1",
        "priceTables": None,
        "regionId": region_id,
        "utm_campaign": None,
        "utm_source": None,
        "utmi_campaign": None,
        "currencyCode": "PEN",
        "currencySymbol": "S/",
        "countryCode": "PER",
        "cultureInfo": "es-PE",
    }
    raw = json.dumps(segment, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _normalize_text(text: str) -> str:
    """Lowercase and strip accents for accent-insensitive store matching."""
    nfd = unicodedata.normalize("NFD", text.lower())
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def match_pickup_point(
    payload: Any,
    pickup_query: str,
) -> tuple[str, list[float]] | None:
    """Find a VTEX pickup point matching pickup_query and return (friendlyName, [lon, lat])."""
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return None
    target = _normalize_text(pickup_query.strip())
    if not target:
        return None

    for entry in items:
        if not isinstance(entry, dict):
            continue
        point = entry.get("pickupPoint") if isinstance(entry.get("pickupPoint"), dict) else entry
        friendly = str(point.get("friendlyName") or point.get("name") or "").strip()
        if not friendly or target not in _normalize_text(friendly):
            continue
        coords = ((point.get("address") or {}).get("geoCoordinates")) or []
        if isinstance(coords, list) and len(coords) >= 2:
            return friendly, [float(coords[0]), float(coords[1])]
    return None


def _resolve_pickup_coords(
    client: HttpClient,
    store: VtexStoreConfig,
    postal_code: str,
    pickup_query: str | None,
) -> tuple[str, list[float] | None]:
    """Resolve exact geoCoordinates for a named pickup store if pickup_query is provided."""
    base_coords = POSTAL_COORDINATES.get(postal_code)
    if not pickup_query:
        return "", base_coords

    pickup_url = f"{store.base_url}/api/checkout/pub/pickup-points"
    params_list: list[dict[str, str]] = []
    if base_coords:
        params_list.append({"geoCoordinates": f"{base_coords[0]};{base_coords[1]}"})
    params_list.append({"postalCode": postal_code})

    for params in params_list:
        code, data = _fetch_json(client, pickup_url, params=params)
        if code != 200 or data is None:
            continue
        matched = match_pickup_point(data, pickup_query)
        if matched:
            return matched[0], matched[1]
    return "", base_coords


def _discover_region(
    client: HttpClient,
    store: VtexStoreConfig,
    postal_code: str,
    coords: list[float] | None = None,
) -> tuple[str, list[str]]:
    """Fetch VTEX regionId and regional seller IDs using geoCoordinates or postalCode."""
    regions_url = f"{store.base_url}/api/checkout/pub/regions"
    active_coords = coords or POSTAL_COORDINATES.get(postal_code)
    attempts: list[dict[str, str]] = []
    if active_coords:
        attempts.append({"country": "PER", "geoCoordinates": f"{active_coords[0]};{active_coords[1]}"})
    attempts.append({"country": "PER", "postalCode": postal_code})

    region_id = ""
    seller_ids: list[str] = []
    for params in attempts:
        code, data = _fetch_json(client, regions_url, params=params)
        if code != 200 or not isinstance(data, list) or not data:
            continue
        for region in data:
            if not isinstance(region, dict):
                continue
            if not region_id and region.get("id"):
                region_id = str(region.get("id"))
            for seller in region.get("sellers") or []:
                sid = str(seller.get("id") or "").strip()
                if sid and sid.lower() != "default" and sid not in seller_ids:
                    seller_ids.append(sid)
        if region_id or seller_ids:
            break
    return region_id, seller_ids


def _simulate_single_deal(
    store: VtexStoreConfig,
    deal: Deal,
    seller_id: str,
    postal_code: str,
    timeout: float,
    coords: list[float] | None = None,
    send_coords: bool = True,
) -> tuple[bool, str]:
    """Simulate a single SKU in checkout; return (endpoint_usable, outcome_reason)."""
    if not deal.sku_id:
        return True, "skip"
    client = HttpClient(timeout=timeout)
    sim_url = f"{store.base_url}/api/checkout/pub/orderForms/simulation?sc=1"
    body: dict[str, Any] = {
        "items": [{"id": deal.sku_id, "quantity": 1, "seller": seller_id}],
        "country": "PER",
        "postalCode": postal_code,
    }
    active_coords = (coords or POSTAL_COORDINATES.get(postal_code)) if send_coords else None
    if active_coords:
        body["geoCoordinates"] = active_coords

    try:
        resp = client.post_json(sim_url, body, headers=DEFAULT_HEADERS)
        if resp.status_code == 400 and "geoCoordinates" in body:
            body.pop("geoCoordinates", None)
            resp = client.post_json(sim_url, body, headers=DEFAULT_HEADERS)
        if resp.status_code in (401, 403, 404, 405, 429):
            return False, f"http_{resp.status_code}"
        if resp.status_code != 200:
            return True, f"http_{resp.status_code}"

        parsed = parse_simulation_result(
            resp.json(),
            fallback_list_price=deal.list_price,
            unit_multiplier=deal.unit_multiplier,
        )
        deal.availability_verified = True
        deal.is_available = bool(parsed["is_available"])
        deal.pickup_available = bool(parsed["pickup_available"])
        deal.free_delivery = bool(parsed["free_delivery"])
        deal.logistics_note = str(parsed["logistics_note"] or "")

        if parsed["sale_price"] is None or float(parsed["sale_price"]) <= 0:
            deal.is_available = False
            return True, "sin_precio_online"
        deal.sale_price = float(parsed["sale_price"])
        if parsed["list_price"] is not None:
            deal.list_price = float(parsed["list_price"])
        deal.discount_pct = compute_discount_pct(deal.list_price, deal.sale_price)
        deal.savings = round(max(deal.list_price - deal.sale_price, 0.0), 2)

        if not deal.is_available:
            return True, "sin_stock_o_sla"
        if not deal.qualifies_fulfillment:
            return True, "solo_delivery_pagado"
        return True, "ok"
    except (urllib.error.URLError, ValueError, OSError):
        return False, "error_red"


def select_balanced_candidates(
    ranked: list[Deal],
    limit: int = 1500,
    per_category: int = 100,
) -> list[Deal]:
    """Select top candidates round-robin across categories so groceries are not starved by bazar."""
    if limit <= 0 or not ranked:
        return []

    by_cat: dict[str, list[Deal]] = {}
    for deal in ranked:
        bucket = by_cat.setdefault(deal.category, [])
        if len(bucket) < per_category:
            bucket.append(deal)

    selected: list[Deal] = []
    seen_keys: set[str] = set()
    for idx in range(per_category):
        for cat in sorted(by_cat):
            bucket = by_cat[cat]
            if idx < len(bucket):
                deal = bucket[idx]
                if deal.unique_key not in seen_keys:
                    selected.append(deal)
                    seen_keys.add(deal.unique_key)
                    if len(selected) >= limit:
                        return selected

    for deal in ranked:
        if len(selected) >= limit:
            break
        if deal.unique_key not in seen_keys:
            selected.append(deal)
            seen_keys.add(deal.unique_key)
    return selected


def scrape_vtex_store(
    store: VtexStoreConfig,
    min_discount_pct: float = 10.0,
    max_pages_per_category: int = 50,
    page_size: int = 50,
    verify_top_logistics: int = 10000,
    include_marketplace: bool = False,
    postal_code: str | None = None,
    pickup_query: str | None = None,
    min_stock: int = 4,
    timeout: float = 10.0,
    progress_cb: Callable[[str], None] | None = None,
) -> StoreResult:
    """Scrape top-discounted deals across categories and verify live checkout stock/price."""
    result = StoreResult(
        store=store.name,
        base_url=store.base_url,
        status="ok",
        store_type=store.store_type,
    )
    deals_by_key: dict[str, Deal] = {}
    seller_by_key: dict[str, str] = {}
    active_postal = postal_code or store.default_postal_code

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(f"[{store.name}] {msg}")

    try:
        log(f"Consultando regiones y categorías (CP {active_postal})...")
        client = HttpClient(timeout=timeout)
        matched_pickup, active_coords = _resolve_pickup_coords(
            client, store, active_postal, pickup_query
        )
        if matched_pickup:
            log(f"Tienda de retiro fijada: {matched_pickup}")
        region_id, regional_sellers = _discover_region(
            client, store, active_postal, coords=active_coords
        )
        regional_tuple = tuple(regional_sellers)
        region_headers: dict[str, str] = {}
        # Only pin catalog search with vtex_segment when /regions yielded real regional seller IDs
        # (stores like Wong return only "default" seller and empty out catalog search when pinned).
        if region_id and regional_sellers:
            region_headers["Cookie"] = f"vtex_segment={build_vtex_segment_cookie(region_id)}"
        if region_id or regional_sellers:
            log(
                f"Región detectada ({region_id or 'sin id'}); vendedores: "
                f"{', '.join(regional_sellers[:5]) or 'default'}"
            )
        official_ids = tuple(dict.fromkeys([*regional_sellers, *store.official_seller_ids]))

        tree_url = f"{store.base_url}/api/catalog_system/pub/category/tree/2"
        status_code, tree_data = _fetch_json(client, tree_url, extra_headers=region_headers)
        if status_code in (403, 429):
            result.status = "blocked"
            result.error_message = (
                f"HTTP {status_code} al consultar árbol de categorías (posible protección anti-bot)."
            )
            log(result.error_message)
            return result
        if status_code != 200 or not isinstance(tree_data, list) or not tree_data:
            if region_headers:
                region_headers = {}
                status_code, tree_data = _fetch_json(client, tree_url)
            if status_code != 200:
                log(f"Aviso: árbol de categorías devolvió HTTP {status_code}.")

        category_queries: list[str | None] = [None]  # None => global best-discount feed
        level1_queries: list[str] = []
        level2_queries: list[str] = []
        seen_l1: set[str] = set()
        seen_l2: set[str] = set()
        if isinstance(tree_data, list):
            for cat in tree_data:
                cat_id = cat.get("id")
                if cat_id is not None:
                    fq1 = f"C:/{cat_id}/"
                    if fq1 not in seen_l1:
                        seen_l1.add(fq1)
                        level1_queries.append(fq1)
                children = cat.get("children") or []
                if isinstance(children, list) and children and cat_id is not None:
                    for child in children:
                        child_id = child.get("id")
                        if child_id is not None:
                            fq2 = f"C:/{cat_id}/{child_id}/"
                            if fq2 not in seen_l2:
                                seen_l2.add(fq2)
                                level2_queries.append(fq2)
                elif cat_id is not None:
                    fq1 = f"C:/{cat_id}/"
                    if fq1 not in seen_l2:
                        seen_l2.add(fq1)
                        level2_queries.append(fq1)

        # Stores like Plaza Vea / Makro have 2,000+ level-2 subcategories; use level-1 for those
        if len(level2_queries) > 350 and level1_queries:
            category_queries.extend(level1_queries)
        else:
            category_queries.extend(level2_queries)

        result.categories_scanned = max(len(category_queries) - 1, 0)
        effective_pages = min(max(max_pages_per_category, 1), 50)
        log(f"{result.categories_scanned} categorías/subcategorías detectadas; navegando hasta {effective_pages} págs/cat (>= {min_discount_pct:.0f}%)...")
        search_url = f"{store.base_url}/api/catalog_system/pub/products/search"

        # Probe global feed first to confirm region_headers works
        def _scan_category(fq: str | None, hdrs: dict[str, str]) -> tuple[int, int, list[tuple[Deal, str]]]:
            cat_client = HttpClient(timeout=timeout)
            cat_deals: list[tuple[Deal, str]] = []
            raw_seen = 0
            last_code = 200
            for page in range(effective_pages):
                start = page * page_size
                end = start + page_size - 1
                params: dict[str, Any] = {
                    "O": "OrderByBestDiscountDESC",
                    "_from": start,
                    "_to": end,
                }
                if fq:
                    params["fq"] = fq

                code, products = _fetch_json(cat_client, search_url, params=params, extra_headers=hdrs)
                if fq is None and page == 0 and hdrs and (not isinstance(products, list) or not products):
                    code, products = _fetch_json(cat_client, search_url, params=params)
                last_code = code
                if not isinstance(products, list) or not products:
                    break

                raw_seen += len(products)
                low_discount_streak = 0
                for raw in products:
                    deal = parse_vtex_product(
                        raw,
                        store,
                        min_discount_pct=min_discount_pct,
                        official_seller_ids=official_ids,
                        regional_seller_ids=regional_tuple,
                        min_stock=min_stock,
                    )
                    if deal is None:
                        low_discount_streak += 1
                        continue
                    if not include_marketplace and not deal.is_official_seller:
                        continue
                    seller_id = regional_sellers[0] if regional_sellers else "1"
                    for item in raw.get("items") or []:
                        if str(item.get("itemId") or "") == deal.sku_id:
                            best_seller = _select_best_seller(
                                item.get("sellers") or [],
                                official_ids,
                                regional_ids=regional_tuple,
                                min_stock=min_stock,
                                store=store,
                            )
                            if best_seller:
                                seller_id = str(best_seller.get("sellerId") or seller_id)
                            break
                    cat_deals.append((deal, seller_id))

                if len(products) < page_size or low_discount_streak == len(products):
                    break
            return last_code, raw_seen, cat_deals

        with ThreadPoolExecutor(max_workers=6) as cat_pool:
            cat_futures = [cat_pool.submit(_scan_category, fq, region_headers) for fq in category_queries]
            blocked_codes = 0
            for completed_idx, fut in enumerate(as_completed(cat_futures), start=1):
                code, raw_seen, cat_deals = fut.result()
                result.raw_products_seen += raw_seen
                if code in (403, 429) and raw_seen == 0:
                    blocked_codes += 1
                for deal, seller_id in cat_deals:
                    existing = deals_by_key.get(deal.unique_key)
                    if existing is None or deal.discount_pct > existing.discount_pct:
                        deals_by_key[deal.unique_key] = deal
                        seller_by_key[deal.unique_key] = seller_id
                if completed_idx % 20 == 0:
                    log(f"Progreso: {completed_idx}/{len(category_queries)} secciones ({len(deals_by_key)} candidatas)...")

        if blocked_codes == len(category_queries) and not deals_by_key:
            result.status = "blocked"
            result.error_message = "HTTP 403/429 en búsqueda de productos."
            log(result.error_message)
            return result

        ranked = sorted(
            deals_by_key.values(),
            key=lambda d: (d.discount_pct, d.savings),
            reverse=True,
        )

        simulation_supported = False
        stats: dict[str, int] = {}
        if verify_top_logistics > 0 and ranked:
            candidates = select_balanced_candidates(ranked, limit=verify_top_logistics, per_category=100)
            log(f"Verificando stock, precio real y recojo/delivery en {len(candidates)} candidatas (balanceado por categoría)...")
            send_coords = True
            usable = False
            reason = "sin_candidatas"
            probed_count = 0
            for probe_deal in candidates[:3]:
                probed_count += 1
                usable, reason = _simulate_single_deal(
                    store,
                    probe_deal,
                    seller_by_key.get(probe_deal.unique_key, "1"),
                    active_postal,
                    timeout,
                    coords=active_coords,
                    send_coords=True,
                )
                if usable and reason == "sin_stock_o_sla" and active_coords:
                    usable_no_geo, reason_no_geo = _simulate_single_deal(
                        store,
                        probe_deal,
                        seller_by_key.get(probe_deal.unique_key, "1"),
                        active_postal,
                        timeout,
                        coords=active_coords,
                        send_coords=False,
                    )
                    if usable_no_geo and reason_no_geo in ("ok", "solo_delivery_pagado"):
                        send_coords = False
                        usable, reason = usable_no_geo, reason_no_geo

                stats[reason] = stats.get(reason, 0) + 1
                if usable:
                    break

            if usable:
                simulation_supported = True
                if len(candidates) > probed_count:
                    with ThreadPoolExecutor(max_workers=30) as sim_pool:
                        futures = [
                            sim_pool.submit(
                                _simulate_single_deal,
                                store,
                                deal,
                                seller_by_key.get(deal.unique_key, "1"),
                                active_postal,
                                timeout,
                                active_coords,
                                send_coords,
                            )
                            for deal in candidates[probed_count:]
                        ]
                        for fut in as_completed(futures):
                            _, r = fut.result()
                            stats[r] = stats.get(r, 0) + 1
                summary_parts = ", ".join(f"{k}={v}" for k, v in sorted(stats.items()))
                log(f"Diagnóstico simulación: {summary_parts}")
            else:
                log(f"Simulación de checkout no disponible ({reason}); manteniendo clasificación 1P.")

        if simulation_supported:
            verified_deals: list[Deal] = []
            gratis_count = 0
            paid_count = 0
            for d in ranked:
                if not d.availability_verified or not d.is_available or d.discount_pct < min_discount_pct:
                    continue
                if d.qualifies_fulfillment:
                    d.fulfillment_type = "gratis"
                    gratis_count += 1
                else:
                    d.fulfillment_type = "delivery_pagado"
                    paid_count += 1
                verified_deals.append(d)
            verified_deals.sort(key=lambda d: (d.discount_pct, d.savings), reverse=True)
            result.deals = verified_deals
            if gratis_count == 0 and paid_count > 0:
                result.error_message = f"{paid_count} ofertas solo con delivery pagado (ver filtro 'Solo Delivery pagado')."
            elif not verified_deals and stats.get("sin_stock_o_sla", 0) > 0:
                result.error_message = "Sin stock o cobertura de entrega/recojo disponible en tu zona."
        else:
            result.deals = [d for d in ranked if d.qualifies_fulfillment]

        if not result.deals and result.raw_products_seen == 0:
            result.status = "partial"
            result.error_message = "No se recibieron productos del catálogo."
        log(f"Finalizado: {len(result.deals)} ofertas vigentes calificadas ({result.status}).")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        result.status = "error"
        result.error_message = f"Error de red: {exc}"
        log(result.error_message)

    return result
