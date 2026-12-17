from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


CHANNEL_URL = "https://t.me/kam1ly_x"
COMMUNITY_URL = "https://t.me/+GjayFsKnscwzYjQ6"


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    database_url: str
    supabase_url: str
    supabase_secret_key: str
    storage_bucket: str
    owner_id: int
    admin_ids: frozenset[int]
    owner_username: str
    review_username: str
    channel_url: str
    community_url: str
    home_photo: str
    shop_photo: str
    orders_photo: str
    shop_description_ru: str
    shop_description_en: str
    orders_description_ru: str
    orders_description_en: str
    media_dir: Path
    log_level: str

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        raw_admins = os.getenv("ADMIN_IDS", "")
        try:
            admin_ids = frozenset(int(item.strip()) for item in raw_admins.split(",") if item.strip())
        except ValueError as exc:
            raise ValueError("ADMIN_IDS must be a comma-separated list of Telegram numeric IDs") from exc
        token = os.getenv("BOT_TOKEN", "").strip()
        database_url = os.getenv("DATABASE_URL", "").strip()
        supabase_url = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
        supabase_secret_key = os.getenv("SUPABASE_SECRET_KEY", "").strip()
        storage_bucket = os.getenv("SUPABASE_STORAGE_BUCKET", "").strip()
        try:
            owner_id = int(os.getenv("OWNER_ID", "8276468723").strip())
        except ValueError as exc:
            raise ValueError("OWNER_ID must be a Telegram numeric ID") from exc
        if not token:
            raise ValueError("BOT_TOKEN is required. Copy .env.example to .env and set it.")
        if not database_url:
            raise ValueError("DATABASE_URL is required. Configure PostgreSQL or Supabase first.")
        if not supabase_url or not supabase_secret_key or not storage_bucket:
            raise ValueError("SUPABASE_URL, SUPABASE_SECRET_KEY, and SUPABASE_STORAGE_BUCKET are required.")
        media_dir = Path(os.getenv("MEDIA_DIR", "media")).expanduser()
        if not media_dir.is_absolute():
            media_dir = Path.cwd() / media_dir
        return cls(
            bot_token=token,
            database_url=database_url,
            supabase_url=supabase_url,
            supabase_secret_key=supabase_secret_key,
            storage_bucket=storage_bucket,
            owner_id=owner_id,
            admin_ids=admin_ids | {owner_id},
            owner_username=os.getenv("OWNER_USERNAME", "").strip().lstrip("@"),
            review_username=os.getenv("REVIEW_USERNAME", "").strip().lstrip("@"),
            channel_url=CHANNEL_URL,
            community_url=COMMUNITY_URL,
            home_photo=str(Path(__file__).resolve().parent.parent / "assets" / "home_menu.jpg"),
            shop_photo=os.getenv("SHOP_PHOTO", "").strip(),
            orders_photo=os.getenv("ORDERS_PHOTO", "").strip(),
            shop_description_ru=os.getenv("SHOP_DESCRIPTION_RU", "").strip(),
            shop_description_en=os.getenv("SHOP_DESCRIPTION_EN", "").strip(),
            orders_description_ru=os.getenv("ORDERS_DESCRIPTION_RU", "").strip(),
            orders_description_en=os.getenv("ORDERS_DESCRIPTION_EN", "").strip(),
            media_dir=media_dir,
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )
