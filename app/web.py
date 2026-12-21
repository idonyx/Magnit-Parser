from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import Settings
from .ocr import OcrError, recognize_image
from .parsing import parse_ocr, parse_text
from .service import run_check
from .storage import Storage
from .stores import (
    STORE_TYPE_META,
    Store,
    StoreSearchError,
    apply_store_to_settings,
    extract_store_from_text,
    search_stores,
    store_from_settings,
)

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class WebApp:
    def __init__(self, settings: Settings, storage: Storage):
        self.settings = settings
        self.storage = storage


def _json_bytes(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def make_handler(app: WebApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "MagnitChecker/0.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            log.debug("web " + fmt, *args)

        # ------------------------------------------------------------- helpers
        def _send_bytes(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if extra:
                for key, value in extra.items():
                    self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_json(self, status: int, payload: Any) -> None:
            self._send_bytes(status, _json_bytes(payload), "application/json; charset=utf-8")

        def _send_error_json(self, status: int, message: str) -> None:
            self._send_json(status, {"ok": False, "error": message})

        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                return None
            if length <= 0 or length > 20 * 1024 * 1024:
                return None
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None
            return data if isinstance(data, dict) else None

        def _serve_static(self, path: str) -> None:
            if path == "/" or path == "":
                target = STATIC_DIR / "index.html"
            elif path.startswith("/static/"):
                relative = path[len("/static/") :]
                target = (STATIC_DIR / relative).resolve()
                if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
                    self._send_error_json(HTTPStatus.FORBIDDEN, "forbidden")
                    return
            else:
                self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
                return
            if not target.exists() or not target.is_file():
                self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
                return
            suffix = target.suffix.lower()
            content_type = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".ico": "image/x-icon",
            }.get(suffix, "application/octet-stream")
            try:
                data = target.read_bytes()
            except OSError:
                self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
                return
            self._send_bytes(HTTPStatus.OK, data, content_type)

        # -------------------------------------------------------------- routes
        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/api/health":
                report = app.storage.get_latest_report(app.settings.shop_code)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "store": app.settings.store_label,
                        "shop_code": app.settings.shop_code,
                        "active_store": store_from_settings(app.settings),
                        "has_report": bool(report),
                    },
                )
                return
            if path == "/api/latest":
                report = app.storage.get_latest_report(app.settings.shop_code)
                self._send_json(HTTPStatus.OK, {"ok": True, "report": report})
                return
            if path == "/api/store":
                self._send_json(HTTPStatus.OK, {"ok": True, "store": store_from_settings(app.settings)})
                return
            if path == "/api/stores/search":
                query = (parse_qs(urlparse(self.path).query).get("q") or [""])[0].strip()
                if len(query) < 3:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Введи улицу и дом (минимум 3 символа).")
                    return
                try:
                    stores = search_stores(query, limit=8)
                except StoreSearchError as exc:
                    self._send_error_json(HTTPStatus.BAD_GATEWAY, str(exc))
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "query": query, "results": [s.to_dict() for s in stores]},
                )
                return
            if path.startswith("/api/"):
                self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
                return
            self._serve_static(path)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path not in {"/api/check", "/api/check-image", "/api/store"}:
                self._send_error_json(HTTPStatus.NOT_FOUND, "not found")
                return
            payload = self._read_json()
            if payload is None:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Некорректный запрос.")
                return
            if path == "/api/check":
                self._handle_check_text(payload)
            elif path == "/api/store":
                self._handle_store_select(payload)
            else:
                self._handle_check_image(payload)

        def _handle_store_select(self, payload: dict[str, Any]) -> None:
            value = str(payload.get("value") or "").strip()
            if value:
                store = extract_store_from_text(value)
                if store is None:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "Не увидел код магазина. Нужна ссылка magnit.ru с shopCode=… или числовой код магазина.",
                    )
                    return
            else:
                code = str(payload.get("code") or "").strip()
                address = str(payload.get("address") or "").strip()
                type_code = str(payload.get("type_code") or "").strip()
                meta = STORE_TYPE_META.get(type_code)
                if not re.fullmatch(r"\d{5,10}", code) or not address or meta is None:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Некорректные данные магазина. Найди магазин поиском по адресу.")
                    return
                store = Store(
                    code=code,
                    address=address[:300],
                    type_code=type_code,
                    store_type="1",
                    format=meta[0],
                    format_confirmed=meta[1],
                )
            store_data = store.to_dict()
            app.storage.set_active_store(store_data)
            apply_store_to_settings(app.settings, store_data)
            log.info("Web active store changed: %s %s", store.code, store.address)
            self._send_json(HTTPStatus.OK, {"ok": True, "store": store_data})

        def _parse_discount(self, payload: dict[str, Any]) -> int | None:
            raw = payload.get("discount")
            if raw is None or raw == "":
                return None
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return None
            return value if 0 <= value <= 90 else None

        def _handle_check_text(self, payload: dict[str, Any]) -> None:
            if not app.settings.shop_code:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Сначала выберите магазин в шапке сайта.")
                return
            text = str(payload.get("text") or "").strip()
            if not text:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Вставь список товаров.")
                return
            parsed = parse_text(text)
            if not parsed.items:
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    "Не увидел товары. Нужны строки вида «Название | 81 ₽ | 19шт» или карточка «Покупка».",
                )
                return
            # A discount embedded in the text/card is authoritative; the select is
            # only a default for plain lists that don't mention it.
            discount = parsed.discount_percent
            if discount is None:
                discount = self._parse_discount(payload)
            if discount is None and not any(item.discount_percent is not None for item in parsed.items):
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Укажи скидку: 30, 40, 50, 70 или 0.")
                return
            try:
                report = run_check(
                    app.settings,
                    app.storage,
                    parsed.items,
                    source_type="web",
                    default_discount=discount,
                )
            except Exception as exc:
                log.exception("Web text check failed")
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Не удалось проверить: {exc}")
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "report": report})

        def _handle_check_image(self, payload: dict[str, Any]) -> None:
            if not app.settings.shop_code:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Сначала выберите магазин в шапке сайта.")
                return
            raw = str(payload.get("image_base64") or "")
            if not raw:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Не передано изображение.")
                return
            if "," in raw and raw.lstrip().startswith("data:"):
                header, raw = raw.split(",", 1)
                suffix = ".png" if "png" in header.lower() else ".jpg"
            else:
                suffix = ".png"
            try:
                image_bytes = base64.b64decode(raw, validate=False)
            except Exception:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Некорректный файл изображения.")
                return
            if not image_bytes or len(image_bytes) > 15 * 1024 * 1024:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Изображение пустое или слишком большое (максимум 15 МБ).")
                return
            temp_path = app.settings.data_dir / "tmp" / f"web_{secrets.token_hex(8)}{suffix}"
            temp_path.write_bytes(image_bytes)
            try:
                passes = recognize_image(app.settings, temp_path)
                caption_discount = self._parse_discount(payload)
                parsed = parse_ocr(passes, caption_discount=caption_discount)
                if not parsed.items:
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "Не удалось найти товары на скриншоте. Попробуй скриншот с видимыми названиями и ценами или пришли текст.",
                    )
                    return
                discount = caption_discount
                if discount is None:
                    discount = parsed.discount_percent
                if discount is None and not any(item.discount_percent is not None for item in parsed.items):
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "Укажи скидку: 30, 40, 50, 70 или 0.")
                    return
                report = run_check(
                    app.settings,
                    app.storage,
                    parsed.items,
                    source_type="web-photo",
                    default_discount=discount,
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "report": report})
            except OcrError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(exc))
            except Exception as exc:
                log.exception("Web image check failed")
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, f"Не удалось проверить: {exc}")
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    return Handler


class WebServer:
    def __init__(self, settings: Settings, storage: Storage):
        self.settings = settings
        self.storage = storage
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> str:
        handler = make_handler(WebApp(self.settings, self.storage))
        self.httpd = ThreadingHTTPServer((self.settings.web_host, self.settings.web_port), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="web-server", daemon=True)
        self.thread.start()
        url = f"http://{self.settings.web_host}:{self.settings.web_port}"
        log.info("Web dashboard: %s", url)
        return url

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
