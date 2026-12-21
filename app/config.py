from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE lines without overriding the real environment."""
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _int_or_none(value: str | None) -> int | None:
    try:
        return int((value or "").strip())
    except ValueError:
        return None


@dataclass
class Settings:
    base_dir: Path
    data_dir: Path
    telegram_bot_token: str
    owner_id: int | None
    shop_code: str
    shop_type: str
    store_format: str
    city: str
    store_address: str
    web_host: str
    web_port: int
    public_url: str
    magnit_min_gap: float
    magnit_timeout: float
    search_limit: int
    cache_ttl: float
    ocr_script: Path
    store_format_confirmed: bool = True

    @property
    def store_label(self) -> str:
        if not self.shop_code:
            return "Магазин не выбран"
        return f"{self.store_format} · {self.store_address}"


def get_settings() -> Settings:
    load_dotenv(BASE_DIR / ".env")
    data_dir = BASE_DIR / "data"
    (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
    (data_dir / "tmp").mkdir(parents=True, exist_ok=True)
    shop_code = (os.environ.get("MAGNIT_SHOP_CODE") or "").strip()
    store_format_env = (os.environ.get("MAGNIT_STORE_FORMAT") or "").strip()
    store_address_env = (os.environ.get("MAGNIT_STORE_ADDRESS") or "").strip()
    store_format = store_format_env or ("Магазин Магнита" if shop_code else "Магазин не выбран")
    store_address = store_address_env or (f"Магазин {shop_code}" if shop_code else "")
    return Settings(
        base_dir=BASE_DIR,
        data_dir=data_dir,
        telegram_bot_token=(os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip(),
        owner_id=_int_or_none(os.environ.get("TELEGRAM_OWNER_ID")),
        shop_code=shop_code,
        shop_type=(os.environ.get("MAGNIT_SHOP_TYPE") or "1").strip(),
        store_format=store_format,
        city=(os.environ.get("MAGNIT_CITY") or "").strip(),
        store_address=store_address,
        web_host=(os.environ.get("WEB_HOST") or "127.0.0.1").strip(),
        web_port=int(os.environ.get("WEB_PORT") or "8765"),
        public_url=(os.environ.get("PUBLIC_URL") or "").strip().rstrip("/"),
        magnit_min_gap=float(os.environ.get("MAGNIT_MIN_GAP") or "1.5"),
        magnit_timeout=float(os.environ.get("MAGNIT_TIMEOUT") or "30"),
        search_limit=int(os.environ.get("MAGNIT_SEARCH_LIMIT") or "10"),
        cache_ttl=float(os.environ.get("MAGNIT_CACHE_TTL") or "180"),
        ocr_script=BASE_DIR / "ocr.ps1",
        store_format_confirmed=bool(shop_code and store_format_env),
    )
