from __future__ import annotations

import unittest

from app.magnit import MagnitError, Product
from app.matcher import build_queries, find_matches, score_product
from app.parsing import SourceItem
from app.utils import build_magnit_url


def product(
    product_id: str,
    name: str,
    *,
    price: int | None = 20999,
    quantity: int | None = 4,
    in_stock: bool | None = True,
    price_kind: str = "card",
) -> Product:
    return Product(
        product_id=product_id,
        name=name,
        price_kopecks=price,
        price_kind=price_kind if price is not None else "",
        in_stock=in_stock,
        quantity=quantity,
        url=build_magnit_url("123456", "1", product_id, "slug"),
        image="",
        badges=[],
        old_price_kopecks=None,
        promotion_discount=None,
        store_code="123456",
        seo_code="slug",
        weight_g=None,
    )


class FakeClient:
    def __init__(self, results: dict[str, list[Product]]):
        self.results = results
        self.queries: list[str] = []

    def search(self, query: str) -> list[Product]:
        self.queries.append(query)
        return self.results.get(query, [])


class TestScoring(unittest.TestCase):
    def test_exact_match_is_high(self) -> None:
        p = product("1", "Пельмени Sибирская Коллекция Сочные с фаршем на молоке 700г")
        score, coverage, seq, note = score_product("Пельмени коллекция сочные с фаршем на молоке 700 г", p)
        self.assertGreaterEqual(score, 0.78)
        self.assertGreaterEqual(coverage, 0.95)
        self.assertEqual(note, "вес совпал")

    def test_different_weight_is_rejected(self) -> None:
        p = product("1", "Пельмени Сибирская Коллекция Сочные с фаршем на молоке 800г")
        score, _, _, note = score_product("Пельмени Сибирская Коллекция Сочные с фаршем на молоке 700 г", p)
        self.assertEqual(score, 0.0)
        self.assertEqual(note, "вес не совпал")

    def test_felix_exact_weight_beats_other_felix(self) -> None:
        p = product("1", "Сухой корм для кошек Двойная вкуснятина с мясом Felix 1.3кг")
        score, _, _, note = score_product("Корм для кошек Felix Сухой 1,3 кг", p)
        self.assertGreaterEqual(score, 0.78)
        self.assertEqual(note, "вес совпал")

    def test_unrelated_product_scores_low(self) -> None:
        p = product("1", "Джем Малиновый Махеевъ 300г")
        score, _, _, _ = score_product("джем FitActive", p)
        self.assertLess(score, 0.5)

    def test_different_latin_brand_is_rejected(self) -> None:
        p = product("1", "Адвент-календарь большой M&M’s & Friends 352г")
        score, _, _, note = score_product("Адвент-календарь Kinder", p)
        self.assertEqual(score, 0.0)
        self.assertEqual(note, "бренд не совпал")


class TestFindMatches(unittest.TestCase):
    def test_clear_winner(self) -> None:
        query = "Пельмени коллекция сочные с фаршем на молоке 700 г"
        exact = product("1", "Пельмени Sибирская Коллекция Сочные с фаршем на молоке 700г")
        client = FakeClient({query: [exact, product("2", "Пельмени Горячая штучка 700г")]})
        outcome = find_matches(client, SourceItem(name=query, detail=True))  # type: ignore[arg-type]
        self.assertEqual(outcome.status, "high")
        self.assertEqual(outcome.candidates[0].product.product_id, "1")
        self.assertEqual(client.queries, [query])

    def test_close_variants_are_ambiguous(self) -> None:
        query = "Набор кондитерский Milka"
        p1 = product("1", "Набор кондитерский Шапка Milka 150г")
        p2 = product("2", "Набор кондитерский Носочек Milka 244г")
        p3 = product("3", "Набор кондитерский Новогодний венок Milka 369г")
        client = FakeClient({query: [p1, p2, p3]})
        outcome = find_matches(client, SourceItem(name=query))  # type: ignore[arg-type]
        self.assertEqual(outcome.status, "maybe")
        self.assertGreaterEqual(len(outcome.candidates), 2)

    def test_ocr_typo_query_is_corrected_and_primary_is_first(self) -> None:
        item = SourceItem(name="Набор кондитерский мика", alt_names=["набор кондитерий MiIka"], from_ocr=True)
        queries = build_queries(item)
        self.assertEqual(queries[0], "Набор кондитерский Milka")

    def test_no_candidates(self) -> None:
        client = FakeClient({"джем FitActive": [product("1", "Джем Малиновый Махеевъ 300г")]})
        outcome = find_matches(client, SourceItem(name="джем FitActive"))  # type: ignore[arg-type]
        self.assertEqual(outcome.status, "none")

    def test_network_error_is_reported(self) -> None:
        class BrokenClient:
            def search(self, query: str) -> list[Product]:
                raise MagnitError("Магнит ограничил частоту запросов (429).")

        outcome = find_matches(BrokenClient(), SourceItem(name="Корм для кошек Felix 1,3 кг"))  # type: ignore[arg-type]
        self.assertEqual(outcome.status, "error")
        self.assertIn("429", outcome.error)


if __name__ == "__main__":
    unittest.main()
