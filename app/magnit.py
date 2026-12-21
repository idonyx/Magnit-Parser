from __future__ import annotations

import gzip
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import Settings
from .utils import build_magnit_url, clean_space, extract_weight_g, normalize_text, token_set

log = logging.getLogger(__name__)


class MagnitError(RuntimeError):
    """Base error for Magnit catalog access."""


class MagnitBlockedError(MagnitError):
    """HTTP 403/429 or an anti-bot page; do not retry aggressively."""


class StoreMismatchError(MagnitError):
    """The API answered for a different store than the configured one."""


class NotFoundError(MagnitError):
    pass


@dataclass
class Product:
    product_id: str
    name: str
    price_kopecks: int | None
    price_kind: str  # "card" | "regular" | ""
    in_stock: bool | None
    quantity: int | None
    url: str
    image: str
    badges: list[str]
    old_price_kopecks: int | None
    promotion_discount: int | None
    store_code: str
    seo_code: str
    weight_g: int | None
    weighted: bool = False

    @property
    def price_label(self) -> str:
        if self.price_kind == "card":
            return "по карте Магнит Плюс"
        if self.price_kind == "regular":
            return "обычная цена"
        return ""

    @property
    def tokens(self) -> set[str]:
        return token_set(self.name)


SEARCH_URL = "https://magnit.ru/webgate/v2/goods/search"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Content-Type": "application/json",
    "Origin": "https://magnit.ru",
    "Referer": "https://magnit.ru/",
    "Accept-Encoding": "gzip",
}
_CHALLENGE_MARKERS = (
    "servicepipe.tech/loaders",
    "/exhkqyad",
    "/xpvnsulc/",
    "__qrator",
    "ddos-guard",
    "cf-browser-verification",
    "smartcaptcha",
)

# One shared pacing clock/cache for all worker threads and web requests.
_GLOBAL_RATE_LOCK = threading.Lock()
_GLOBAL_LAST_REQUEST = 0.0
_GLOBAL_CACHE_LOCK = threading.Lock()
_GLOBAL_CACHE: dict[str, tuple[float, list["Product"]]] = {}


def _decode_json(raw: bytes, content_encoding: str | None) -> dict[str, Any]:
    if (content_encoding or "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MagnitError("Магнит вернул ответ не в UTF-8.") from exc
    if not text.lstrip().startswith(("{", "[")):
        low = text[:4096].lower()
        if any(marker in low for marker in _CHALLENGE_MARKERS):
            raise MagnitBlockedError("Магнит вернул антибот-заглушку.")
        raise MagnitError("Магнит вернул не JSON (возможно, заглушку или ошибку).")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MagnitError("Не удалось разобрать JSON Магнита.") from exc
    if not isinstance(parsed, dict):
        raise MagnitError("Неожиданный формат ответа Магнита.")
    return parsed


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_product(raw: dict[str, Any], settings: Settings, requested_store: str) -> Product | None:
    pid = str(raw.get("id") or raw.get("productId") or "").strip()
    name = clean_space(str(raw.get("name") or ""))
    if not pid or not name:
        return None
    store_code = str(raw.get("storeCode") or requested_store).strip()
    if store_code and store_code != requested_store:
        raise StoreMismatchError(
            f"Магнит вернул магазин {store_code} вместо {requested_store}. "
            "Проверь код магазина и повтори позже."
        )

    badges: list[str] = []
    is_loyalty = False
    for badge in raw.get("badges") or []:
        if not isinstance(badge, dict):
            continue
        text = clean_space(str(badge.get("text") or ""))
        if text and text not in badges:
            badges.append(text)
        badge_id = str(badge.get("id") or "")
        if badge_id == "3" or normalize_text(text) in {"по карте", "цена по карте"}:
            is_loyalty = True

    quantity = _as_int(raw.get("quantity"))
    is_missing = raw.get("isMissing")
    if is_missing is True:
        in_stock: bool | None = False
    elif quantity is not None:
        in_stock = quantity > 0
    elif is_missing is False:
        in_stock = True
    else:
        in_stock = None

    price_kopecks: int | None = None
    if in_stock is not False:
        raw_price = _as_int(raw.get("price"))
        if raw_price is not None and raw_price > 0:
            price_kopecks = raw_price
    promo = raw.get("promotion") if isinstance(raw.get("promotion"), dict) else {}
    old_price = _as_int(promo.get("oldPrice"))
    if old_price is not None and old_price <= 0:
        old_price = None
    promo_discount = _as_int(promo.get("discountPercent"))
    if promo_discount is not None and not (1 <= promo_discount <= 99):
        promo_discount = None

    weighted_raw = raw.get("weighted") if isinstance(raw.get("weighted"), dict) else {}
    is_weighted = bool(weighted_raw.get("isWeighted") is True)
    gallery = raw.get("gallery") or []
    image = ""
    for entry in gallery:
        if isinstance(entry, dict) and str(entry.get("url") or "").startswith("https://"):
            image = str(entry["url"])
            break

    seo_code = str(raw.get("seoCode") or "").strip()
    url = build_magnit_url(settings.shop_code, settings.shop_type, pid, seo_code)
    return Product(
        product_id=pid,
        name=name,
        price_kopecks=price_kopecks,
        price_kind=("card" if is_loyalty else "regular") if price_kopecks is not None else "",
        in_stock=in_stock,
        quantity=quantity,
        url=url,
        image=image,
        badges=badges,
        old_price_kopecks=old_price,
        promotion_discount=promo_discount,
        store_code=store_code,
        seo_code=seo_code,
        weight_g=extract_weight_g(name),
        weighted=is_weighted,
    )


class MagnitClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _pace(self) -> None:
        global _GLOBAL_LAST_REQUEST
        with _GLOBAL_RATE_LOCK:
            now = time.monotonic()
            wait = self.settings.magnit_min_gap - (now - _GLOBAL_LAST_REQUEST)
            if wait > 0:
                time.sleep(wait)
            _GLOBAL_LAST_REQUEST = time.monotonic()

    def _request_once(self, query: str) -> dict[str, Any]:
        body = {
            "term": query,
            "pagination": {"limit": self.settings.search_limit, "offset": 0},
            "sort": {"order": "desc", "type": "popularity"},
            "storeCode": self.settings.shop_code,
            "storeType": self.settings.shop_type,
            "catalogType": "1",
            "includeAdultGoods": True,
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(SEARCH_URL, data=data, headers=HEADERS, method="POST")
        with urllib.request.urlopen(request, timeout=self.settings.magnit_timeout) as response:
            raw = response.read()
            return _decode_json(raw, response.headers.get("Content-Encoding"))

    def search(self, query: str) -> list[Product]:
        query = clean_space(query)
        if not query:
            return []
        key = f"{self.settings.shop_code}:{query.lower()}"
        now = time.monotonic()
        with _GLOBAL_CACHE_LOCK:
            cached = _GLOBAL_CACHE.get(key)
            if cached and now - cached[0] < self.settings.cache_ttl:
                return list(cached[1])

        last_exc: Exception | None = None
        for attempt in range(3):
            self._pace()
            try:
                payload = self._request_once(query)
                raw_items = payload.get("items")
                if not isinstance(raw_items, list):
                    raise MagnitError("В ответе Магнита нет списка товаров.")
                products: list[Product] = []
                for raw in raw_items:
                    if isinstance(raw, dict):
                        product = _normalize_product(raw, self.settings, self.settings.shop_code)
                        if product is not None:
                            products.append(product)
                with _GLOBAL_CACHE_LOCK:
                    _GLOBAL_CACHE[key] = (time.monotonic(), products)
                return products
            except urllib.error.HTTPError as exc:
                last_exc = exc
                body = ""
                try:
                    body = exc.read(2048).decode("utf-8", errors="replace").lower()
                except Exception:
                    pass
                if exc.code == 429:
                    retry_after = 5
                    try:
                        retry_after = min(30, max(3, int(exc.headers.get("Retry-After", "5"))))
                    except (TypeError, ValueError):
                        pass
                    if attempt < 1:
                        log.warning("Magnit 429; sleeping %ss before retry", retry_after)
                        time.sleep(retry_after)
                        continue
                    raise MagnitBlockedError("Магнит ограничил частоту запросов (429). Попробуй чуть позже.") from exc
                if exc.code == 403 or any(marker in body for marker in _CHALLENGE_MARKERS):
                    raise MagnitBlockedError("Магнит заблокировал автоматический запрос (403/антибот).") from exc
                if exc.code >= 500 and attempt < 1:
                    time.sleep(1.5)
                    continue
                raise MagnitError(f"Магнит ответил HTTP {exc.code}.") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt < 1:
                    time.sleep(1.5)
                    continue
                raise MagnitError(f"Не удалось связаться с Магнитом: {exc}") from exc
            except MagnitError:
                raise
        raise MagnitError(f"Не удалось получить данные Магнита: {last_exc}")
