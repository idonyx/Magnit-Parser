from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from .utils import (
    clean_space,
    extract_discount_hint,
    fix_ocr_text,
    normalize_text,
    parse_price_kopecks,
)


@dataclass
class SourceItem:
    name: str
    source_price: int | None = None
    source_qty: int | None = None
    discount_percent: int | None = None
    alt_names: list[str] = field(default_factory=list)
    source_title: str = ""
    store_formats: list[str] = field(default_factory=list)
    detail: bool = False
    from_ocr: bool = False

    def all_names(self) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for name in [self.name, *self.alt_names]:
            cleaned = clean_space(name).strip(" .,;•-—")
            key = normalize_text(cleaned)
            if cleaned and key not in seen:
                seen.add(key)
                result.append(cleaned)
        return result


@dataclass
class ParsedInput:
    items: list[SourceItem]
    discount_percent: int | None = None
    kind: str = "empty"  # list | card | empty
    text: str = ""
    note: str = ""


def _strip_prefix(line: str) -> str:
    line = clean_space(line)
    # Remove bullets and leading emoji/pictographs, keeping letters, digits and currency signs.
    line = re.sub(r"^[^\wА-Яа-яЁё0-9₽\[\(]+", "", line, flags=re.UNICODE)
    return line.strip()


_NOISE_PATTERNS = [
    r"выберите\s+нужный",
    r"ваш\s+баланс",
    r"сохрани\s+наш",
    r"избежать\s+потери",
    r"авторск",
    r"чтобы\s+прочитать",
    r"нужную\s+позицию",
    r"введите\s+количеств",
    r"^магазины\s*:",
    r"^описание\s*:",
    r"^товар\s*:",
    r"^цена\s*:",
    r"^доступно\s*:",
    r"^скидка\b",
    r"^купон",
    r"\bкупоны?\b",
    r"гамнит",
    r"^закрыть$",
    r"^покупка$",
    r"^гамнит$",
    r"^\d{1,2}:\d{2}$",
    r"^[^\wА-Яа-яЁё]+$",
]
_NOISE_RE = re.compile("|".join(_NOISE_PATTERNS), re.IGNORECASE)


def _is_noise(line: str) -> bool:
    line = _strip_prefix(line)
    if len(line) < 2:
        return True
    return bool(_NOISE_RE.search(line))


_PRICE = r"(?P<price>\d+(?:[.,]\d{1,2})?)"
_CURRENCY = r"(?:₽|руб(?:\.|лей|ля)?|р\.?|Р|е|€)"
_QTY_WITH_UNIT = re.compile(
    rf"^(?P<name>.+?)\s+{_PRICE}\s*{_CURRENCY}?\s+(?P<qtytext>\d[\d\s]{{0,6}}?[A-Za-zА-Яа-я]?\s*(?:шт\.?|шт|пгг|пип))\b\.?\s*$",
    re.IGNORECASE,
)
_PRICE_NO_QTY = re.compile(
    rf"^(?P<name>.+?)\s+{_PRICE}\s*(?:{_CURRENCY}\b.*|{_CURRENCY}\s*)$",
    re.IGNORECASE,
)


def _parse_list_line(line: str) -> SourceItem | None:
    cleaned = _strip_prefix(line.replace("|", " "))
    cleaned = cleaned.replace("—", " ").replace("–", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # OCR often prepends "[50%]"/"[5004"/"[ЯМ" from the emoji and discount
    # marker, or a stray single letter from a bullet pictograph.
    for _ in range(2):
        cleaned = re.sub(
            r"^\[(?:\d{1,4}\s*%?[A-Za-zА-Яа-я]?|[A-Za-zА-Яа-яЁё]{1,3})\]?\s+",
            "",
            cleaned,
        ).strip()
        cleaned = re.sub(r"^[A-Za-zА-Яа-яЁё][.,]?\s+(?=\S)", "", cleaned).strip()
    if not cleaned or _is_noise(cleaned):
        return None

    for regex in (_QTY_WITH_UNIT, _PRICE_NO_QTY):
        match = regex.match(cleaned)
        if not match:
            continue
        name = _strip_prefix(match.group("name")).strip(" -,;:")
        if len(name) < 2:
            continue
        price = parse_price_kopecks(match.group("price"))
        if price is None:
            continue
        qty = None
        if "qtytext" in match.groupdict() and match.group("qtytext"):
            try:
                digits = re.sub(r"\D", "", match.group("qtytext"))
                qty = int(digits) if digits else None
                if qty < 0:
                    qty = None
            except ValueError:
                qty = None
        return SourceItem(name=name, source_price=price, source_qty=qty)

    # Conservative fallback for a plain one-product-per-line list.
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", cleaned)
    words = [w for w in re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", cleaned) if len(w) > 1]
    if len(letters) >= 5 and len(words) >= 2 and ":" not in cleaned[:20]:
        if not re.search(r"(?i)баланс|сайт|http|лавка|товар|цена|скидк|купон|магазин", cleaned):
            return SourceItem(name=cleaned)
    return None


_SECTION_DESCRIPTION = re.compile(r"^\s*описание\s*:?", re.IGNORECASE)
_SECTION_DISCOUNT = re.compile(r"^\s*скидк[а-я]*\b", re.IGNORECASE)
_SECTION_STORES = re.compile(r"^\s*магазины\s*:?", re.IGNORECASE)
_SECTION_OTHER = re.compile(r"^\s*(?:введите\s+количеств|покупка\b)", re.IGNORECASE)


def _find_line_value(lines: Iterable[str], label: str) -> str:
    regex = re.compile(rf"^\s*(?:[A-Za-zА-Яа-яЁё]\s+)?{label}\s*:?\s*(.*)$", re.IGNORECASE)
    for line in lines:
        m = regex.match(line)
        if m:
            return clean_space(m.group(1))
    return ""


def _clean_product_name(value: str) -> str:
    value = clean_space(value)
    value = re.sub(r"^[•·*-]\s*", "", value)
    if value.startswith("["):
        # "[50%] Название" or OCR-corrupted "[5004 Название".
        value = re.sub(r"^\[[^\]]*\]\s*", "", value)
        value = re.sub(r"^\[\S*\s+", "", value)
    value = re.sub(r"^\(\d{1,2}\s*%\s*\)\s*", "", value)
    value = re.sub(r"^\d{1,2}\s*%\s*\)?\s*", "", value)
    value = value.strip(" •·-—.,;:")
    return clean_space(value)


def parse_card(text: str) -> SourceItem | None:
    """Parse a forwarded «Покупка» card (text or OCR result)."""
    lines = [_strip_prefix(line) for line in text.splitlines() if clean_space(line)]
    lines = [line for line in lines if line]
    if not lines:
        return None
    joined = "\n".join(lines)
    has_card_markers = bool(re.search(r"(?im)^\s*товар\s*:", joined)) and bool(
        re.search(r"(?im)^\s*(?:доступно|цена|скидка)\b", joined)
    )
    if not has_card_markers:
        return None

    title = _strip_prefix(_find_line_value(lines, r"товар"))
    title = re.sub(r"^[^\wА-Яа-яЁё0-9]+", "", title).strip()
    price_line = _find_line_value(lines, r"цена")
    qty_line = _find_line_value(lines, r"доступно")
    price_match = re.search(r"(\d+(?:[.,]\d{1,2})?)", price_line)
    qty_match = re.search(r"(\d{1,4})", qty_line)
    source_price = parse_price_kopecks(price_match.group(1)) if price_match else None
    source_qty = int(qty_match.group(1)) if qty_match else None

    # Description block, until the next semantic section.
    desc_lines: list[str] = []
    in_desc = False
    for line in lines:
        if _SECTION_DESCRIPTION.match(line):
            in_desc = True
            rest = re.sub(r"^\s*описание\s*:?\s*", "", line, flags=re.IGNORECASE)
            if rest:
                desc_lines.append(rest)
            continue
        if in_desc:
            if _SECTION_DISCOUNT.match(line) or _SECTION_STORES.match(line) or _SECTION_OTHER.match(line):
                break
            desc_lines.append(line)
    desc_text = _clean_product_name(" ".join(desc_lines))
    # Remove a trailing "Скидка предоставляется..." if it stuck to the description.
    desc_text = re.split(r"\s+Скидка предоставляется\b", desc_text, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    desc_text = re.sub(r"\s+Скидка\s+\d{1,2}%.*$", "", desc_text, flags=re.IGNORECASE).strip()

    # OCR sometimes loses the "Описание:" heading but keeps the "[50%] ..." line.
    if not desc_text or len(desc_text) < 8:
        for idx, line in enumerate(lines):
            if not re.match(r"^\[\s*\d{1,4}\b", line):
                continue
            segments = [re.sub(r"^\[\S+\s*", "", line)]
            for nxt in lines[idx + 1 :]:
                if (
                    _SECTION_DISCOUNT.match(nxt)
                    or _SECTION_STORES.match(nxt)
                    or _SECTION_OTHER.match(nxt)
                    or re.match(r"^\s*Скидка предоставляется", nxt, re.IGNORECASE)
                    or re.match(r"^\s*введите\b", nxt, re.IGNORECASE)
                ):
                    break
                segments.append(nxt)
            candidate = _clean_product_name(" ".join(segments))
            if len(candidate) >= 8:
                desc_text = candidate
                break

    # The description names the exact product applied by the discount.
    name = desc_text if len(desc_text) >= 4 else title
    if not name:
        return None

    # Discount: explicit "Скидка 50%" or "[50%]" in the description.
    discount: int | None = None
    m = re.search(r"(?im)^\s*скидк[а-я]*\s*:?\s*(\d{1,2})\s*%", joined)
    if m:
        discount = int(m.group(1))
    if discount is None:
        found = [int(x) for x in re.findall(r"\[(\d{1,2})\s*%\]", joined)]
        found = [x for x in found if 1 <= x <= 90]
        if found:
            discount = found[0]
    if discount is None:
        found = [int(x) for x in re.findall(r"(?<!\d)(\d{1,2})\s*%", joined)]
        found = [x for x in found if 1 <= x <= 90]
        if found:
            discount = found[0]
    if discount is not None and not (1 <= discount <= 90):
        discount = None

    # Store formats list.
    formats: list[str] = []
    in_stores = False
    for line in lines:
        if _SECTION_STORES.match(line):
            in_stores = True
            rest = re.sub(r"^\s*магазины\s*:?\s*", "", line, flags=re.IGNORECASE)
            if rest:
                formats.append(_strip_prefix(rest))
            continue
        if in_stores:
            if _SECTION_OTHER.match(line) or re.match(r"^\s*(?:введите|количество)", line, re.IGNORECASE):
                break
            if len(line) < 50 and not re.search(r"(?i)скидк|предоставля|товар|цена|доступно", line):
                formats.append(line)
    formats = [f for f in formats if f and len(f) < 50]

    return SourceItem(
        name=name,
        source_price=source_price,
        source_qty=source_qty,
        discount_percent=discount,
        source_title=title,
        store_formats=formats,
        detail=True,
    )


def parse_list(text: str) -> list[SourceItem]:
    items: list[SourceItem] = []
    for raw_line in text.splitlines():
        line = clean_space(raw_line)
        if not line:
            continue
        item = _parse_list_line(line)
        if item is not None:
            items.append(item)
    return items


def _score_card(item: SourceItem) -> tuple:
    return (
        item.discount_percent is not None,
        len(item.store_formats),
        len(item.name),
        item.source_qty is not None,
        item.source_price is not None,
    )


def parse_text(text: str) -> ParsedInput:
    """Parse a text message: a forwarded card or a product list."""
    text = clean_space(text) if "\n" not in text else text
    if not text.strip():
        return ParsedInput([], kind="empty", text="")
    card = parse_card(text)
    if card is not None:
        return ParsedInput([card], discount_percent=card.discount_percent, kind="card", text=text)
    items = parse_list(text)
    discount = extract_discount_hint(text)
    return ParsedInput(items, discount_percent=discount, kind="list" if items else "empty", text=text)


def _pick_primary_name(high: str, low: str) -> tuple[str, list[str]]:
    """Merge two OCR passes for the same row; keep the other spelling as a query alternative."""
    high = clean_space(high)
    low = clean_space(low)
    if not low:
        return high, []
    if not high:
        return low, []
    if normalize_text(high) == normalize_text(low):
        return high, []
    high_score = len(re.findall(r"[A-Za-zА-Яа-яЁё]", high))
    low_score = len(re.findall(r"[A-Za-zА-Яа-яЁё]", low))
    # Prefer high-res unless the low-res pass recovered materially more of the name
    # (typical for small brand lettering such as "Kinder", "FitActive", "Milka").
    if low_score > high_score * 1.25:
        return low, [high]
    return high, [low]


def parse_ocr(texts: list[str], caption_discount: int | None = None) -> ParsedInput:
    """Parse two OCR passes of the same screenshot and merge them conservatively."""
    nonempty = [t for t in texts if t and t.strip()]
    if not nonempty:
        return ParsedInput([], discount_percent=caption_discount, kind="empty")

    # A purchase card is unambiguous; select the best pass.
    cards: list[SourceItem] = []
    list_variants: list[list[SourceItem]] = []
    for text in nonempty:
        parsed = parse_text(text)
        if parsed.kind == "card" and parsed.items:
            cards.append(parsed.items[0])
        elif parsed.kind == "list" and parsed.items:
            list_variants.append(parsed.items)

    text_discounts = [
        parsed.discount_percent
        for text in nonempty
        for parsed in [parse_text(text)]
        if parsed.discount_percent is not None
    ]
    if cards:
        best = max(cards, key=_score_card)
        if best.discount_percent is None:
            best.discount_percent = caption_discount
        best.from_ocr = True
        best.name = fix_ocr_text(best.name)
        best.source_title = fix_ocr_text(best.source_title)
        best.alt_names = list(dict.fromkeys(fix_ocr_text(a) for a in best.alt_names if fix_ocr_text(a) != best.name))[:3]
        return ParsedInput([best], discount_percent=best.discount_percent, kind="card", note="ocr")

    if not list_variants:
        return ParsedInput([], discount_percent=caption_discount, kind="empty", note="ocr")
    if caption_discount is None and len(set(text_discounts)) == 1:
        caption_discount = text_discounts[0]

    # Pick the pass with the most product rows. If both found the same number,
    # merge by row order; screenshots are read top-to-bottom in both passes.
    max_count = max(len(v) for v in list_variants)
    candidates = [v for v in list_variants if len(v) == max_count]
    if len(candidates) == 1 or max_count == 0:
        base = list(candidates[0])
    else:
        high, low = candidates[0], candidates[1]
        base = []
        for h, l in zip(high, low):
            primary, alt = _pick_primary_name(h.name, l.name)
            merged_alt = list(dict.fromkeys([*alt, *h.alt_names, *l.alt_names]))
            source_price = h.source_price if h.source_price is not None else l.source_price
            base.append(
                SourceItem(
                    name=primary,
                    source_price=source_price,
                    source_qty=None,  # OCR often confuses 1/7, 12/112 etc.; don't present as fact
                    discount_percent=caption_discount,
                    alt_names=merged_alt,
                    from_ocr=True,
                )
            )
    for item in base:
        item.from_ocr = True
        item.name = fix_ocr_text(item.name)
        item.alt_names = list(dict.fromkeys(fix_ocr_text(a) for a in item.alt_names if fix_ocr_text(a) != item.name))
        item.discount_percent = item.discount_percent if item.discount_percent is not None else caption_discount
        # OCR list quantities are not trustworthy enough to state as source stock.
        item.source_qty = None
    return ParsedInput(base, discount_percent=caption_discount, kind="list", note="ocr")


def apply_discount(parsed: ParsedInput, discount_percent: int | None) -> ParsedInput:
    """Attach the user's chosen discount where the message itself didn't provide one."""
    if discount_percent is not None:
        parsed.discount_percent = discount_percent
        for item in parsed.items:
            if item.discount_percent is None:
                item.discount_percent = discount_percent
    return parsed
