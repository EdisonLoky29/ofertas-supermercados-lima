"""Unit tests for supermarket discount parsing, logistics verification, and reporting."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from supermarket_deals.analyzer import analyze_deals, extract_unit_price  # noqa: E402
from supermarket_deals.falabella import FALABELLA_STORES, parse_falabella_results_list  # noqa: E402
from supermarket_deals.models import Deal, StoreResult  # noqa: E402
from supermarket_deals.ngr import NGR_STORES, parse_ngr_html  # noqa: E402
from supermarket_deals.publisher import find_git_executable, publish_docs_to_github  # noqa: E402
from supermarket_deals.report import get_lima_tz, is_food_or_grocery, write_reports  # noqa: E402
from supermarket_deals.ripley import parse_ripley_html, parse_ripley_products_list  # noqa: E402
from supermarket_deals.tottus import parse_tottus_next_data  # noqa: E402
from supermarket_deals.vtex import (  # noqa: E402
    VtexStoreConfig,
    build_vtex_segment_cookie,
    compute_discount_pct,
    match_pickup_point,
    parse_simulation_logistics,
    parse_simulation_result,
    parse_vtex_product,
    select_balanced_candidates,
)


class SupermarketScraperTests(unittest.TestCase):
    """Verify parsers, stock/price simulation filtering, and report outputs."""

    def test_compute_discount_pct(self) -> None:
        self.assertEqual(compute_discount_pct(100.0, 60.0), 40.0)
        self.assertEqual(compute_discount_pct(0.0, 10.0), 0.0)
        self.assertEqual(compute_discount_pct(50.0, 55.0), 0.0)

    def test_parse_vtex_product_filters_and_selects_official_seller(self) -> None:
        store = VtexStoreConfig(name="Metro", base_url="https://www.metro.pe")
        raw_product = {
            "productId": "101",
            "productName": "Aceite Vegetal Primor 900ml",
            "brand": "Primor",
            "categories": ["/Abarrotes/Aceites/"],
            "link": "/aceite-primor-900ml/p",
            "items": [
                {
                    "itemId": "5001",
                    "name": "Aceite Primor 900ml",
                    "images": [{"imageUrl": "https://img.example/primor.jpg"}],
                    "sellers": [
                        {
                            "sellerId": "999",
                            "sellerName": "Vendedor Externo",
                            "sellerDefault": False,
                            "commertialOffer": {
                                "AvailableQuantity": 5,
                                "ListPrice": 20.0,
                                "Price": 8.0,
                            },
                        },
                        {
                            "sellerId": "1",
                            "sellerName": "Metro",
                            "sellerDefault": True,
                            "commertialOffer": {
                                "AvailableQuantity": 12,
                                "ListPrice": 15.0,
                                "Price": 9.0,
                            },
                        },
                    ],
                }
            ],
        }
        deal = parse_vtex_product(raw_product, store, min_discount_pct=30.0)
        self.assertIsNotNone(deal)
        assert deal is not None
        self.assertTrue(deal.is_official_seller)
        self.assertEqual(deal.discount_pct, 40.0)
        self.assertEqual(deal.savings, 6.0)
        self.assertEqual(deal.url, "https://www.metro.pe/aceite-primor-900ml/p")
        self.assertEqual(deal.category, "Abarrotes")

    def test_parse_vtex_product_skips_out_of_stock_or_low_discount(self) -> None:
        store = VtexStoreConfig(name="Wong", base_url="https://www.wong.pe")
        out_of_stock = {
            "productId": "102",
            "productName": "Café",
            "items": [
                {
                    "itemId": "5002",
                    "sellers": [
                        {
                            "sellerId": "1",
                            "commertialOffer": {
                                "AvailableQuantity": 0,
                                "ListPrice": 40.0,
                                "Price": 15.0,
                            },
                        }
                    ],
                }
            ],
        }
        self.assertIsNone(parse_vtex_product(out_of_stock, store, min_discount_pct=30.0))

    def test_parse_vtex_product_rejects_expired_offer_and_builds_region_cookie(self) -> None:
        store = VtexStoreConfig(name="Metro", base_url="https://www.metro.pe")
        expired = {
            "productId": "103",
            "productName": "Panetón vencido",
            "items": [
                {
                    "itemId": "5003",
                    "sellers": [
                        {
                            "sellerId": "1",
                            "commertialOffer": {
                                "AvailableQuantity": 5,
                                "ListPrice": 30.0,
                                "Price": 10.0,
                                "PriceValidUntil": "2026-11-26T23:59:59Z",
                            },
                        }
                    ],
                }
            ],
        }
        now_utc = datetime(2026, 11, 27, 17, 0, tzinfo=timezone.utc)
        self.assertIsNone(parse_vtex_product(expired, store, min_discount_pct=30.0, now_utc=now_utc))
        cookie = build_vtex_segment_cookie("SW123")
        self.assertTrue(len(cookie) > 10)

    def test_min_stock_and_match_pickup_point(self) -> None:
        store = VtexStoreConfig(name="Metro", base_url="https://www.metro.pe")
        low_stock = {
            "productId": "104",
            "productName": "Juguete Últimas Unidades",
            "items": [
                {
                    "itemId": "5004",
                    "sellers": [
                        {
                            "sellerId": "1",
                            "commertialOffer": {
                                "AvailableQuantity": 2,
                                "ListPrice": 20.0,
                                "Price": 3.0,
                            },
                        }
                    ],
                }
            ],
        }
        self.assertIsNone(parse_vtex_product(low_stock, store, min_discount_pct=30.0, min_stock=4))
        pickup_payload = {
            "items": [
                {
                    "pickupPoint": {
                        "friendlyName": "Metro Angélica Gamarra",
                        "address": {"geoCoordinates": [-77.0815, -12.0042]},
                    }
                }
            ]
        }
        matched = match_pickup_point(pickup_payload, "angelica gamarra")
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched[0], "Metro Angélica Gamarra")

    def test_parse_simulation_logistics_available_and_empty_slas(self) -> None:
        payload = {
            "items": [{"availability": "available", "price": 990, "listPrice": 1990}],
            "logisticsInfo": [
                {
                    "slas": [
                        {
                            "deliveryChannel": "pickup-in-point",
                            "price": 0,
                            "pickupStoreInfo": {"friendlyName": "Wong San Miguel"},
                        },
                        {"deliveryChannel": "delivery", "price": 990},
                    ]
                }
            ],
        }
        pickup, free_del, note = parse_simulation_logistics(payload)
        self.assertTrue(pickup)
        self.assertFalse(free_del)
        self.assertIn("Wong San Miguel", note)
        self.assertIn("Delivery desde S/ 9.90", note)

        unavailable_payload = {
            "items": [{"availability": "withoutStock", "price": 90}],
            "logisticsInfo": [{"slas": []}],
        }
        parsed = parse_simulation_result(unavailable_payload, fallback_list_price=14.99)
        self.assertFalse(parsed["is_available"])
        self.assertFalse(parsed["pickup_available"])
        self.assertFalse(parsed["free_delivery"])

    def test_parse_simulation_result_normalizes_weighted_unit_multiplier(self) -> None:
        # Simulates Metro weighted SKU: price=29 (0.1 kg => S/ 2.90/kg), listPrice=479 (already 1 kg => S/ 4.79/kg)
        lemon_payload = {
            "items": [
                {
                    "availability": "available",
                    "price": 29,
                    "listPrice": 479,
                    "unitMultiplier": 0.1,
                }
            ],
            "logisticsInfo": [
                {"slas": [{"deliveryChannel": "pickup-in-point", "price": 0}]}
            ],
        }
        lemon = parse_simulation_result(lemon_payload, fallback_list_price=4.79, unit_multiplier=0.1)
        self.assertTrue(lemon["is_available"])
        self.assertEqual(lemon["sale_price"], 2.90)
        self.assertEqual(lemon["list_price"], 4.79)
        self.assertEqual(compute_discount_pct(lemon["list_price"], lemon["sale_price"]), 39.46)

        # Pera at S/ 1.02 per 0.1kg = S/ 10.20/kg vs S/ 4.99/kg => 0% discount (not 89%)
        pear_payload = {
            "items": [{"availability": "available", "price": 102, "listPrice": 499, "unitMultiplier": 0.1}],
            "logisticsInfo": [{"slas": [{"deliveryChannel": "pickup-in-point", "price": 0}]}],
        }
        pear = parse_simulation_result(pear_payload, fallback_list_price=4.99, unit_multiplier=0.1)
        self.assertEqual(pear["sale_price"], 10.20)
        self.assertEqual(pear["list_price"], 4.99)
        self.assertEqual(compute_discount_pct(pear["list_price"], pear["sale_price"]), 0.0)

        no_price_payload = {
            "items": [{"availability": "available", "price": 0, "sellingPrice": 0}],
            "logisticsInfo": [{"slas": [{"deliveryChannel": "pickup-in-point", "price": 0}]}],
        }
        no_price = parse_simulation_result(no_price_payload, fallback_list_price=10.0)
        self.assertFalse(no_price["is_available"])
        self.assertIsNone(no_price["sale_price"])

    def test_deal_qualifies_fulfillment_rejects_unavailable_or_no_free_option(self) -> None:
        stale_deal = Deal(
            store="Wong",
            product_id="1045089",
            sku_id="1045089",
            name="Bowl Krea Ramekin",
            brand="Krea",
            category="Hogar",
            list_price=14.99,
            sale_price=0.90,
            discount_pct=94.0,
            savings=14.09,
            url="https://www.wong.pe/bowl/p",
            availability_verified=True,
            is_available=False,
            pickup_available=False,
            free_delivery=False,
        )
        self.assertFalse(stale_deal.qualifies_fulfillment)

        paid_delivery_only = Deal(
            store="Wong",
            product_id="2",
            sku_id="2",
            name="Producto solo delivery pagado",
            brand="Marca",
            category="Hogar",
            list_price=20.0,
            sale_price=10.0,
            discount_pct=50.0,
            savings=10.0,
            url="https://www.wong.pe/prod/p",
            availability_verified=True,
            is_available=True,
            pickup_available=False,
            free_delivery=False,
        )
        self.assertFalse(paid_delivery_only.qualifies_fulfillment)

    def test_select_balanced_candidates_includes_groceries_alongside_bazar(self) -> None:
        bazar = [
            Deal(
                store="Metro",
                product_id=f"B{i}",
                sku_id=f"B{i}",
                name=f"Juguete {i}",
                brand="Krea",
                category="Juguetería",
                list_price=100.0,
                sale_price=15.0,
                discount_pct=85.0,
                savings=85.0,
                url="https://www.metro.pe/b",
            )
            for i in range(20)
        ]
        groceries = [
            Deal(
                store="Metro",
                product_id=f"A{i}",
                sku_id=f"A{i}",
                name=f"Arroz {i}",
                brand="Costeño",
                category="Abarrotes",
                list_price=20.0,
                sale_price=13.0,
                discount_pct=35.0,
                savings=7.0,
                url="https://www.metro.pe/a",
            )
            for i in range(5)
        ]
        selected = select_balanced_candidates([*bazar, *groceries], limit=10, per_category=5)
        cats = {d.category for d in selected}
        self.assertIn("Abarrotes", cats)
        self.assertIn("Juguetería", cats)
        self.assertTrue(is_food_or_grocery("Abarrotes"))
        self.assertFalse(is_food_or_grocery("Juguetería"))

    def test_parse_tottus_next_data(self) -> None:
        next_data = {
            "props": {
                "pageProps": {
                    "results": [
                        {
                            "productId": "T1",
                            "skuId": "T1-SKU",
                            "displayName": "Detergente Bolívar 2.6kg",
                            "brand": "Bolívar",
                            "url": "/tottus-pe/articulo/T1",
                            "sellerName": "Tottus",
                            "multipurposeIcons": ["Retira en tienda", "Envío gratis"],
                            "prices": [
                                {"type": "eventPrice", "price": ["24.90"]},
                                {"type": "normalPrice", "price": ["49.80"]},
                            ],
                        },
                        {
                            "productId": "T2",
                            "skuId": "T2-OOS",
                            "displayName": "Producto Agotado",
                            "brand": "Tottus",
                            "url": "/tottus-pe/articulo/T2",
                            "isOutOfStock": True,
                            "prices": [
                                {"type": "eventPrice", "price": ["10.00"]},
                                {"type": "normalPrice", "price": ["20.00"]},
                            ],
                        },
                    ]
                }
            }
        }
        html_doc = (
            "<html><body>"
            f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script>'
            "</body></html>"
        )
        deals = parse_tottus_next_data(html_doc, category_name="Limpieza", min_discount_pct=30.0)
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0].discount_pct, 50.0)
        self.assertTrue(deals[0].pickup_available)
        self.assertTrue(deals[0].free_delivery)

    def test_write_reports_and_change_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            now = datetime(2026, 11, 27, 15, 0, tzinfo=get_lima_tz())
            deal = Deal(
                store="Plaza Vea",
                product_id="P1",
                sku_id="SKU1",
                name="Arroz Extra 5kg",
                brand="Costeño",
                category="Abarrotes",
                list_price=30.0,
                sale_price=18.0,
                discount_pct=40.0,
                savings=12.0,
                url="https://www.plazavea.com.pe/arroz-5kg/p",
                availability_verified=True,
                is_available=True,
                pickup_available=True,
                free_delivery=False,
                logistics_note="Recojo en tienda",
            )
            res = StoreResult(
                store="Plaza Vea",
                base_url="https://www.plazavea.com.pe",
                status="ok",
                deals=[deal],
                categories_scanned=10,
                raw_products_seen=200,
            )
            paths = write_reports([deal], [res], out_dir, min_discount_pct=30.0, generated_at=now)
            self.assertTrue(deal.is_new_deal)
            self.assertTrue(paths["json"].exists())
            self.assertTrue(paths["markdown"].exists())
            self.assertTrue(paths["html"].exists())
            self.assertIn("Arroz Extra 5kg", paths["html"].read_text(encoding="utf-8"))
            self.assertIn("-40%", paths["markdown"].read_text(encoding="utf-8"))

            # Second run 1 hour later: deal drops price and a new deal appears
            later = datetime(2026, 11, 27, 16, 0, tzinfo=get_lima_tz())
            deal_dropped = Deal(
                store="Plaza Vea",
                product_id="P1",
                sku_id="SKU1",
                name="Arroz Extra 5kg",
                brand="Costeño",
                category="Abarrotes",
                list_price=30.0,
                sale_price=15.0,
                discount_pct=50.0,
                savings=15.0,
                url="https://www.plazavea.com.pe/arroz-5kg/p",
                availability_verified=True,
                is_available=True,
                pickup_available=True,
                logistics_note="Recojo en tienda",
            )
            deal_new = Deal(
                store="Metro",
                product_id="M2",
                sku_id="SKU2",
                name="Aceite Primor 1L",
                brand="Primor",
                category="Abarrotes",
                list_price=12.0,
                sale_price=8.0,
                discount_pct=33.3,
                savings=4.0,
                url="https://www.metro.pe/aceite/p",
                availability_verified=True,
                is_available=True,
                pickup_available=True,
                logistics_note="Recojo en tienda",
            )
            paths2 = write_reports([deal_dropped, deal_new], [res], out_dir, min_discount_pct=30.0, generated_at=later)
            html2 = paths2["html"].read_text(encoding="utf-8")
            md2 = paths2["markdown"].read_text(encoding="utf-8")
            self.assertTrue(deal_dropped.price_dropped)
            self.assertFalse(deal_dropped.is_new_deal)
            self.assertEqual(deal_dropped.prev_sale_price, 18.0)
            self.assertTrue(deal_new.is_new_deal)
            self.assertIn("recentChangesSection", html2)
            self.assertIn("changesFilter", html2)
            self.assertIn("Solo subieron de precio", html2)
            self.assertIn("Comparado con 27/11 15:00 → 16:00", html2)
            self.assertIn("15:00 → 16:00", md2)

            # Third run: deal_new stays same price, deal_dropped goes up in price
            later3 = datetime(2026, 11, 27, 17, 0, tzinfo=get_lima_tz())
            deal_up = Deal(
                store="Plaza Vea",
                product_id="P1",
                sku_id="SKU1",
                name="Arroz Extra 5kg",
                brand="Costeño",
                category="Abarrotes",
                list_price=30.0,
                sale_price=19.0,
                discount_pct=36.7,
                savings=11.0,
                url="https://www.plazavea.com.pe/arroz-5kg/p",
                availability_verified=True,
                is_available=True,
                pickup_available=True,
                logistics_note="Recojo en tienda",
            )
            deal_same = Deal(
                store="Metro",
                product_id="M2",
                sku_id="SKU2",
                name="Aceite Primor 1L",
                brand="Primor",
                category="Abarrotes",
                list_price=12.0,
                sale_price=8.0,
                discount_pct=33.3,
                savings=4.0,
                url="https://www.metro.pe/aceite/p",
                availability_verified=True,
                is_available=True,
                pickup_available=True,
                logistics_note="Recojo en tienda",
            )
            write_reports([deal_up, deal_same], [res], out_dir, min_discount_pct=30.0, generated_at=later3)
            self.assertTrue(deal_up.price_increased)
            self.assertEqual(deal_up.prev_sale_price, 15.0)
            self.assertFalse(deal_same.is_new_deal)
            self.assertFalse(deal_same.price_dropped)
            self.assertFalse(deal_same.price_increased)

    def test_analyzer_unit_price_cross_store_and_inflated_detection(self) -> None:
        label, val, kind = extract_unit_price("Nuggets de Pechuga de Pollo Braedt 330g", 7.25)
        self.assertEqual(kind, "kg")
        self.assertAlmostEqual(val or 0.0, 21.97, places=2)
        self.assertEqual(label, "S/ 21.97/kg")

        metro_iron = Deal(
            store="Metro",
            product_id="I1",
            sku_id="I1",
            name="Plancha a Vapor Nex ANTIAD1500",
            brand="Nex",
            category="Electrohogar",
            list_price=117.0,
            sale_price=29.0,
            discount_pct=75.2,
            savings=88.0,
            url="https://metro.pe/i1",
        )
        wong_iron = Deal(
            store="Wong",
            product_id="I2",
            sku_id="I2",
            name="Plancha a Vapor Nex ANTIAD1500",
            brand="Nex",
            category="Electrohogar",
            list_price=117.0,
            sale_price=49.9,
            discount_pct=57.3,
            savings=67.1,
            url="https://wong.pe/i2",
        )
        braedt_nuggets = Deal(
            store="Metro",
            product_id="N1",
            sku_id="N1",
            name="Nuggets de Pechuga de Pollo Braedt 330g",
            brand="Braedt",
            category="Carnes, Aves y Pescados",
            list_price=14.5,
            sale_price=7.25,
            discount_pct=50.0,
            savings=7.25,
            url="https://metro.pe/n1",
        )
        glitch_phone = Deal(
            store="Ripley",
            product_id="G1",
            sku_id="G1",
            name="IPHONE 15 128GB",
            brand="APPLE",
            category="Tecnología",
            list_price=3299.0,
            sale_price=3.0,
            discount_pct=99.9,
            savings=3296.0,
            url="https://simple.ripley.com.pe/g1",
        )
        samsung_tv = Deal(
            store="Saga Falabella",
            product_id="S1",
            sku_id="S1",
            name="Smart TV Samsung 55",
            brand="Samsung",
            category="Tecnología",
            list_price=2000.0,
            sale_price=1300.0,
            discount_pct=35.0,
            savings=700.0,
            url="https://www.falabella.com.pe/s1",
        )
        analyze_deals([metro_iron, wong_iron, braedt_nuggets, glitch_phone, samsung_tv], history_path=None)
        self.assertEqual(wong_iron.value_verdict, "revisar")
        self.assertIn("Más barato en Metro", wong_iron.value_reason)
        self.assertEqual(metro_iron.value_verdict, "revisar")  # private label >=65% + high MSRP
        self.assertEqual(braedt_nuggets.value_verdict, "recomendado")
        self.assertIn("Marca reconocida", braedt_nuggets.value_reason)
        self.assertEqual(glitch_phone.value_verdict, "revisar")
        self.assertIn("Posible error de precio", glitch_phone.value_reason)
        self.assertEqual(samsung_tv.value_verdict, "recomendado")
        self.assertIn("Vale totalmente la pena", samsung_tv.value_reason)

    def test_write_reports_docs_index_and_git_publish(self) -> None:
        from unittest.mock import MagicMock, patch

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ".git").mkdir()
            docs_dir = repo / "docs"
            out_dir = repo / "output"
            now = datetime(2026, 11, 30, 9, 45, tzinfo=get_lima_tz())
            paths = write_reports([], [], out_dir, min_discount_pct=30.0, generated_at=now, docs_dir=docs_dir)
            self.assertTrue(paths["docs_index"].exists())
            self.assertTrue((docs_dir / ".nojekyll").exists())

            def fake_run(cmd, **kwargs):
                res = MagicMock()
                if "remote" in cmd:
                    res.returncode, res.stdout, res.stderr = 0, "origin\n", ""
                elif "diff" in cmd:
                    res.returncode, res.stdout, res.stderr = 1, "", ""  # has staged changes
                else:
                    res.returncode, res.stdout, res.stderr = 0, "", ""
                return res

            with patch("supermarket_deals.publisher.find_git_executable", return_value="git.exe"), patch(
                "supermarket_deals.publisher.subprocess.run", side_effect=fake_run
            ) as mock_run:
                ok, msg = publish_docs_to_github(repo)
                self.assertTrue(ok, msg)
                self.assertIn("Publicado en GitHub Pages", msg)
                called_cmds = [" ".join(c.args[0]) for c in mock_run.call_args_list]
                self.assertTrue(any("commit" in c for c in called_cmds))
                self.assertTrue(any("push" in c for c in called_cmds))

    def test_falabella_saga_sodimac_and_ripley_parsers(self) -> None:
        saga_cfg = next(c for c in FALABELLA_STORES if c.name == "Saga Falabella")
        saga_deals = parse_falabella_results_list(
            [
                {
                    "productId": "F1",
                    "skuId": "F1-S",
                    "displayName": "Zapatillas Running",
                    "brand": "Nike",
                    "url": "/falabella-pe/product/F1",
                    "sellerName": "Falabella",
                    "prices": [
                        {"type": "eventPrice", "price": ["199.00"]},
                        {"type": "normalPrice", "price": ["399.00"]},
                    ],
                },
                {
                    "productId": "F2",
                    "skuId": "F2-S",
                    "displayName": "Reloj Externo",
                    "sellerName": "Tienda Externa SAC",
                    "prices": [
                        {"type": "eventPrice", "price": ["50.00"]},
                        {"type": "normalPrice", "price": ["100.00"]},
                    ],
                },
            ],
            category_name="Moda Hombre",
            config=saga_cfg,
            min_discount_pct=10.0,
        )
        self.assertEqual(len(saga_deals), 2)
        self.assertEqual(saga_deals[0].store_type, "tienda")
        self.assertTrue(saga_deals[0].is_official_seller)
        self.assertFalse(saga_deals[1].is_official_seller)

        ripley_html = (
            '<html><script>window.__PRELOADED_STATE__ = {"catalog": {"products": ['
            '{"partNumber": "20001", "name": "Casaca Denim; edición limitada", "brand": "Index", '
            '"url": "/casaca-denim-20001", "isMarketplaceProduct": false, '
            '"isAvailableForPickup": true, '
            '"prices": {"listPrice": 200.0, "offerPrice": 99.0}}'
            ']}};</script></html>'
        )
        ripley_deals = parse_ripley_html(ripley_html, category_name="Moda Mujer", min_discount_pct=10.0)
        self.assertEqual(len(ripley_deals), 1)
        self.assertEqual(ripley_deals[0].store, "Ripley")
        self.assertEqual(ripley_deals[0].store_type, "tienda")
        self.assertTrue(ripley_deals[0].pickup_available)
        self.assertEqual(ripley_deals[0].discount_pct, 50.5)

        out_of_stock_ripley = parse_ripley_products_list(
            [{"partNumber": "X", "name": "Sin stock", "isOutOfStock": True, "prices": {"listPrice": 100, "offerPrice": 40}}],
            category_name="Hogar",
        )
        self.assertEqual(out_of_stock_ripley, [])

        ripley_next_html = (
            '<html><script id="__NEXT_DATA__" type="application/json">'
            '{"props":{"pageProps":{"findabilityProps":{"data":{"products":['
            '{"code":"uuid-1","sku":"2065374062748","name":"CELULAR SAMSUNG GALAXY A57 5G 256GB","brand":"SAMSUNG",'
            '"masterPriceNumber":2249,"priceNumber":1899,"ripleyPriceNumber":1799,"discountSalePrice":16,'
            '"discount":20,"inStock":true,"seller":"RIPLEY",'
            '"badgesMiddle":[{"tag":"envio_gratis_desarrollo","label":"Envío gratis"}],'
            '"primaryImage":"//home.ripley.com.pe/img.jpg"}'
            ']}}}}}</script></html>'
        )
        ripley_next = parse_ripley_html(ripley_next_html, category_name="Tecnología", min_discount_pct=10.0)
        self.assertEqual(len(ripley_next), 1)
        self.assertEqual(ripley_next[0].brand, "SAMSUNG")
        self.assertEqual(ripley_next[0].sale_price, 1899.0)
        self.assertEqual(ripley_next[0].list_price, 2249.0)
        self.assertIn("2065374062748", ripley_next[0].url)
        self.assertTrue(ripley_next[0].free_delivery)
        self.assertTrue(ripley_next[0].image_url.startswith("https://"))

    def test_paid_delivery_separated_from_free_pickup_in_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            free_deal = Deal(
                store="Metro",
                product_id="M1",
                sku_id="M1",
                name="Arroz 5kg",
                brand="Costeño",
                category="Abarrotes",
                list_price=25.0,
                sale_price=15.0,
                discount_pct=40.0,
                savings=10.0,
                url="https://metro.pe/m1",
                fulfillment_type="gratis",
                pickup_available=True,
                logistics_note="Recojo (Metro)",
            )
            paid_deal = Deal(
                store="Vega",
                product_id="V1",
                sku_id="V1",
                name="Aceite Vega 1L",
                brand="Vega",
                category="Abarrotes",
                list_price=12.0,
                sale_price=8.0,
                discount_pct=33.3,
                savings=4.0,
                url="https://vega.pe/v1",
                fulfillment_type="delivery_pagado",
                pickup_available=False,
                free_delivery=False,
                logistics_note="Delivery desde S/ 7.00",
            )
            paths = write_reports([free_deal, paid_deal], [], out, min_discount_pct=10.0)
            html_txt = paths["html"].read_text(encoding="utf-8")
            md_txt = paths["markdown"].read_text(encoding="utf-8")
            self.assertIn("fulfillmentFilter", html_txt)
            self.assertIn("storeFilterWrap", html_txt)
            self.assertIn("categoryFilterWrap", html_txt)
            self.assertIn("createMultiSelect", html_txt)
            self.assertIn("Solo Delivery pagado (1)", html_txt)
            self.assertIn("Ofertas solo con delivery pagado (separadas: 1)", md_txt)

    def test_ngr_fastfood_parser(self) -> None:
        popeyes_cfg = next(c for c in NGR_STORES if c.name == "Popeyes")
        html_doc = (
            '<html>'
            '<script id="gtm-plp-product-data" type="application/json">'
            '[{"id":"2146","name":"Locura Popeyes","price":19.9,"price_regular":34.9,'
            '"brand":"Popeyes","categories":"[\\"Menú\\",\\"Promociones\\"]"},'
            '{"id":"2147","name":"Promo Agotada","price":15.0,"price_regular":30.0,'
            '"brand":"Popeyes","categories":"[\\"Menú\\",\\"Promociones\\"]"}]'
            '</script>'
            '<ul><li class="item product product-item">'
            '<div class="product-item-info" id="product-item-info_1">'
            '<a href="https://www.popeyes.com.pe/locura-popeyes" class="product-item-link">Locura Popeyes</a>'
            '<img class="product-image-photo" src="https://www.popeyes.com.pe/img.jpg" />'
            '<form class="tocart-form" data-product-sku="2146"></form>'
            '</div>'
            '</li></ul></html>'
        )
        deals = parse_ngr_html(html_doc, config=popeyes_cfg, min_discount_pct=10.0)
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0].sku_id, "2146")
        self.assertEqual(deals[0].store, "Popeyes")
        self.assertEqual(deals[0].store_type, "restaurante")
        self.assertTrue(deals[0].availability_verified)
        self.assertEqual(deals[0].discount_pct, 42.98)
        self.assertEqual(deals[0].url, "https://www.popeyes.com.pe/locura-popeyes")
        self.assertEqual(deals[0].image_url, "https://www.popeyes.com.pe/img.jpg")


if __name__ == "__main__":
    unittest.main()
