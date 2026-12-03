"""Data models for supermarket deals and store scrape results."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class Deal:
    """Represents a discounted product from a Peruvian supermarket."""

    store: str
    product_id: str
    sku_id: str
    name: str
    brand: str
    category: str
    list_price: float
    sale_price: float
    discount_pct: float
    savings: float
    url: str
    store_type: str = "supermercado"  # "supermercado" | "tienda"
    image_url: str = ""
    seller_name: str = ""
    is_official_seller: bool = True
    pickup_available: bool | None = None
    free_delivery: bool | None = None
    availability_verified: bool = False
    is_available: bool = True
    unit_multiplier: float = 1.0
    stock: int | None = None
    logistics_note: str = ""
    unit_price_label: str = ""
    value_verdict: str = "normal"  # "recomendado", "normal", "revisar"
    value_reason: str = ""
    fulfillment_type: str = "gratis"  # "gratis" | "delivery_pagado"
    is_new_deal: bool = False
    price_dropped: bool = False
    price_increased: bool = False
    prev_sale_price: float | None = None

    @property
    def unique_key(self) -> str:
        """Return a stable identifier for deduplication across runs."""
        return f"{self.store}:{self.sku_id or self.product_id}"

    @property
    def qualifies_fulfillment(self) -> bool:
        """Return True only when stock is available and pickup or free delivery qualifies."""
        if not self.is_available:
            return False
        if self.availability_verified:
            return self.pickup_available is True or self.free_delivery is True
        if self.pickup_available is False and self.free_delivery is not True:
            return False
        return self.is_official_seller

    def to_dict(self) -> dict[str, Any]:
        """Serialize deal to a JSON-friendly dictionary."""
        return asdict(self)


@dataclass(slots=True)
class StoreResult:
    """Summary of scraping outcome for a single supermarket."""

    store: str
    base_url: str
    status: str  # "ok", "partial", "blocked", "error"
    store_type: str = "supermercado"
    deals: list[Deal] = field(default_factory=list)
    categories_scanned: int = 0
    raw_products_seen: int = 0
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize store summary without duplicating full deal payloads."""
        return {
            "store": self.store,
            "base_url": self.base_url,
            "status": self.status,
            "store_type": self.store_type,
            "deals_count": len(self.deals),
            "categories_scanned": self.categories_scanned,
            "raw_products_seen": self.raw_products_seen,
            "error_message": self.error_message,
        }
