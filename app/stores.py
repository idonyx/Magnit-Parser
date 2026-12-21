from __future__ import annotations

import gzip
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import Settings
from .utils import clean_space, normalize_text

log = logging.getLogger(__name__)


class StoreSearchError(RuntimeError):
    pass


# Magnit store-type codes observed in the public stores-facade API.
# Only MM ("Магнит у дома") is confirmed against the user's source coupon format.
# Other labels are best-effort display names; format_confirmed=False keeps them
# from being hard-filtered by coupon store-format rules until verified.
STORE_TYPE_META: dict[str, tuple[str, bool]] = {
    "MM": ("Магнит у дома", True),
    "MM_MINI": ("Магнит у дома (мини)", False),
    "GM": ("Магнит Экстра", False),
    "ME": ("Магнит Семейный", False),
    "MO": ("Магнит Опт", False),
}
SEARCH_STORE_TYPES = list(STORE_TYPE_META.keys())

STORE_SEARCH_URL = "https://magnit.ru/webgate/v1/stores-facade/search/detail"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Content-Type": "application/json",
    "Origin": "https://magnit.ru",
    "Referer": "https://magnit.ru/shops",
    "Accept-Encoding": "gzip",
}

_RATE_LOCK = threading.Lock()
_LAST_REQUEST = 0.0
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, list["Store"]]] = {}


@dataclass
class Store:
    code: str
    address: str
    type_code: str = ""
    store_type: str = "1"
    format: str = "Магазин Магнита"
    format_confirmed: bool = False

    @property
    def label(self) -> str:
        if not self.code:
            return "Магазин не выбран"
        return f"{self.format} · {self.address}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "address": self.address,
            "type_code": self.type_code,
            "store_type": self.store_type,
            "format": self.format,
            "format_confirmed": self.format_confirmed,
            "label": self.label,
        }


def store_from_dict(data: dict[str, Any]) -> Store:
    return Store(
        code=str(data.get("code") or "").strip(),
        address=str(data.get("address") or "").strip(),
        type_code=str(data.get("type_code") or "").strip(),
        store_type=str(data.get("store_type") or "1").strip() or "1",
        format=str(data.get("format") or "Магазин Магнита").strip(),
        format_confirmed=bool(data.get("format_confirmed")),
    )


def store_from_settings(settings: Settings) -> dict[str, Any]:
    if not settings.shop_code:
        return Store(
            code="",
            address="",
            type_code="",
            store_type=settings.shop_type,
            format="Магазин не выбран",
            format_confirmed=False,
        ).to_dict()
    return Store(
        code=settings.shop_code,
        address=settings.store_address,
        type_code="",
        store_type=settings.shop_type,
        format=settings.store_format,
        format_confirmed=settings.store_format_confirmed,
    ).to_dict()


def apply_store_to_settings(settings: Settings, data: dict[str, Any] | Store) -> Store:
    store = data if isinstance(data, Store) else store_from_dict(data)
    settings.shop_code = store.code
    settings.shop_type = store.store_type or "1"
    settings.store_format = store.format or "Магазин Магнита"
    settings.store_address = store.address or f"Магазин {store.code}"
    settings.store_format_confirmed = store.format_confirmed
    return store


def store_from_search_item(item: dict[str, Any]) -> Store | None:
    if not isinstance(item, dict) or item.get("isActive") is False:
        return None
    if str(item.get("status") or "") == "STATUS_INACTIVE":
        return None
    code = str((item.get("externalId") or {}).get("storeCode") or "").strip()
    address = clean_space(str(item.get("address") or ""))
    type_code = str(item.get("storeTypeV2") or "").strip()
    if not re.fullmatch(r"\d{5,10}", code) or not address:
        return None
    meta = STORE_TYPE_META.get(type_code)
    if meta is None:
        return None
    store_format, confirmed = meta
    return Store(
        code=code,
        address=address,
        type_code=type_code,
        store_type="1",
        format=store_format,
        format_confirmed=confirmed,
    )


def extract_store_from_text(value: str) -> Store | None:
    """Accept a Magnit store URL with shopCode or a bare numeric store code."""
    text = clean_space(value)
    if not text:
        return None
    code_match = re.search(r"(?i)shopcode=(\d{5,10})", text)
    if code_match:
        code = code_match.group(1)
        type_match = re.search(r"(?i)shoptype=([^&\s]+)", text)
        store_type = type_match.group(1) if type_match else "1"
    elif re.fullmatch(r"\d{5,10}", text):
        code = text
        store_type = "1"
    else:
        return None
    return Store(
        code=code,
        address=f"Магазин {code} (адрес уточняется)",
        type_code="",
        store_type=store_type,
        format="Магазин Магнита",
        format_confirmed=False,
    )


def normalize_address_query(value: str) -> str:
    text = clean_space(value).replace("ё", "е").replace("Ё", "Е")
    text = text.replace(",", " ")
    text = re.sub(r"(?i)(\d+)\s*к\s*(\d+)", r"\1 к \2", text)
    text = re.sub(r"(?i)(\d+)\s*корп(?:ус)?\.?\s*(\d+)", r"\1 к \2", text)
    text = re.sub(r"(?i)(\d+)\s*строение\s*(\d+)", r"\1 стр \2", text)
    text = re.sub(
        r"(?i)\b(?:улица|ул\.?|проспект|пр-т|пр\.?|переулок|пер\.?|шоссе|бульвар|б-р|"
        r"набережная|наб\.?|площадь|пл\.?|дом|д\.?|корпус|корп\.?|строение|стр\.?|"
        r"литера|лит\.?|помещение|помещ\.?|офис|оф\.?|г\.?)\b",
        " ",
        text,
    )
    text = re.sub(r"[.,;()№]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def address_query_variants(value: str) -> list[str]:
    base = normalize_address_query(value)
    if not base:
        return []
    variants = [base]
    tokens = base.split()
    first_number = next((i for i, token in enumerate(tokens) if re.search(r"\d", token)), None)
    if first_number is not None and first_number > 0:
        street_only = " ".join(tokens[:first_number]).strip()
        if street_only and street_only not in variants:
            variants.append(street_only)
    return variants


def _pace() -> None:
    global _LAST_REQUEST
    with _RATE_LOCK:
        now = time.monotonic()
        wait = 0.8 - (now - _LAST_REQUEST)
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST = time.monotonic()


def _fetch(query: str, limit: int) -> list[Store]:
    _pace()
    body = {
        "filters": {"query": query, "storeTypeListV2": SEARCH_STORE_TYPES},
        "pagination": {"size": max(limit, 10)},
    }
    request = urllib.request.Request(
        STORE_SEARCH_URL,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=HEADERS,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            if (response.headers.get("Content-Encoding") or "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            text = raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(500).decode("utf-8", errors="replace")
        except Exception:
            pass
        raise StoreSearchError(f"Поиск магазинов ответил HTTP {exc.code}: {detail[:160]}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StoreSearchError(f"Не удалось связаться с поиском магазинов: {type(exc).__name__}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StoreSearchError("Поиск магазинов вернул не JSON.") from exc
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    stores: list[Store] = []
    for item in rows:
        store = store_from_search_item(item)
        if store is not None:
            stores.append(store)
    return stores


def search_stores(query: str, limit: int = 8) -> list[Store]:
    raw_query = clean_space(query)
    if len(raw_query) < 3:
        return []
    variants = address_query_variants(raw_query)
    if not variants:
        return []
    for q in variants:
        key = normalize_text(q) + f":{limit}"
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            if cached and now - cached[0] < 300:
                return cached[1]
        stores = _fetch(q, limit)
        if stores:
            # Deduplicate by store code, keeping the API relevance order.
            unique: list[Store] = []
            seen: set[str] = set()
            for store in stores:
                if store.code not in seen:
                    seen.add(store.code)
                    unique.append(store)
            result = unique[:limit]
            with _CACHE_LOCK:
                _CACHE[key] = (time.monotonic(), result)
            log.info("store search %r -> %s via %r", raw_query, [(s.code, s.type_code) for s in result], q)
            return result
    return []
