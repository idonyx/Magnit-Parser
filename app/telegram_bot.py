from __future__ import annotations

import html
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .config import Settings
from .formatting import (
    build_messages,
    build_need_discount_text,
    build_progress_text,
)
from .ocr import OcrError, recognize_image
from .parsing import SourceItem, parse_ocr, parse_text
from .service import CHECK_LOCK, run_check
from .stores import (
    Store,
    StoreSearchError,
    apply_store_to_settings,
    extract_store_from_text,
    search_stores,
    store_from_dict,
    store_from_settings,
)
from .storage import Storage
from .utils import extract_discount_hint

log = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    def __init__(self, method: str, description: str, code: int | None = None):
        self.method = method
        self.description = description
        self.code = code
        super().__init__(f"Telegram {method}: {description}")


def _strip_html(text: str) -> str:
    plain = re.sub(r"<a [^>]*>(.*?)</a>", r"\1", text)
    plain = re.sub(r"</?(?:b|i|u|code|pre|strong|em)>", "", plain)
    return html.unescape(plain)


class TelegramAPI:
    def __init__(self, token: str):
        if not token:
            raise TelegramError("init", "TELEGRAM_BOT_TOKEN не задан в .env")
        self._token = token
        self._base = f"https://api.telegram.org/bot{token}"
        self._file_base = f"https://api.telegram.org/file/bot{token}"
        proxy = (os.environ.get("TELEGRAM_PROXY") or "").strip()
        if proxy:
            self._opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            )
            log.info("Telegram API uses configured TELEGRAM_PROXY")
        else:
            self._opener = urllib.request.build_opener()

    def _call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 40.0) -> Any:
        body = json.dumps(params or {}, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self._base}/{method}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            description = ""
            try:
                parsed = json.loads(exc.read().decode("utf-8", errors="replace"))
                description = str(parsed.get("description") or "")
            except Exception:
                pass
            raise TelegramError(method, description or f"HTTP {exc.code}", exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            detail = f"{type(reason).__name__}: {str(reason)[:100]}" if reason is not None else type(exc).__name__
            raise TelegramError(method, f"сетевая ошибка: {detail}") from exc
        except ValueError as exc:
            raise TelegramError(method, "некорректный JSON от Telegram") from exc
        if not isinstance(payload, dict) or not payload.get("ok"):
            description = str(payload.get("description") if isinstance(payload, dict) else "unknown")
            raise TelegramError(method, description or "unknown error", payload.get("error_code") if isinstance(payload, dict) else None)
        return payload.get("result")

    def get_me(self) -> dict[str, Any]:
        return self._call("getMe", timeout=20)

    def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            params["offset"] = offset
        result = self._call("getUpdates", params, timeout=timeout + 15)
        return result if isinstance(result, list) else []

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        reply_to: int | None = None,
        disable_preview: bool = True,
    ) -> dict[str, Any] | None:
        if len(text) > 4096:
            text = text[:4090] + "…"
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_preview,
        }
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        if reply_to is not None:
            params["reply_to_message_id"] = reply_to
        try:
            return self._call("sendMessage", params)
        except TelegramError as exc:
            if "parse" not in exc.description.lower() and "entity" not in exc.description.lower():
                raise
            log.warning("sendMessage HTML rejected; retrying as plain text")
            params["text"] = _strip_html(text)
            params.pop("parse_mode", None)
            return self._call("sendMessage", params)

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        if len(text) > 4096:
            text = text[:4090] + "…"
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        try:
            return self._call("editMessageText", params)
        except TelegramError as exc:
            if "message is not modified" in exc.description.lower():
                return None
            if "parse" not in exc.description.lower() and "entity" not in exc.description.lower():
                raise
            log.warning("editMessageText HTML rejected; retrying as plain text")
            params["text"] = _strip_html(text)
            params.pop("parse_mode", None)
            return self._call("editMessageText", params)

    def delete_message(self, chat_id: int, message_id: int) -> Any:
        return self._call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> Any:
        params: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            params["text"] = text[:190]
        return self._call("answerCallbackQuery", params, timeout=15)

    def get_file(self, file_id: str) -> str:
        result = self._call("getFile", {"file_id": file_id}, timeout=20)
        return str((result or {}).get("file_path") or "")

    def download_file(self, file_path: str, destination: Path) -> Path:
        request = urllib.request.Request(f"{self._file_base}/{file_path}", method="GET")
        try:
            with self._opener.open(request, timeout=40) as response:
                data = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            detail = f"{type(reason).__name__}: {str(reason)[:100]}" if reason is not None else type(exc).__name__
            raise TelegramError("downloadFile", f"сетевая ошибка: {detail}") from exc
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        return destination


HELP_TEXT = """🏪 <b>Проверка скидок Магнита</b>
Магазин: {store_format}, {store_address} · код <code>{shop_code}</code>

Что присылать:
1. <b>Скриншот списка</b> из бота-источника. Если на скриншоте не видно процента скидки, добавь подпись к фото: <b>50%</b> (или 30/40/70).
2. <b>Карточку «Покупка»</b> из бота-источника — просто перешли её. В карточке уже есть точное название, вес, скидка и магазины.
3. <b>Текст списка</b> строками вида <code>Название | 81 ₽ | 19шт</code>. Скидку укажи в том же сообщении: 50%.

Я проверю наличие в Магните и посчитаю цену после скидки.

⚠️ Пересланный список без кнопок не содержит товаров: они были в кнопках. В этом случае нужен скриншот или карточка.

Команды: /last — последний результат, /status — магазин, /id — твой Telegram ID."""
HELP_TEXT += """

🏬 <b>Сменить магазин:</b> <code>/shop Примерная 10 к 1</code> — пришли улицу и дом, я найду магазины и дам выбрать. Можно также прислать ссылку Магнита с <code>shopCode=</code> или код магазина."""


class Bot:
    def __init__(self, settings: Settings, storage: Storage, api: TelegramAPI | None = None):
        self.settings = settings
        self.storage = storage
        self.api = api or TelegramAPI(settings.telegram_bot_token)
        self._stop = threading.Event()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcheck")

    # ------------------------------------------------------------------ utils
    def _store_line(self) -> str:
        return f"{self.settings.store_format} · {self.settings.store_address}"

    def _help_text(self) -> str:
        return HELP_TEXT.format(
            store_format=html.escape(self.settings.store_format),
            store_address=html.escape(self.settings.store_address),
            shop_code=html.escape(self.settings.shop_code),
        )

    def _is_owner_or_claim(self, user_id: int) -> tuple[bool, bool]:
        """Return (allowed, just_claimed)."""
        before = self.storage.get_owner_id()
        allowed, owner = self.storage.claim_owner_if_empty(user_id)
        just_claimed = allowed and before is None and owner == user_id
        return allowed, just_claimed

    def _send(self, chat_id: int, text: str, **kwargs: Any) -> dict[str, Any] | None:
        try:
            return self.api.send_message(chat_id, text, **kwargs)
        except TelegramError as exc:
            log.error("send_message failed: method=%s code=%s desc=%s", exc.method, exc.code, exc.description)
            return None

    def _edit(self, chat_id: int, message_id: int, text: str, **kwargs: Any) -> bool:
        try:
            self.api.edit_message_text(chat_id, message_id, text, **kwargs)
            return True
        except TelegramError as exc:
            log.warning("edit_message_text failed: code=%s desc=%s", exc.code, exc.description)
            return False

    # ------------------------------------------------------------------ loop
    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        # Do not die on a transient Telegram/network outage during startup.
        # A bad token (401/404) is still fatal; everything else is retried.
        while not self._stop.is_set():
            try:
                me = self.api.get_me()
                log.info("Telegram bot started: @%s (id=%s)", me.get("username"), me.get("id"))
                break
            except TelegramError as exc:
                if exc.code in {401, 404}:
                    raise
                log.warning(
                    "Telegram unavailable on startup (%s: %s); retrying in 5s",
                    exc.code,
                    exc.description,
                )
                self._stop.wait(5)
        if self._stop.is_set():
            return
        offset: int | None = None
        while not self._stop.is_set():
            try:
                updates = self.api.get_updates(offset, timeout=25)
            except TelegramError as exc:
                if exc.code == 409:
                    log.error(
                        "getUpdates conflict (409): этот же токен уже опрашивает другой экземпляр "
                        "или установлен вебхук. Останови лишний процесс/вебхук и перезапусти."
                    )
                elif exc.code in {401, 404}:
                    log.error("getUpdates rejected (%s): проверь TELEGRAM_BOT_TOKEN. %s", exc.code, exc.description)
                else:
                    log.warning("getUpdates failed: code=%s desc=%s", exc.code, exc.description)
                time.sleep(2.5)
                continue
            for update in updates:
                update_id = int(update.get("update_id") or 0)
                offset = max(offset or 0, update_id + 1)
                try:
                    self._dispatch(update)
                except Exception:
                    log.exception("Unhandled update error")
        log.info("Telegram bot stopped")

    def _dispatch(self, update: dict[str, Any]) -> None:
        callback = update.get("callback_query")
        if callback:
            self._handle_callback(callback)
            return
        message = update.get("message")
        if not message:
            return
        chat = message.get("chat") or {}
        if chat.get("type") != "private":
            return
        user = message.get("from") or {}
        user_id = int(user.get("id") or 0)
        chat_id = int(chat.get("id") or 0)
        if not user_id or not chat_id:
            return
        allowed, just_claimed = self._is_owner_or_claim(user_id)
        if not allowed:
            if (message.get("text") or "").lower().startswith("/start"):
                self._send(chat_id, "Это личный бот. Доступ есть только у владельца.")
            return
        if just_claimed:
            log.info("Owner claimed by Telegram user %s (@%s)", user_id, user.get("username") or "")
        text = (message.get("text") or "").strip()
        if text.startswith("/"):
            self._handle_command(chat_id, user_id, text)
            return
        self._executor.submit(self._handle_message_safe, message, user_id, chat_id)

    def _handle_command(self, chat_id: int, user_id: int, text: str) -> None:
        parts = text.split(maxsplit=1)
        command = parts[0].split("@")[0].lower()
        args = parts[1].strip() if len(parts) > 1 else ""
        if command in {"/start", "/help"}:
            self._send(chat_id, self._help_text())
        elif command == "/id":
            self._send(chat_id, f"👤 Твой Telegram ID: <code>{user_id}</code>\nЧат: <code>{chat_id}</code>")
        elif command == "/shop":
            if not args:
                self._send(
                    chat_id,
                    "🏬 <b>Текущий магазин</b>\n"
                    f"{html.escape(self.settings.store_format)} · {html.escape(self.settings.store_address)}\n"
                    f"Код: <code>{html.escape(self.settings.shop_code)}</code>\n\n"
                    "Чтобы сменить магазин, пришли адрес:\n"
                    "<code>/shop Примерная 10 к 1</code>\n"
                    "Можно прислать улицу без дома — покажу варианты. "
                    "Также принимаются ссылка Магнита с <code>shopCode=</code> или код магазина.",
                )
            else:
                self._executor.submit(self._shop_lookup_safe, chat_id, user_id, args)
        elif command == "/status":
            owner = self.storage.get_owner_id()
            last = self.storage.get_latest_report(self.settings.shop_code)
            lines = [
                "⚙️ <b>Статус</b>",
                f"Магазин: {html.escape(self._store_line())}",
                f"Код магазина: <code>{html.escape(self.settings.shop_code)}</code>",
                f"Формат подтверждён: {'да' if self.settings.store_format_confirmed else 'нет (по коду магазина)'}",
                f"Владелец: <code>{owner}</code>",
            ]
            if last:
                sm = last.get("summary") or {}
                lines.append(
                    f"Последняя проверка: {html.escape(str(last.get('created_at_label') or ''))} — "
                    f"всего {sm.get('total', 0)}, можно купить {sm.get('buy', 0)}, проверить {sm.get('maybe', 0)}"
                )
            else:
                lines.append("Проверок ещё не было.")
            self._send(chat_id, "\n".join(lines))
        elif command == "/last":
            last = self.storage.get_latest_report(self.settings.shop_code)
            if not last:
                self._send(chat_id, "Для этого магазина проверок ещё не было. Пришли скриншот списка или карточку «Покупка».")
                return
            messages = build_messages(last, self.settings.public_url)
            for msg in messages:
                self._send(chat_id, msg)
        elif command == "/cancel":
            self._send(chat_id, "Ок. Новый список можно прислать в любой момент.")
        else:
            self._send(chat_id, "Не знаю такую команду. /help — что присылать, /last — последний результат, /status — магазин.")

    # ----------------------------------------------------------- store choice
    def _activate_store(self, store: Store) -> None:
        data = store.to_dict()
        self.storage.set_active_store(data)
        apply_store_to_settings(self.settings, data)
        log.info("Active store changed: %s %s (%s)", store.code, store.address, store.type_code or "code-only")

    def _store_confirmation(self, store: Store) -> str:
        lines = [
            "✅ <b>Магазин изменён</b>",
            f"<b>{html.escape(store.format)}</b> · {html.escape(store.address)}",
            f"Код: <code>{html.escape(store.code)}</code>",
            "",
            "Проверки теперь идут по этому магазину.",
        ]
        if not store.format_confirmed:
            lines.append(
                "<i>Формат определён по коду магазина; условия акции источника могут не действовать для него — проверяй перед покупкой.</i>"
            )
        return "\n".join(lines)

    def _shop_lookup_safe(self, chat_id: int, user_id: int, query: str) -> None:
        try:
            self._shop_lookup(chat_id, user_id, query)
        except Exception as exc:
            log.exception("Store lookup failed")
            self._send(chat_id, f"⚠️ Не удалось сменить магазин: {html.escape(str(exc)[:250])}")

    def _shop_lookup(self, chat_id: int, user_id: int, query: str) -> None:
        query = query.strip()
        direct = extract_store_from_text(query)
        if direct is not None:
            self._activate_store(direct)
            self._send(chat_id, self._store_confirmation(direct))
            return
        ack = self._send(chat_id, f"🔎 Ищу магазины по адресу: «{html.escape(query[:120])}»…")
        ack_id = int(ack["message_id"]) if ack and ack.get("message_id") else None
        try:
            stores = search_stores(query, limit=8)
        except StoreSearchError as exc:
            log.warning("Store search failed: %s", exc)
            msg = "Не получилось найти магазин: сервис Магнита не ответил. Попробуй ещё раз чуть позже."
            if ack_id:
                self._edit(chat_id, ack_id, msg)
            else:
                self._send(chat_id, msg)
            return
        if not stores:
            msg = (
                "Магазины по этому запросу не нашлись. Уточни улицу и дом, например: "
                "<code>/shop Примерная 10 к 1</code>. "
                "Можно также прислать ссылку Магнита с <code>shopCode=</code> или код магазина."
            )
            if ack_id:
                self._edit(chat_id, ack_id, msg)
            else:
                self._send(chat_id, msg)
            return
        if len(stores) == 1:
            store = stores[0]
            self._activate_store(store)
            msg = self._store_confirmation(store)
            if ack_id:
                if not self._edit(chat_id, ack_id, msg):
                    self._send(chat_id, msg)
            else:
                self._send(chat_id, msg)
            return

        token = secrets.token_hex(6)
        self.storage.save_store_choices(token, user_id, chat_id, [s.to_dict() for s in stores[:8]])
        lines = [f"🏬 Нашёл магазины по запросу «{html.escape(query[:100])}»:"]
        rows: list[list[dict[str, str]]] = []
        for index, store in enumerate(stores[:8]):
            lines.append(
                f"{index + 1}. {html.escape(store.address)} — {html.escape(store.format)}, "
                f"<code>{html.escape(store.code)}</code>"
            )
            button_label = store.address
            if len(button_label) > 48:
                button_label = button_label[:45] + "…"
            rows.append([{"text": button_label, "callback_data": f"shop:{token}:{index}"}])
        lines.append("")
        lines.append("Выбери подходящий магазин кнопкой ниже. Если нужного нет — уточни улицу и дом.")
        markup = {"inline_keyboard": rows}
        if ack_id:
            if not self._edit(chat_id, ack_id, "\n".join(lines), reply_markup=markup):
                self._send(chat_id, "\n".join(lines), reply_markup=markup)
        else:
            self._send(chat_id, "\n".join(lines), reply_markup=markup)

    # ------------------------------------------------------------- callbacks
    def _handle_callback(self, callback: dict[str, Any]) -> None:
        cb_id = str(callback.get("id") or "")
        user = callback.get("from") or {}
        user_id = int(user.get("id") or 0)
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = int(chat.get("id") or 0)
        message_id = int(message.get("message_id") or 0)
        data = str(callback.get("data") or "")

        def answer(text: str = "") -> None:
            try:
                self.api.answer_callback_query(cb_id, text)
            except TelegramError as exc:
                log.warning("answerCallbackQuery failed: %s %s", exc.code, exc.description)

        allowed, _ = self._is_owner_or_claim(user_id)
        if not allowed or not chat_id or not message_id:
            answer("Нет доступа.")
            return
        parts = data.split(":")
        if len(parts) == 3 and parts[0] == "shop":
            token, raw_index = parts[1], parts[2]
            try:
                index = int(raw_index)
            except ValueError:
                answer("Некорректный выбор.")
                return
            pending = self.storage.pop_store_choices(token)
            if not pending or int(pending.get("user_id") or 0) != user_id:
                answer("Кнопка устарела. Пришли /shop и адрес ещё раз.")
                return
            choices = pending.get("choices") or []
            if index < 0 or index >= len(choices):
                answer("Кнопка устарела. Пришли /shop и адрес ещё раз.")
                return
            store = store_from_dict(choices[index])
            self._activate_store(store)
            answer("Магазин выбран")
            confirmation = self._store_confirmation(store)
            if not self._edit(chat_id, message_id, confirmation, reply_markup={"inline_keyboard": []}):
                self._send(chat_id, confirmation)
            return
        if len(parts) != 3 or parts[0] != "disc":
            answer("Эта кнопка устарела.")
            return
        token, raw_percent = parts[1], parts[2]
        try:
            percent = int(raw_percent)
        except ValueError:
            answer("Некорректная скидка.")
            return
        if not (0 <= percent <= 90):
            answer("Некорректная скидка.")
            return
        pending = self.storage.pop_pending(token)
        if not pending or int(pending.get("user_id") or 0) != user_id:
            answer("Кнопка устарела или уже обработана. Пришли список ещё раз.")
            return
        answer("Проверяю…")
        items: list[SourceItem] = pending["items"]
        source_type = "photo" if any(item.from_ocr for item in items) else "text"
        progress_text = (
            f"⏳ Проверяю {len(items)} товар(ов) в Магните…"
            if percent
            else f"⏳ Проверяю {len(items)} товар(ов) в Магните без скидки…"
        )
        edited = self._edit(chat_id, message_id, progress_text, reply_markup={"inline_keyboard": []})
        progress_id = message_id if edited else None
        if not edited:
            sent = self._send(chat_id, progress_text)
            progress_id = int(sent["message_id"]) if sent and sent.get("message_id") else None
        self._executor.submit(self._process_items, chat_id, items, percent, source_type, progress_id)

    # --------------------------------------------------------------- messages
    def _handle_message_safe(self, message: dict[str, Any], user_id: int, chat_id: int) -> None:
        try:
            self._handle_message(message, user_id, chat_id)
        except Exception as exc:
            log.exception("Message handling failed")
            self._send(chat_id, f"⚠️ Внутренняя ошибка: {html.escape(str(exc)[:300])}")

    def _download_photo(self, message: dict[str, Any]) -> Path | None:
        photo = None
        if message.get("photo"):
            photos = message["photo"]
            photo = max(photos, key=lambda p: (int(p.get("width") or 0) * int(p.get("height") or 0)))
        elif message.get("document") and str((message["document"] or {}).get("mime_type") or "").startswith("image/"):
            photo = message["document"]
        if not photo:
            return None
        file_id = str(photo.get("file_id") or "")
        if not file_id:
            return None
        file_path = self.api.get_file(file_id)
        if not file_path:
            raise TelegramError("getFile", "Telegram не вернул путь к файлу")
        suffix = Path(file_path).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
            suffix = ".jpg"
        unique = re.sub(r"[^A-Za-z0-9_-]", "_", str(photo.get("file_unique_id") or secrets.token_hex(6)))
        destination = self.settings.data_dir / "uploads" / f"{unique}{suffix}"
        self.api.download_file(file_path, destination)
        return destination

    def _handle_message(self, message: dict[str, Any], user_id: int, chat_id: int) -> None:
        if not self.settings.shop_code:
            self._send(
                chat_id,
                "🏬 Сначала выбери магазин: пришли <code>/shop улица и дом</code>, например "
                "<code>/shop Примерная 10 к 1</code>. После этого можно присылать список.",
            )
            return
        caption = (message.get("caption") or "").strip()
        text = (message.get("text") or "").strip()
        has_image = bool(message.get("photo") or (
            message.get("document") and str((message["document"] or {}).get("mime_type") or "").startswith("image/")
        ))

        if has_image:
            self._handle_image(message, user_id, chat_id, caption)
            return
        if not text:
            self._send(chat_id, "Пришли скриншот списка, карточку «Покупка» или текст списка. /help — подробнее.")
            return

        parsed = parse_text(text)
        if not parsed.items:
            if re.search(r"(?i)выберите\s+нужный|лавка|скидк[а-я]*\s+\d+\s*%", text):
                self._send(
                    chat_id,
                    "В пересланном сообщении нет самих товаров — они были в кнопках. "
                    "Пришли <b>скриншот списка</b> (можно с подписью «50%») или перешли <b>карточку «Покупка»</b>.",
                )
            else:
                self._send(
                    chat_id,
                    "Не увидел товары в сообщении. Пришли скриншот списка, карточку «Покупка» "
                    "или текст строками вида <code>Название | 81 ₽ | 19шт</code> и укажи скидку.",
                )
            return

        discount = parsed.discount_percent
        if discount is None:
            # If items carry individual discounts, no prompt is needed.
            discounts = {item.discount_percent for item in parsed.items if item.discount_percent is not None}
            if not discounts:
                self._ask_discount(chat_id, user_id, parsed.items, progress_msg_id=None)
                return
            discount = next(iter(discounts)) if len(discounts) == 1 else None
        sent = self._send(chat_id, f"⏳ Проверяю {len(parsed.items)} товар(ов) в Магните…")
        progress_id = int(sent["message_id"]) if sent and sent.get("message_id") else None
        self._process_items(chat_id, parsed.items, discount, "text", progress_id)

    def _handle_image(self, message: dict[str, Any], user_id: int, chat_id: int, caption: str) -> None:
        ack = self._send(chat_id, "🔎 Распознаю изображение…")
        progress_id = int(ack["message_id"]) if ack and ack.get("message_id") else None
        try:
            path = self._download_photo(message)
            if path is None:
                raise OcrError("В сообщении нет изображения.")
            passes = recognize_image(self.settings, path)
            try:
                debug_path = self.settings.data_dir / "last_ocr.txt"
                debug_path.write_text(
                    "\n\n=== PASS ===\n\n".join(passes), encoding="utf-8"
                )
            except OSError:
                pass
            caption_discount = extract_discount_hint(caption)
            parsed = parse_ocr(passes, caption_discount=caption_discount)
            log.info(
                "OCR parsed: kind=%s items=%s discount=%s",
                parsed.kind,
                len(parsed.items),
                parsed.discount_percent,
            )
            if not parsed.items:
                msg = (
                    "На изображении не нашёл список товаров или карточку «Покупка». "
                    "Пришли скриншот, где видны названия товаров и цены; для точности можно добавить подпись «50%»."
                    if parsed.kind != "card"
                    else "Не удалось разобрать карточку. Попробуй другой скриншот."
                )
                if progress_id:
                    self._edit(chat_id, progress_id, msg)
                else:
                    self._send(chat_id, msg)
                return
            if parsed.discount_percent is None:
                item_discounts = {i.discount_percent for i in parsed.items if i.discount_percent is not None}
                if not item_discounts:
                    self._ask_discount(chat_id, user_id, parsed.items, progress_msg_id=progress_id)
                    return
                parsed.discount_percent = next(iter(item_discounts)) if len(item_discounts) == 1 else None
            discount = parsed.discount_percent
            progress_text = f"⏳ Нашёл {len(parsed.items)} товар(ов). Проверяю в Магните…"
            if progress_id:
                self._edit(chat_id, progress_id, progress_text)
            self._process_items(chat_id, parsed.items, discount, "photo", progress_id)
        except OcrError as exc:
            log.warning("OCR failed: %s", exc)
            msg = (
                "Не смог распознать изображение. Попробуй отправить скриншот ещё раз "
                "или пришли карточку «Покупка» текстом."
            )
            if progress_id:
                self._edit(chat_id, progress_id, msg)
            else:
                self._send(chat_id, msg)
        except TelegramError as exc:
            log.warning("Image handling Telegram error: %s %s", exc.code, exc.description)
            if progress_id:
                self._edit(chat_id, progress_id, "Не удалось получить изображение из Telegram. Попробуй ещё раз.")
            else:
                self._send(chat_id, "Не удалось получить изображение из Telegram. Попробуй ещё раз.")

    def _ask_discount(
        self,
        chat_id: int,
        user_id: int,
        items: list[SourceItem],
        progress_msg_id: int | None,
    ) -> None:
        token = secrets.token_hex(6)
        self.storage.save_pending(token, user_id, chat_id, items)
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "30%", "callback_data": f"disc:{token}:30"},
                    {"text": "40%", "callback_data": f"disc:{token}:40"},
                    {"text": "50%", "callback_data": f"disc:{token}:50"},
                ],
                [
                    {"text": "70%", "callback_data": f"disc:{token}:70"},
                    {"text": "Без скидки", "callback_data": f"disc:{token}:0"},
                ],
            ]
        }
        text = (
            build_need_discount_text(len(items))
            + "\n\nЕсли нужна другая скидка — пришли список с подписью, например «60%»."
        )
        if progress_msg_id:
            ok = self._edit(chat_id, progress_msg_id, text, reply_markup=keyboard)
            if ok:
                return
        self._send(chat_id, text, reply_markup=keyboard)

    def _process_items(
        self,
        chat_id: int,
        items: list[SourceItem],
        discount: int | None,
        source_type: str,
        progress_msg_id: int | None,
    ) -> None:
        if progress_msg_id is None:
            sent = self._send(chat_id, f"⏳ Проверяю {len(items)} товар(ов) в Магните…")
            progress_msg_id = int(sent["message_id"]) if sent and sent.get("message_id") else None
        last_edit = [0.0]

        def progress(index: int, total: int, name: str) -> None:
            now = time.monotonic()
            if progress_msg_id is None:
                return
            if index < total and now - last_edit[0] < 2.2:
                return
            last_edit[0] = now
            try:
                self.api.edit_message_text(
                    chat_id,
                    progress_msg_id,
                    build_progress_text(index, total, name),
                )
            except TelegramError:
                pass

        try:
            report = run_check(
                self.settings,
                self.storage,
                items,
                source_type=source_type,
                default_discount=discount,
                progress=progress,
            )
        except Exception as exc:
            log.exception("Check failed")
            message = f"⚠️ Не удалось проверить: {html.escape(str(exc)[:300])}"
            if progress_msg_id:
                self._edit(chat_id, progress_msg_id, message)
            else:
                self._send(chat_id, message)
            return

        messages = build_messages(report, self.settings.public_url)
        log.info("Report #%s ready: %s", report.get("id"), report.get("summary"))
        if not messages:
            return
        if progress_msg_id:
            try:
                self.api.edit_message_text(
                    chat_id,
                    progress_msg_id,
                    messages[0],
                )
                rest = messages[1:]
            except TelegramError as exc:
                log.warning("Could not put report into progress message: %s %s", exc.code, exc.description)
                rest = messages
        else:
            rest = messages
        for msg in rest:
            self._send(chat_id, msg)
