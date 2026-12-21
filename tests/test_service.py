from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path
from unittest.mock import patch

from app.config import get_settings
from app.magnit import Product
from app.matcher import MatchOutcome, ScoredProduct
from app.parsing import SourceItem
from app.service import build_report, run_check
from app.storage import Storage
from app.utils import build_magnit_url
from tests.helpers import workspace_tempdir


def make_product(name: str, *, price: int = 20999, quantity: int = 4, in_stock: bool = True, kind: str = "card") -> Product:
    return Product(
        product_id="1000373743",
        name=name,
        price_kopecks=price if in_stock else None,
        price_kind=kind if in_stock else "",
        in_stock=in_stock,
        quantity=quantity,
        url=build_magnit_url("123456", "1", "1000373743", "slug"),
        image="",
        badges=["По карте"] if kind == "card" else [],
        old_price_kopecks=None,
        promotion_discount=None,
        store_code="123456",
        seo_code="slug",
        weight_g=700,
    )


def outcome(status: str, product: Product | None = None, score: float = 0.95) -> MatchOutcome:
    if product is None:
        return MatchOutcome(status=status, queries=["q"])
    candidate = ScoredProduct(product=product, score=score, coverage=1.0, sequence=0.9, weight_note="вес совпал")
    return MatchOutcome(status=status, candidates=[candidate], queries=["q"])


def settings_for(tmp: Path):
    base = get_settings()
    return dataclasses.replace(
        base,
        data_dir=tmp,
        owner_id=None,
        shop_code="123456",
        store_format="Магнит у дома",
        store_address="ул. Примерная, 10",
        store_format_confirmed=True,
    )


class TestBuildReport(unittest.TestCase):
    def test_buy_status_and_price_math(self) -> None:
        product = make_product("Пельмени Sибирская Коллекция Сочные с фаршем на молоке 700г")
        with workspace_tempdir() as tmp:
            settings = settings_for(tmp)
            with patch("app.service.find_matches", return_value=outcome("high", product)):
                report = build_report(settings, [SourceItem(name="Пельмени ... 700 г", source_price=8100, discount_percent=50)])
        self.assertEqual(report["summary"]["buy"], 1)
        item = report["items"][0]
        self.assertEqual(item["status"], "buy")
        self.assertEqual(item["product"]["final_price_kopecks"], 10500)
        self.assertEqual(item["product"]["final_price_label"], "105 ₽")
        self.assertEqual(item["discount_percent"], 50)

    def test_out_of_stock_is_not_buyable(self) -> None:
        product = make_product("Пельмени ... 700г", in_stock=False, quantity=0)
        with workspace_tempdir() as tmp:
            settings = settings_for(tmp)
            with patch("app.service.find_matches", return_value=outcome("high", product)):
                report = build_report(settings, [SourceItem(name="Пельмени ... 700 г", discount_percent=50)])
        self.assertEqual(report["items"][0]["status"], "out")
        self.assertEqual(report["summary"]["out"], 1)

    def test_ambiguous_match_is_maybe_with_candidates(self) -> None:
        p1 = make_product("Набор кондитерский Шапка Milka 150г", price=26999)
        p2 = make_product("Набор кондитерский Носочек Milka 244г", price=39999)
        ambiguous = MatchOutcome(
            status="maybe",
            candidates=[
                ScoredProduct(product=p1, score=0.73, coverage=0.8, sequence=0.7),
                ScoredProduct(product=p2, score=0.71, coverage=0.8, sequence=0.65),
            ],
            queries=["Набор кондитерский Milka"],
        )
        with workspace_tempdir() as tmp:
            settings = settings_for(tmp)
            with patch("app.service.find_matches", return_value=ambiguous):
                report = build_report(settings, [SourceItem(name="Набор кондитерский Milka", discount_percent=50)])
        item = report["items"][0]
        self.assertEqual(item["status"], "maybe")
        self.assertEqual(len(item["candidates"]), 2)
        self.assertEqual(item["candidates"][0]["final_price_kopecks"], 13500)

    def test_none_and_error(self) -> None:
        with workspace_tempdir() as tmp:
            settings = settings_for(tmp)
            with patch("app.service.find_matches", side_effect=[outcome("none"), MatchOutcome(status="error", error="429")]):
                report = build_report(
                    settings,
                    [SourceItem(name="Неизвестный товар", discount_percent=50), SourceItem(name="Ошибка", discount_percent=50)],
                )
        self.assertEqual(report["summary"]["not_found"], 1)
        self.assertEqual(report["summary"]["error"], 1)
        self.assertEqual(report["items"][1]["status"], "error")

    def test_wrong_store_format_downgrades_buy_to_maybe(self) -> None:
        product = make_product("Пельмени ... 700г")
        item = SourceItem(name="Пельмени ... 700 г", discount_percent=50, store_formats=["Экстра", "Опт"])
        with workspace_tempdir() as tmp:
            settings = settings_for(tmp)
            with patch("app.service.find_matches", return_value=outcome("high", product)):
                report = build_report(settings, [item])
        self.assertEqual(report["items"][0]["status"], "maybe")
        self.assertIn("Формат магазина", report["items"][0]["note"])

    def test_run_check_saves_latest_report(self) -> None:
        product = make_product("Пельмени ... 700г")
        with workspace_tempdir() as tmp:
            settings = settings_for(tmp)
            storage = Storage(settings)
            with patch("app.service.find_matches", return_value=outcome("high", product)):
                report = run_check(settings, storage, [SourceItem(name="Пельмени ... 700 г", discount_percent=50)])
            latest = storage.get_latest_report()
            self.assertIsNotNone(latest)
            assert latest is not None
            self.assertEqual(latest["id"], report["id"])


if __name__ == "__main__":
    unittest.main()
