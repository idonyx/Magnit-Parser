from __future__ import annotations

import argparse
import logging
import socket
import sys
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config import get_settings
from app.magnit import MagnitClient
from app.stores import apply_store_to_settings
from app.storage import Storage
from app.telegram_bot import Bot, TelegramAPI, TelegramError
from app.web import WebServer


def configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    # Keep the console quiet; start.bat tells the user what to do. Errors still go to the log.


def acquire_bot_lock(path: Path):
    """Hold an OS-level file lock so a second `python main.py` cannot poll the same bot."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = open(path, "a+", encoding="utf-8")
        handle.seek(0)
        handle.write(" ")
        handle.flush()
        handle.seek(0)
        try:
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        try:
            handle.close()  # type: ignore[possibly-undefined]
        except Exception:
            pass
        return None


def run_doctor(settings, storage: Storage) -> int:
    print("=== Диагностика Magnit Discount Parser ===")
    print("Токен Telegram:", "задан" if settings.telegram_bot_token else "НЕ ЗАДАН")
    print("Владелец бота:", storage.get_owner_id())
    print("Активный магазин:", settings.store_label, f"(код {settings.shop_code})")
    token_ok = False
    magnit_ok = False
    print("\n[1] Сеть до Telegram (api.telegram.org:443)")
    try:
        sock = socket.create_connection(("api.telegram.org", 443), timeout=7)
        sock.close()
        print("  ✓ TCP-соединение установлено")
        if settings.telegram_bot_token:
            print("[2] Проверка токена через getMe")
            try:
                me = TelegramAPI(settings.telegram_bot_token).get_me()
                print(f"  ✓ Бот: @{me.get('username')} (id={me.get('id')})")
                token_ok = True
            except TelegramError as exc:
                print(f"  ✗ getMe: {exc.description} (код {exc.code})")
                if exc.code in {401, 404}:
                    print("    Токен недействителен — перевыпусти в @BotFather и обнови .env.")
                elif exc.code == 409:
                    print("    Тот же бот уже используется другим экземпляром или вебхуком.")
        else:
            print("  Пропускаю getMe: токен не задан.")
    except OSError as exc:
        print(f"  ✗ Telegram недоступен: {type(exc).__name__}: {exc}")
        print("    Проверь VPN/другую сеть. Бот продолжит попытки автоматически.")
    print("\n[3] Каталог Магнита")
    if not settings.shop_code:
        print("  — Магазин не выбран. Выбери его в боте: /shop <улица и дом>, или впиши MAGNIT_SHOP_CODE в .env.")
    else:
        try:
            products = MagnitClient(settings).search("молоко")
            print(f"  ✓ Поиск работает, товаров: {len(products)}; магазин: {settings.shop_code}")
            magnit_ok = True
        except Exception as exc:
            print(f"  ✗ Магнит: {type(exc).__name__}: {exc}")
    print("\n[4] Локальный сайт")
    host = "127.0.0.1" if settings.web_host in {"0.0.0.0", "::"} else settings.web_host
    try:
        with urllib.request.urlopen(f"http://{host}:{settings.web_port}/api/health", timeout=3) as response:
            print(f"  ✓ Сайт отвечает ({response.status})")
    except Exception as exc:
        print(f"  — Сайт не запущен или недоступен ({type(exc).__name__})")
    print("\nИтог:", "Telegram доступен" if token_ok else "Telegram НЕДОСТУПЕН", "|",
          "Магнит доступен" if magnit_ok else ("магазин не выбран" if not settings.shop_code else "Магнит НЕДОСТУПЕН"))
    if not token_ok:
        print("Подсказка: если Telegram не открывается и в браузере/телефоне через ту же сеть — это блокировка сети/провайдера;")
        print("включи VPN на компьютере (системный, не только браузер) или раздай интернет с телефона. Бот сам переподключится.")
    return 0 if (token_ok and magnit_ok) else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Личный помощник по скидкам Магнита")
    parser.add_argument("--web-only", action="store_true", help="Запустить только сайт, без Telegram-бота")
    parser.add_argument("--no-web", action="store_true", help="Запустить только Telegram-бота")
    parser.add_argument("--reset-owner", action="store_true", help="Сбросить владельца бота: следующий /start снова привяжет бота")
    parser.add_argument("--doctor", action="store_true", help="Проверить Telegram, Магнит, магазин и сайт; ничего не запускать")
    args = parser.parse_args()

    settings = get_settings()
    configure_logging(settings.data_dir / "app.log")
    log = logging.getLogger("main")
    storage = Storage(settings)
    saved_store = storage.get_active_store()
    if saved_store:
        apply_store_to_settings(settings, saved_store)
        log.info("Active store restored: %s %s", saved_store.get("code"), saved_store.get("address"))
    if args.reset_owner:
        storage.reset_owner()
        print("Владелец бота сброшен. Следующее личное сообщение боту снова привяжет его к отправителю.")
        return 0
    if args.doctor:
        return run_doctor(settings, storage)
    bot_lock = None
    if not args.web_only:
        bot_lock = acquire_bot_lock(settings.data_dir / "bot.lock")
        if bot_lock is None:
            print("Бот уже запущен другим экземпляром (data\\bot.lock). Закрой лишний процесс и повтори.")
            return 1
    web: WebServer | None = None
    if not args.no_web:
        try:
            web = WebServer(settings, storage)
            url = web.start()
            print(f"Сайт: {url}")
        except OSError as exc:
            print(f"Не удалось запустить сайт на {settings.web_host}:{settings.web_port}: {exc}", file=sys.stderr)
            log.exception("Web server start failed")
            web = None
            if args.web_only:
                return 1

    if args.web_only:
        print("Сайт запущен. Нажми Ctrl+C, чтобы остановить.")
        try:
            while True:
                import time
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        finally:
            if web:
                web.stop()
            if bot_lock is not None:
                try:
                    bot_lock.close()
                except OSError:
                    pass
        return 0

    if not settings.telegram_bot_token:
        print("В .env не задан TELEGRAM_BOT_TOKEN.", file=sys.stderr)
        if web:
            web.stop()
        if bot_lock is not None:
            bot_lock.close()
        return 1

    bot = Bot(settings, storage)
    try:
        print("Бот запущен. Открой Telegram и напиши ему /start.")
        bot.run()
    except TelegramError as exc:
        log.error("Telegram startup failed: method=%s code=%s desc=%s", exc.method, exc.code, exc.description)
        print(f"Ошибка Telegram: {exc.description}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        bot.stop()
    finally:
        if web:
            web.stop()
        bot._executor.shutdown(wait=False, cancel_futures=True)
        if bot_lock is not None:
            try:
                bot_lock.close()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
