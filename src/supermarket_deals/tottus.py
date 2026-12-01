"""Backwards-compatible Tottus entry point delegating to falabella.py."""

from __future__ import annotations

from typing import Any, Callable

from .falabella import (
    FALABELLA_STORES,
    parse_falabella_next_data,
    parse_falabella_results_list,
    scrape_falabella_store,
)
from .models import Deal, StoreResult

TOTTUS_CONFIG = FALABELLA_STORES[0]
TOTTUS_BASE_URL = TOTTUS_CONFIG.base_url


def parse_tottus_results_list(
    results: list[dict[str, Any]],
    category_name: str,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Parse Falabella/Tottus JSON results entries into Deal objects."""
    return parse_falabella_results_list(
        results, category_name=category_name, config=TOTTUS_CONFIG, min_discount_pct=min_discount_pct
    )


def parse_tottus_next_data(
    html_doc: str,
    category_name: str,
    min_discount_pct: float = 10.0,
) -> list[Deal]:
    """Extract discounted products from Tottus __NEXT_DATA__ HTML."""
    return parse_falabella_next_data(
        html_doc, category_name=category_name, config=TOTTUS_CONFIG, min_discount_pct=min_discount_pct
    )


def scrape_tottus(
    min_discount_pct: float = 10.0,
    include_marketplace: bool = False,
    timeout: float = 10.0,
    progress_cb: Callable[[str], None] | None = None,
) -> StoreResult:
    """Scrape discounted deals from Tottus Peru."""
    return scrape_falabella_store(
        TOTTUS_CONFIG,
        min_discount_pct=min_discount_pct,
        include_marketplace=include_marketplace,
        timeout=timeout,
        progress_cb=progress_cb,
    )
