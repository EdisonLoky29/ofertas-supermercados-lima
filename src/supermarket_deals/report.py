"""Report generation (JSON, Markdown, interactive HTML) and deal change tracking."""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .analyzer import analyze_deals
from .models import Deal, StoreResult


def get_lima_tz() -> tzinfo:
    """Return America/Lima timezone, falling back to fixed UTC-5 on Windows without tzdata."""
    try:
        return ZoneInfo("America/Lima")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=-5), name="PET")


LIMA_TZ = get_lima_tz()

FOOD_CATEGORY_KEYWORDS: tuple[str, ...] = (
    "abarrote",
    "alimento",
    "desayuno",
    "bebida",
    "licor",
    "cerveza",
    "vino",
    "lácteo",
    "lacteo",
    "huevo",
    "carne",
    "ave",
    "pollo",
    "pescado",
    "marisco",
    "embutido",
    "fiambre",
    "queso",
    "fruta",
    "verdura",
    "panader",
    "pasteler",
    "congelado",
    "snack",
    "dulce",
    "golosina",
    "comida",
    "despensa",
    "fresco",
)


def is_food_or_grocery(category: str) -> bool:
    """Return True when category name belongs to food, groceries, or beverages."""
    cat_low = category.lower()
    return any(kw in cat_low for kw in FOOD_CATEGORY_KEYWORDS)


def annotate_deal_changes(
    deals: list[Deal],
    seen_path: Path,
    failed_stores: set[str] | None = None,
) -> None:
    """Compare deals against previous snapshot and update seen_deals.json."""
    previous: dict[str, float] = {}
    if seen_path.exists():
        try:
            loaded = json.loads(seen_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                previous = {str(k): float(v) for k, v in loaded.items()}
        except (ValueError, OSError):
            previous = {}

    updated: dict[str, float] = {}
    if failed_stores:
        for key, prev_val in previous.items():
            store_prefix = key.split(":", 1)[0]
            if store_prefix in failed_stores:
                updated[key] = prev_val

    for deal in deals:
        deal.is_new_deal = False
        deal.price_dropped = False
        deal.price_increased = False
        deal.prev_sale_price = None
        key = deal.unique_key
        prev_price = previous.get(key)
        if prev_price is None:
            deal.is_new_deal = True
        elif deal.sale_price < prev_price - 0.005:
            deal.price_dropped = True
            deal.prev_sale_price = round(prev_price, 2)
        elif deal.sale_price > prev_price + 0.005:
            deal.price_increased = True
            deal.prev_sale_price = round(prev_price, 2)
        updated[key] = deal.sale_price

    seen_path.parent.mkdir(parents=True, exist_ok=True)
    seen_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")


def _status_badge(status: str) -> str:
    """Return human-readable Spanish status label."""
    labels = {
        "ok": "OK",
        "partial": "Parcial",
        "blocked": "Bloqueado (anti-bot)",
        "error": "Error",
    }
    return labels.get(status, status)


def _verdict_label(verdict: str) -> str:
    labels = {
        "recomendado": "✅ Vale la pena",
        "normal": "⚖️ Normal",
        "revisar": "⚠️ Revisar",
    }
    return labels.get(verdict, verdict)


def build_markdown_report(
    deals: list[Deal],
    store_results: list[StoreResult],
    generated_at: datetime,
    min_discount_pct: float,
    max_rows: int = 80,
    prev_generated_at: datetime | None = None,
) -> str:
    """Render a concise Markdown summary of top deals and store statuses."""
    free_deals = [d for d in deals if d.fulfillment_type != "delivery_pagado"]
    paid_deals = [d for d in deals if d.fulfillment_type == "delivery_pagado"]
    recommended_count = sum(1 for d in free_deals if d.value_verdict == "recomendado")
    flagged_count = sum(1 for d in free_deals if d.value_verdict == "revisar")
    new_deals = [d for d in deals if d.is_new_deal]
    dropped_deals = [d for d in deals if d.price_dropped]
    increased_deals = [d for d in deals if d.price_increased]
    window_note = (
        f"{prev_generated_at.strftime('%Y-%m-%d %H:%M')} → {generated_at.strftime('%H:%M')}"
        if prev_generated_at is not None
        else "Primera ejecución registrada"
    )
    lines = [
        f"# Mejores Ofertas en Supermercados (Lima Metropolitana)",
        "",
        f"- **Actualizado:** {generated_at.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"- **Novedades ({window_note}):** `{len(new_deals)}` 🆕 nuevas · `{len(dropped_deals)}` 📉 bajaron de precio · `{len(increased_deals)}` 📈 subieron de precio",
        f"- **Filtro principal:** Descuento >= {min_discount_pct:.0f}% | Recojo en tienda o delivery gratuito (tiendas 1P / SLA verificado)",
        f"- **Ofertas con recojo/envío gratis:** {len(free_deals)} (`{recommended_count}` ✅ Vale la pena · `{flagged_count}` ⚠️ Posible precio inflado/revisar)",
        f"- **Ofertas solo con delivery pagado (separadas):** {len(paid_deals)}",
        "",
        "## Estado por tienda",
        "",
        "| Tienda | Tipo | Estado | Categorías | Ofertas | Detalle |",
        "| --- | --- | --- | ---: | ---: | --- |",
    ]

    for res in store_results:
        detail = res.error_message or "Extracción completada"
        kind_label = (
            "Supermercado"
            if res.store_type == "supermercado"
            else ("Restaurante" if res.store_type == "restaurante" else "Tienda/Hogar")
        )
        lines.append(
            f"| {res.store} | {kind_label} | {_status_badge(res.status)} | {res.categories_scanned} | {len(res.deals)} | {detail} |"
        )

    lines.extend(["", "## Top Compras Reales Recomendadas (sin precios inflados)", ""])
    best_real = [d for d in free_deals if d.value_verdict == "recomendado"]
    if not best_real:
        lines.append("_No se detectaron ofertas recomendadas con los criterios actuales._")
    else:
        lines.extend(
            [
                "| # | Tienda | Producto | Categoría | Antes | Ahora | Unitario | Desc. | Análisis |",
                "| ---: | --- | --- | --- | ---: | ---: | --- | ---: | --- |",
            ]
        )
        for idx, deal in enumerate(best_real[:35], start=1):
            safe_name = deal.name.replace("|", "-")
            lines.append(
                f"| {idx} | {deal.store} | [{safe_name}]({deal.url}) | {deal.category} | "
                f"S/ {deal.list_price:.2f} | **S/ {deal.sale_price:.2f}** | {deal.unit_price_label or '-'} | "
                f"**-{deal.discount_pct:.0f}%** | {deal.value_reason} |"
            )

    lines.extend(["", "## Top ofertas en Comida, Abarrotes y Bebidas", ""])
    food_deals = [
        d
        for d in free_deals
        if d.store_type == "supermercado"
        and is_food_or_grocery(d.category)
        and "ropero" not in d.name.lower()
    ]
    if not food_deals:
        lines.append("_No se encontraron ofertas de comida/abarrotes que cumplan los filtros._")
    else:
        lines.extend(
            [
                "| # | Tienda | Producto | Categoría | Antes | Ahora | Unitario | Desc. | Veredicto | Logística |",
                "| ---: | --- | --- | --- | ---: | ---: | --- | ---: | --- | --- |",
            ]
        )
        for idx, deal in enumerate(food_deals[:40], start=1):
            tag = "🆕 " if deal.is_new_deal else ("📉 " if deal.price_dropped else ("📈 " if deal.price_increased else ""))
            safe_name = deal.name.replace("|", "-")
            lines.append(
                f"| {idx} | {deal.store} | {tag}[{safe_name}]({deal.url}) | {deal.category} | "
                f"S/ {deal.list_price:.2f} | **S/ {deal.sale_price:.2f}** | {deal.unit_price_label or '-'} | "
                f"**-{deal.discount_pct:.0f}%** | {_verdict_label(deal.value_verdict)} | {deal.logistics_note} |"
            )

    lines.extend(["", f"## Top {min(len(free_deals), max_rows)} mejores descuentos (Recojo en tienda / Delivery gratis)", ""])
    if not free_deals:
        lines.append("_No se encontraron ofertas que cumplan los filtros en esta ejecución._")
    else:
        lines.extend(
            [
                "| # | Tienda | Producto | Categoría | Antes | Ahora | Desc. | Veredicto | Análisis |",
                "| ---: | --- | --- | --- | ---: | ---: | ---: | --- | --- |",
            ]
        )
        for idx, deal in enumerate(free_deals[:max_rows], start=1):
            tag = "🆕 " if deal.is_new_deal else ("📉 " if deal.price_dropped else ("📈 " if deal.price_increased else ""))
            safe_name = deal.name.replace("|", "-")
            lines.append(
                f"| {idx} | {deal.store} | {tag}[{safe_name}]({deal.url}) | {deal.category} | "
                f"S/ {deal.list_price:.2f} | **S/ {deal.sale_price:.2f}** | "
                f"**-{deal.discount_pct:.0f}%** | {_verdict_label(deal.value_verdict)} | {deal.value_reason} |"
            )

    if paid_deals:
        lines.extend(["", f"## Ofertas solo con delivery pagado (separadas: {len(paid_deals)})", ""])
        lines.extend(
            [
                "| # | Tienda | Producto | Categoría | Antes | Ahora | Desc. | Logística |",
                "| ---: | --- | --- | --- | ---: | ---: | ---: | --- |",
            ]
        )
        for idx, deal in enumerate(paid_deals[:40], start=1):
            safe_name = deal.name.replace("|", "-")
            lines.append(
                f"| {idx} | {deal.store} | [{safe_name}]({deal.url}) | {deal.category} | "
                f"S/ {deal.list_price:.2f} | **S/ {deal.sale_price:.2f}** | "
                f"**-{deal.discount_pct:.0f}%** | {deal.logistics_note} |"
            )

    return "\n".join(lines) + "\n"


def build_html_report(
    deals: list[Deal],
    store_results: list[StoreResult],
    generated_at: datetime,
    min_discount_pct: float,
    prev_generated_at: datetime | None = None,
) -> str:
    """Render an interactive standalone HTML dashboard for browsing supermarket deals."""
    recommended_count = sum(1 for d in deals if d.value_verdict == "recomendado")
    normal_count = sum(1 for d in deals if d.value_verdict == "normal")
    flagged_count = sum(1 for d in deals if d.value_verdict == "revisar")
    free_count = sum(1 for d in deals if d.fulfillment_type != "delivery_pagado")
    paid_count = sum(1 for d in deals if d.fulfillment_type == "delivery_pagado")
    new_count = sum(1 for d in deals if d.is_new_deal)
    dropped_count = sum(1 for d in deals if d.price_dropped)
    increased_count = sum(1 for d in deals if d.price_increased)
    changes_count = new_count + dropped_count + increased_count
    unchanged_count = len(deals) - changes_count
    compare_label = (
        f"Comparado con {prev_generated_at.strftime('%d/%m %H:%M')} → {generated_at.strftime('%H:%M')}"
        if prev_generated_at is not None
        else "Primera ejecución registrada"
    )
    has_prev_run = prev_generated_at is not None
    deals_json = json.dumps([d.to_dict() for d in deals], ensure_ascii=False)
    stores_json = json.dumps([r.to_dict() for r in store_results], ensure_ascii=False)
    updated_str = html.escape(generated_at.strftime("%Y-%m-%d %H:%M:%S %Z"))
    compare_label_esc = html.escape(compare_label)

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Ofertas Supermercados Lima ({updated_str})</title>
  <style>
    :root {{
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #22c55e;
      --warn: #f59e0b;
      --danger: #ef4444;
      --link: #38bdf8;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 24px;
    }}
    .container {{ max-width: 1320px; margin: 0 auto; }}
    header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 20px;
    }}
    h1 {{ margin: 0; font-size: 1.6rem; }}
    .meta {{ color: var(--muted); font-size: 0.9rem; }}
    .status-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
      gap: 12px;
      margin-bottom: 20px;
    }}
    .status-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
    }}
    .status-card .name {{ font-weight: 700; font-size: 1rem; }}
    .status-card .badge {{
      display: inline-block;
      margin-top: 6px;
      font-size: 0.78rem;
      padding: 2px 8px;
      border-radius: 999px;
      font-weight: 600;
    }}
    .badge-ok {{ background: rgba(34,197,94,.2); color: var(--accent); }}
    .badge-blocked, .badge-error {{ background: rgba(239,68,68,.2); color: var(--danger); }}
    .badge-partial {{ background: rgba(245,158,11,.2); color: var(--warn); }}
    .controls {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px;
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      margin-bottom: 18px;
    }}
    input, select, .multi-btn {{
      background: var(--bg);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 0.92rem;
    }}
    input[type="search"] {{ flex: 1 1 240px; }}
    .multi-select {{ position: relative; display: inline-block; }}
    .multi-btn {{
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 8px;
      white-space: nowrap;
    }}
    .multi-btn.active {{ border-color: var(--link); color: var(--link); }}
    .multi-menu {{
      position: absolute;
      top: calc(100% + 4px);
      left: 0;
      z-index: 50;
      min-width: 240px;
      max-width: 320px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px;
      box-shadow: 0 10px 25px rgba(0, 0, 0, 0.45);
      display: none;
    }}
    .multi-menu.open {{ display: block; }}
    .multi-search {{ width: 100%; margin-bottom: 6px; padding: 6px 8px; font-size: 0.85rem; }}
    .multi-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.78rem;
      color: var(--muted);
      margin-bottom: 6px;
    }}
    .multi-clear {{
      background: transparent;
      border: none;
      color: var(--link);
      cursor: pointer;
      font-size: 0.78rem;
      padding: 0;
    }}
    .multi-list {{ max-height: 240px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px; }}
    .multi-opt {{
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 0.86rem;
      padding: 4px 6px;
      border-radius: 6px;
      cursor: pointer;
    }}
    .multi-opt:hover {{ background: rgba(148, 163, 184, 0.12); }}
    .deals-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(270px, 1fr));
      gap: 14px;
    }}
    .deal-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 10px;
    }}
    .deal-top {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
    .store-pill {{
      font-size: 0.78rem;
      font-weight: 700;
      padding: 3px 8px;
      border-radius: 6px;
      background: #0ea5e922;
      color: var(--link);
    }}
    .disc-pill {{
      font-size: 0.85rem;
      font-weight: 800;
      padding: 3px 9px;
      border-radius: 6px;
      background: #22c55e22;
      color: var(--accent);
    }}
    .deal-img {{
      width: 100%;
      height: 150px;
      object-fit: contain;
      background: #ffffff;
      border-radius: 8px;
      padding: 6px;
    }}
    .deal-title {{
      font-weight: 600;
      font-size: 0.95rem;
      line-height: 1.3;
      color: var(--text);
      text-decoration: none;
    }}
    .deal-title:hover {{ color: var(--link); text-decoration: underline; }}
    .deal-cat {{ font-size: 0.8rem; color: var(--muted); }}
    .prices {{ display: flex; align-items: baseline; gap: 10px; }}
    .sale-price {{ font-size: 1.25rem; font-weight: 800; color: var(--accent); }}
    .list-price {{ font-size: 0.88rem; color: var(--muted); text-decoration: line-through; }}
    .logistics {{ font-size: 0.8rem; color: #cbd5e1; }}
    .new-tag {{ color: #fde047; font-size: 0.78rem; font-weight: 700; }}
    .up-tag {{ color: #fb923c; font-size: 0.78rem; font-weight: 700; }}
    .verdict {{ font-size: 0.78rem; font-weight: 700; padding: 3px 8px; border-radius: 6px; display: inline-block; margin-top: 6px; }}
    .verdict-recomendado {{ background: rgba(34,197,94,.2); color: var(--accent); }}
    .verdict-normal {{ background: rgba(148,163,184,.18); color: #cbd5e1; }}
    .verdict-revisar {{ background: rgba(245,158,11,.22); color: var(--warn); }}
    .reason {{ font-size: 0.77rem; color: var(--muted); margin-top: 4px; line-height: 1.3; }}
    .changes-panel {{
      background: var(--card);
      border: 1px solid rgba(250, 204, 21, 0.35);
      border-radius: 12px;
      padding: 14px 16px;
      margin-bottom: 18px;
    }}
    .changes-head {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
    }}
    .changes-title {{ font-weight: 700; font-size: 1rem; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
    .changes-pill-new {{
      font-size: 0.78rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;
      background: rgba(250, 204, 21, 0.16); color: #fde047;
    }}
    .changes-pill-drop {{
      font-size: 0.78rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;
      background: rgba(34, 197, 94, 0.18); color: var(--accent);
    }}
    .changes-pill-up {{
      font-size: 0.78rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;
      background: rgba(251, 146, 60, 0.18); color: #fb923c;
    }}
    .changes-actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    .changes-btn {{
      background: var(--bg); color: var(--text); border: 1px solid var(--border);
      border-radius: 8px; padding: 6px 12px; font-size: 0.85rem; cursor: pointer;
    }}
    .changes-btn:hover {{ border-color: var(--link); color: var(--link); }}
    .changes-strip {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
      gap: 10px;
      margin-top: 12px;
    }}
    .change-mini {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Ofertas Supermercados Lima</h1>
        <div class="meta">Actualizado: {updated_str} &middot; Descuento mínimo base: {min_discount_pct:.0f}%</div>
      </div>
      <div id="countLabel" class="meta"></div>
    </header>

    <section id="statusGrid" class="status-grid"></section>

    <section id="recentChangesSection" class="changes-panel"></section>

    <section class="controls">
      <input id="searchInput" type="search" placeholder="Buscar producto, marca o categoría..." />
      <select id="storeTypeFilter">
        <option value="">Todos los rubros</option>
        <option value="supermercado">🛒 Solo Supermercados</option>
        <option value="restaurante">🍔 Solo Comida rápida / Restaurantes</option>
        <option value="tienda">🏬 Solo Tiendas por dpto. / Hogar</option>
      </select>
      <div id="storeFilterWrap" class="multi-select"></div>
      <div id="categoryFilterWrap" class="multi-select"></div>
      <select id="minDiscFilter">
        <option value="10">10%+ desc.</option>
        <option value="20">20%+ desc.</option>
        <option value="30">30%+ desc.</option>
        <option value="40">40%+ desc.</option>
        <option value="50">50%+ desc.</option>
        <option value="60">60%+ desc.</option>
      </select>
      <select id="sortBy">
        <option value="discount">Mayor % descuento</option>
        <option value="savings">Mayor ahorro (S/)</option>
        <option value="price_asc">Menor precio</option>
      </select>
      <select id="fulfillmentFilter">
        <option value="gratis" selected>🆓 Recojo en tienda / Delivery gratis ({free_count})</option>
        <option value="delivery_pagado">🚚 Solo Delivery pagado ({paid_count})</option>
        <option value="">Todos los envíos ({len(deals)})</option>
      </select>
      <select id="verdictFilter">
        <option value="">Todos los análisis ({len(deals)})</option>
        <option value="recomendado">✅ Solo los que valen la pena ({recommended_count})</option>
        <option value="no_inflado">✅ Vale la pena + ⚖️ Normal ({recommended_count + normal_count})</option>
        <option value="revisar">⚠️ Solo posibles inflados ({flagged_count})</option>
      </select>
      <select id="changesFilter">
        <option value="">Todas (nuevas, cambios y sin cambios)</option>
        <option value="changes">🕒 Novedades última actualización ({changes_count})</option>
        <option value="new">🆕 Solo nuevas ofertas ({new_count})</option>
        <option value="dropped">📉 Solo bajaron de precio ({dropped_count})</option>
        <option value="increased">📈 Solo subieron de precio ({increased_count})</option>
        <option value="unchanged">⏸️ Solo las que se mantienen igual ({unchanged_count})</option>
      </select>
      <label style="font-size:0.88rem;display:flex;align-items:center;gap:6px;">
        <input id="foodOnly" type="checkbox" /> Solo comida, abarrotes y bebidas
      </label>
      <label style="font-size:0.88rem;display:flex;align-items:center;gap:6px;">
        <input id="verifiedOnly" type="checkbox" /> Solo recojo/delivery gratis verificado
      </label>
    </section>

    <main id="dealsGrid" class="deals-grid"></main>
    <div id="loadMoreWrap" style="text-align:center;margin-top:20px;display:none;">
      <button id="loadMoreBtn" style="background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:10px 20px;font-size:0.95rem;cursor:pointer;">Mostrar más ofertas</button>
      <button id="showAllBtn" style="background:transparent;color:var(--link);border:1px solid var(--border);border-radius:8px;padding:10px 16px;font-size:0.95rem;cursor:pointer;margin-left:8px;">Mostrar todas</button>
    </div>
  </div>

  <script>
    const STORES = {stores_json};
    const DEALS = {deals_json};
    const FOOD_KWS = {json.dumps(list(FOOD_CATEGORY_KEYWORDS), ensure_ascii=False)};
    const COMPARE_LABEL = {json.dumps(compare_label, ensure_ascii=False)};
    const HAS_PREV_RUN = {'true' if has_prev_run else 'false'};

    const statusGrid = document.getElementById('statusGrid');
    const recentChangesSection = document.getElementById('recentChangesSection');
    const dealsGrid = document.getElementById('dealsGrid');
    const storeTypeFilter = document.getElementById('storeTypeFilter');
    const storeFilterWrap = document.getElementById('storeFilterWrap');
    const categoryFilterWrap = document.getElementById('categoryFilterWrap');
    const searchInput = document.getElementById('searchInput');
    const minDiscFilter = document.getElementById('minDiscFilter');
    const sortBy = document.getElementById('sortBy');
    const fulfillmentFilter = document.getElementById('fulfillmentFilter');
    const verdictFilter = document.getElementById('verdictFilter');
    const changesFilter = document.getElementById('changesFilter');
    const foodOnly = document.getElementById('foodOnly');
    const verifiedOnly = document.getElementById('verifiedOnly');
    const countLabel = document.getElementById('countLabel');
    const loadMoreWrap = document.getElementById('loadMoreWrap');
    const loadMoreBtn = document.getElementById('loadMoreBtn');
    const showAllBtn = document.getElementById('showAllBtn');
    let displayLimit = 300;

    function esc(s) {{
      return String(s ?? '').replace(/[&<>"']/g, c => ({{
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
      }}[c]));
    }}

    STORES.forEach(s => {{
      const cls = s.status === 'ok' ? 'badge-ok' : (s.status === 'partial' ? 'badge-partial' : 'badge-blocked');
      const kind = s.store_type === 'tienda' ? 'Tienda/Hogar' : (s.store_type === 'restaurante' ? 'Restaurante' : 'Supermercado');
      const card = document.createElement('div');
      card.className = 'status-card';
      card.innerHTML = `
        <div class="name">${{esc(s.store)}} <span class="meta" style="font-weight:400;font-size:0.75rem;">(${{kind}})</span></div>
        <span class="badge ${{cls}}">${{esc(s.status.toUpperCase())}} &middot; ${{s.deals_count}} ofertas</span>
        <div class="meta" style="margin-top:6px;font-size:0.78rem;">${{esc(s.error_message || (s.categories_scanned + ' categorías'))}}</div>
      `;
      statusGrid.appendChild(card);
    }});

    function createMultiSelect(container, options, allLabel, pluralNoun, onChange) {{
      const selected = new Set();
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'multi-btn';
      const menu = document.createElement('div');
      menu.className = 'multi-menu';

      const search = document.createElement('input');
      search.type = 'search';
      search.className = 'multi-search';
      search.placeholder = 'Filtrar...';

      const head = document.createElement('div');
      head.className = 'multi-head';
      const countSpan = document.createElement('span');
      const clearBtn = document.createElement('button');
      clearBtn.type = 'button';
      clearBtn.className = 'multi-clear';
      clearBtn.textContent = 'Limpiar';
      head.append(countSpan, clearBtn);

      const list = document.createElement('div');
      list.className = 'multi-list';

      const checkboxes = [];
      options.forEach(val => {{
        const lbl = document.createElement('label');
        lbl.className = 'multi-opt';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.value = val;
        const txt = document.createElement('span');
        txt.textContent = val;
        lbl.append(cb, txt);
        list.appendChild(lbl);
        checkboxes.push({{ cb, lbl, val: val.toLowerCase() }});
      }});

      function updateLabel() {{
        const n = selected.size;
        countSpan.textContent = n === 0 ? 'Todas' : `${{n}} sel.`;
        btn.classList.toggle('active', n > 0);
        if (n === 0) {{
          btn.textContent = `${{allLabel}} ▾`;
        }} else if (n === 1) {{
          btn.textContent = `${{[...selected][0]}} ▾`;
        }} else {{
          const joined = [...selected].join(', ');
          btn.textContent = joined.length <= 24 ? `${{joined}} ▾` : `${{n}} ${{pluralNoun}} ▾`;
        }}
      }}

      list.addEventListener('change', e => {{
        if (e.target && e.target.type === 'checkbox') {{
          if (e.target.checked) selected.add(e.target.value);
          else selected.delete(e.target.value);
          updateLabel();
          onChange();
        }}
      }});

      clearBtn.addEventListener('click', () => {{
        selected.clear();
        checkboxes.forEach(x => {{ x.cb.checked = false; }});
        updateLabel();
        onChange();
      }});

      search.addEventListener('input', () => {{
        const term = search.value.trim().toLowerCase();
        checkboxes.forEach(x => {{
          x.lbl.style.display = (!term || x.val.includes(term)) ? 'flex' : 'none';
        }});
      }});

      btn.addEventListener('click', e => {{
        e.stopPropagation();
        const isOpen = menu.classList.contains('open');
        document.querySelectorAll('.multi-menu.open').forEach(m => m.classList.remove('open'));
        if (!isOpen) {{
          menu.classList.add('open');
          search.focus();
        }}
      }});
      menu.addEventListener('click', e => e.stopPropagation());

      menu.append(search, head, list);
      container.append(btn, menu);
      updateLabel();
      return {{ getSelected: () => selected }};
    }}

    document.addEventListener('click', () => {{
      document.querySelectorAll('.multi-menu.open').forEach(m => m.classList.remove('open'));
    }});

    const storeOptions = [...new Set(DEALS.map(d => d.store))].sort();
    const catOptions = [...new Set(DEALS.map(d => d.category))].sort();
    const storeMulti = createMultiSelect(storeFilterWrap, storeOptions, 'Todas las tiendas', 'tiendas', () => {{ displayLimit = 300; render(); }});
    const categoryMulti = createMultiSelect(categoryFilterWrap, catOptions, 'Todas las categorías', 'categorías', () => {{ displayLimit = 300; render(); }});

    let changesPreviewOpen = false;
    function changeBadgeHtml(d, extraStyle = '') {{
      if (d.is_new_deal) {{
        return `<div class="new-tag" style="${{extraStyle}}">🆕 Nueva oferta</div>`;
      }}
      if (d.price_dropped) {{
        const prevTxt = d.prev_sale_price ? ` (antes S/ ${{Number(d.prev_sale_price).toFixed(2)}})` : '';
        return `<div class="new-tag" style="${{extraStyle}}">📉 Bajó de precio${{prevTxt}}</div>`;
      }}
      if (d.price_increased) {{
        const prevTxt = d.prev_sale_price ? ` (antes S/ ${{Number(d.prev_sale_price).toFixed(2)}})` : '';
        return `<div class="up-tag" style="${{extraStyle}}">📈 Subió de precio${{prevTxt}}</div>`;
      }}
      return '';
    }}

    function renderChangesPanel() {{
      const changedDeals = DEALS.filter(d => d.is_new_deal || d.price_dropped || d.price_increased);
      const newDealsCount = DEALS.filter(d => d.is_new_deal).length;
      const droppedDealsCount = DEALS.filter(d => d.price_dropped).length;
      const increasedDealsCount = DEALS.filter(d => d.price_increased).length;

      if (HAS_PREV_RUN && changedDeals.length > 0 && changedDeals.length <= 250 && !recentChangesSection.dataset.toggled) {{
        changesPreviewOpen = true;
      }}

      if (changedDeals.length === 0) {{
        recentChangesSection.innerHTML = `
          <div class="changes-head">
            <div class="changes-title">
              🕒 Novedades de la última hora
              <span class="meta" style="font-weight:400;">(${{esc(COMPARE_LABEL)}})</span>
            </div>
            <div class="meta">Sin ofertas nuevas ni cambios de precio respecto a la ejecución anterior.</div>
          </div>
        `;
        return;
      }}

      const prioritized = [...changedDeals].sort((a, b) => {{
        const aFree = (a.fulfillment_type || 'gratis') === 'gratis' ? 1 : 0;
        const bFree = (b.fulfillment_type || 'gratis') === 'gratis' ? 1 : 0;
        if (bFree !== aFree) return bFree - aFree;
        if (Boolean(b.price_dropped) !== Boolean(a.price_dropped)) return b.price_dropped ? 1 : -1;
        return b.discount_pct - a.discount_pct || b.savings - a.savings;
      }});
      const preview = prioritized.slice(0, 12);

      recentChangesSection.innerHTML = `
        <div class="changes-head">
          <div class="changes-title">
            🕒 Novedades de la última hora
            <span class="changes-pill-new">🆕 ${{newDealsCount}} nuevas</span>
            <span class="changes-pill-drop">📉 ${{droppedDealsCount}} bajaron</span>
            <span class="changes-pill-up">📈 ${{increasedDealsCount}} subieron</span>
            <span class="meta" style="font-weight:400;">(${{esc(COMPARE_LABEL)}})</span>
          </div>
          <div class="changes-actions">
            <button type="button" id="filterChangesBtn" class="changes-btn">Filtrar novedades en la grilla (${{changedDeals.length}})</button>
            <button type="button" id="toggleChangesPreviewBtn" class="changes-btn">${{changesPreviewOpen ? 'Ocultar vista rápida' : `Ver vista rápida (${{preview.length}})`}}</button>
          </div>
        </div>
        ${{changesPreviewOpen ? `<div class="changes-strip">${{preview.map(d => `
          <div class="change-mini">
            <div class="deal-top">
              <span class="store-pill">${{esc(d.store)}}</span>
              <span class="disc-pill">-${{Math.round(d.discount_pct)}}%</span>
            </div>
            ${{changeBadgeHtml(d)}}
            <a class="deal-title" style="font-size:0.86rem;" href="${{esc(d.url)}}" target="_blank" rel="noopener noreferrer">${{esc(d.name)}}</a>
            <div class="prices">
              <span class="sale-price" style="font-size:1.05rem;">S/ ${{Number(d.sale_price).toFixed(2)}}</span>
              <span class="list-price" style="font-size:0.8rem;">S/ ${{Number(d.list_price).toFixed(2)}}</span>
            </div>
          </div>
        `).join('')}}</div>` : ''}}
      `;

      document.getElementById('filterChangesBtn').addEventListener('click', () => {{
        changesFilter.value = 'changes';
        displayLimit = 300;
        render();
        document.querySelector('.controls').scrollIntoView({{ behavior: 'smooth', block: 'start' }});
      }});
      document.getElementById('toggleChangesPreviewBtn').addEventListener('click', () => {{
        recentChangesSection.dataset.toggled = '1';
        changesPreviewOpen = !changesPreviewOpen;
        renderChangesPanel();
      }});
    }}
    renderChangesPanel();

    function render() {{
      const q = searchInput.value.trim().toLowerCase();
      const sType = storeTypeFilter.value;
      const selectedStores = storeMulti.getSelected();
      const selectedCats = categoryMulti.getSelected();
      const minD = Number(minDiscFilter.value || 0);
      const fFilter = fulfillmentFilter.value;
      const vFilter = verdictFilter.value;
      const cFilter = changesFilter.value;
      const onlyFood = foodOnly.checked;
      const onlyVer = verifiedOnly.checked;

      let filtered = DEALS.filter(d => {{
        if (sType && (d.store_type || 'supermercado') !== sType) return false;
        if (fFilter && (d.fulfillment_type || 'gratis') !== fFilter) return false;
        if (cFilter === 'changes' && !d.is_new_deal && !d.price_dropped && !d.price_increased) return false;
        if (cFilter === 'new' && !d.is_new_deal) return false;
        if (cFilter === 'dropped' && !d.price_dropped) return false;
        if (cFilter === 'increased' && !d.price_increased) return false;
        if (cFilter === 'unchanged' && (d.is_new_deal || d.price_dropped || d.price_increased)) return false;
        if (selectedStores.size > 0 && !selectedStores.has(d.store)) return false;
        if (selectedCats.size > 0 && !selectedCats.has(d.category)) return false;
        if (d.discount_pct < minD) return false;
        if (vFilter === 'recomendado' && d.value_verdict !== 'recomendado') return false;
        if (vFilter === 'no_inflado' && d.value_verdict === 'revisar') return false;
        if (vFilter === 'revisar' && d.value_verdict !== 'revisar') return false;
        if (onlyFood) {{
          const cLow = (d.category || '').toLowerCase();
          if (!FOOD_KWS.some(kw => cLow.includes(kw))) return false;
        }}
        if (onlyVer && d.pickup_available !== true && d.free_delivery !== true) return false;
        if (q) {{
          const hay = `${{d.name}} ${{d.brand}} ${{d.category}} ${{d.store}}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }}
        return true;
      }});

      const mode = sortBy.value;
      filtered.sort((a, b) => {{
        if (mode === 'savings') return b.savings - a.savings || b.discount_pct - a.discount_pct;
        if (mode === 'price_asc') return a.sale_price - b.sale_price;
        return b.discount_pct - a.discount_pct || b.savings - a.savings;
      }});

      const shown = filtered.slice(0, displayLimit);
      countLabel.textContent = `Mostrando ${{shown.length}} de ${{filtered.length}} ofertas (total extraídas: ${{DEALS.length}})`;
      loadMoreWrap.style.display = filtered.length > displayLimit ? 'block' : 'none';
      dealsGrid.innerHTML = shown.map(d => `
        <article class="deal-card">
          <div>
            <div class="deal-top">
              <span class="store-pill">${{esc(d.store)}}</span>
              <span class="disc-pill">-${{Math.round(d.discount_pct)}}%</span>
            </div>
            ${{changeBadgeHtml(d, 'margin-top:6px;')}}
            ${{d.image_url ? `<img class="deal-img" loading="lazy" src="${{esc(d.image_url)}}" alt="${{esc(d.name)}}" style="margin-top:8px;" />` : ''}}
            <div style="margin-top:10px;">
              <a class="deal-title" href="${{esc(d.url)}}" target="_blank" rel="noopener noreferrer">${{esc(d.name)}}</a>
              <div class="deal-cat">${{esc(d.brand ? d.brand + ' · ' : '')}}${{esc(d.category)}}</div>
            </div>
          </div>
          <div>
            <div class="prices">
              <span class="sale-price">S/ ${{Number(d.sale_price).toFixed(2)}}</span>
              <span class="list-price">S/ ${{Number(d.list_price).toFixed(2)}}</span>
              ${{d.unit_price_label ? `<span class="meta">(${{esc(d.unit_price_label)}})</span>` : ''}}
            </div>
            <div class="logistics">Ahorras S/ ${{Number(d.savings).toFixed(2)}}${{d.stock ? ` &middot; Stock: ${{d.stock}}` : ''}} &middot; ${{esc(d.logistics_note)}}</div>
            <span class="verdict verdict-${{esc(d.value_verdict || 'normal')}}">${{d.value_verdict === 'recomendado' ? '✅ Vale la pena' : (d.value_verdict === 'revisar' ? '⚠️ Posible inflado' : '⚖️ Normal')}}</span>
            ${{d.value_reason ? `<div class="reason">${{esc(d.value_reason)}}</div>` : ''}}
          </div>
        </article>
      `).join('');
    }}

    [searchInput, storeTypeFilter, minDiscFilter, sortBy, fulfillmentFilter, verdictFilter, changesFilter, foodOnly, verifiedOnly]
      .forEach(el => el.addEventListener('input', () => {{ displayLimit = 300; render(); }}));
    loadMoreBtn.addEventListener('click', () => {{ displayLimit += 300; render(); }});
    showAllBtn.addEventListener('click', () => {{ displayLimit = 999999; render(); }});
    render();
  </script>
</body>
</html>
"""


def write_reports(
    deals: list[Deal],
    store_results: list[StoreResult],
    output_dir: Path,
    min_discount_pct: float,
    generated_at: datetime | None = None,
    update_history: bool = True,
    docs_dir: Path | None = None,
) -> dict[str, Path]:
    """Persist JSON, Markdown, HTML, and optional GitHub Pages docs/index.html."""
    now = generated_at or datetime.now(LIMA_TZ)
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / "latest_deals.json"
    prev_generated_at: datetime | None = None
    if json_path.exists():
        try:
            prev_payload = json.loads(json_path.read_text(encoding="utf-8"))
            raw_prev_ts = prev_payload.get("generated_at") if isinstance(prev_payload, dict) else None
            if isinstance(raw_prev_ts, str) and raw_prev_ts.strip():
                prev_generated_at = datetime.fromisoformat(raw_prev_ts)
        except (ValueError, OSError):
            prev_generated_at = None

    failed_stores = {r.store for r in store_results if r.status in ("error", "blocked")}
    annotate_deal_changes(deals, output_dir / "seen_deals.json", failed_stores=failed_stores)
    analyze_deals(deals, history_path=(output_dir / "price_history.json") if update_history else None)

    md_path = output_dir / "reporte_ofertas.md"
    html_path = output_dir / "reporte_ofertas.html"

    payload: dict[str, Any] = {
        "generated_at": now.isoformat(),
        "min_discount_pct": min_discount_pct,
        "stores": [r.to_dict() for r in store_results],
        "deals_count": len(deals),
        "deals": [d.to_dict() for d in deals],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(
        build_markdown_report(
            deals,
            store_results,
            now,
            min_discount_pct,
            prev_generated_at=prev_generated_at,
        ),
        encoding="utf-8",
    )
    html_content = build_html_report(
        deals,
        store_results,
        now,
        min_discount_pct,
        prev_generated_at=prev_generated_at,
    )
    html_path.write_text(html_content, encoding="utf-8")

    result_paths: dict[str, Path] = {"json": json_path, "markdown": md_path, "html": html_path}
    if docs_dir is not None:
        docs_dir.mkdir(parents=True, exist_ok=True)
        index_path = docs_dir / "index.html"
        index_path.write_text(html_content, encoding="utf-8")
        nojekyll_path = docs_dir / ".nojekyll"
        if not nojekyll_path.exists():
            nojekyll_path.write_text("", encoding="utf-8")
        result_paths["docs_index"] = index_path
    return result_paths
