from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def clean_space(value: str) -> str:
    value = value.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
    value = unicodedata.normalize("NFKC", value)
    return re.sub(r"[ \t]+", " ", value).strip()


def normalize_text(value: str) -> str:
    value = clean_space(value).lower().replace("ё", "е")
    value = value.replace("—", "-").replace("–", "-")
    return value


def _latin_to_cyr_lookalike(token: str) -> str:
    table = str.maketrans(
        {
            "A": "а", "B": "в", "C": "с", "E": "е", "H": "н", "K": "к",
            "M": "м", "O": "о", "P": "р", "T": "т", "X": "х", "Y": "у",
            "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у",
        }
    )
    return token.translate(table)


# A few recurring OCR/brand variants from the source screenshots.
TOKEN_ALIASES = {
    "miika": "milka",
    "мика": "milka",
    "млка": "milka",
    "сен": "sen",
    "сой": "soy",
    "fltactive": "fitactive",
    "fltactlve": "fitactive",
    "fitactlve": "fitactive",
}

# Recurring OCR slips from screenshots of the source bot. Applied only to OCR
# output before display/search; this is deliberately a small, explainable list.
_OCR_FIXES = [
    (r"\bмика\b", "Milka"),
    (r"\bmiika\b", "Milka"),
    (r"\bмлка\b", "Milka"),
    (r"\bмдвент\b", "Адвент"),
    (r"\bадпнт\b", "Адвент"),
    (r"\bколлещия\b", "коллекция"),
    (r"\bкондитерий\b", "кондитерский"),
    (r"\bfltactive\b", "FitActive"),
    (r"\bfltactlve\b", "FitActive"),
    (r"\bkinder\b", "Kinder"),
    (r"\bfelix\b", "Felix"),
    (r"\$иби(?:\s*[—–-]?\s*ая)?", "Сибирская"),
    (r"(?i)^фпицца\b", "Пицца"),
    (r"(?i)\bувлажный\b", "Влажный"),
    (r"(?i)\bsattletts\b", "Saltletts"),
    (r"(?i)\bсоо1\s*сок\b", "Cool Cola"),
    (r"(?i)\bсоо1\s*со1а\b", "Cool Cola"),
    (r"(?i)\bсоо1\b", "Cool Cola"),
    (r"(?i)\bмавжелад\b", "Мармелад"),
    (r"(?i)\bапвская\b", "Азовская"),
    (r"(?i)\bсок\s+сады\s+придонья\b", "Сок Сады Придонья"),
]


def fix_ocr_text(value: str) -> str:
    result = clean_space(value)
    for pattern, replacement in _OCR_FIXES:
        result = re.sub(pattern, replacement, result, flags=re.IGNORECASE)
    return result


def token_set(value: str) -> set[str]:
    """Normalized token set, including Cyrillic lookalikes for mixed-script OCR."""
    raw = normalize_text(value)
    raw = re.sub(r"[^0-9a-zа-я]+", " ", raw)
    tokens: set[str] = set()
    for token in raw.split():
        if not token:
            continue
        tokens.add(token)
        if re.search(r"[a-z]", token) and re.search(r"[а-я]", token):
            tokens.add(_latin_to_cyr_lookalike(token))
        if token in TOKEN_ALIASES:
            tokens.add(TOKEN_ALIASES[token])
        # normalise decimal comma inside a token, e.g. 1,3кг
    return tokens


def word_tokens(value: str) -> list[str]:
    normalized = normalize_text(value)
    return re.findall(r"[0-9a-zа-я]+", normalized)


_STOP_WORDS = {
    "для", "и", "с", "в", "на", "из", "по", "к", "от", "до", "или", "а",
    "the", "and", "with", "for",
}


def is_stop_word(token: str) -> bool:
    return token in _STOP_WORDS


_MASS_RE = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(кг|г|гр)(?![а-яa-z])", re.IGNORECASE)
_VOLUME_RE = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(мл|л)(?![а-яa-z])", re.IGNORECASE)


def extract_weight_g(value: str) -> int | None:
    matches = _MASS_RE.findall(value)
    if not matches:
        return None
    parsed: list[int] = []
    for number, unit in matches:
        try:
            amount = Decimal(number.replace(",", "."))
        except InvalidOperation:
            continue
        grams = int((amount * 1000).to_integral_value(rounding=ROUND_HALF_UP)) if unit.lower() == "кг" else int(
            amount.to_integral_value(rounding=ROUND_HALF_UP)
        )
        if 1 <= grams <= 100_000:
            parsed.append(grams)
    if not parsed:
        return None
    # A title can have one package weight. Prefer the largest declared one.
    return max(parsed)


def extract_volume_ml(value: str) -> int | None:
    matches = _VOLUME_RE.findall(value)
    if not matches:
        return None
    parsed: list[int] = []
    for number, unit in matches:
        try:
            amount = Decimal(number.replace(",", "."))
        except InvalidOperation:
            continue
        ml = int((amount * 1000).to_integral_value(rounding=ROUND_HALF_UP)) if unit.lower() == "л" else int(
            amount.to_integral_value(rounding=ROUND_HALF_UP)
        )
        if 1 <= ml <= 100_000:
            parsed.append(ml)
    return max(parsed) if parsed else None


def parse_price_kopecks(value: str | int | float | Decimal | None) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value).replace("\u00a0", " ").replace(" ", "").replace(",", ".")
    text = re.sub(r"[^\d.]", "", text)
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if amount <= 0:
        return None
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def format_money(kopecks: int | None) -> str:
    if kopecks is None:
        return "—"
    amount = (Decimal(int(kopecks)) / Decimal(100)).quantize(Decimal("0.01"))
    if amount == amount.to_integral_value():
        text = f"{int(amount):,}".replace(",", " ")
        return f"{text} ₽"
    text = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} ₽"


def format_quantity(value: int | None) -> str:
    if value is None:
        return "—"
    return f"{value} шт"


def discounted_price_kopecks(price_kopecks: int | None, discount_percent: int | None) -> int | None:
    if price_kopecks is None:
        return None
    percent = 0 if discount_percent is None else max(0, min(95, int(discount_percent)))
    amount = Decimal(price_kopecks) * (Decimal(100 - percent) / Decimal(100))
    return int(amount.to_integral_value(rounding=ROUND_HALF_UP))


def extract_discount_hint(text: str) -> int | None:
    """Find an explicit percent in a caption or small header, e.g. '50%' or '/d 50'."""
    if not text:
        return None
    normalized = clean_space(text).lower()
    percents = [int(x) for x in re.findall(r"(?<!\d)(\d{1,2})\s*%", normalized)]
    percents = [p for p in percents if 1 <= p <= 90]
    if percents:
        unique = sorted(set(percents))
        if len(unique) == 1:
            return unique[0]
        return None
    # A caption that is simply "50" is convenient for forwarded screenshots.
    bare = re.fullmatch(r"(?:/d(?:iscount)?\s+)?(\d{1,2})", normalized)
    if bare:
        value = int(bare.group(1))
        if 1 <= value <= 90:
            return value
    return None


def normalize_store_format(value: str) -> str:
    return normalize_text(value).replace("магазин", "").strip(" .,-")


def build_magnit_url(shop_code: str, shop_type: str, product_id: str, seo_code: str = "") -> str:
    slug = f"{product_id}-{seo_code}" if seo_code else product_id
    return f"https://magnit.ru/product/{slug}?shopCode={shop_code}&shopType={shop_type}"
