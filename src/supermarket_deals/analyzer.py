"""Real-value analyzer: unit-price extraction, cross-store comparison, and inflated-MSRP detection."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from .models import Deal

PRIVATE_OR_CLEARANCE_BRANDS: tuple[str, ...] = (
    "krea",
    "home care",
    "blackline",
    "nex",
    "eureka",
    "baby eureka",
    "singular",
    "beauty care",
    "pet's fun",
    "pets fun",
    "kids'n play",
    "kidsn play",
    "tendance",
    "beef maker",
    "kuzler",
    "cuisine & co",
    "cuisine&co",
    "basement",
    "sybilla",
    "university club",
    "alaniz",
    "jbe",
    "marquis",
    "bauker",
    "just home collection",
    "roberta allen",
    "mica",
    "bell's",
    "bells",
    "precio uno",
    "aro",
    "wurzburg",
    "recco",
    "miray",
    "orange",
    "generic",
    "generico",
    "sin marca",
)

REPUTABLE_COMMERCIAL_BRANDS: tuple[str, ...] = (
    # Alimentos y bebidas
    "gloria",
    "laive",
    "nestle",
    "donofrio",
    "d'onofrio",
    "alicorp",
    "costeno",
    "primor",
    "cocinero",
    "molitalia",
    "don vittorio",
    "nicolini",
    "anita",
    "san fernando",
    "redondos",
    "braedt",
    "otto kunz",
    "suiza",
    "bimbo",
    "kellogg",
    "quaker",
    "inca kola",
    "coca cola",
    "coca-cola",
    "pepsi",
    "san luis",
    "san mateo",
    "frugos",
    "pulp",
    "nescafe",
    "altomayo",
    "juan valdez",
    "sublime",
    "ferrero",
    "lindt",
    "milka",
    "oreo",
    "lays",
    "doritos",
    "pringles",
    "heinz",
    "hellmann",
    "alacena",
    "florida",
    "campomar",
    "fanny",
    # Limpieza y cuidado personal
    "ariel",
    "ace",
    "bolivar",
    "marsella",
    "opal",
    "downy",
    "suavitel",
    "ayudin",
    "sapolio",
    "poett",
    "clorox",
    "lysol",
    "elite",
    "suave",
    "scott",
    "kleenex",
    "huggies",
    "pampers",
    "babysec",
    "dove",
    "pantene",
    "head & shoulders",
    "sedal",
    "elvive",
    "nivea",
    "eucerin",
    "cerave",
    "la roche",
    "garnier",
    "loreal",
    "l'oreal",
    "colgate",
    "oral-b",
    "oral b",
    "sensodyne",
    "gillette",
    "rexona",
    "old spice",
    "always",
    "nosotras",
    "kotex",
    # Tecnología y electrohogar
    "samsung",
    "lg",
    "sony",
    "apple",
    "xiaomi",
    "motorola",
    "lenovo",
    "hp",
    "asus",
    "acer",
    "dell",
    "epson",
    "canon",
    "jbl",
    "bose",
    "philips",
    "oster",
    "bosch",
    "electrolux",
    "mabe",
    "whirlpool",
    "indurama",
    "sole",
    "imaco",
    "thomas",
    "black+decker",
    "black & decker",
    "dewalt",
    "makita",
    "stanley",
    "tramontina",
    "pyrex",
    "tefal",
    "t-fal",
    # Moda y calzado
    "nike",
    "adidas",
    "puma",
    "reebok",
    "under armour",
    "new balance",
    "converse",
    "vans",
    "skechers",
    "caterpillar",
    "columbia",
    "north face",
    "levi's",
    "levis",
    "tommy hilfiger",
    "calvin klein",
    "lacoste",
    "guess",
    "dockers",
    "umbro",
    # Comida rápida
    "bembos",
    "popeyes",
    "chinawok",
    "papa johns",
    "papa john's",
    "don belisario",
)

STOPWORDS: set[str] = {
    "de",
    "la",
    "el",
    "los",
    "las",
    "con",
    "para",
    "en",
    "y",
    "x",
    "un",
    "paquete",
    "empaque",
    "bolsa",
    "caja",
    "frasco",
    "botella",
    "lata",
    "pote",
    "doypack",
}

_QTY_PATTERN = re.compile(
    r"(?:(?P<mult>\d+)\s*[x×]\s*)?"
    r"(?P<val>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>kg|kilo|kilos|g|gr|gramos|ml|l|lt|lts|litros|un|und|unid|unidades|pares)\b",
    re.IGNORECASE,
)


def _norm(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text.lower())
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def extract_unit_price(name: str, sale_price: float) -> tuple[str, float | None, str]:
    """Extract normalized unit price (per kg, L, or unit) from a product title."""
    if sale_price <= 0:
        return "", None, ""

    norm_name = _norm(name)
    matches = list(_QTY_PATTERN.finditer(norm_name))
    if not matches:
        return "", None, ""

    # Prefer weight/volume over pack counts when both appear
    best_kg: float | None = None
    best_l: float | None = None
    best_un: float | None = None

    for m in matches:
        mult = float(m.group("mult")) if m.group("mult") else 1.0
        val = float(m.group("val").replace(",", ".")) * mult
        unit = m.group("unit")
        if val <= 0:
            continue
        if unit in ("kg", "kilo", "kilos"):
            best_kg = val
        elif unit in ("g", "gr", "gramos"):
            best_kg = val / 1000.0
        elif unit in ("l", "lt", "lts", "litros"):
            best_l = val
        elif unit == "ml":
            best_l = val / 1000.0
        elif unit in ("un", "und", "unid", "unidades", "pares"):
            best_un = val

    if best_kg and best_kg > 0:
        ppu = round(sale_price / best_kg, 2)
        return f"S/ {ppu:.2f}/kg", ppu, "kg"
    if best_l and best_l > 0:
        ppu = round(sale_price / best_l, 2)
        return f"S/ {ppu:.2f}/L", ppu, "L"
    if best_un and best_un > 1:
        ppu = round(sale_price / best_un, 2)
        return f"S/ {ppu:.2f}/un", ppu, "un"
    return "", None, ""


def _comparison_signature(deal: Deal) -> str:
    """Build a fuzzy key to match equivalent products across different supermarkets."""
    tokens = re.findall(r"[a-z0-9]+", _norm(deal.name))
    filtered = [t for t in tokens if t not in STOPWORDS]
    if deal.brand:
        brand_toks = re.findall(r"[a-z0-9]+", _norm(deal.brand))
        for bt in brand_toks:
            if bt and bt not in filtered:
                filtered.append(bt)
    return " ".join(sorted(set(filtered)))


def _update_price_history(
    deals: list[Deal], history_path: Path | None
) -> dict[str, dict[str, Any]]:
    """Load and update per-SKU price history across runs."""
    history: dict[str, dict[str, Any]] = {}
    if history_path and history_path.exists():
        try:
            loaded = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                history = loaded
        except (ValueError, OSError):
            history = {}

    for deal in deals:
        rec = history.get(deal.unique_key)
        if not isinstance(rec, dict):
            history[deal.unique_key] = {
                "min_sale": deal.sale_price,
                "max_sale": deal.sale_price,
                "last_sale": deal.sale_price,
                "last_list": deal.list_price,
                "runs": 1,
                "same_price_streak": 1,
            }
        else:
            prev_min = float(rec.get("min_sale") or deal.sale_price)
            prev_last = float(rec.get("last_sale") or deal.sale_price)
            rec["min_sale"] = min(prev_min, deal.sale_price)
            rec["max_sale"] = max(float(rec.get("max_sale") or deal.sale_price), deal.sale_price)
            rec["runs"] = int(rec.get("runs") or 1) + 1
            if abs(deal.sale_price - prev_last) < 0.01:
                rec["same_price_streak"] = int(rec.get("same_price_streak") or 1) + 1
            else:
                rec["same_price_streak"] = 1
            rec["last_sale"] = deal.sale_price
            rec["last_list"] = deal.list_price

    if history_path:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        history_path.write_text(
            json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return history


def _is_private_label(deal: Deal) -> bool:
    brand_n = _norm(deal.brand)
    name_n = _norm(deal.name)
    return any(pb in brand_n or pb in name_n for pb in PRIVATE_OR_CLEARANCE_BRANDS)


def _is_reputable_brand(deal: Deal) -> bool:
    brand_n = _norm(deal.brand)
    name_n = _norm(deal.name)
    store_n = _norm(deal.store)
    return any(rb in brand_n or rb in name_n or (deal.store_type == "restaurante" and rb in store_n) for rb in REPUTABLE_COMMERCIAL_BRANDS)


def _check_inflated_heuristics(deal: Deal, unit_val: float | None, unit_kind: str) -> list[str]:
    """Detect common Peruvian retail inflated-MSRP, glitch-price, or poor unit-value patterns."""
    warnings: list[str] = []
    name_n = _norm(deal.name)
    cat_n = _norm(deal.category)

    if (deal.list_price >= 400 and deal.sale_price <= 35) or (deal.discount_pct >= 92 and deal.list_price >= 200):
        warnings.append(f"Posible error de precio o cuota (S/ {deal.sale_price:.2f} vs S/ {deal.list_price:.0f})")
    if not deal.is_official_seller and deal.discount_pct >= 60:
        warnings.append(f"Vendedor tercero ({deal.seller_name or 'Marketplace'}) con % muy alto")
    if "licuadora" in name_n and deal.list_price >= 700:
        warnings.append(f"Precio regular inflado para licuadora (S/ {deal.list_price:.0f})")
    if ("plancha" in name_n or "hervidor" in name_n or "cafetera" in name_n) and deal.list_price >= 110 and _is_private_label(deal):
        warnings.append(f"Marca propia con precio base alto (S/ {deal.list_price:.0f})")
    if _is_private_label(deal) and deal.discount_pct >= 65:
        warnings.append("Marca propia en liquidación (validar por precio final, no por %)")
    if "halloween" in name_n or "navidad" in name_n:
        warnings.append("Liquidación estacional")
    if unit_val is not None:
        if unit_kind == "kg" and any(w in name_n for w in ("caramelo", "fruna", "chupet", "gomita", "mogul", "chocolate")):
            if unit_val > 55:
                warnings.append(f"Caro por peso ({unit_val:.2f}/kg)")
        if unit_kind == "L" and ("soda" in name_n or "gaseosa" in name_n or "mixer" in name_n or "agua" in name_n):
            if unit_val > 12:
                warnings.append(f"Caro por litro (S/ {unit_val:.2f}/L)")
    if "ropero" in name_n and "abarrote" in cat_n:
        warnings.append("Categoría mal etiquetada (no es alimento)")
    if deal.store_type == "supermercado" and deal.discount_pct >= 80 and deal.list_price >= 70 and deal.sale_price <= 20:
        warnings.append(f"Precio base atípico para supermercado (S/ {deal.list_price:.0f})")
    return warnings


def analyze_deals(
    deals: list[Deal],
    history_path: Path | None = None,
) -> list[Deal]:
    """Annotate each deal with unit_price_label, value_verdict, and value_reason."""
    history = _update_price_history(deals, history_path)

    # Index cross-store matches by normalized token signature
    sig_groups: dict[str, list[Deal]] = {}
    for deal in deals:
        sig = _comparison_signature(deal)
        if sig:
            sig_groups.setdefault(sig, []).append(deal)

    for deal in deals:
        unit_label, unit_val, unit_kind = extract_unit_price(deal.name, deal.sale_price)
        deal.unit_price_label = unit_label

        warnings = _check_inflated_heuristics(deal, unit_val, unit_kind)
        positives: list[str] = []

        # Cross-store price check
        sig = _comparison_signature(deal)
        peers = sig_groups.get(sig, [])
        other_stores = [p for p in peers if p.store != deal.store]
        if other_stores:
            cheapest_other = min(other_stores, key=lambda p: p.sale_price)
            if deal.sale_price > cheapest_other.sale_price + 0.50:
                warnings.append(
                    f"Más barato en {cheapest_other.store} (S/ {cheapest_other.sale_price:.2f})"
                )
            elif deal.sale_price + 0.50 < cheapest_other.sale_price:
                positives.append(
                    f"Mejor precio vs {cheapest_other.store} (S/ {cheapest_other.sale_price:.2f})"
                )

        # Price history check (hourly runs: only flag as permanent if unchanged across ~5+ days)
        hist = history.get(deal.unique_key) or {}
        runs = int(hist.get("runs") or 1)
        streak = int(hist.get("same_price_streak") or 1)
        min_seen = float(hist.get("min_sale") or deal.sale_price)
        if runs >= 2 and deal.sale_price < min_seen:
            positives.append("Mínimo histórico registrado")
        elif streak >= 120:
            warnings.append(f"Precio sin cambios en {streak} corridas (posible oferta fija)")

        # Positive unit-value signals
        if unit_val is not None and unit_kind == "kg":
            if ("hamburguesa" in _norm(deal.name) or "nugget" in _norm(deal.name) or "pollo" in _norm(deal.name)) and unit_val <= 25:
                positives.append(f"Buen precio/kg ({unit_label})")
            elif "detergente" in _norm(deal.name) and unit_val <= 8.0:
                positives.append(f"Económico ({unit_label})")
        elif unit_val is not None and unit_kind == "L":
            if "detergente" in _norm(deal.name) and unit_val <= 9.0:
                positives.append(f"Económico ({unit_label})")

        is_priv = _is_private_label(deal)
        is_reputable = _is_reputable_brand(deal)
        brand_label = deal.brand.strip() or deal.store
        if is_reputable:
            positives.insert(0, f"Marca reconocida ({brand_label})")
        elif not is_priv and deal.brand.strip():
            if deal.discount_pct >= 30.0:
                positives.insert(0, f"Marca comercial ({brand_label})")

        if deal.savings >= 15.0 and deal.store_type in ("supermercado", "restaurante"):
            positives.append(f"Ahorro alto (S/ {deal.savings:.2f})")
        elif deal.savings >= 50.0 and deal.store_type == "tienda":
            positives.append(f"Ahorro alto (S/ {deal.savings:.2f})")

        if warnings:
            deal.value_verdict = "revisar"
            deal.value_reason = " · ".join([*warnings, *positives]) + " → Revisar antes de comprar"
        elif (
            (is_reputable and deal.discount_pct >= 25.0)
            or (not is_priv and deal.discount_pct >= 35.0)
            or any("Mejor precio vs" in p or "Mínimo histórico" in p or "Buen precio/" in p or "Económico" in p for p in positives)
        ):
            deal.value_verdict = "recomendado"
            if not positives:
                positives.append("Marca comercial con buen % real")
            deal.value_reason = " · ".join(positives) + " → Vale totalmente la pena"
        else:
            deal.value_verdict = "normal"
            if is_priv:
                deal.value_reason = f"Marca propia ({brand_label}) · Validar calidad/precio final → Compra normal"
            elif is_reputable:
                deal.value_reason = f"Marca reconocida ({brand_label}) · Descuento moderado (-{deal.discount_pct:.0f}%) → Útil si ya lo ibas a comprar"
            else:
                deal.value_reason = f"Descuento estándar (-{deal.discount_pct:.0f}%) → Compra normal"

    return deals
