from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, Callable

from .config import Settings
from .magnit import MagnitClient, Product
from .matcher import MatchOutcome, ScoredProduct, find_matches
from .parsing import SourceItem
from .storage import Storage
from .utils import (
    discounted_price_kopecks,
    format_money,
    normalize_store_format,
)

log = logging.getLogger(__name__)
CHECK_LOCK = threading.Lock()

ProgressCallback = Callable[[int, int, str], None]

STATUS_LABELS = {
    "buy": "Можно покупать",
    "maybe": "Нужно проверить",
    "out": "Нет в наличии",
    "not_found": "Не найдено",
    "error": "Ошибка проверки",
}


def _candidate_dict(candidate: ScoredProduct, discount_percent: int | None) -> dict[str, Any]:
    product: Product = candidate.product
    final_price = discounted_price_kopecks(product.price_kopecks, discount_percent)
    return {
        "product_id": product.product_id,
        "name": product.name,
        "price_kopecks": product.price_kopecks,
        "price_display": format_money(product.price_kopecks),
        "price_label": product.price_label,
        "price_kind": product.price_kind,
        "old_price_kopecks": product.old_price_kopecks,
        "old_price_display": format_money(product.old_price_kopecks),
        "promotion_discount": product.promotion_discount,
        "in_stock": product.in_stock,
        "stock_qty": product.quantity,
        "final_price_kopecks": final_price,
        "final_price_label": format_money(final_price),
        "url": product.url,
        "image": product.image,
        "score": round(candidate.score, 3),
        "coverage": round(candidate.coverage, 3),
        "weight_note": candidate.weight_note,
        "badges": product.badges,
        "weighted": product.weighted,
    }


def _store_format_ok(item: SourceItem, settings: Settings) -> bool | None:
    if not item.store_formats:
        return None
    if not getattr(settings, "store_format_confirmed", True):
        return None
    allowed = {normalize_store_format(f) for f in item.store_formats}
    ours = normalize_store_format(settings.store_format)
    return ours in allowed


def _build_item_result(
    settings: Settings,
    item: SourceItem,
    position: int,
    outcome: MatchOutcome,
) -> dict[str, Any]:
    discount = item.discount_percent if item.discount_percent is not None else 0
    base: dict[str, Any] = {
        "position": position,
        "source_name": item.name,
        "source_alt_names": item.alt_names,
        "source_title": item.source_title,
        "source_price_kopecks": item.source_price,
        "source_price_label": format_money(item.source_price),
        "source_qty": item.source_qty,
        "discount_percent": discount,
        "from_ocr": item.from_ocr,
        "detail": item.detail,
        "store_formats": item.store_formats,
        "queries": outcome.queries,
        "status": "error",
        "status_label": STATUS_LABELS["error"],
        "confidence": "none",
        "note": "",
        "product": None,
        "candidates": [],
        "error": outcome.error,
    }
    format_ok = _store_format_ok(item, settings)
    base["store_format_ok"] = format_ok

    if outcome.status == "error":
        base["note"] = "Не удалось проверить товар в Магните."
        return base
    if outcome.status == "none" or not outcome.candidates:
        base["status"] = "not_found"
        base["status_label"] = STATUS_LABELS["not_found"]
        base["error"] = ""
        base["note"] = (
            "В каталоге этого магазина не найдено достаточно близкого товара. "
            "Пришли карточку «Покупка» из бота — по точному названию и весу проверка будет надёжнее."
        )
        return base

    candidates = [_candidate_dict(c, discount) for c in outcome.candidates]
    base["candidates"] = candidates
    base["error"] = ""
    top_dict = candidates[0]
    base["product"] = top_dict

    if outcome.status == "high":
        if format_ok is False:
            base["status"] = "maybe"
            base["confidence"] = "maybe"
            base["note"] = "Формат магазина не входит в список магазинов из карточки источника — проверь условия."
        elif top_dict["in_stock"] is True:
            base["status"] = "buy"
            base["confidence"] = "high"
            if top_dict["price_kind"] == "card":
                base["note"] = "Цена Магнита указана по карте Магнит Плюс."
        elif top_dict["in_stock"] is False:
            base["status"] = "out"
            base["confidence"] = "high"
            base["note"] = "Точное совпадение найдено, но в этом магазине товара сейчас нет."
        else:
            base["status"] = "maybe"
            base["confidence"] = "maybe"
            base["note"] = "Товар найден, но Магнит не сообщил наличие — проверь на сайте."
    else:
        base["status"] = "maybe"
        base["confidence"] = "maybe"
        base["note"] = (
            "Точное совпадение не подтверждено: в каталоге есть несколько похожих позиций. "
            "Сверь вес/вкус или пришли карточку «Покупка» — уточню."
        )
        if format_ok is False:
            base["note"] += " Формат магазина не входит в список условий источника."
    base["status_label"] = STATUS_LABELS[base["status"]]
    return base


def build_report(
    settings: Settings,
    items: list[SourceItem],
    *,
    source_type: str = "text",
    default_discount: int | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    now = datetime.now().astimezone()
    normalized_items: list[SourceItem] = []
    for item in items:
        if item.discount_percent is None:
            item.discount_percent = default_discount
        normalized_items.append(item)
    discount_values = [i.discount_percent for i in normalized_items if i.discount_percent is not None]
    report_discount = default_discount
    if discount_values:
        unique = sorted(set(discount_values))
        report_discount = unique[0] if len(unique) == 1 else None

    client = MagnitClient(settings)
    results: list[dict[str, Any]] = []
    total = len(normalized_items)
    for idx, item in enumerate(normalized_items, 1):
        if progress:
            try:
                progress(idx, total, item.name)
            except Exception:
                log.exception("progress callback failed")
        try:
            outcome = find_matches(client, item)
        except Exception as exc:  # defensive: one bad item must not kill the report
            log.exception("Unexpected matcher error for %r", item.name)
            outcome = MatchOutcome(status="error", error=f"Внутренняя ошибка проверки: {exc}")
        results.append(_build_item_result(settings, item, idx, outcome))

    summary = {
        "total": total,
        "buy": sum(1 for r in results if r["status"] == "buy"),
        "maybe": sum(1 for r in results if r["status"] == "maybe"),
        "out": sum(1 for r in results if r["status"] == "out"),
        "not_found": sum(1 for r in results if r["status"] == "not_found"),
        "error": sum(1 for r in results if r["status"] == "error"),
    }
    report: dict[str, Any] = {
        "created_at": now.isoformat(),
        "created_at_label": now.strftime("%d.%m.%Y, %H:%M"),
        "source_type": source_type,
        "discount_percent": report_discount,
        "store": {
            "code": settings.shop_code,
            "type": settings.shop_type,
            "format": settings.store_format,
            "address": settings.store_address,
            "city": settings.city,
            "label": settings.store_label,
            "format_confirmed": bool(getattr(settings, "store_format_confirmed", True)),
        },
        "summary": summary,
        "items": results,
        "disclaimer": (
            "Цена после скидки — расчёт от текущей цены Магнита (цена × (1 − скидка)). "
            "Если цена указана «по карте», нужна карта Магнит Плюс. "
            "Итоговая цена на кассе и наличие могут отличаться; проверка выполнена по данным сайта magnit.ru."
        ),
    }
    return report


def run_check(
    settings: Settings,
    storage: Storage,
    items: list[SourceItem],
    *,
    source_type: str = "text",
    default_discount: int | None = None,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    with CHECK_LOCK:
        report = build_report(
            settings,
            items,
            source_type=source_type,
            default_discount=default_discount,
            progress=progress,
        )
    return storage.save_report(report)
