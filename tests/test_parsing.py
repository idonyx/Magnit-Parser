from __future__ import annotations

import json
import unittest
from pathlib import Path

from app.parsing import parse_card, parse_list, parse_ocr, parse_text
from app.utils import (
    discounted_price_kopecks,
    extract_discount_hint,
    extract_weight_g,
    format_money,
    parse_price_kopecks,
)


FIXTURES = Path(__file__).resolve().parent / "fixtures"
OCR_TEXTS = json.loads((FIXTURES / "ocr_texts.json").read_text(encoding="utf-8"))


class TestOcrParsing(unittest.TestCase):
    def test_user_screenshot_cleans_markers_and_ocr_noise(self) -> None:
        raw = (FIXTURES / "sample_list_ocr.txt").read_text(encoding="utf-8")
        texts = [part.strip() for part in raw.split("\n\n=== PASS ===\n\n") if part.strip()]
        parsed = parse_ocr(texts, caption_discount=50)
        self.assertEqual(len(parsed.items), 18)
        names = [item.name for item in parsed.items]
        self.assertEqual(
            names,
            [
                "Напиток Cool Cola",
                "Напиток Cool Cola",
                "Пицца La",
                "Сок Сады Придонья (1 л)",
                "Крупа Увелка",
                "Напиток Черноголовка 0.5",
                "Мармелад Азовская КФ",
                "Чай черный Азерчай",
                "Уход за волосами Fructis SOS",
                "семечки от Мартина",
                "Печенье Мультизлаковое Фрутоняня",
                "Пирожное Kinder",
                "Йогурт Даниссимо",
                "Питьевая вода Святой Источник",
                "Мясной снек Meat House",
                "Уход за волосами Elseve",
                "Влажный корм Pedigree для собак",
                "снэки Saltletts",
            ],
        )
        self.assertEqual(parsed.items[0].source_price, 1800)
        self.assertTrue(all(item.discount_percent == 50 for item in parsed.items))

    def test_list_screenshot_is_parsed_and_cleaned(self) -> None:
        parsed = parse_ocr(OCR_TEXTS["offer_list.png"], caption_discount=50)
        self.assertEqual(parsed.kind, "list")
        self.assertEqual(len(parsed.items), 9)
        self.assertEqual(parsed.discount_percent, 50)
        names = [item.name for item in parsed.items]
        self.assertEqual(
            names,
            [
                "Мясо курицы Петелинка",
                "Адвент-календарь Kinder",
                "Филе цыпленка-бройлера Петелинка",
                "Конфеты 35",
                "Корм для кошек Felix Сухой 1,3 кг",
                "Пельмени Коллекция Элитные",
                "Набор кондитерский Milka",
                "Водоросли Sen Soy",
                "джем FitActive",
            ],
        )
        prices = [item.source_price for item in parsed.items]
        self.assertEqual(prices, [44820, 35820, 27000, 11700, 8100, 8100, 7200, 7200, 6300])
        self.assertTrue(all(item.discount_percent == 50 for item in parsed.items))
        # OCR quantity is deliberately not presented as fact (1/7 and 12/112 get confused).
        self.assertTrue(all(item.source_qty is None for item in parsed.items))

    def test_detail_screenshot_has_exact_name_weight_and_discount(self) -> None:
        parsed = parse_ocr(OCR_TEXTS["offer_detail.png"], caption_discount=None)
        self.assertEqual(parsed.kind, "card")
        self.assertEqual(parsed.discount_percent, 50)
        self.assertEqual(len(parsed.items), 1)
        item = parsed.items[0]
        self.assertEqual(item.name, "Пельмени коллекция сочные с фаршем на молоке 700 г")
        self.assertEqual(item.source_price, 8100)
        self.assertEqual(item.source_qty, 19)
        self.assertEqual(item.discount_percent, 50)
        self.assertIn("Магнит у дома", item.store_formats)
        self.assertIn("Экстра", item.store_formats)
        self.assertTrue(item.detail)
        self.assertTrue(item.from_ocr)

    def test_coupon_menu_is_not_treated_as_products(self) -> None:
        parsed = parse_ocr(OCR_TEXTS["coupon_menu.png"], caption_discount=None)
        self.assertEqual(parsed.kind, "empty")
        self.assertEqual(parsed.items, [])


class TestTextParsing(unittest.TestCase):
    def test_forwarded_card(self) -> None:
        text = """Покупка
Товар: Пельмени Коллекция Элитные
Цена: 81 ₽
Доступно: 19 шт
Описание:
[50%] Пельмени коллекция сочные с фаршем на молоке 700 г
Скидка 50%
Скидка предоставляется на следующие товары:
• Пельмени Коллекция Сочные с фаршем на молоке 700г
Магазины:
• Магнит у дома
• Семейный
Введите количество товаров для покупки:
1 2 3"""
        parsed = parse_text(text)
        self.assertEqual(parsed.kind, "card")
        self.assertEqual(len(parsed.items), 1)
        item = parsed.items[0]
        self.assertEqual(item.name, "Пельмени коллекция сочные с фаршем на молоке 700 г")
        self.assertEqual(item.source_price, 8100)
        self.assertEqual(item.source_qty, 19)
        self.assertEqual(item.discount_percent, 50)
        self.assertEqual(item.store_formats, ["Магнит у дома", "Семейный"])

    def test_text_list_with_header_discount(self) -> None:
        text = """Скидка 50% купоны
Мясо курицы Петелинка | 448.2 ₽ | 7шт
Корм для кошек Felix Сухой 1,3 кг | 81 ₽ | 17шт
Конфеты 35 — 117 ₽ — 5 шт"""
        parsed = parse_text(text)
        self.assertEqual(parsed.kind, "list")
        self.assertEqual(parsed.discount_percent, 50)
        self.assertEqual([item.name for item in parsed.items], ["Мясо курицы Петелинка", "Корм для кошек Felix Сухой 1,3 кг", "Конфеты 35"])
        self.assertEqual(parsed.items[0].source_price, 44820)
        self.assertEqual(parsed.items[0].source_qty, 7)

    def test_card_without_buttons_in_text_returns_greeting_only(self) -> None:
        text = "Выберите нужный товар:\nВаш Баланс: 0.00 ₽\nСохрани наш сайт https://example.invalid/"
        parsed = parse_text(text)
        self.assertEqual(parsed.items, [])

    def test_list_parser_handles_plain_lines(self) -> None:
        items = parse_list("Водоросли Sen Soy 72 ₽\nПельмени Сибирская коллекция 700г | 81 ₽ | 19шт")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1].source_price, 8100)
        self.assertEqual(items[1].source_qty, 19)

    def test_parse_card_requires_a_colon_after_tovar(self) -> None:
        self.assertIsNone(parse_card("Товар за 1Р Купоны\nСкидка 50% купоны\nЗакрыть"))


class TestMoneyAndMeasures(unittest.TestCase):
    def test_weight_parsing(self) -> None:
        self.assertEqual(extract_weight_g("Пельмени ... 700 г"), 700)
        self.assertEqual(extract_weight_g("Корм Felix 1,3 кг"), 1300)
        self.assertEqual(extract_weight_g("Набор 150г"), 150)
        self.assertIsNone(extract_weight_g("Конфеты 35"))

    def test_price_parsing(self) -> None:
        self.assertEqual(parse_price_kopecks("448.2"), 44820)
        self.assertEqual(parse_price_kopecks("81,00 ₽"), 8100)
        self.assertIsNone(parse_price_kopecks("0"))

    def test_discount_math(self) -> None:
        self.assertEqual(discounted_price_kopecks(20999, 50), 10500)
        self.assertEqual(discounted_price_kopecks(52999, 50), 26500)
        self.assertEqual(discounted_price_kopecks(29999, 50), 15000)
        self.assertEqual(discounted_price_kopecks(20999, 0), 20999)
        self.assertIsNone(discounted_price_kopecks(None, 50))

    def test_money_format(self) -> None:
        self.assertEqual(format_money(8100), "81 ₽")
        self.assertEqual(format_money(44820), "448,20 ₽")
        self.assertEqual(format_money(10500), "105 ₽")
        self.assertEqual(format_money(None), "—")

    def test_discount_hint(self) -> None:
        self.assertEqual(extract_discount_hint("50%"), 50)
        self.assertEqual(extract_discount_hint("50"), 50)
        self.assertEqual(extract_discount_hint("Скидка 40% на товары"), 40)
        self.assertIsNone(extract_discount_hint("просто текст"))
        self.assertIsNone(extract_discount_hint("30% и 50%"))


if __name__ == "__main__":
    unittest.main()
