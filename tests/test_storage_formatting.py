from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path

from app.config import get_settings
from app.formatting import build_messages
from app.parsing import SourceItem
from app.storage import Storage
from tests.helpers import workspace_tempdir


def settings_for(tmp: Path):
    base = get_settings()
    return dataclasses.replace(
        base,
        data_dir=tmp,
        owner_id=None,
        public_url="",
        store_format="Магнит у дома",
        store_address="ул. Примерная, 10",
        shop_code="123456",
        shop_type="1",
    )


class TestStorage(unittest.TestCase):
    def test_owner_claim_and_pending_discount(self) -> None:
        with workspace_tempdir() as tmp:
            storage = Storage(settings_for(tmp))
            allowed, owner = storage.claim_owner_if_empty(111)
            self.assertTrue(allowed)
            self.assertEqual(owner, 111)
            self.assertFalse(storage.claim_owner_if_empty(222)[0])
            self.assertTrue(storage.claim_owner_if_empty(111)[0])

            item = SourceItem(name="Корм для кошек Felix 1,3 кг", source_price=8100, from_ocr=True)
            storage.save_pending("tok123", 111, 111, [item])
            pending = storage.pop_pending("tok123")
            self.assertIsNotNone(pending)
            assert pending is not None
            self.assertEqual(pending["items"][0].name, item.name)
            self.assertEqual(pending["items"][0].source_price, 8100)
            self.assertTrue(pending["items"][0].from_ocr)
            self.assertIsNone(storage.pop_pending("tok123"))

    def test_report_roundtrip(self) -> None:
        with workspace_tempdir() as tmp:
            storage = Storage(settings_for(tmp))
            report = {"created_at": "2026-12-20T13:00:00+03:00", "source_type": "text", "discount_percent": 50, "items": []}
            saved = storage.save_report(report)
            self.assertIn("id", saved)
            latest = storage.get_latest_report()
            self.assertIsNotNone(latest)
            assert latest is not None
            self.assertEqual(latest["discount_percent"], 50)


def make_report() -> dict:
    product = {
        "product_id": "1000373743",
        "name": "Пельмени Sибирская Коллекция Сочные с фаршем на молоке 700г",
        "price_kopecks": 20999,
        "price_display": "209,99 ₽",
        "price_label": "по карте Магнит Плюс",
        "price_kind": "card",
        "old_price_kopecks": None,
        "promotion_discount": None,
        "in_stock": True,
        "stock_qty": 4,
        "final_price_kopecks": 10500,
        "final_price_label": "105 ₽",
        "url": "https://magnit.ru/product/1?shopCode=123456&shopType=1",
        "image": "",
        "score": 0.99,
        "coverage": 1.0,
        "weight_note": "вес совпал",
        "badges": [],
        "weighted": False,
    }
    return {
        "id": 1,
        "created_at": "2026-12-20T13:00:00+03:00",
        "created_at_label": "20.12.2026, 13:00",
        "source_type": "text",
        "discount_percent": 50,
        "store": {"code": "123456", "format": "Магнит у дома", "address": "ул. Примерная, 10", "label": "Магнит у дома · ул. Примерная, 10"},
        "summary": {"total": 1, "buy": 1, "maybe": 0, "out": 0, "not_found": 0, "error": 0},
        "items": [
            {
                "position": 1,
                "source_name": "Пельмени коллекция сочные с фаршем на молоке 700 г",
                "source_price_kopecks": 8100,
                "source_price_label": "81 ₽",
                "source_qty": 19,
                "discount_percent": 50,
                "status": "buy",
                "status_label": "Можно покупать",
                "confidence": "high",
                "note": "",
                "product": product,
                "candidates": [product],
                "error": "",
            }
        ],
        "disclaimer": "Расчёт: текущая цена Магнита × (1 − скидка).",
    }


class TestFormatting(unittest.TestCase):
    def test_buy_message_contains_prices_and_link(self) -> None:
        messages = build_messages(make_report())
        self.assertEqual(len(messages), 1)
        text = messages[0]
        self.assertIn("Можно покупать", text)
        self.assertIn("после скидки 50%", text)
        self.assertIn("105 ₽", text)
        self.assertIn("В источнике: 81 ₽", text)
        self.assertIn("https://magnit.ru/product/1?shopCode=123456&amp;shopType=1", text)
        self.assertLessEqual(len(text), 4096)

    def test_message_splits_long_lists_under_telegram_limit(self) -> None:
        report = make_report()
        items = []
        for i in range(1, 31):
            item = dict(report["items"][0])
            item["position"] = i
            item["status"] = "not_found"
            item["product"] = None
            item["candidates"] = []
            item["source_name"] = f"Очень длинное название товара номер {i} " + "х" * 60
            items.append(item)
        report["items"] = items
        report["summary"] = {"total": 30, "buy": 0, "maybe": 0, "out": 0, "not_found": 30, "error": 0}
        messages = build_messages(report)
        self.assertGreater(len(messages), 1)
        for message in messages:
            self.assertLessEqual(len(message), 4096)
        joined = "\n".join(messages)
        for i in range(1, 31):
            self.assertIn(f"номер {i}", joined)

    def test_untrusted_html_is_escaped(self) -> None:
        report = make_report()
        report["items"][0]["source_name"] = "<script>alert(1)</script>"
        report["items"][0]["product"]["name"] = "<b>Товар</b> & Co"
        messages = build_messages(report)
        text = "\n".join(messages)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;b&gt;Товар&lt;/b&gt; &amp; Co", text)


if __name__ == "__main__":
    unittest.main()
