from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path

from app.config import get_settings
from app.storage import Storage
from app.stores import (
    Store,
    address_query_variants,
    apply_store_to_settings,
    extract_store_from_text,
    normalize_address_query,
    store_from_search_item,
)
from tests.helpers import workspace_tempdir


class TestAddressNormalization(unittest.TestCase):
    def test_attached_building_is_normalized(self) -> None:
        variants = address_query_variants("Примерная 10к1")
        self.assertEqual(variants[0], "Примерная 10 к 1")
        self.assertIn("Примерная", variants)

    def test_full_address_with_street_and_city(self) -> None:
        self.assertEqual(
            normalize_address_query("Тестоград, Примерная улица, 10к1"),
            "Тестоград Примерная 10 к 1",
        )

    def test_korpus(self) -> None:
        self.assertEqual(normalize_address_query("Примерная 10 корпус 1"), "Примерная 10 к 1")

    def test_store_from_search_item_maps_mm(self) -> None:
        store = store_from_search_item(
            {
                "address": "г Тестоград, ул Примерная, д 10 к 1 стр 1",
                "externalId": {"owner": "OWNER_MAGNIT", "storeCode": "123456"},
                "isActive": True,
                "status": "STATUS_ACTIVE",
                "storeTypeV2": "MM",
            }
        )
        self.assertIsNotNone(store)
        assert store is not None
        self.assertEqual(store.code, "123456")
        self.assertEqual(store.format, "Магнит у дома")
        self.assertTrue(store.format_confirmed)

    def test_extract_code_or_url(self) -> None:
        store = extract_store_from_text("https://magnit.ru/?shopCode=123456&shopType=1")
        self.assertIsNotNone(store)
        assert store is not None
        self.assertEqual(store.code, "123456")
        self.assertEqual(store.store_type, "1")
        self.assertIsNone(extract_store_from_text("Примерная 10 к 1"))
        self.assertEqual(extract_store_from_text("123456").code, "123456")


class TestActiveStoreStorage(unittest.TestCase):
    def test_set_and_restore_active_store_and_filter_reports(self) -> None:
        with workspace_tempdir() as tmp:
            base = get_settings()
            settings = dataclasses.replace(
                base,
                data_dir=tmp,
                owner_id=None,
                shop_code="123456",
                store_format="Магнит у дома",
                store_address="ул. Примерная, 10",
                store_format_confirmed=True,
            )
            storage = Storage(settings)
            self.assertIsNone(storage.get_active_store())
            store = Store(code="654321", address="ул. Примерная, 10", type_code="MM", format="Магнит у дома", format_confirmed=True)
            storage.set_active_store(store.to_dict())
            self.assertEqual(storage.get_active_store()["code"], "654321")

            report_a = {"created_at": "2026-12-20T20:00:00+03:00", "store": {"code": "123456"}, "items": []}
            report_b = {"created_at": "2026-12-20T20:01:00+03:00", "store": {"code": "654321"}, "items": []}
            storage.save_report(report_a)
            storage.save_report(report_b)
            self.assertEqual(storage.get_latest_report()["store"]["code"], "654321")
            self.assertEqual(storage.get_latest_report("123456")["store"]["code"], "123456")

            apply_store_to_settings(settings, store)
            self.assertEqual(settings.shop_code, "654321")
            self.assertEqual(settings.store_format, "Магнит у дома")

    def test_pending_store_choices_roundtrip(self) -> None:
        with workspace_tempdir() as tmp:
            settings = dataclasses.replace(get_settings(), data_dir=tmp, owner_id=None)
            storage = Storage(settings)
            storage.save_store_choices("tok", 1, 1, [{"code": "123456", "address": "x"}])
            pending = storage.pop_store_choices("tok")
            self.assertIsNotNone(pending)
            assert pending is not None
            self.assertEqual(pending["choices"][0]["code"], "123456")
            self.assertIsNone(storage.pop_store_choices("tok"))


if __name__ == "__main__":
    unittest.main()
