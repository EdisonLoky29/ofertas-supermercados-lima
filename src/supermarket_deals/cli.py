"""CLI entry point for scraping Peruvian supermarket and retail store discounts."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from .falabella import FALABELLA_STORES, scrape_falabella_store
from .models import Deal, StoreResult
from .ngr import NGR_STORES, scrape_ngr_store
from .publisher import publish_docs_to_github
from .report import is_food_or_grocery, write_reports
from .ripley import scrape_ripley
from .vtex import VTEX_STORES, scrape_vtex_store

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
DEFAULT_DOCS_DIR = PROJECT_ROOT / "docs"
_PRINT_LOCK = threading.Lock()

STORE_TYPE_BY_NAME: dict[str, str] = {
    **{c.name: c.store_type for c in VTEX_STORES},
    **{c.name: c.store_type for c in FALABELLA_STORES},
    **{c.name: "restaurante" for c in NGR_STORES},
    "Ripley": "tienda",
}


def _log(msg: str) -> None:
    """Thread-safe unbuffered console logging."""
    with _PRINT_LOCK:
        print(msg, flush=True)


def _matches_type(store_type: str, filter_mode: str) -> bool:
    if filter_mode == "supermercados":
        return store_type == "supermercado"
    if filter_mode == "tiendas":
        return store_type == "tienda"
    if filter_mode == "restaurantes":
        return store_type == "restaurante"
    return True


def run_scrape(
    min_discount_pct: float = 10.0,
    max_pages_per_category: int = 50,
    verify_top_logistics: int = 10000,
    include_marketplace: bool = False,
    postal_code: str = "15001",
    pickup_query: str = "",
    min_stock: int = 4,
    selected_stores: set[str] | None = None,
    store_type_filter: str = "todos",
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    docs_dir: Path | None = DEFAULT_DOCS_DIR,
    quiet: bool = False,
) -> tuple[list[Deal], list[StoreResult], dict[str, Path]]:
    """Run all configured supermarket and store scrapers in parallel and write reports."""
    tasks = []
    store_results: list[StoreResult] = []
    progress_cb = None if quiet else _log

    vtex_targets = [
        cfg
        for cfg in VTEX_STORES
        if _matches_type(cfg.store_type, store_type_filter)
        and (
            cfg.name.lower() in selected_stores
            if selected_stores
            else cfg.enabled_by_default
        )
    ]
    falabella_targets = [
        cfg
        for cfg in FALABELLA_STORES
        if _matches_type(cfg.store_type, store_type_filter)
        and (not selected_stores or cfg.name.lower() in selected_stores)
    ]
    ngr_targets = [
        cfg
        for cfg in NGR_STORES
        if _matches_type("restaurante", store_type_filter)
        and (not selected_stores or cfg.name.lower() in selected_stores)
    ]
    run_ripley = _matches_type("tienda", store_type_filter) and (
        not selected_stores or "ripley" in selected_stores
    )

    total_stores = len(vtex_targets) + len(falabella_targets) + len(ngr_targets) + (1 if run_ripley else 0)
    if not quiet:
        _log(
            f"Iniciando extracción en {total_stores} tienda(s) "
            f"(CP {postal_code}, descuento >= {min_discount_pct:.0f}%)..."
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        for cfg in vtex_targets:
            tasks.append(
                pool.submit(
                    scrape_vtex_store,
                    cfg,
                    min_discount_pct=min_discount_pct,
                    max_pages_per_category=max_pages_per_category,
                    verify_top_logistics=verify_top_logistics,
                    include_marketplace=include_marketplace,
                    postal_code=postal_code,
                    pickup_query=pickup_query or None,
                    min_stock=min_stock,
                    progress_cb=progress_cb,
                )
            )
        for cfg in falabella_targets:
            tasks.append(
                pool.submit(
                    scrape_falabella_store,
                    cfg,
                    min_discount_pct=min_discount_pct,
                    include_marketplace=include_marketplace,
                    progress_cb=progress_cb,
                )
            )
        for cfg in ngr_targets:
            tasks.append(
                pool.submit(
                    scrape_ngr_store,
                    cfg,
                    min_discount_pct=min_discount_pct,
                    progress_cb=progress_cb,
                )
            )
        if run_ripley:
            tasks.append(
                pool.submit(
                    scrape_ripley,
                    min_discount_pct=min_discount_pct,
                    include_marketplace=include_marketplace,
                    progress_cb=progress_cb,
                )
            )

        for fut in as_completed(tasks):
            store_results.append(fut.result())

    store_results.sort(key=lambda r: (r.store_type, r.store))
    all_deals: list[Deal] = []
    for res in store_results:
        all_deals.extend(res.deals)

    all_deals.sort(key=lambda d: (d.discount_pct, d.savings), reverse=True)
    if not quiet:
        _log("Generando reportes JSON, Markdown y HTML...")
    paths = write_reports(
        all_deals,
        store_results,
        output_dir=output_dir,
        min_discount_pct=min_discount_pct,
        docs_dir=docs_dir,
    )
    return all_deals, store_results, paths


def _acquire_run_lock(output_dir: Path) -> object | None:
    """Acquire a non-blocking cross-process lockfile so two scrapes never overlap."""
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / ".scrape.lock"
    fh = lock_path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute scraping, and print a concise summary."""
    parser = argparse.ArgumentParser(
        description="Extrae mejores descuentos en supermercados y tiendas de Lima (recojo en tienda / delivery gratis)."
    )
    parser.add_argument(
        "--min-discount",
        type=float,
        default=10.0,
        help="Porcentaje mínimo de descuento (default: 10).",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=50,
        help="Páginas (de 50 productos) a consultar por categoría VTEX (default: 50).",
    )
    parser.add_argument(
        "--verify-logistics",
        type=int,
        default=10000,
        help="Cantidad máxima de ofertas por tienda VTEX a verificar en tiempo real (default: 10000).",
    )
    parser.add_argument(
        "--postal-code",
        type=str,
        default="15001",
        help="Código postal de Lima para verificar stock y envío/recojo (ej: 15103 SMP/Angélica Gamarra, 15301 Los Olivos, 15088 San Miguel; default: 15001).",
    )
    parser.add_argument(
        "--pickup",
        type=str,
        default="",
        help="Nombre parcial del local de retiro preferido (ej: 'Angelica Gamarra', 'San Miguel').",
    )
    parser.add_argument(
        "--min-stock",
        type=int,
        default=4,
        help="Stock mínimo en catálogo para evitar últimas unidades agotadas (default: 4).",
    )
    parser.add_argument(
        "--stores",
        type=str,
        default="",
        help="Lista separada por comas (ej: Metro,Wong,Plaza Vea,Tottus,Saga Falabella,Ripley,Oechsle,Promart,Sodimac).",
    )
    parser.add_argument(
        "--store-type",
        choices=("todos", "supermercados", "tiendas", "restaurantes"),
        default="todos",
        help="Filtrar ejecución por tipo: todos, supermercados, tiendas o restaurantes (default: todos).",
    )
    parser.add_argument(
        "--include-marketplace",
        action="store_true",
        help="Incluir vendedores marketplace terceros además de tienda oficial (1P).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Carpeta donde guardar latest_deals.json, reporte_ofertas.md y reporte_ofertas.html.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Ocultar progreso en tiempo real y mostrar solo el resumen final.",
    )
    parser.add_argument(
        "--reanalyze",
        action="store_true",
        help="Re-analizar el latest_deals.json existente sin volver a consultar internet.",
    )
    parser.add_argument(
        "--git-push",
        action="store_true",
        help="Confirmar y subir docs/index.html a GitHub Pages automáticamente al finalizar.",
    )
    args = parser.parse_args(argv)

    if args.reanalyze:
        json_path = args.output_dir / "latest_deals.json"
        if not json_path.exists():
            print(f"No existe {json_path}", flush=True)
            return 1
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        deals = []
        for item in raw.get("deals") or []:
            filtered = {k: v for k, v in item.items() if k in Deal.__dataclass_fields__}
            filtered.setdefault(
                "store_type", STORE_TYPE_BY_NAME.get(filtered.get("store", ""), "supermercado")
            )
            deals.append(Deal(**filtered))
        results = [
            StoreResult(
                store=s["store"],
                base_url=s["base_url"],
                status=s["status"],
                store_type=s.get("store_type") or STORE_TYPE_BY_NAME.get(s["store"], "supermercado"),
                deals=[d for d in deals if d.store == s["store"]],
                categories_scanned=s.get("categories_scanned", 0),
                raw_products_seen=s.get("raw_products_seen", 0),
                error_message=s.get("error_message", ""),
            )
            for s in raw.get("stores") or []
        ]
        gen_dt = datetime.fromisoformat(raw["generated_at"]) if raw.get("generated_at") else None
        paths = write_reports(
            deals,
            results,
            output_dir=args.output_dir,
            min_discount_pct=float(raw.get("min_discount_pct") or args.min_discount),
            generated_at=gen_dt,
            update_history=False,
            docs_dir=DEFAULT_DOCS_DIR,
        )
    else:
        lock_fh = _acquire_run_lock(args.output_dir)
        if lock_fh is None:
            print("Ya hay otra ejecución en curso; saliendo para evitar duplicados.", flush=True)
            return 0
        try:
            selected = (
                {s.strip().lower() for s in args.stores.split(",") if s.strip()}
                if args.stores.strip()
                else None
            )

            deals, results, paths = run_scrape(
                min_discount_pct=args.min_discount,
                max_pages_per_category=args.pages,
                verify_top_logistics=args.verify_logistics,
                include_marketplace=args.include_marketplace,
                postal_code=args.postal_code,
                pickup_query=args.pickup,
                min_stock=args.min_stock,
                selected_stores=selected,
                store_type_filter=args.store_type,
                output_dir=args.output_dir,
                docs_dir=DEFAULT_DOCS_DIR,
                quiet=args.quiet,
            )
        finally:
            try:
                lock_fh.close()
            except OSError:
                pass

    print("\n=== Resumen por tienda ===", flush=True)
    for res in results:
        msg = f" | {res.error_message}" if res.error_message else ""
        kind = (
            "super"
            if res.store_type == "supermercado"
            else ("comida" if res.store_type == "restaurante" else "tienda")
        )
        print(
            f"- {res.store:<14} ({kind:<6}) | estado={res.status:<7} | cats={res.categories_scanned:<2} "
            f"| ofertas={len(res.deals)}{msg}",
            flush=True,
        )

    print(f"\nTotal ofertas vigentes calificadas (>= {args.min_discount:.0f}%): {len(deals)}", flush=True)
    recommended = [d for d in deals if d.value_verdict == "recomendado"]
    flagged = [d for d in deals if d.value_verdict == "revisar"]
    print(f"Análisis de valor: {len(recommended)} ✅ Vale la pena | {len(flagged)} ⚠️ Posible precio inflado/revisar", flush=True)
    food_deals = [
        d
        for d in deals
        if d.store_type == "supermercado"
        and is_food_or_grocery(d.category)
        and "ropero" not in d.name.lower()
    ]
    if food_deals:
        print(f"\nTop 10 en Comida, Abarrotes y Bebidas ({len(food_deals)} encontradas):", flush=True)
        for idx, d in enumerate(food_deals[:10], start=1):
            print(
                f"{idx:>2}. [{d.store}] -{d.discount_pct:.0f}% | S/ {d.sale_price:.2f} "
                f"(antes S/ {d.list_price:.2f}) | {d.unit_price_label or '-'} | {d.value_verdict} | {d.name[:45]}",
                flush=True,
            )

    if deals:
        print("\nTop 10 mejores descuentos (Todas las categorías):", flush=True)
        for idx, d in enumerate(deals[:10], start=1):
            print(
                f"{idx:>2}. [{d.store}] -{d.discount_pct:.0f}% | S/ {d.sale_price:.2f} "
                f"(antes S/ {d.list_price:.2f}) | {d.name[:60]} | {d.logistics_note}",
                flush=True,
            )

    print("\nArchivos generados:", flush=True)
    for kind, path in paths.items():
        print(f"- {kind}: {path}", flush=True)

    if args.git_push:
        ok, msg = publish_docs_to_github(PROJECT_ROOT)
        print(f"\n[GitHub Pages] {msg}", flush=True)
        if not ok:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
