from __future__ import annotations

import html
from typing import Any

from .utils import format_money

STATUS_ORDER = ["buy", "maybe", "out", "not_found", "error"]
STATUS_TITLES = {
    "buy": "🟢 Можно покупать",
    "maybe": "🟡 Нужно проверить",
    "out": "🔴 Нет в наличии",
    "not_found": "⚪ Не найдено",
    "error": "⚠️ Не удалось проверить",
}


def _e(value: Any) -> str:
    return html.escape(str(value or ""), quote=False)


def _a(url: str, text: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}">{_e(text)}</a>'


def _discount_phrase(percent: int | None) -> str:
    if percent is None:
        return "после скидки"
    if percent <= 0:
        return "цена без скидки"
    return f"после скидки {percent}%"


def _source_line(item: dict[str, Any]) -> str:
    parts: list[str] = []
    if item.get("source_price_kopecks") is not None:
        parts.append(f"В источнике: {_e(format_money(item['source_price_kopecks']))}")
    if item.get("source_qty") is not None:
        parts.append(f"{_e(item['source_qty'])} шт у источника")
    return " · ".join(parts)


def _candidate_price_line(candidate: dict[str, Any], discount: int | None) -> str:
    if candidate.get("in_stock") is False:
        return "нет в наличии"
    if candidate.get("price_kopecks") is None:
        return "цена не указана"
    price = _e(format_money(candidate["price_kopecks"]))
    label = candidate.get("price_label") or ""
    price_text = f"{price} ({_e(label)})" if label else price
    final = candidate.get("final_price_kopecks")
    if final is None:
        return price_text
    if discount and discount > 0:
        return (
            f"{price_text} → {_e(_discount_phrase(discount))}: "
            f"<b>{_e(format_money(final))}</b>"
        )
    return price_text


def _stock_text(candidate: dict[str, Any]) -> str:
    qty = candidate.get("stock_qty")
    if candidate.get("in_stock") is True:
        return f"в наличии {qty} шт" if qty is not None else "в наличии"
    if candidate.get("in_stock") is False:
        return "нет в наличии"
    return "наличие не указано"


def _render_buy(item: dict[str, Any]) -> str:
    product = item.get("product") or {}
    discount = item.get("discount_percent")
    lines: list[str] = []
    lines.append(f"<b>{item['position']}. {_a(product.get('url', ''), product.get('name', ''))}</b>")
    if product.get("coverage", 1) < 0.88:
        lines.append(f"<i>Из списка: {_e(item['source_name'])}</i>")
    lines.append(
        f"✅ {_e(_stock_text(product))} · {_e(format_money(product.get('price_kopecks')))}"
        + (f" ({_e(product.get('price_label'))})" if product.get("price_label") else "")
    )
    final = product.get("final_price_kopecks")
    if final is not None:
        lines.append(f"💰 {_e(_discount_phrase(discount))}: <b>{_e(format_money(final))}</b>")
    source = _source_line(item)
    if source:
        lines.append(f"🏷 {source}")
    lines.append(f"🔗 {_a(product.get('url', ''), 'Открыть товар в Магните')}")
    return "\n".join(lines)


def _render_maybe(item: dict[str, Any]) -> str:
    discount = item.get("discount_percent")
    lines: list[str] = [f"<b>{item['position']}. {_e(item['source_name'])}</b>"]
    source = _source_line(item)
    if source:
        lines.append(f"🏷 {source}")
    lines.append("Похожие товары в этом магазине:")
    candidates = item.get("candidates") or []
    for candidate in candidates[:3]:
        name = _a(candidate.get("url", ""), candidate.get("name", ""))
        lines.append(
            f"• {name} — {_e(_stock_text(candidate))}; "
            f"{_candidate_price_line(candidate, discount)}"
        )
    lines.append(f"<i>{_e(item.get('note') or 'Точное совпадение не подтверждено.')}</i>")
    return "\n".join(lines)


def _render_out(item: dict[str, Any]) -> str:
    product = item.get("product") or {}
    lines: list[str] = [
        f"<b>{item['position']}. {_a(product.get('url', ''), product.get('name', ''))}</b>"
    ]
    if product.get("coverage", 1) < 0.88:
        lines.append(f"<i>Из списка: {_e(item['source_name'])}</i>")
    lines.append("🔴 Сейчас нет в наличии в этом магазине (по данным сайта).")
    source = _source_line(item)
    if source:
        lines.append(f"🏷 {source}")
    return "\n".join(lines)


def _render_not_found(item: dict[str, Any]) -> str:
    lines: list[str] = [f"<b>{item['position']}. {_e(item['source_name'])}</b>"]
    source = _source_line(item)
    if source:
        lines.append(f"🏷 {source}")
    lines.append("⚪ Не найдено в каталоге этого магазина.")
    return "\n".join(lines)


def _render_error(item: dict[str, Any]) -> str:
    lines: list[str] = [f"<b>{item['position']}. {_e(item['source_name'])}</b>"]
    lines.append(f"⚠️ {_e(item.get('error') or 'Не удалось проверить товар.')}")
    return "\n".join(lines)


_RENDERERS = {
    "buy": _render_buy,
    "maybe": _render_maybe,
    "out": _render_out,
    "not_found": _render_not_found,
    "error": _render_error,
}


def _header(report: dict[str, Any]) -> str:
    store = report.get("store") or {}
    discount = report.get("discount_percent")
    lines = [
        "🏪 <b>Проверка скидок Магнита</b>",
        f"{_e(store.get('format'))} · {_e(store.get('address'))}",
        f"🕒 {_e(report.get('created_at_label'))}",
    ]
    if discount is not None:
        lines.append(f"🎟 Скидка источника: <b>{_e(discount)}%</b>")
    summary = report.get("summary") or {}
    lines.append(
        "Всего: {total} · 🟢 {buy} · 🟡 {maybe} · 🔴 {out} · ⚪ {not_found}".format(
            total=summary.get("total", 0),
            buy=summary.get("buy", 0),
            maybe=summary.get("maybe", 0),
            out=summary.get("out", 0),
            not_found=summary.get("not_found", 0),
        )
    )
    return "\n".join(lines)


def _footer(report: dict[str, Any], public_url: str = "") -> str:
    lines = [
        "<i>Расчёт: текущая цена Магнита × (1 − скидка). "
        "Цена «по карте» требует карту Магнит Плюс. "
        "Наличие и итоговая цена на кассе могут отличаться.</i>",
    ]
    if public_url:
        lines.append(f"🌐 {_a(public_url, 'Открыть веб-версию')}")
    return "\n".join(lines)


def build_messages(report: dict[str, Any], public_url: str = "", limit: int = 3900) -> list[str]:
    """Render a report into Telegram HTML messages below the 4096 char limit."""
    header = _header(report)
    footer = _footer(report, public_url)
    items = report.get("items") or []
    messages: list[str] = []
    current = header

    for status in STATUS_ORDER:
        group = [item for item in items if item.get("status") == status]
        if not group:
            continue
        title = f"<b>{STATUS_TITLES[status]}</b>"
        section_started = False
        for item in group:
            active_title = title if not section_started else ""
            piece = _RENDERERS[status](item)
            addition = (active_title + "\n\n" if active_title else "") + piece
            separator = "\n\n" if current else ""
            if current and len(current) + len(separator) + len(addition) > limit:
                messages.append(current)
                current = addition
            else:
                current = current + separator + addition if current else addition
            section_started = True

    if not messages and current == header:
        current = f"{header}\n\n<i>В сообщении не нашлось товаров для проверки.</i>"

    separator = "\n\n" if current else ""
    if current and len(current) + len(separator) + len(footer) > limit:
        messages.append(current)
        messages.append(footer)
    else:
        messages.append((current + separator + footer) if current else footer)
    return [m for m in messages if m.strip()]


def build_progress_text(current: int, total: int, item_name: str) -> str:
    short = item_name if len(item_name) <= 60 else item_name[:57] + "…"
    return f"⏳ Проверяю товары в Магните: {current}/{total}\n{_e(short)}"


def build_need_discount_text(count: int) -> str:
    return (
        f"Нашёл товаров: <b>{count}</b>.\n"
        "Выбери скидку из бота-источника — посчитаю цену после её применения."
    )
