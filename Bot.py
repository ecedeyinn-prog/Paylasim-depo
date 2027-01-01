import asyncio
from datetime import datetime, timedelta, timezone
from contextlib import suppress
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import logging
import os
import subprocess
import tempfile
import threading
import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import CommandStart
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import CallbackQuery, ErrorEvent, InlineKeyboardButton, InlineKeyboardMarkup, Message
import aiohttp
import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
BOT_STARTED_MONOTONIC = time.monotonic()

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.environ.get("ADMIN_ID", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DEFAULT_CHANNEL_ID_RAW = os.environ.get("CHANNEL_ID", "").strip()
GROUP_INVITE_LINK = os.environ.get("GROUP_LINK", "https://t.me/").strip()
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
BACKUP_S3_ENDPOINT = os.environ.get("BACKUP_S3_ENDPOINT", "").strip() or None
BACKUP_S3_BUCKET = os.environ.get("BACKUP_S3_BUCKET", "").strip()
BACKUP_S3_ACCESS_KEY = os.environ.get("BACKUP_S3_ACCESS_KEY", "").strip()
BACKUP_S3_SECRET_KEY = os.environ.get("BACKUP_S3_SECRET_KEY", "").strip()
BACKUP_S3_REGION = os.environ.get("BACKUP_S3_REGION", "auto").strip()

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN ortam degiskeni eksik.")
if not ADMIN_ID_RAW.isdigit():
    raise RuntimeError("ADMIN_ID sayisal bir Telegram kullanici ID olmalidir.")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL ortam degiskeni eksik.")

ADMIN_ID = int(ADMIN_ID_RAW)
PHOTO_REWARD_POINTS = 0.5
VIDEO_REWARD_POINTS = 1.0
TRIBUTE_REWARD_POINTS = 1.0
COMMENTATOR_REWARD_POINTS = 0.5
SHARE_REWARD_POINTS = 2.0
DAILY_REWARD_POINTS = 2.0
REFERRAL_REWARD_POINTS = 1.5
EVENT_BONUS_MULTIPLIER = 1.5
SURPRISE_EVERY_N_MEDIA = 5
SURPRISE_BONUS_POINTS = 1.0
PHOTO_COST_POINTS = 1.0
VIDEO_COST_POINTS = 2.0
VIP_COST_POINTS = 2.0
WHEEL_COST_POINTS = 2.0
BOX_COST_POINTS = 1.5
NUMBER_PICK_COST_POINTS = 2.0
AROUSE_GAME_COST_POINTS = 2.0
HIGHLOW_COST_POINTS = 1.5
DICE_COST_POINTS = 1.5
REFLEX_COST_POINTS = 1.0
POLL_PARTICIPATION_POINTS = 2.0
GIFT_BATCH_SIZE = 6
SHARE_COOLDOWN_HOURS = 24
DAILY_COOLDOWN_HOURS = 24
POLL_DURATION_HOURS = 24
DEFAULT_GALLERY_GOAL = 500
KEEP_ALIVE_INTERVAL_SECONDS = 600
MAX_RANDOM_PHOTOS = 30
TRIBUTE_MAX_REROLLS = 3
COMMENTATOR_MAX_REROLLS = 3
POLL_PHOTO_BATCH_SIZE = 10
VIP_REWARD_CHOICES: tuple[int, ...] = (1, 2, 3, 4, 5)

POINTS_PER_TRY = 100.0
MIN_WITHDRAW_TRY = 25.0
SIMILARITY_THRESHOLD = 0.80

rng = __import__("random").SystemRandom()

RARE_BUTTON_DESCRIPTION = (
    "bu butonu kullanmak için yüksek puana sahip olup admin tarafından "
    "ücretsiz olarak vip üye olarak terfi edilmeniz gerekmektedir."
)

AROUSE_GAME_DESCRIPTION = (
    "Botu azdirirsan 1 resim ve 4 puan gelir, botu memnun edersen 2 puan gelir, "
    "memnun olmazsa puan gelmez."
)

SUPPORT_CATEGORIES: dict[str, str] = {
    "sikayet": "Sikayet",
    "destek": "Destek",
    "yorum": "Yorum / Oneri",
}

DELETE_REASONS: dict[str, str] = {
    "hatali": "Hatali yukledim",
    "kaldir": "Kaldirilmasini istiyorum",
}

QUICK_ANNOUNCEMENTS: dict[str, str] = {
    "havuz": "Galeri havuzuna yeni onayli icerikler eklendi! Butonlardan inceleyebilirsin.",
    "odul": "Gunluk odul, seri bonusu, gorevler ve paylasim puanlarini kontrol edebilirsin.",
    "bakim": "Bot kisa sureli bakim/guncelleme islemlerinden gecmektedir.",
}

ROLE_CONFIG: dict[str, dict] = {
    "tribute": {
        "flag_col": "is_tribute",
        "reroll_col": "tribute_rerolls_left",
        "pool_col": "is_tribute_pool",
        "max_rerolls": TRIBUTE_MAX_REROLLS,
        "label": "Tribute Yap",
        "apply_label": "Tribute Basvurusu",
        "pool_label": "Tribute",
        "send_btn": "Tributeyi Gonder",
    },
    "commentator": {
        "flag_col": "is_commentator",
        "reroll_col": "commentator_rerolls_left",
        "pool_col": "is_commentator_pool",
        "max_rerolls": COMMENTATOR_MAX_REROLLS,
        "label": "Yorumcu Yap",
        "apply_label": "Yorumcu Basvurusu",
        "pool_label": "Yorumcu",
        "send_btn": "Yorumu Gonder",
    },
    "vip": {
        "flag_col": "is_vip",
        "reroll_col": "tribute_rerolls_left",
        "pool_col": "is_vip_pool",
        "max_rerolls": TRIBUTE_MAX_REROLLS,
        "label": "VIP Uyelik",
        "apply_label": "VIP Basvurusu",
        "pool_label": "VIP",
        "send_btn": "Gonder",
    },
    "admin": {
        "flag_col": "is_admin_role",
        "reroll_col": "tribute_rerolls_left",
        "pool_col": "is_vip_pool",
        "max_rerolls": TRIBUTE_MAX_REROLLS,
        "label": "Moderatör Yetkisi",
        "apply_label": "Moderatör Başvurusu",
        "pool_label": "Moderatör",
        "send_btn": "Gonder",
    },
}

pending_support_category: dict[int, str] = {}
pending_custom_delete_sub: dict[int, int] = {}
pending_admin_dm_user: dict[int, int] = {}
pending_admin_dm_lookup: set[int] = set()
pending_admin_user_info_lookup: set[int] = set()
pending_admin_gift_note_sub: dict[int, int] = {}
pending_admin_goal_set: set[int] = set()
pending_admin_broadcast: set[int] = set()
pending_user_media_comment_sub: dict[int, int] = {}
pending_commentator_photo_user: dict[int, int] = {}
pending_number_pick_user: set[int] = set()
pending_arouse_media_user: set[int] = set()
pending_photo_lookup_admin: set[int] = set()
pending_watch_photo_admin: set[int] = set()
pending_gallery_hist_type: dict[int, str] = {}
pending_gallery_hist_sub_mode: dict[int, str] = {}
pending_gallery_hist_count_admin: set[int] = set()
pending_rand_interval_admin: set[int] = set()
pending_rand_count_admin: set[int] = set()
pending_random_ban_media_admin: set[int] = set()
pending_shop_price_admin: dict[int, str] = {}
pending_restore_backup_admin: dict[int, str] = {}
pending_user_upload_mode: dict[int, str] = {}
pending_tribute_delivery: dict[int, tuple[int, int, int]] = {}
pending_commentator_delivery: dict[int, tuple[int, int, int]] = {}
pending_role_application_mode: dict[int, str] = {}

pending_quest_target_lookup: set[int] = set()
pending_quest_draft: dict[int, dict] = {}
pending_quest_custom_pts: set[int] = set()
pending_quest_title: set[int] = set()

pending_highlow_game: dict[int, int] = {}
pending_reflex_game: dict[int, float] = {}

pending_poll_creation: set[int] = set()
pending_poll_photo_user: set[int] = set()
pending_poll_history_lookup: set[int] = set()
pending_poll_finish_lookup: set[int] = set()
pending_poll_winner_bonus: dict[int, dict] = {}
pending_points_convert: set[int] = set()
pending_similar_upload: dict[int, dict] = {}
pending_event_hours_admin: set[int] = set()
pending_admin_personal_media: dict[int, dict] = {}

# Eleme usulü anket oylama oturumları: (user_id, poll_id) -> state
active_poll_brackets: dict[tuple[int, int], dict] = {}

router = Router()


def clear_pending_for_user(uid: int) -> None:
    pending_support_category.pop(uid, None)
    pending_custom_delete_sub.pop(uid, None)
    pending_user_media_comment_sub.pop(uid, None)
    pending_commentator_photo_user.pop(uid, None)
    pending_number_pick_user.discard(uid)
    pending_arouse_media_user.discard(uid)
    pending_user_upload_mode.pop(uid, None)
    pending_tribute_delivery.pop(uid, None)
    pending_commentator_delivery.pop(uid, None)
    pending_role_application_mode.pop(uid, None)
    pending_highlow_game.pop(uid, None)
    pending_reflex_game.pop(uid, None)
    pending_points_convert.discard(uid)
    pending_similar_upload.pop(uid, None)
    pending_poll_photo_user.discard(uid)
    if uid == ADMIN_ID or is_moderator_only(uid):
        pending_admin_dm_user.pop(uid, None)
        pending_admin_dm_lookup.discard(uid)
        pending_admin_user_info_lookup.discard(uid)
        pending_admin_gift_note_sub.pop(uid, None)
        pending_admin_broadcast.discard(uid)
        pending_admin_goal_set.discard(uid)
        pending_photo_lookup_admin.discard(uid)
        pending_watch_photo_admin.discard(uid)
        pending_gallery_hist_type.pop(uid, None)
        pending_gallery_hist_sub_mode.pop(uid, None)
        pending_gallery_hist_count_admin.discard(uid)
        pending_rand_interval_admin.discard(uid)
        pending_rand_count_admin.discard(uid)
        pending_random_ban_media_admin.discard(uid)
        pending_shop_price_admin.pop(uid, None)
        pending_restore_backup_admin.pop(uid, None)
        pending_quest_target_lookup.discard(uid)
        pending_quest_draft.pop(uid, None)
        pending_quest_custom_pts.discard(uid)
        pending_quest_title.discard(uid)
        pending_poll_creation.discard(uid)
        pending_poll_history_lookup.discard(uid)
        pending_poll_finish_lookup.discard(uid)
        pending_poll_winner_bonus.pop(uid, None)
        pending_event_hours_admin.discard(uid)
        pending_admin_personal_media.pop(uid, None)


# PostgreSQL baglantilari her sorguda yeniden acilmasin diye tek havuz kullanilir.
_db_pool: ConnectionPool | None = None


def init_pool() -> None:
    """Senkron psycopg baglanti havuzunu baslatir (run_db ile thread'de cagrilir)."""
    global _db_pool
    if _db_pool is not None:
        return
    pool = ConnectionPool(
        conninfo=DATABASE_URL,
        min_size=1,
        max_size=5,
        timeout=10,
        max_waiting=20,
        kwargs={"autocommit": True, "connect_timeout": 10},
        open=False,
    )
    pool.open(wait=True, timeout=15)
    _db_pool = pool
    logger.info("PostgreSQL baglanti havuzu hazir (min=1, max=5).")


def close_db_pool() -> None:
    """Uygulama kapanirken havuzdaki baglantilari duzgun kapatir."""
    global _db_pool
    if _db_pool is not None:
        _db_pool.close()
        _db_pool = None


def get_db_connection():
    if _db_pool is None:
        raise RuntimeError("PostgreSQL baglanti havuzu baslatilmamis.")
    return _db_pool.connection()


def is_super_admin(user_id: int | None) -> bool:
    return user_id is not None and int(user_id) == ADMIN_ID


def is_moderator_only(user_id: int | None) -> bool:
    if user_id is None or int(user_id) == ADMIN_ID:
        return False
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT is_admin_role FROM users WHERE user_id = %s;", (int(user_id),))
                row = cur.fetchone()
                return bool(row[0]) if row else False
    except Exception:
        return False


def is_admin_user(user_id: int | None) -> bool:
    return is_super_admin(user_id)


def can_moderate_media(user_id: int | None) -> bool:
    return is_super_admin(user_id) or is_moderator_only(user_id)


def with_back(rows: list[list[InlineKeyboardButton]], back_cb: str) -> InlineKeyboardMarkup:
    copied = [list(r) for r in rows]
    copied.append([InlineKeyboardButton(text="Geri", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=copied)


def continue_games_keyboard(retry_cb: str, retry_label: str = "Tekrar Oyna") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=retry_label, callback_data=retry_cb),
                InlineKeyboardButton(text="Oyunlar Menüsü", callback_data="menu:games"),
            ],
            [
                InlineKeyboardButton(text="Puan Kazan", callback_data="menu:rewards"),
                InlineKeyboardButton(text="Ana Menü", callback_data="menu:main"),
            ],
        ]
    )


def recovery_keyboard(primary_cb: str, primary_label: str = "Puan Kazan") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=primary_label, callback_data=primary_cb),
                InlineKeyboardButton(text="Oyunlar", callback_data="menu:games"),
            ],
            [
                InlineKeyboardButton(text="Galeri", callback_data="menu:gallery"),
                InlineKeyboardButton(text="Ana Menü", callback_data="menu:main"),
            ],
        ]
    )


async def run_db(func, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)


async def safe_delete_message(msg: Message | None) -> None:
    if not msg:
        return
    try:
        await msg.delete()
    except Exception:
        pass


async def safe_delete_by_id(bot: Bot, chat_id: int, message_id: int | None) -> None:
    if not message_id:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=int(message_id))
    except Exception:
        pass


def fmt_pts(value: float) -> str:
    val = round(float(value), 2)
    if val.is_integer():
        return str(int(val))
    return f"{val:g}"


def fmt_copyable_id(user_id: int) -> str:
    return f"<code>{int(user_id)}</code>"


def fmt_copyable_username(username: str | None) -> str:
    if not username:
        return "kullanici adi yok"
    cleaned = html.escape(username.lstrip("@"))
    return f"<code>@{cleaned}</code>"


def fmt_copyable_user(user_id: int, username: str | None, full_name: str | None) -> str:
    safe_name = html.escape(full_name or f"ID:{user_id}")
    uname_part = fmt_copyable_username(username)
    return f"{safe_name} | {uname_part} | ID: {fmt_copyable_id(user_id)}"


def get_reward_for_media(media_type: str | None) -> float:
    base = VIDEO_REWARD_POINTS if media_type == "video" else PHOTO_REWARD_POINTS
    if is_event_active():
        return round(base * EVENT_BONUS_MULTIPLIER, 2)
    return base


def get_cost_for_media(media_type: str) -> float:
    return VIDEO_COST_POINTS if media_type == "video" else PHOTO_COST_POINTS


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def _start_health_server() -> None:
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    server.serve_forever()


async def keep_alive_loop() -> None:
    if not RENDER_EXTERNAL_URL:
        return
    ping_url = f"{RENDER_EXTERNAL_URL}/"
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as http_session:
        while True:
            await asyncio.sleep(KEEP_ALIVE_INTERVAL_SECONDS)
            try:
                async with http_session.get(ping_url) as resp:
                    logger.info("Keep-alive (%s) -> HTTP %s", ping_url, resp.status)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Keep-alive hatasi: %s", exc)


def _parse_channel_id(raw: str | None) -> int | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.lstrip("-").isdigit():
        return int(cleaned)
    return None


def _parse_float(raw: str) -> float | None:
    try:
        val = float(raw.replace(",", "."))
        if val != val or val == float("inf") or val == float("-inf"):
            return None
        return val
    except ValueError:
        return None


def _role_meta(role: str) -> dict:
    return ROLE_CONFIG.get(role, ROLE_CONFIG["commentator"])


def get_setting(key: str) -> str | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT value FROM bot_settings WHERE key = %s;", (key,))
            row = cur.fetchone()
            return row[0] if row else None


def set_setting(key: str, value: str | None) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if value is None:
                cur.execute("DELETE FROM bot_settings WHERE key = %s;", (key,))
            else:
                cur.execute(
                    """
                    INSERT INTO bot_settings (key, value) VALUES (%s, %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
                    """,
                    (key, value),
                )


def is_event_active() -> bool:
    active = get_setting("event_active") == "1"
    if not active:
        return False
    ends_raw = get_setting("event_ends_at")
    if not ends_raw:
        return True
    try:
        ends_dt = datetime.fromisoformat(ends_raw)
        if ends_dt.tzinfo is None:
            ends_dt = ends_dt.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) >= ends_dt:
            set_setting("event_active", "0")
            return False
        return True
    except Exception:
        return True


def activate_timed_event(hours: int) -> datetime:
    safe_h = max(1, min(72, int(hours)))
    ends_dt = datetime.now(timezone.utc) + timedelta(hours=safe_h)
    set_setting("event_active", "1")
    set_setting("event_ends_at", ends_dt.isoformat())
    return ends_dt


def init_db() -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    username TEXT,
                    full_name TEXT,
                    points DOUBLE PRECISION NOT NULL DEFAULT 0,
                    cash_balance_try DOUBLE PRECISION NOT NULL DEFAULT 0,
                    is_banned BOOLEAN NOT NULL DEFAULT FALSE,
                    is_vip BOOLEAN NOT NULL DEFAULT FALSE,
                    is_tribute BOOLEAN NOT NULL DEFAULT FALSE,
                    is_commentator BOOLEAN NOT NULL DEFAULT FALSE,
                    is_admin_role BOOLEAN NOT NULL DEFAULT FALSE,
                    tribute_rerolls_left INTEGER NOT NULL DEFAULT 3,
                    commentator_rerolls_left INTEGER NOT NULL DEFAULT 3,
                    streak_count INTEGER NOT NULL DEFAULT 0,
                    daily_plays INTEGER NOT NULL DEFAULT 0,
                    weekly_plays INTEGER NOT NULL DEFAULT 0,
                    last_share_at TIMESTAMPTZ,
                    last_daily_at TIMESTAMPTZ,
                    referred_by BIGINT,
                    referral_rewarded BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("ALTER TABLE users ALTER COLUMN points TYPE DOUBLE PRECISION;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS cash_balance_try DOUBLE PRECISION NOT NULL DEFAULT 0;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_vip BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_tribute BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_commentator BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin_role BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS tribute_rerolls_left INTEGER NOT NULL DEFAULT 3;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS commentator_rerolls_left INTEGER NOT NULL DEFAULT 3;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS streak_count INTEGER NOT NULL DEFAULT 0;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS daily_plays INTEGER NOT NULL DEFAULT 0;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS weekly_plays INTEGER NOT NULL DEFAULT 0;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_share_at TIMESTAMPTZ;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_daily_at TIMESTAMPTZ;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS referral_rewarded BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ;")
            cur.execute("UPDATE users SET created_at = TIMESTAMPTZ '1970-01-01 00:00:00+00' WHERE created_at IS NULL;")
            cur.execute("ALTER TABLE users ALTER COLUMN created_at SET DEFAULT NOW();")
            cur.execute("ALTER TABLE users ALTER COLUMN created_at SET NOT NULL;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS submissions (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    media_type TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    file_unique_id TEXT,
                    caption TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    is_vip_pool BOOLEAN NOT NULL DEFAULT FALSE,
                    is_tribute_pool BOOLEAN NOT NULL DEFAULT FALSE,
                    is_commentator_pool BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    removed_at TIMESTAMPTZ
                );
                """
            )
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS file_unique_id TEXT;")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS risk_score INTEGER NOT NULL DEFAULT 0;")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS risk_level TEXT NOT NULL DEFAULT 'low';")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS media_moderation_flags (
                    id BIGSERIAL PRIMARY KEY,
                    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                    reason TEXT NOT NULL,
                    score INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_media_moderation_flags_sub ON media_moderation_flags (submission_id);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_file_unique_id ON submissions (file_unique_id);")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS is_vip_pool BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS is_tribute_pool BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS is_commentator_pool BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS removed_at TIMESTAMPTZ;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS gallery_deliveries (
                    id SERIAL PRIMARY KEY,
                    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                    chat_id BIGINT NOT NULL,
                    message_id BIGINT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_gallery_deliveries_sub ON gallery_deliveries (submission_id);")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS watched_photos (
                    submission_id INTEGER PRIMARY KEY REFERENCES submissions(id) ON DELETE CASCADE,
                    added_by BIGINT NOT NULL,
                    note TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS role_applications (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    role_type TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    comment_text TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    reviewed_at TIMESTAMPTZ
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS withdrawal_requests (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    points_spent DOUBLE PRECISION NOT NULL,
                    amount_try DOUBLE PRECISION NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    resolved_at TIMESTAMPTZ
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS polls (
                    id SERIAL PRIMARY KEY,
                    creator_user_id BIGINT NOT NULL,
                    question TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    is_open BOOLEAN NOT NULL DEFAULT TRUE,
                    rewards_distributed BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    expires_at TIMESTAMPTZ
                );
                """
            )
            cur.execute("ALTER TABLE polls ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;")
            cur.execute("ALTER TABLE polls ADD COLUMN IF NOT EXISTS rewards_distributed BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("UPDATE polls SET expires_at = created_at + INTERVAL '24 hours' WHERE expires_at IS NULL;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS poll_votes (
                    poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    option_index INTEGER NOT NULL,
                    voted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (poll_id, user_id)
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS poll_seen_options (
                    poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    option_index INTEGER NOT NULL,
                    seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (poll_id, user_id, option_index)
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS poll_pending_photos (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    file_id TEXT NOT NULL,
                    file_unique_id TEXT,
                    caption TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    reviewed_at TIMESTAMPTZ
                );
                """
            )
            cur.execute("ALTER TABLE poll_pending_photos ADD COLUMN IF NOT EXISTS file_unique_id TEXT;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS poll_photo_entries (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    file_id TEXT NOT NULL,
                    file_unique_id TEXT,
                    caption TEXT,
                    poll_id INTEGER REFERENCES polls(id) ON DELETE SET NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("ALTER TABLE poll_photo_entries ADD COLUMN IF NOT EXISTS file_unique_id TEXT;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS tribute_delivery_logs (
                    id SERIAL PRIMARY KEY,
                    pool_type TEXT NOT NULL DEFAULT 'tribute',
                    source_submission_id INTEGER REFERENCES submissions(id) ON DELETE SET NULL,
                    requester_user_id BIGINT NOT NULL REFERENCES users(user_id),
                    requester_username TEXT,
                    requester_full_name TEXT,
                    executor_user_id BIGINT NOT NULL REFERENCES users(user_id),
                    executor_username TEXT,
                    executor_full_name TEXT,
                    delivered_media_type TEXT NOT NULL,
                    delivered_file_id TEXT NOT NULL,
                    delivered_caption TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_intelligence_logs (
                    id SERIAL PRIMARY KEY,
                    target_user_id BIGINT,
                    query_input TEXT,
                    raw_summary TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_quests (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    title TEXT NOT NULL,
                    reward_points DOUBLE PRECISION NOT NULL DEFAULT 1.0,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    completed_at TIMESTAMPTZ
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS gallery_logs (
                    id SERIAL PRIMARY KEY,
                    recipient_user_id BIGINT NOT NULL,
                    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_gallery_logs_recipient_sub ON gallery_logs (recipient_user_id, submission_id);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_personal_media (
                    user_id BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                    assigned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, submission_id)
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_user_personal_media_user ON user_personal_media (user_id, submission_id);")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS gift_logs (
                    id SERIAL PRIMARY KEY,
                    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS media_comments (
                    id SERIAL PRIMARY KEY,
                    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    comment_text TEXT NOT NULL,
                    is_liked BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS game_submissions (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    game_type TEXT NOT NULL DEFAULT 'arouse',
                    media_type TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    caption TEXT,
                    verdict TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS delete_requests (
                    id SERIAL PRIMARY KEY,
                    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                    requester_user_id BIGINT NOT NULL REFERENCES users(user_id),
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS support_tickets (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    message_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    closed_at TIMESTAMPTZ
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS random_broadcast_state (
                    id INTEGER PRIMARY KEY DEFAULT 1,
                    is_running BOOLEAN NOT NULL DEFAULT FALSE,
                    interval_minutes INTEGER NOT NULL DEFAULT 15,
                    target_count INTEGER NOT NULL DEFAULT 5,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                INSERT INTO random_broadcast_state (id, is_running, interval_minutes, target_count)
                VALUES (1, FALSE, 15, 5)
                ON CONFLICT (id) DO NOTHING;
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS random_broadcast_banned_media (
                    submission_id INTEGER PRIMARY KEY REFERENCES submissions(id) ON DELETE CASCADE,
                    added_by BIGINT NOT NULL,
                    note TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_random_banned_media_created ON random_broadcast_banned_media (created_at DESC);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS random_broadcast_ban_log (
                    id BIGSERIAL PRIMARY KEY,
                    submission_id INTEGER NOT NULL,
                    admin_id BIGINT NOT NULL,
                    action TEXT NOT NULL CHECK (action IN ('ban', 'unban')),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS shop_products (
                    code TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    price_points DOUBLE PRECISION NOT NULL CHECK (price_points >= 0),
                    product_type TEXT NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS shop_purchases (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    product_code TEXT NOT NULL,
                    product_title TEXT NOT NULL,
                    price_points DOUBLE PRECISION NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_shop_purchases_user ON shop_purchases (user_id, created_at DESC);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_daily_activity (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    activity_type TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_user_daily_activity_user_type_time ON user_daily_activity (user_id, activity_type, created_at DESC);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_daily_task_claims (
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    task_date DATE NOT NULL,
                    task_code TEXT NOT NULL,
                    reward_points DOUBLE PRECISION NOT NULL,
                    claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (user_id, task_date, task_code)
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS database_backup_logs (
                    id BIGSERIAL PRIMARY KEY,
                    object_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    size_bytes BIGINT NOT NULL DEFAULT 0,
                    details TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                INSERT INTO shop_products (code, title, description, price_points, product_type)
                VALUES
                    ('vip_access', 'Kalıcı VIP Üyelik', 'VIP galerisine erişim sağlar.', 50, 'vip'),
                    ('tribute_reroll', 'Tribute Ekstra Seçim', 'Tribute havuzunda +1 yeniden seçim hakkı.', 5, 'tribute_reroll'),
                    ('commentator_reroll', 'Yorumcu Ekstra Seçim', 'Yorumcu havuzunda +1 yeniden seçim hakkı.', 5, 'commentator_reroll')
                ON CONFLICT (code) DO NOTHING;
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            env_channel = _parse_channel_id(DEFAULT_CHANNEL_ID_RAW)
            if env_channel is not None:
                cur.execute(
                    """
                    INSERT INTO bot_settings (key, value)
                    VALUES ('channel_id', %s)
                    ON CONFLICT (key) DO NOTHING;
                    """,
                    (str(env_channel),),
                )
            cur.execute(
                """
                INSERT INTO bot_settings (key, value)
                VALUES ('gallery_goal', %s)
                ON CONFLICT (key) DO NOTHING;
                """,
                (str(DEFAULT_GALLERY_GOAL),),
            )
            cur.execute(
                """
                INSERT INTO bot_settings (key, value)
                VALUES ('event_active', '0')
                ON CONFLICT (key) DO NOTHING;
                """
            )


            # Moderator sistemi: mevcut tablolara ekleme yapar, mevcut verileri silmez.
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS mod_assigned_at TIMESTAMPTZ;")
            cur.execute("""CREATE TABLE IF NOT EXISTS mod_gift_logs (
                id SERIAL PRIMARY KEY,
                mod_user_id BIGINT NOT NULL REFERENCES users(user_id),
                target_user_id BIGINT NOT NULL REFERENCES users(user_id),
                gift_label TEXT NOT NULL,
                points DOUBLE PRECISION NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );""")
            cur.execute("""CREATE TABLE IF NOT EXISTS mod_activity_log (
                id SERIAL PRIMARY KEY,
                mod_user_id BIGINT NOT NULL REFERENCES users(user_id),
                action TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );""")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mod_activity_uid_time ON mod_activity_log (mod_user_id, created_at);")
            cur.execute("""CREATE TABLE IF NOT EXISTS mod_media_actions (
                id SERIAL PRIMARY KEY,
                mod_user_id BIGINT NOT NULL REFERENCES users(user_id),
                submission_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );""")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mod_media_actions_mod ON mod_media_actions (mod_user_id, id);")
            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS reply_text TEXT;")
            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS answered_by BIGINT;")
            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS answered_at TIMESTAMPTZ;")


# --- 3. İZLEMEDEKİ FOTOLAR DB YARDIMCILARI ---
def add_watched_photo(submission_id: int, added_by: int, note: str | None = None) -> tuple[bool, str]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, media_type FROM submissions WHERE id = %s;", (submission_id,))
            row = cur.fetchone()
            if not row:
                return False, f"#{submission_id} numarali gonderi bulunamadi."
            cur.execute(
                """
                INSERT INTO watched_photos (submission_id, added_by, note)
                VALUES (%s, %s, %s)
                ON CONFLICT (submission_id) DO UPDATE
                SET added_by = EXCLUDED.added_by,
                    note = COALESCE(EXCLUDED.note, watched_photos.note),
                    created_at = NOW();
                """,
                (submission_id, added_by, note),
            )
            return True, f"#{submission_id} izlemedeki fotolara eklendi."


def remove_watched_photo(submission_id: int) -> bool:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM watched_photos WHERE submission_id = %s;", (submission_id,))
            return cur.rowcount > 0


def get_watched_photos_with_recipients(limit: int = 30) -> list[dict]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT w.submission_id, s.media_type, s.file_id, s.caption, s.status, s.is_vip_pool,
                       s.user_id, ou.username, ou.full_name, w.created_at
                FROM watched_photos w
                JOIN submissions s ON s.id = w.submission_id
                LEFT JOIN users ou ON ou.user_id = s.user_id
                WHERE s.status <> 'deleted'
                ORDER BY w.created_at DESC, w.submission_id DESC
                LIMIT %s;
                """,
                (safe_lim,),
            )
            base_rows = cur.fetchall()
            results: list[dict] = []
            for sub_id, m_type, f_id, cap, status, is_vip, o_uid, o_un, o_fn, w_at in base_rows:
                cur.execute(
                    """
                    SELECT g.recipient_user_id, ru.username, ru.full_name, g.sent_at
                    FROM gallery_logs g
                    LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                    WHERE g.submission_id = %s
                    ORDER BY g.sent_at DESC, g.id DESC
                    LIMIT 20;
                    """,
                    (int(sub_id),),
                )
                recips = cur.fetchall()
                cur.execute("SELECT 1 FROM gift_logs WHERE submission_id = %s LIMIT 1;", (int(sub_id),))
                was_gifted = cur.fetchone() is not None
                results.append(
                    {
                        "submission_id": int(sub_id),
                        "media_type": str(m_type),
                        "file_id": str(f_id),
                        "caption": cap,
                        "status": str(status),
                        "is_vip": bool(is_vip),
                        "owner_uid": int(o_uid) if o_uid else None,
                        "owner_uname": o_un,
                        "owner_fname": o_fn,
                        "watched_at": w_at,
                        "recipients": recips,
                        "was_gifted": was_gifted,
                    }
                )
            return results


def attach_referrer_if_new(user_id: int, referrer_id: int) -> None:
    if user_id == referrer_id:
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE users
                SET referred_by = %s
                WHERE user_id = %s AND referred_by IS NULL AND referral_rewarded = FALSE;
                """,
                (referrer_id, user_id),
            )


def claim_referral_reward_on_activity(user_id: int) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT referred_by, referral_rewarded
                FROM users
                WHERE user_id = %s;
                """,
                (user_id,),
            )
            row = cur.fetchone()
            if not row or not row[0] or bool(row[1]):
                return False, None
            ref_uid = int(row[0])
            cur.execute(
                """
                UPDATE users
                SET referral_rewarded = TRUE,
                    points = points + %s,
                    updated_at = NOW()
                WHERE user_id = %s AND referral_rewarded = FALSE;
                """,
                (REFERRAL_REWARD_POINTS, user_id),
            )
            if cur.rowcount == 0:
                return False, None
            cur.execute(
                """
                UPDATE users
                SET points = points + %s,
                    updated_at = NOW()
                WHERE user_id = %s;
                """,
                (REFERRAL_REWARD_POINTS, ref_uid),
            )
            return True, ref_uid


def get_referral_count(user_id: int) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users WHERE referred_by = %s;", (user_id,))
            row = cur.fetchone()
            return int(row[0]) if row else 0


def find_existing_media_duplicate(file_id: str, file_unique_id: str | None) -> tuple[int, int, str | None, str | None, str, str] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if file_unique_id:
                cur.execute(
                    """
                    SELECT s.id, s.user_id, u.username, u.full_name, s.status, s.media_type
                    FROM submissions s
                    LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.file_unique_id = %s OR s.file_id = %s
                    ORDER BY s.id ASC
                    LIMIT 1;
                    """,
                    (file_unique_id, file_id),
                )
            else:
                cur.execute(
                    """
                    SELECT s.id, s.user_id, u.username, u.full_name, s.status, s.media_type
                    FROM submissions s
                    LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.file_id = %s
                    ORDER BY s.id ASC
                    LIMIT 1;
                    """,
                    (file_id,),
                )
            row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), int(row[1]), row[2], row[3], str(row[4]), str(row[5])


def _format_duplicate_warning_html(dup: tuple[int, int, str | None, str | None, str, str] | None) -> str:
    if not dup:
        return ""
    first_id, first_uid, first_uname, first_fname, first_status, _ = dup
    return f"\n⚠️ <b>Bu medya daha önce sisteme eklenmiş.</b> Kayıt: <b>#{first_id}</b> | Durum: {html.escape(first_status)}"


def record_delivery_message(submission_id: int, chat_id: int, message_id: int | None) -> None:
    if not message_id:
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO gallery_deliveries (submission_id, chat_id, message_id)
                VALUES (%s, %s, %s);
                """,
                (submission_id, chat_id, message_id),
            )


async def purge_submission_everywhere(bot: Bot, submission_id: int) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT chat_id, message_id FROM gallery_deliveries WHERE submission_id = %s;",
                (submission_id,),
            )
            deliveries = cur.fetchall()
            cur.execute("DELETE FROM gallery_deliveries WHERE submission_id = %s;", (submission_id,))
            cur.execute("DELETE FROM gallery_logs WHERE submission_id = %s;", (submission_id,))
            cur.execute("DELETE FROM media_comments WHERE submission_id = %s;", (submission_id,))
            cur.execute("DELETE FROM delete_requests WHERE submission_id = %s;", (submission_id,))
            cur.execute(
                """
                UPDATE submissions
                SET status = 'deleted',
                    is_vip_pool = FALSE,
                    is_tribute_pool = FALSE,
                    is_commentator_pool = FALSE,
                    removed_at = COALESCE(removed_at, NOW())
                WHERE id = %s;
                """,
                (submission_id,),
            )

    deleted_count = 0
    for chat_id, msg_id in deliveries:
        try:
            await bot.delete_message(chat_id=int(chat_id), message_id=int(msg_id))
            deleted_count += 1
            await asyncio.sleep(0.05)
        except Exception:
            continue
    return deleted_count


def find_similar_captions(caption: str | None) -> list[tuple[int, str, float]]:
    cleaned = (caption or "").strip().lower()
    if len(cleaned) < 4:
        return []
    matches: list[tuple[int, str, float]] = []
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, caption
                FROM submissions
                WHERE caption IS NOT NULL AND TRIM(caption) <> '' AND status <> 'deleted'
                ORDER BY id DESC
                LIMIT 200;
                """
            )
            rows = cur.fetchall()
    for sid, cap in rows:
        other = str(cap or "").strip().lower()
        if len(other) < 4:
            continue
        ratio = SequenceMatcher(None, cleaned, other).ratio()
        if ratio >= SIMILARITY_THRESHOLD:
            matches.append((int(sid), str(cap), round(ratio * 100, 1)))
    matches.sort(key=lambda x: x[2], reverse=True)
    return matches[:3]


def convert_points_to_cash_try(user_id: int, points_amount: float) -> tuple[bool, str, float, float]:
    if points_amount < POINTS_PER_TRY:
        return False, f"En az {fmt_pts(POINTS_PER_TRY)} puan donusturebilirsin.", 0.0, 0.0
    earned_try = round(points_amount / POINTS_PER_TRY, 2)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE users
                SET points = points - %s,
                    cash_balance_try = ROUND((cash_balance_try + %s)::numeric, 2)::double precision,
                    updated_at = NOW()
                WHERE user_id = %s AND points >= %s
                RETURNING points, cash_balance_try;
                """,
                (points_amount, earned_try, user_id, points_amount),
            )
            row = cur.fetchone()
            if not row:
                return False, "Yetersiz puan bakiyesi.", 0.0, 0.0
            return True, f"+{earned_try:.2f} TL bakiye eklendi.", float(row[0]), float(row[1])


def create_withdrawal_request_from_balance(user_id: int) -> tuple[bool, str, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT cash_balance_try FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            bal = round(float(row[0] or 0.0), 2) if row else 0.0
            if bal < MIN_WITHDRAW_TRY:
                return False, f"Minimum cekim tutari {MIN_WITHDRAW_TRY:.2f} TL. Mevcut bakiye: {bal:.2f} TL", None
            cur.execute(
                "UPDATE users SET cash_balance_try = 0, updated_at = NOW() WHERE user_id = %s;",
                (user_id,),
            )
            cur.execute(
                """
                INSERT INTO withdrawal_requests (user_id, points_spent, amount_try, status)
                VALUES (%s, %s, %s, 'pending')
                RETURNING id;
                """,
                (user_id, bal * POINTS_PER_TRY, bal),
            )
            req_id = int(cur.fetchone()[0])
            return True, f"{bal:.2f} TL cekim talebi (#{req_id}) olusturuldu.", req_id


def get_pending_withdrawals(limit: int = 20) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT w.id, w.user_id, u.username, u.full_name, w.points_spent, w.amount_try, w.created_at
                FROM withdrawal_requests w
                LEFT JOIN users u ON u.user_id = w.user_id
                WHERE w.status = 'pending'
                ORDER BY w.id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def resolve_withdrawal_request(req_id: int, approve: bool) -> tuple[bool, int | None, float]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, amount_try, status FROM withdrawal_requests WHERE id = %s;",
                (req_id,),
            )
            row = cur.fetchone()
            if not row or row[2] != "pending":
                return False, None, 0.0
            t_uid, amt = int(row[0]), float(row[1])
            if approve:
                cur.execute(
                    "UPDATE withdrawal_requests SET status = 'approved', resolved_at = NOW() WHERE id = %s;",
                    (req_id,),
                )
            else:
                cur.execute(
                    "UPDATE withdrawal_requests SET status = 'rejected', resolved_at = NOW() WHERE id = %s;",
                    (req_id,),
                )
                cur.execute(
                    """
                    UPDATE users
                    SET cash_balance_try = ROUND((cash_balance_try + %s)::numeric, 2)::double precision,
                        updated_at = NOW()
                    WHERE user_id = %s;
                    """,
                    (amt, t_uid),
                )
            return True, t_uid, amt


def expire_due_polls_db() -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE polls
                SET is_open = FALSE
                WHERE is_open = TRUE
                  AND expires_at IS NOT NULL
                  AND expires_at <= NOW();
                """
            )
            return int(cur.rowcount or 0)


def _open_poll_from_entries_in_cur(cur, batch: list[tuple], creator_user_id: int, early: bool = False) -> int:
    entry_ids = [int(r[0]) for r in batch]
    options = [
        f"Foto #{eid}" + (f" ({str(cap)[:24]})" if cap else "")
        for eid, _, cap in batch
    ]
    prefix = "Erken Başlatılan Anket" if early else "Anket"
    question = f"{prefix} (#{entry_ids[0]} - #{entry_ids[-1]}) — Favori fotoğrafa oy ver (24 Saat)"
    cur.execute(
        """
        INSERT INTO polls (creator_user_id, question, options_json, is_open, rewards_distributed, expires_at)
        VALUES (%s, %s, %s, TRUE, FALSE, NOW() + (%s || ' hours')::interval)
        RETURNING id;
        """,
        (creator_user_id, question, json.dumps(options, ensure_ascii=False), str(POLL_DURATION_HOURS)),
    )
    new_poll_id = int(cur.fetchone()[0])
    cur.execute(
        """
        UPDATE poll_photo_entries
        SET poll_id = %s
        WHERE id = ANY(%s);
        """,
        (new_poll_id, entry_ids),
    )
    return new_poll_id


def start_poll_early_db(creator_user_id: int) -> tuple[bool, str, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, user_id, caption
                FROM poll_photo_entries
                WHERE poll_id IS NULL
                ORDER BY id ASC
                LIMIT %s;
                """,
                (POLL_PHOTO_BATCH_SIZE,),
            )
            rows = cur.fetchall()
            if len(rows) < 2:
                return False, f"Anketi erken başlatmak için kotada en az 2 onaylı fotoğraf olmalı (Mevcut: {len(rows)}).", None
            new_poll_id = _open_poll_from_entries_in_cur(cur, rows, creator_user_id, early=True)
            return True, f"24 saatlik Anket #{new_poll_id} ({len(rows)} fotoğraf ile) erken başlatıldı!", new_poll_id


def create_poll_pending_photo(
    user_id: int,
    file_id: str,
    caption: str | None,
    file_unique_id: str | None = None,
) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO poll_pending_photos (user_id, file_id, file_unique_id, caption, status)
                VALUES (%s, %s, %s, %s, 'pending')
                RETURNING id;
                """,
                (user_id, file_id, file_unique_id, caption),
            )
            return int(cur.fetchone()[0])


def get_pending_poll_photos(limit: int = 25) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.id, p.user_id, u.username, u.full_name, p.file_id, p.caption, p.created_at, p.file_unique_id
                FROM poll_pending_photos p
                LEFT JOIN users u ON u.user_id = p.user_id
                WHERE p.status = 'pending'
                ORDER BY p.id ASC
                LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def reject_poll_pending_photo(pending_id: int) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE poll_pending_photos
                SET status = 'rejected', reviewed_at = NOW()
                WHERE id = %s AND status = 'pending'
                RETURNING user_id;
                """,
                (pending_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None
            return True, int(row[0])


def approve_poll_photo_and_maybe_open_poll(pending_id: int) -> tuple[bool, str, int | None, int | None, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE poll_pending_photos
                SET status = 'approved', reviewed_at = NOW()
                WHERE id = %s AND status = 'pending'
                RETURNING user_id, file_id, caption, file_unique_id;
                """,
                (pending_id,),
            )
            p_row = cur.fetchone()
            if not p_row:
                return False, "Bekleyen anket fotografi bulunamadi veya zaten islenmis.", None, None, None

            sub_uid = int(p_row[0])
            file_id = str(p_row[1])
            caption = p_row[2]
            f_uid = p_row[3]

            cur.execute(
                """
                INSERT INTO poll_photo_entries (user_id, file_id, file_unique_id, caption, poll_id)
                VALUES (%s, %s, %s, %s, NULL)
                RETURNING id;
                """,
                (sub_uid, file_id, f_uid, caption),
            )
            entry_id = int(cur.fetchone()[0])

            cur.execute(
                """
                SELECT id, user_id, caption
                FROM poll_photo_entries
                WHERE poll_id IS NULL
                ORDER BY id ASC;
                """
            )
            unlinked_rows = cur.fetchall()
            unlinked_cnt = len(unlinked_rows)

            if unlinked_cnt < POLL_PHOTO_BATCH_SIZE:
                return (
                    True,
                    f"Anket kotasina eklendi (#{entry_id}). Kota: {unlinked_cnt}/{POLL_PHOTO_BATCH_SIZE}",
                    sub_uid,
                    unlinked_cnt,
                    None,
                )

            batch = unlinked_rows[:POLL_PHOTO_BATCH_SIZE]
            new_poll_id = _open_poll_from_entries_in_cur(cur, batch, ADMIN_ID, early=False)
            remaining_unlinked = unlinked_cnt - len(batch)
            return (
                True,
                f"Kota ({POLL_PHOTO_BATCH_SIZE}/{POLL_PHOTO_BATCH_SIZE}) doldu! 24 saatlik Anket #{new_poll_id} acildi.",
                sub_uid,
                remaining_unlinked,
                new_poll_id,
            )


def get_poll_photos_for_poll(poll_id: int) -> list[tuple[int, int, str | None, str | None, str, str | None]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.id, e.user_id, u.username, u.full_name, e.file_id, e.caption
                FROM poll_photo_entries e
                LEFT JOIN users u ON u.user_id = e.user_id
                WHERE e.poll_id = %s
                ORDER BY e.id ASC;
                """,
                (poll_id,),
            )
            return [(int(r[0]), int(r[1]), r[2], r[3], str(r[4]), r[5]) for r in cur.fetchall()]


def get_poll_seen_indices(poll_id: int, user_id: int) -> set[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT option_index FROM poll_seen_options WHERE poll_id = %s AND user_id = %s;",
                (poll_id, user_id),
            )
            return {int(r[0]) for r in cur.fetchall()}


def has_user_voted_in_poll(poll_id: int, user_id: int) -> bool:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM poll_votes WHERE poll_id = %s AND user_id = %s;",
                (poll_id, user_id),
            )
            return cur.fetchone() is not None


def mark_poll_options_seen(poll_id: int, user_id: int, indices: list[int]) -> None:
    if not indices:
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            for idx in indices:
                cur.execute(
                    """
                    INSERT INTO poll_seen_options (poll_id, user_id, option_index)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (poll_id, user_id, option_index) DO NOTHING;
                    """,
                    (poll_id, user_id, int(idx)),
                )


def get_poll_winner_candidate(poll_id: int) -> dict | None:
    summary = get_poll_summary_db(poll_id)
    if not summary:
        return None
    q_txt, opts, counts, is_open, expires_at = summary
    photos = get_poll_photos_for_poll(poll_id)
    total_votes = sum(counts.values())

    best_idx = 0
    best_votes = -1
    for idx in range(len(opts)):
        v = counts.get(idx, 0)
        if v > best_votes:
            best_votes = v
            best_idx = idx

    like_pct = round((best_votes / total_votes) * 100, 1) if total_votes > 0 else 0.0
    winner_photo = photos[best_idx] if best_idx < len(photos) else None

    return {
        "poll_id": poll_id,
        "question": q_txt,
        "option_index": best_idx,
        "option_label": opts[best_idx] if best_idx < len(opts) else f"Seçenek {best_idx + 1}",
        "votes": best_votes,
        "total_votes": total_votes,
        "like_pct": like_pct,
        "photo": winner_photo,
    }


def finalize_poll_and_distribute_rewards(poll_id: int, winner_bonus_points: float) -> tuple[bool, str, dict]:
    safe_bonus = max(0.0, float(winner_bonus_points))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT question, options_json, rewards_distributed
                FROM polls
                WHERE id = %s;
                """,
                (poll_id,),
            )
            p_row = cur.fetchone()
            if not p_row:
                return False, "Anket bulunamadi.", {}
            if bool(p_row[2]):
                return False, f"Anket #{poll_id} puanlari zaten dagitilmis.", {}

            opts = [str(o) for o in json.loads(p_row[1])]

            cur.execute(
                """
                UPDATE polls
                SET is_open = FALSE, rewards_distributed = TRUE
                WHERE id = %s;
                """,
                (poll_id,),
            )

            cur.execute(
                """
                SELECT option_index, COUNT(*)
                FROM poll_votes
                WHERE poll_id = %s
                GROUP BY option_index;
                """,
                (poll_id,),
            )
            counts = {int(r[0]): int(r[1]) for r in cur.fetchall()}
            total_votes = sum(counts.values())

            cur.execute(
                """
                SELECT DISTINCT user_id
                FROM poll_votes
                WHERE poll_id = %s;
                """,
                (poll_id,),
            )
            voters = [int(r[0]) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT id, user_id, file_id, caption
                FROM poll_photo_entries
                WHERE poll_id = %s
                ORDER BY id ASC;
                """,
                (poll_id,),
            )
            photos = [(int(r[0]), int(r[1]), str(r[2]), r[3]) for r in cur.fetchall()]

            best_idx = 0
            best_votes = -1
            for idx in range(len(opts)):
                v = counts.get(idx, 0)
                if v > best_votes:
                    best_votes = v
                    best_idx = idx

            winner_entry = photos[best_idx] if best_idx < len(photos) else None
            winner_entry_id = winner_entry[0] if winner_entry else None
            winner_uid = winner_entry[1] if winner_entry else None

            user_breakdown: dict[int, dict] = {}
            for v_uid in voters:
                surprise_pts = SURPRISE_BONUS_POINTS if rng.random() < 0.15 else 0.0
                user_breakdown[v_uid] = {
                    "total": round(POLL_PARTICIPATION_POINTS + surprise_pts, 2),
                    "participation": POLL_PARTICIPATION_POINTS,
                    "like_pts": 0.0,
                    "like_pct": 0.0,
                    "bonus": 0.0,
                    "surprise": surprise_pts,
                }

            photo_results: list[dict] = []
            for idx, (entry_id, owner_uid, file_id, cap) in enumerate(photos):
                v_cnt = counts.get(idx, 0)
                like_pct = round((v_cnt / total_votes) * 100, 1) if total_votes > 0 else 0.0
                like_pts = round(like_pct / 20.0, 2)
                is_winner = (entry_id == winner_entry_id)
                extra_for_this = round(safe_bonus, 2) if (is_winner and safe_bonus > 0) else 0.0

                photo_results.append(
                    {
                        "entry_id": entry_id,
                        "owner_uid": owner_uid,
                        "file_id": file_id,
                        "caption": cap,
                        "votes": v_cnt,
                        "total_votes": total_votes,
                        "like_pct": like_pct,
                        "like_pts": like_pts,
                        "is_winner": is_winner,
                        "bonus_pts": extra_for_this,
                    }
                )

                if owner_uid not in user_breakdown:
                    user_breakdown[owner_uid] = {
                        "total": 0.0,
                        "participation": 0.0,
                        "like_pts": 0.0,
                        "like_pct": 0.0,
                        "bonus": 0.0,
                        "surprise": 0.0,
                    }
                user_breakdown[owner_uid]["like_pct"] = max(user_breakdown[owner_uid]["like_pct"], like_pct)
                user_breakdown[owner_uid]["like_pts"] = round(user_breakdown[owner_uid]["like_pts"] + like_pts, 2)
                user_breakdown[owner_uid]["total"] = round(user_breakdown[owner_uid]["total"] + like_pts, 2)

            if winner_uid is not None and safe_bonus > 0:
                if winner_uid not in user_breakdown:
                    user_breakdown[winner_uid] = {
                        "total": 0.0,
                        "participation": 0.0,
                        "like_pts": 0.0,
                        "like_pct": 0.0,
                        "bonus": 0.0,
                        "surprise": 0.0,
                    }
                user_breakdown[winner_uid]["bonus"] = round(user_breakdown[winner_uid]["bonus"] + safe_bonus, 2)
                user_breakdown[winner_uid]["total"] = round(user_breakdown[winner_uid]["total"] + safe_bonus, 2)

            for target_uid, info in user_breakdown.items():
                gain = round(info["total"], 2)
                if gain > 0:
                    cur.execute(
                        """
                        INSERT INTO users (user_id, points)
                        VALUES (%s, %s)
                        ON CONFLICT (user_id) DO UPDATE
                        SET points = users.points + %s, updated_at = NOW();
                        """,
                        (target_uid, gain, gain),
                    )

            return True, f"Anket #{poll_id} tamamlandı ve puanlar dağıtıldı!", {
                "poll_id": poll_id,
                "winner_uid": winner_uid,
                "winner_bonus": safe_bonus,
                "breakdown": user_breakdown,
                "photo_results": photo_results,
            }


def cast_poll_vote_db(poll_id: int, user_id: int, option_index: int) -> tuple[bool, str]:
    expire_due_polls_db()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT is_open, (expires_at IS NOT NULL AND expires_at <= NOW()) AS is_expired
                FROM polls
                WHERE id = %s;
                """,
                (poll_id,),
            )
            p_row = cur.fetchone()
            if not p_row:
                return False, "Anket bulunamadi."
            if not bool(p_row[0]) or bool(p_row[1]):
                cur.execute("UPDATE polls SET is_open = FALSE WHERE id = %s;", (poll_id,))
                return False, "Bu anket sona ermis (24 saat doldu veya kapatildi)."
            cur.execute(
                "SELECT 1 FROM poll_votes WHERE poll_id = %s AND user_id = %s;",
                (poll_id, user_id),
            )
            if cur.fetchone():
                return False, "Bu ankette zaten seçim yaptın, tekrar oy veremezsin."
            cur.execute(
                """
                INSERT INTO poll_votes (poll_id, user_id, option_index)
                VALUES (%s, %s, %s);
                """,
                (poll_id, user_id, option_index),
            )
            cur.execute(
                """
                INSERT INTO poll_seen_options (poll_id, user_id, option_index)
                VALUES (%s, %s, %s)
                ON CONFLICT (poll_id, user_id, option_index) DO NOTHING;
                """,
                (poll_id, user_id, option_index),
            )
            return True, "Seçimin kaydedildi."


def get_poll_summary_db(poll_id: int) -> tuple[str, list[str], dict[int, int], bool, datetime | None] | None:
    expire_due_polls_db()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT question, options_json, is_open, expires_at FROM polls WHERE id = %s;", (poll_id,))
            p_row = cur.fetchone()
            if not p_row:
                return None
            cur.execute(
                """
                SELECT option_index, COUNT(*)
                FROM poll_votes
                WHERE poll_id = %s
                GROUP BY option_index;
                """,
                (poll_id,),
            )
            counts = {int(r[0]): int(r[1]) for r in cur.fetchall()}
    options = json.loads(p_row[1])
    return str(p_row[0]), [str(o) for o in options], counts, bool(p_row[2]), p_row[3]


def get_recent_polls_db(limit: int = 12, only_open: bool = False) -> list[tuple[int, str, bool, datetime | None]]:
    expire_due_polls_db()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if only_open:
                cur.execute(
                    """
                    SELECT id, question, is_open, expires_at
                    FROM polls
                    WHERE is_open = TRUE AND (expires_at IS NULL OR expires_at > NOW())
                    ORDER BY id DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
            else:
                cur.execute(
                    "SELECT id, question, is_open, expires_at FROM polls ORDER BY id DESC LIMIT %s;",
                    (limit,),
                )
            return [(int(r[0]), str(r[1]), bool(r[2]), r[3]) for r in cur.fetchall()]


# --- 4. ELEME USULÜ ANKET OYLAMASI (2 RESİM -> 1 KALIR, 1 SİLİNİR -> ŞAMPİYON) ---
async def _send_bracket_round_pair(
    bot: Bot,
    chat_id: int,
    user_id: int,
    poll_id: int,
    state: dict,
) -> tuple[bool, str]:
    queue: list[int] = state["queue"]
    if len(queue) < 2:
        return False, "Yeterli aday kalmadı."

    idx_a = queue.pop(0)
    idx_b = queue.pop(0)
    state["current_pair"] = (idx_a, idx_b)

    photos = state["photos"]
    round_num = int(state.get("round_num", 1))
    total_initial = len(photos)
    remaining_alive = len(state["survivors"]) + len(queue) + 2
    eliminated_cnt = max(0, total_initial - remaining_alive)

    sent_msg_ids: list[int] = []
    for opt_idx in (idx_a, idx_b):
        entry_id, _, _, _, file_id, cap = photos[opt_idx]
        select_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Seç (Kalsın)",
                        callback_data=f"pbr_pick:{poll_id}:{opt_idx}",
                    )
                ]
            ]
        )
        p_cap = (
            f"<b>Anket #{poll_id} — Eleme Turu #{round_num}</b> | Foto #{entry_id}\n"
            f"Kalan: {remaining_alive}/{total_initial} | Elenen: {eliminated_cnt}"
            + (f"\n{html.escape(cap)}" if cap else "")
        )
        try:
            sent_p = await bot.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=p_cap[:1024],
                parse_mode="HTML",
                protect_content=True,
                reply_markup=select_kb,
            )
            if getattr(sent_p, "message_id", None):
                sent_msg_ids.append(int(sent_p.message_id))
            await asyncio.sleep(0.05)
        except Exception:
            continue

    if len(sent_msg_ids) < 2:
        for mid in sent_msg_ids:
            await safe_delete_by_id(bot, chat_id, mid)
        return False, "Fotoğraflar gönderilemedi."

    joined_ids = "_".join(str(m) for m in sent_msg_ids)
    info_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="İptal / Geri", callback_data=f"poll_cancel_view:{poll_id}:{joined_ids}")]
        ]
    )
    info_msg = await bot.send_message(
        chat_id=chat_id,
        text=(
            f"Tur #{round_num}: Sevdiğini seç; seçilmeyen elenir ve silinir. "
            f"Son 1 resim kalana kadar devam eder."
        ),
        reply_markup=info_kb,
    )
    if getattr(info_msg, "message_id", None):
        all_ids = joined_ids + f"_{int(info_msg.message_id)}"
        try:
            await info_msg.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="İptal / Geri", callback_data=f"poll_cancel_view:{poll_id}:{all_ids}")]
                    ]
                )
            )
        except Exception:
            pass
        sent_msg_ids.append(int(info_msg.message_id))

    state["current_msg_ids"] = sent_msg_ids
    return True, ""


async def _start_or_continue_bracket_poll(bot: Bot, chat_id: int, user_id: int, poll_id: int) -> tuple[bool, str]:
    summary = await run_db(get_poll_summary_db, poll_id)
    if not summary:
        return False, "Anket bulunamadi."
    _, opts, _, is_open, _ = summary
    if not is_open:
        return False, "Bu anket kapalı veya süresi dolmuş."
    if await run_db(has_user_voted_in_poll, poll_id, user_id):
        return False, "Bu ankette zaten oylamayı tamamladın; tekrar oy veremezsin."

    photos = await run_db(get_poll_photos_for_poll, poll_id)
    if len(photos) < 2:
        return False, "Oylanacak en az 2 fotoğraf bulunmuyor."

    key = (user_id, poll_id)
    state = active_poll_brackets.get(key)
    if not state:
        indices = list(range(len(photos)))
        rng.shuffle(indices)
        state = {
            "photos": photos,
            "queue": indices,
            "survivors": [],
            "eliminated": [],
            "round_num": 1,
            "current_pair": None,
            "current_msg_ids": [],
        }
        active_poll_brackets[key] = state

    return await _send_bracket_round_pair(bot, chat_id, user_id, poll_id, state)


async def _send_two_poll_photos_for_voting(
    bot: Bot,
    chat_id: int,
    poll_id: int,
    user_id: int | None = None,
    exclude_indices: set[int] | None = None,
) -> tuple[bool, str]:
    uid_check = user_id if user_id is not None else chat_id
    return await _start_or_continue_bracket_poll(bot, chat_id, uid_check, poll_id)


async def _send_winner_to_admin_for_scoring(bot: Bot, chat_id: int, poll_id: int) -> None:
    win = await run_db(get_poll_winner_candidate, poll_id)
    if not win:
        await bot.send_message(
            chat_id=chat_id,
            text=f"#{poll_id} numarali anket bulunamadi.",
            reply_markup=with_back([], "apanel:poll_manage"),
        )
        return

    clear_pending_for_user(ADMIN_ID)
    pending_poll_winner_bonus[ADMIN_ID] = {"poll_id": poll_id}

    w_photo = win.get("photo")
    votes = int(win.get("votes", 0))
    total_votes = int(win.get("total_votes", 0))
    like_pct = float(win.get("like_pct", 0.0))
    opt_lbl = str(win.get("option_label", ""))

    if w_photo:
        entry_id, owner_uid, owner_uname, owner_fname, file_id, cap = w_photo
        info_txt = (
            f"<b>Anket #{poll_id} — 1. Olan Resim!</b>\n"
            f"Resim No: <b>#{entry_id}</b> | Seçenek: {html.escape(opt_lbl)}\n"
            f"Sahibi: {fmt_copyable_user(owner_uid, owner_uname, owner_fname)}\n"
            f"Oy / Sevilme Oranı: <b>%{like_pct}</b> ({votes}/{total_votes} oy)\n"
            + (f"Not: {html.escape(cap)}\n" if cap else "")
            + f"\nLütfen 1. resim için <b>ekstra puan</b> yaz (örnek: <code>10</code> veya <code>0</code>)."
        )
        await bot.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=info_txt[:1024],
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:poll_manage"),
        )
    else:
        info_txt = (
            f"<b>Anket #{poll_id} — 1. Seçenek!</b>\n"
            f"Seçenek: {html.escape(opt_lbl)}\n"
            f"Oy / Sevilme Oranı: <b>%{like_pct}</b> ({votes}/{total_votes} oy)\n\n"
            f"Lütfen 1. olan için <b>ekstra puan</b> yaz (örnek: <code>10</code> veya <code>0</code>):"
        )
        await bot.send_message(
            chat_id=chat_id,
            text=info_txt,
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:poll_manage"),
        )


async def _notify_users_after_poll_finalized(bot: Bot, result_data: dict) -> None:
    poll_id = int(result_data.get("poll_id", 0))
    winner_uid = result_data.get("winner_uid")
    breakdown: dict[int, dict] = result_data.get("breakdown", {})
    photo_results: list[dict] = result_data.get("photo_results", [])

    for p_item in photo_results:
        owner_uid = int(p_item["owner_uid"])
        entry_id = int(p_item["entry_id"])
        file_id = str(p_item["file_id"])
        cap = p_item.get("caption")
        votes_cnt = int(p_item.get("votes", 0))
        total_v = int(p_item.get("total_votes", 0))
        like_pct = float(p_item.get("like_pct", 0.0))
        like_pts = float(p_item.get("like_pts", 0.0))
        is_winner = bool(p_item.get("is_winner", False))
        bonus_pts = float(p_item.get("bonus_pts", 0.0))

        lines = [
            f"<b>Anket #{poll_id} Bitti — Resmin (#{entry_id})</b>",
            f"• Sevilme Oranı: <b>%{like_pct}</b> ({votes_cnt}/{total_v} oy)",
            f"• Sevilme Puanı: <b>+{fmt_pts(like_pts)}</b>",
        ]
        if is_winner:
            lines.append("• Durum: <b>🏆 Anket 1.'si!</b>")
            if bonus_pts > 0:
                lines.append(f"• 1. Resim Ekstra Puanı: <b>+{fmt_pts(bonus_pts)}</b>")
        if cap:
            lines.append(f"• Not: {html.escape(str(cap))}")

        try:
            await bot.send_photo(chat_id=owner_uid, photo=file_id, caption="\n".join(lines)[:1024], parse_mode="HTML")
            await asyncio.sleep(0.1)
        except Exception:
            continue

    notified_owners = {int(p["owner_uid"]) for p in photo_results}
    for target_uid, info in breakdown.items():
        part_pts = float(info.get("participation", 0.0))
        like_pts = float(info.get("like_pts", 0.0))
        like_pct = float(info.get("like_pct", 0.0))
        bonus_pts = float(info.get("bonus", 0.0))
        surprise_pts = float(info.get("surprise", 0.0))
        total_pts = float(info.get("total", 0.0))

        if target_uid in notified_owners and part_pts <= 0:
            continue

        lines = [f"<b>Anket #{poll_id} Tamamlandı!</b>"]
        if part_pts > 0:
            lines.append(f"• Ankete katılım puanı: <b>+{fmt_pts(part_pts)}</b>")
        if surprise_pts > 0:
            lines.append(f"• Sürpriz şans bonusu: <b>+{fmt_pts(surprise_pts)}</b>")
        if target_uid not in notified_owners and (like_pts > 0 or like_pct > 0):
            lines.append(f"• Sevilme oranı (<b>%{like_pct}</b>): <b>+{fmt_pts(like_pts)}</b>")
        if bonus_pts > 0 and winner_uid == target_uid:
            lines.append(f"• <b>1. Resim Ekstra Puan:</b> <b>+{fmt_pts(bonus_pts)}</b>")
        lines.append(f"• Toplam kazanılan puan: <b>+{fmt_pts(total_pts)}</b>")

        try:
            await bot.send_message(chat_id=target_uid, text="\n".join(lines), parse_mode="HTML")
            await asyncio.sleep(0.05)
        except Exception:
            continue


def get_user_gallery_history(user_id: int, limit: int = 15) -> list[tuple]:
    safe_lim = max(1, min(30, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT g.id, g.submission_id, s.media_type, s.file_id, s.caption, s.is_vip_pool, g.sent_at
                FROM gallery_logs g
                JOIN submissions s ON s.id = g.submission_id
                WHERE g.recipient_user_id = %s AND s.status = 'approved'
                ORDER BY g.sent_at DESC, g.id DESC
                LIMIT %s;
                """,
                (user_id, safe_lim),
            )
            return cur.fetchall()


def set_user_vip(user_id: int, is_vip: bool) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (user_id, points, is_vip)
                VALUES (%s, 0, %s)
                ON CONFLICT (user_id) DO UPDATE
                SET is_vip = EXCLUDED.is_vip, updated_at = NOW();
                """,
                (user_id, is_vip),
            )


def set_user_role_flag(user_id: int, role: str, enabled: bool) -> None:
    meta = _role_meta(role)
    col = sql.Identifier(meta["flag_col"])
    reroll_col = sql.Identifier(meta["reroll_col"])
    max_rerolls = int(meta["max_rerolls"])
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    INSERT INTO users (user_id, points, {col}, {reroll_col})
                    VALUES (%s, 0, %s, %s)
                    ON CONFLICT (user_id) DO UPDATE
                    SET {col} = EXCLUDED.{col},
                        {reroll_col} = CASE
                            WHEN EXCLUDED.{col} = TRUE AND users.{reroll_col} <= 0 THEN %s
                            ELSE users.{reroll_col}
                        END,
                        updated_at = NOW();
                    """
                ).format(col=col, reroll_col=reroll_col),
                (user_id, enabled, max_rerolls, max_rerolls),
            )


def is_user_vip(user_id: int) -> bool:
    if is_super_admin(user_id):
        return True
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_vip FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


def has_role_access(user_id: int, role: str) -> bool:
    if role == "admin":
        return is_super_admin(user_id)
    if role == "vip":
        return is_user_vip(user_id)
    col = sql.Identifier(_role_meta(role)["flag_col"])
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("SELECT {col} FROM users WHERE user_id = %s;").format(col=col), (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


def create_role_application(user_id: int, role_type: str, media_type: str, file_id: str, comment_text: str | None) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO role_applications (user_id, role_type, media_type, file_id, comment_text, status)
                VALUES (%s, %s, %s, %s, %s, 'pending')
                RETURNING id;
                """,
                (user_id, role_type, media_type, file_id, comment_text),
            )
            return int(cur.fetchone()[0])


def get_pending_role_applications(limit: int = 25) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.id, a.user_id, u.username, u.full_name, a.role_type,
                       a.media_type, a.file_id, a.comment_text, a.created_at
                FROM role_applications a
                LEFT JOIN users u ON u.user_id = a.user_id
                WHERE a.status = 'pending'
                ORDER BY a.id ASC
                LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def get_role_application_by_id(app_id: int) -> tuple | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.id, a.user_id, u.username, u.full_name, a.role_type,
                       a.media_type, a.file_id, a.comment_text, a.status, a.created_at
                FROM role_applications a
                LEFT JOIN users u ON u.user_id = a.user_id
                WHERE a.id = %s;
                """,
                (app_id,),
            )
            return cur.fetchone()


def resolve_role_application(app_id: int, approve: bool) -> tuple[bool, int | None, str | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, role_type, status FROM role_applications WHERE id = %s;", (app_id,))
            row = cur.fetchone()
            if not row or row[2] != "pending":
                return False, None, None
            target_uid = int(row[0])
            role_type = str(row[1])
            new_status = "approved" if approve else "rejected"
            cur.execute("UPDATE role_applications SET status = %s, reviewed_at = NOW() WHERE id = %s;", (new_status, app_id))
    if approve and role_type in ROLE_CONFIG:
        if role_type == "vip":
            set_user_vip(target_uid, True)
        else:
            set_user_role_flag(target_uid, role_type, True)
    return True, target_uid, role_type


def get_or_init_role_rerolls(user_id: int, role: str) -> int:
    meta = _role_meta(role)
    reroll_col = sql.Identifier(meta["reroll_col"])
    max_rerolls = int(meta["max_rerolls"])
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("SELECT {reroll_col} FROM users WHERE user_id = %s;").format(reroll_col=reroll_col), (user_id,))
            row = cur.fetchone()
            if not row:
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO users (user_id, points, {reroll_col})
                        VALUES (%s, 0, %s)
                        ON CONFLICT (user_id) DO UPDATE
                        SET {reroll_col} = %s, updated_at = NOW()
                        RETURNING {reroll_col};
                        """
                    ).format(reroll_col=reroll_col),
                    (user_id, max_rerolls, max_rerolls),
                )
                return int(cur.fetchone()[0])
            left = int(row[0] or 0)
            if left <= 0:
                cur.execute(
                    sql.SQL("UPDATE users SET {reroll_col} = %s, updated_at = NOW() WHERE user_id = %s RETURNING {reroll_col};").format(reroll_col=reroll_col),
                    (max_rerolls, user_id),
                )
                return int(cur.fetchone()[0])
            return left


def consume_role_reroll(user_id: int, role: str) -> tuple[bool, int]:
    reroll_col = sql.Identifier(_role_meta(role)["reroll_col"])
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    UPDATE users
                    SET {reroll_col} = {reroll_col} - 1, updated_at = NOW()
                    WHERE user_id = %s AND {reroll_col} > 0
                    RETURNING {reroll_col};
                    """
                ).format(reroll_col=reroll_col),
                (user_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, 0
            return True, int(row[0])


def grant_role_rerolls_after_completion(user_id: int, role: str) -> int:
    meta = _role_meta(role)
    reroll_col = sql.Identifier(meta["reroll_col"])
    max_rerolls = int(meta["max_rerolls"])
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    INSERT INTO users (user_id, points, {reroll_col})
                    VALUES (%s, 0, %s)
                    ON CONFLICT (user_id) DO UPDATE
                    SET {reroll_col} = %s, updated_at = NOW()
                    RETURNING {reroll_col};
                    """
                ).format(reroll_col=reroll_col),
                (user_id, max_rerolls, max_rerolls),
            )
            return int(cur.fetchone()[0])


def get_random_role_pool_media(role: str, exclude_sub_id: int | None = None) -> tuple[int, int, str, str, str | None] | None:
    meta = _role_meta(role)
    pool_col = sql.Identifier(meta["pool_col"])
    exclusive_filters = ""
    if role == "tribute":
        exclusive_filters = " AND is_vip_pool = FALSE AND is_commentator_pool = FALSE"
    elif role == "commentator":
        exclusive_filters = " AND is_vip_pool = FALSE AND is_tribute_pool = FALSE"

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if exclude_sub_id is not None:
                cur.execute(
                    sql.SQL(
                        """
                        SELECT id, user_id, media_type, file_id, caption
                        FROM submissions
                        WHERE status = 'approved' AND {pool_col} = TRUE {excl}
                          AND media_type IN ('photo', 'video') AND id <> %s
                        ORDER BY RANDOM() LIMIT 1;
                        """
                    ).format(pool_col=pool_col, excl=sql.SQL(exclusive_filters)),
                    (exclude_sub_id,),
                )
                row = cur.fetchone()
                if row:
                    return int(row[0]), int(row[1]), str(row[2]), str(row[3]), row[4]

            cur.execute(
                sql.SQL(
                    """
                    SELECT id, user_id, media_type, file_id, caption
                    FROM submissions
                    WHERE status = 'approved' AND {pool_col} = TRUE {excl}
                      AND media_type IN ('photo', 'video')
                    ORDER BY RANDOM() LIMIT 1;
                    """
                ).format(pool_col=pool_col, excl=sql.SQL(exclusive_filters))
            )
            row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), int(row[1]), str(row[2]), str(row[3]), row[4]


def get_role_pool_source_by_id(role: str, sub_id: int) -> tuple[int, int, str, str, str | None] | None:
    pool_col = sql.Identifier(_role_meta(role)["pool_col"])
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("SELECT id, user_id, media_type, file_id, caption FROM submissions WHERE id = %s AND status = 'approved' AND {pool_col} = TRUE;").format(pool_col=pool_col),
                (sub_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), int(row[1]), str(row[2]), str(row[3]), row[4]


def record_role_delivery_log(
    pool_type: str,
    source_submission_id: int | None,
    requester_user_id: int,
    executor_user_id: int,
    executor_username: str | None,
    executor_full_name: str | None,
    delivered_media_type: str,
    delivered_file_id: str,
    delivered_caption: str | None,
) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT username, full_name FROM users WHERE user_id = %s;", (requester_user_id,))
            req_row = cur.fetchone()
            req_uname = req_row[0] if req_row else None
            req_fname = req_row[1] if req_row else None

            cur.execute(
                """
                INSERT INTO tribute_delivery_logs (
                    pool_type, source_submission_id, requester_user_id, requester_username, requester_full_name,
                    executor_user_id, executor_username, executor_full_name,
                    delivered_media_type, delivered_file_id, delivered_caption
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id;
                """,
                (
                    pool_type, source_submission_id, requester_user_id, req_uname, req_fname,
                    executor_user_id, executor_username, executor_full_name,
                    delivered_media_type, delivered_file_id, delivered_caption,
                ),
            )
            return int(cur.fetchone()[0])


def record_user_intelligence_log(target_user_id: int | None, query_input: str, raw_summary: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO user_intelligence_logs (target_user_id, query_input, raw_summary) VALUES (%s, %s, %s) RETURNING id;",
                (target_user_id, query_input, raw_summary),
            )
            return int(cur.fetchone()[0])


def get_role_delivery_logs(pool_type: str, limit: int = 20) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    l.id, l.source_submission_id, l.requester_user_id,
                    COALESCE(ru.username, l.requester_username), COALESCE(ru.full_name, l.requester_full_name),
                    l.executor_user_id,
                    COALESCE(eu.username, l.executor_username), COALESCE(eu.full_name, l.executor_full_name),
                    l.delivered_media_type, l.delivered_file_id, l.delivered_caption, l.created_at
                FROM tribute_delivery_logs l
                LEFT JOIN users ru ON ru.user_id = l.requester_user_id
                LEFT JOIN users eu ON eu.user_id = l.executor_user_id
                WHERE l.pool_type = %s
                ORDER BY l.id DESC LIMIT %s;
                """,
                (pool_type, safe_lim),
            )
            return cur.fetchall()


def assign_user_quest(user_id: int, title: str, reward_points: float = 1.0) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO users (user_id, points) VALUES (%s, 0) ON CONFLICT (user_id) DO NOTHING;", (user_id,))
            cur.execute(
                "INSERT INTO user_quests (user_id, title, reward_points, status) VALUES (%s, %s, %s, 'active') RETURNING id;",
                (user_id, title.strip(), float(reward_points)),
            )
            return int(cur.fetchone()[0])


def get_active_quests_for_user(user_id: int) -> list[tuple[int, str, float]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, title, reward_points FROM user_quests WHERE user_id = %s AND status = 'active' ORDER BY id ASC;", (user_id,))
            return [(int(r[0]), str(r[1]), float(r[2])) for r in cur.fetchall()]


def mark_quest_pending_review(quest_id: int, user_id: int) -> tuple[bool, str | None, float]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE user_quests SET status = 'review' WHERE id = %s AND user_id = %s AND status = 'active' RETURNING title, reward_points;", (quest_id, user_id))
            row = cur.fetchone()
            if not row:
                return False, None, 0.0
            return True, str(row[0]), float(row[1])


def resolve_user_quest(quest_id: int, approved: bool) -> tuple[bool, int | None, str | None, float]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, title, reward_points, status FROM user_quests WHERE id = %s;", (quest_id,))
            row = cur.fetchone()
            if not row or row[3] not in ("active", "review"):
                return False, None, None, 0.0
            q_uid, q_title, q_pts = int(row[0]), str(row[1]), float(row[2])
            if approved:
                cur.execute("UPDATE user_quests SET status = 'completed', completed_at = NOW() WHERE id = %s;", (quest_id,))
                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (q_pts, q_uid))
                return True, q_uid, q_title, q_pts
            cur.execute("UPDATE user_quests SET status = 'active' WHERE id = %s;", (quest_id,))
            return True, q_uid, q_title, 0.0


def create_vip_pending_submission(user_id: int, media_type: str, file_id: str, caption: str | None, file_unique_id: str | None = None) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (
                    user_id, media_type, file_id, file_unique_id, caption, status,
                    is_vip_pool, is_tribute_pool, is_commentator_pool
                )
                VALUES (%s, %s, %s, %s, %s, 'vip_pending', TRUE, FALSE, FALSE)
                RETURNING id;
                """,
                (user_id, media_type, file_id, file_unique_id, caption),
            )
            return int(cur.fetchone()[0])


def get_pending_vip_submissions(limit: int = 25) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.file_id, s.caption, s.file_unique_id
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.status = 'vip_pending'
                ORDER BY s.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def approve_vip_submission_with_score(submission_id: int, reward_points: int) -> tuple[bool, int | None, str | None, str | None, str | None, bool]:
    safe_pts = max(1, min(5, int(reward_points)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE submissions
                SET status = 'approved', is_vip_pool = TRUE, is_tribute_pool = FALSE, is_commentator_pool = FALSE
                WHERE id = %s AND status = 'vip_pending'
                RETURNING user_id, media_type, file_id, caption;
                """,
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None, None, None, None, False
            target_uid, m_type, f_id, cap = int(row[0]), str(row[1]), str(row[2]), row[3]
            cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (float(safe_pts), target_uid))
            cur.execute("SELECT COUNT(*) FROM submissions WHERE user_id = %s AND status = 'approved';", (target_uid,))
            app_cnt = int(cur.fetchone()[0] or 0)
            surprise_vip = (app_cnt % SURPRISE_EVERY_N_MEDIA == 0)
            if surprise_vip:
                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (SURPRISE_BONUS_POINTS, target_uid))
            return True, target_uid, m_type, f_id, cap, surprise_vip


def reject_vip_to_normal_pending(submission_id: int) -> tuple[bool, int | None, str | None, str | None, str | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE submissions
                SET status = 'pending', is_vip_pool = FALSE, is_tribute_pool = FALSE, is_commentator_pool = FALSE
                WHERE id = %s AND status = 'vip_pending'
                RETURNING user_id, media_type, file_id, caption;
                """,
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None, None, None, None
            return True, int(row[0]), str(row[1]), str(row[2]), row[3]


def mark_submission_commentator_pool(submission_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE submissions SET is_commentator_pool = TRUE, is_vip_pool = FALSE, is_tribute_pool = FALSE WHERE id = %s;", (submission_id,))


def get_pool_photos(pool_type: str, limit: int = 20) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if pool_type == "vip":
                cur.execute(
                    """
                    SELECT s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name, s.created_at
                    FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo' AND s.status = 'approved' AND s.is_vip_pool = TRUE
                      AND s.is_tribute_pool = FALSE AND s.is_commentator_pool = FALSE
                    ORDER BY s.id DESC LIMIT %s;
                    """,
                    (safe_lim,),
                )
                return cur.fetchall()
            if pool_type == "tribute":
                cur.execute(
                    """
                    SELECT s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name, s.created_at
                    FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo' AND s.status = 'approved' AND s.is_tribute_pool = TRUE
                      AND s.is_vip_pool = FALSE AND s.is_commentator_pool = FALSE
                    ORDER BY s.id DESC LIMIT %s;
                    """,
                    (safe_lim,),
                )
                return cur.fetchall()
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name,
                       COALESCE(STRING_AGG(COALESCE(cu.username, cu.full_name, mc.user_id::text) || ': ' || mc.comment_text, ' | ' ORDER BY mc.id DESC), '-')
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                LEFT JOIN media_comments mc ON mc.submission_id = s.id
                LEFT JOIN users cu ON cu.user_id = mc.user_id
                WHERE s.media_type = 'photo' AND s.is_vip_pool = FALSE AND s.is_tribute_pool = FALSE
                  AND (s.is_commentator_pool = TRUE OR mc.id IS NOT NULL)
                GROUP BY s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name
                ORDER BY s.id DESC LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def get_banned_users_page(page: int = 0, page_size: int = 8) -> tuple[list[tuple[int, str | None, str | None, float]], int]:
    offset = max(0, page) * page_size
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users WHERE is_banned = TRUE;")
            total_cnt = int(cur.fetchone()[0] or 0)
            cur.execute(
                "SELECT user_id, username, full_name, points FROM users WHERE is_banned = TRUE ORDER BY updated_at DESC, user_id ASC LIMIT %s OFFSET %s;",
                (page_size, offset),
            )
            rows = [(int(r[0]), r[1], r[2], float(r[3])) for r in cur.fetchall()]
            return rows, total_cnt


def get_random_dist_state() -> tuple[bool, int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_running, interval_minutes, target_count FROM random_broadcast_state WHERE id = 1;")
            row = cur.fetchone()
            if not row:
                return False, 15, 5
            return bool(row[0]), int(row[1]), int(row[2])


def set_random_dist_running(running: bool) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO random_broadcast_state (id, is_running, interval_minutes, target_count, updated_at) VALUES (1, %s, 15, 5, NOW()) ON CONFLICT (id) DO UPDATE SET is_running = EXCLUDED.is_running, updated_at = NOW();",
                (running,),
            )


def set_random_dist_interval(minutes: int) -> None:
    safe_min = max(1, min(1440, minutes))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE random_broadcast_state SET interval_minutes = %s, updated_at = NOW() WHERE id = 1;", (safe_min,))


def set_random_dist_count(count: int) -> None:
    safe_cnt = max(1, min(50, count))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE random_broadcast_state SET target_count = %s, updated_at = NOW() WHERE id = 1;", (safe_cnt,))


def get_photo_history_by_number(submission_id: int) -> tuple | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption, s.status, s.is_vip_pool,
                       s.user_id, ou.username, ou.full_name, s.created_at
                FROM submissions s LEFT JOIN users ou ON ou.user_id = s.user_id
                WHERE s.id = %s AND s.media_type = 'photo';
                """,
                (submission_id,),
            )
            sub_row = cur.fetchone()
            if not sub_row:
                return None
            cur.execute(
                """
                SELECT g.recipient_user_id, ru.username, ru.full_name, g.sent_at
                FROM gallery_logs g LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                WHERE g.submission_id = %s ORDER BY g.sent_at DESC, g.id DESC;
                """,
                (submission_id,),
            )
            return sub_row, cur.fetchall()


def get_unique_added_photos(limit: int) -> list[tuple]:
    safe_lim = max(1, min(100, limit))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption, s.status, s.is_vip_pool,
                       s.user_id, u.username, u.full_name, s.created_at
                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.media_type = 'photo' AND s.status <> 'deleted'
                ORDER BY s.id DESC LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def get_removed_pool_photos(limit: int = 20, today_only: bool = False) -> list[dict]:
    # 1. Günlük galeri geçmişinde en fazla 100
    # 2. Toplu hediye edilen resimler 1 tane olarak gözüksün ve "Toplu atıldı" yazsın
    safe_lim = max(1, min(100, int(limit)))
    today_filter = (
        " AND g.sent_at >= DATE_TRUNC('day', NOW() AT TIME ZONE 'Europe/Istanbul') AT TIME ZONE 'Europe/Istanbul'"
        if today_only
        else ""
    )
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    s.id, s.media_type, s.file_id, s.caption, s.is_vip_pool,
                    g.recipient_user_id, ru.username, ru.full_name, g.sent_at, g.id,
                    EXISTS(SELECT 1 FROM gift_logs gl WHERE gl.submission_id = s.id) AS is_gifted
                FROM gallery_logs g
                JOIN submissions s ON s.id = g.submission_id
                LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                WHERE s.status = 'approved' AND s.media_type IN ('photo', 'video') {today_filter}
                ORDER BY g.sent_at DESC, g.id DESC
                LIMIT %s;
                """,
                (safe_lim * 3,),
            )
            raw_rows = cur.fetchall()

    grouped: list[dict] = []
    seen_gift_subs: set[int] = set()
    for sub_id, m_type, file_id, caption, is_vip, rec_uid, rec_user, rec_name, sent_time, log_id, is_gifted in raw_rows:
        sid = int(sub_id)
        if bool(is_gifted):
            if sid in seen_gift_subs:
                continue
            seen_gift_subs.add(sid)
            grouped.append(
                {
                    "submission_id": sid,
                    "media_type": str(m_type),
                    "file_id": str(file_id),
                    "caption": caption,
                    "is_vip": bool(is_vip),
                    "recipient_uid": int(rec_uid) if rec_uid else None,
                    "recipient_user": rec_user,
                    "recipient_name": rec_name,
                    "sent_time": sent_time,
                    "log_id": int(log_id),
                    "is_gifted": True,
                }
            )
        else:
            grouped.append(
                {
                    "submission_id": sid,
                    "media_type": str(m_type),
                    "file_id": str(file_id),
                    "caption": caption,
                    "is_vip": bool(is_vip),
                    "recipient_uid": int(rec_uid) if rec_uid else None,
                    "recipient_user": rec_user,
                    "recipient_name": rec_name,
                    "sent_time": sent_time,
                    "log_id": int(log_id),
                    "is_gifted": False,
                }
            )
        if len(grouped) >= safe_lim:
            break
    return grouped


def get_gift_batch_head_and_tail(per_side: int = 3) -> list[tuple[int, str, str | None, str]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, file_id, caption FROM submissions WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = FALSE AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE ORDER BY id ASC LIMIT 25;"
            )
            head_rows = cur.fetchall()
            cur.execute(
                "SELECT id, file_id, caption FROM submissions WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = FALSE AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE ORDER BY id DESC LIMIT 25;"
            )
            tail_rows = cur.fetchall()

    chosen: list[tuple[int, str, str | None, str]] = []
    seen_ids: set[int] = set()
    rng.shuffle(head_rows)
    for r in head_rows:
        sid = int(r[0])
        if sid not in seen_ids:
            seen_ids.add(sid)
            chosen.append((sid, str(r[1]), r[2], "Galerinin Basi"))
            if len(chosen) >= per_side:
                break
    rng.shuffle(tail_rows)
    tail_added = 0
    for r in tail_rows:
        sid = int(r[0])
        if sid not in seen_ids:
            seen_ids.add(sid)
            chosen.append((sid, str(r[1]), r[2], "Galerinin Sonu"))
            tail_added += 1
            if tail_added >= per_side:
                break
    return chosen


def get_random_vip_photo(recipient_user_id: int) -> tuple[int, str, str | None] | None:
    """VIP medyada tekrarları azaltır; geçmişi silmeden en eski gösterileni döndürür."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH pool AS (
                    SELECT DISTINCT ON (COALESCE(NULLIF(s.file_unique_id, ''), s.file_id))
                           s.id, s.file_id, s.caption
                    FROM submissions s
                    WHERE s.media_type = 'photo' AND s.status = 'approved'
                      AND s.is_vip_pool = TRUE AND s.is_tribute_pool = FALSE AND s.is_commentator_pool = FALSE
                    ORDER BY COALESCE(NULLIF(s.file_unique_id, ''), s.file_id), s.id
                )
                SELECT p.id, p.file_id, p.caption FROM pool p
                WHERE NOT EXISTS (SELECT 1 FROM gallery_logs g WHERE g.recipient_user_id = %s AND g.submission_id = p.id)
                ORDER BY RANDOM() LIMIT 1;
                """, (int(recipient_user_id),)
            )
            row = cur.fetchone()
            if not row:
                cur.execute(
                    """
                    WITH pool AS (
                        SELECT DISTINCT ON (COALESCE(NULLIF(s.file_unique_id, ''), s.file_id))
                               s.id, s.file_id, s.caption
                        FROM submissions s
                        WHERE s.media_type = 'photo' AND s.status = 'approved'
                          AND s.is_vip_pool = TRUE AND s.is_tribute_pool = FALSE AND s.is_commentator_pool = FALSE
                        ORDER BY COALESCE(NULLIF(s.file_unique_id, ''), s.file_id), s.id
                    )
                    SELECT p.id, p.file_id, p.caption FROM pool p
                    LEFT JOIN LATERAL (SELECT MAX(g.sent_at) AS last_sent FROM gallery_logs g
                                       WHERE g.recipient_user_id = %s AND g.submission_id = p.id) h ON TRUE
                    ORDER BY h.last_sent ASC NULLS FIRST, RANDOM() LIMIT 1;
                    """, (int(recipient_user_id),)
                )
                row = cur.fetchone()
            return (int(row[0]), str(row[1]), row[2]) if row else None


def get_random_standard_media(recipient_user_id: int, media_type: str) -> tuple[int, str, str | None] | None:
    """Adminin kullanıcıya atadığı medyaları önce dağıtır; bu liste bitince
    normal standart havuzdan devam eder. Her iki aşamada da kullanıcı geçmişi korunur.
    Aynı Telegram medyasının mükerrer kayıtları file_unique_id ile tekilleştirilir.
    """
    uid = int(recipient_user_id)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            # 1) Önce adminin bu kullanıcıya özel olarak seçtiği, henüz gösterilmemiş
            # medyalar. Bunlar normal havuzdan çıkarılmaz; sadece öncelik kazanır.
            cur.execute(
                """
                WITH priority_pool AS (
                    SELECT DISTINCT ON (COALESCE(NULLIF(s.file_unique_id, ''), s.file_id))
                           s.id, s.file_id, s.caption, up.assigned_at
                    FROM user_personal_media up
                    JOIN submissions s ON s.id = up.submission_id
                    WHERE up.user_id = %s AND s.media_type = %s
                      AND s.status = 'approved'
                      AND s.is_vip_pool = FALSE AND s.is_tribute_pool = FALSE
                      AND s.is_commentator_pool = FALSE
                    ORDER BY COALESCE(NULLIF(s.file_unique_id, ''), s.file_id), up.assigned_at, s.id
                )
                SELECT p.id, p.file_id, p.caption
                FROM priority_pool p
                WHERE NOT EXISTS (
                    SELECT 1 FROM gallery_logs g
                    WHERE g.recipient_user_id = %s AND g.submission_id = p.id
                )
                ORDER BY p.assigned_at ASC, RANDOM()
                LIMIT 1;
                """,
                (uid, media_type, uid),
            )
            row = cur.fetchone()
            if row:
                return (int(row[0]), str(row[1]), row[2])

            # 2) Özel liste bitmişse (veya bu tür için özel medya atanmamışsa),
            # tüm normal standart havuzdan devam et. Özel medyalar da normal havuzun
            # parçası olarak kalır; daha önce gönderildikleri için ilk turda elenir.
            cur.execute(
                """
                WITH standard_pool AS (
                    SELECT DISTINCT ON (COALESCE(NULLIF(s.file_unique_id, ''), s.file_id))
                           s.id, s.file_id, s.caption
                    FROM submissions s
                    WHERE s.media_type = %s AND s.status = 'approved'
                      AND s.is_vip_pool = FALSE AND s.is_tribute_pool = FALSE
                      AND s.is_commentator_pool = FALSE
                    ORDER BY COALESCE(NULLIF(s.file_unique_id, ''), s.file_id), s.id
                )
                SELECT p.id, p.file_id, p.caption
                FROM standard_pool p
                WHERE NOT EXISTS (
                    SELECT 1 FROM gallery_logs g
                    WHERE g.recipient_user_id = %s AND g.submission_id = p.id
                )
                ORDER BY RANDOM()
                LIMIT 1;
                """,
                (media_type, uid),
            )
            row = cur.fetchone()
            if row:
                return (int(row[0]), str(row[1]), row[2])

            # 3) Kullanıcı tüm normal havuzu gördüyse geçmişi silmeden,
            # en uzun süredir gösterilmeyen medyayı yeniden ver.
            cur.execute(
                """
                WITH standard_pool AS (
                    SELECT DISTINCT ON (COALESCE(NULLIF(s.file_unique_id, ''), s.file_id))
                           s.id, s.file_id, s.caption
                    FROM submissions s
                    WHERE s.media_type = %s AND s.status = 'approved'
                      AND s.is_vip_pool = FALSE AND s.is_tribute_pool = FALSE
                      AND s.is_commentator_pool = FALSE
                    ORDER BY COALESCE(NULLIF(s.file_unique_id, ''), s.file_id), s.id
                )
                SELECT p.id, p.file_id, p.caption
                FROM standard_pool p
                LEFT JOIN LATERAL (
                    SELECT MAX(g.sent_at) AS last_sent
                    FROM gallery_logs g
                    WHERE g.recipient_user_id = %s AND g.submission_id = p.id
                ) h ON TRUE
                ORDER BY h.last_sent ASC NULLS FIRST, RANDOM()
                LIMIT 1;
                """,
                (media_type, uid),
            )
            row = cur.fetchone()
            return (int(row[0]), str(row[1]), row[2]) if row else None


def set_user_personal_media_pool(user_id: int, submission_ids: list[int]) -> tuple[bool, str, int]:
    """Adminin seçtiği medyaları kullanıcı için öncelikli sıraya koyar; normal havuz korunur."""
    clean_ids = list(dict.fromkeys(int(x) for x in submission_ids if int(x) > 0))
    if not clean_ids or len(clean_ids) > 100:
        return False, "1 ile 100 arasında geçerli medya numarası girilmelidir.", 0
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM users WHERE user_id = %s;", (int(user_id),))
            if not cur.fetchone():
                return False, "Kullanıcı bulunamadı.", 0
            cur.execute(
                """SELECT id FROM submissions WHERE id = ANY(%s) AND status = 'approved'
                   AND media_type IN ('photo','video') AND is_vip_pool = FALSE
                   AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE;""", (clean_ids,)
            )
            valid = {int(r[0]) for r in cur.fetchall()}
            if len(valid) != len(clean_ids):
                return False, "Bazı medya numaraları bulunamadı, onaylı değil veya standart havuzda değil.", len(valid)
            cur.execute("DELETE FROM user_personal_media WHERE user_id = %s;", (int(user_id),))
            cur.executemany(
                "INSERT INTO user_personal_media (user_id, submission_id) VALUES (%s, %s) ON CONFLICT DO NOTHING;",
                [(int(user_id), sid) for sid in clean_ids]
            )
            return True, "Kişiye özel medya havuzu kaydedildi.", len(clean_ids)


def clear_user_personal_media_pool(user_id: int) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM user_personal_media WHERE user_id = %s;", (int(user_id),))
            return int(cur.rowcount or 0)


def get_approved_standard_media_count(media_type: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM submissions WHERE media_type = %s AND status = 'approved' AND is_vip_pool = FALSE AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE;",
                (media_type,),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def get_approved_vip_photo_count() -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM submissions WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = TRUE AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE;"
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def increment_game_plays(user_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET daily_plays = daily_plays + 1, weekly_plays = weekly_plays + 1, updated_at = NOW() WHERE user_id = %s;", (user_id,))
            cur.execute("INSERT INTO user_daily_activity (user_id, activity_type) VALUES (%s, 'game');", (int(user_id),))


def get_quest_stats(user_id: int) -> tuple[int, int, int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT daily_plays, weekly_plays FROM users WHERE user_id = %s;", (user_id,))
            u_row = cur.fetchone() or (0, 0)
            cur.execute("SELECT COUNT(*) FROM submissions WHERE user_id = %s AND status = 'approved' AND created_at >= NOW() - INTERVAL '7 days';", (user_id,))
            s_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM poll_votes WHERE user_id = %s;", (user_id,))
            v_row = cur.fetchone() or (0,)
            return int(u_row[0] or 0), int(u_row[1] or 0), int(s_row[0] or 0), int(v_row[0] or 0)


def create_game_submission(user_id: int, media_type: str, file_id: str, caption: str | None) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO game_submissions (user_id, game_type, media_type, file_id, caption, verdict) VALUES (%s, 'arouse', %s, %s, %s, NULL) RETURNING id;",
                (user_id, media_type, file_id, caption),
            )
            return int(cur.fetchone()[0])


def get_pending_arouse_submissions(limit: int = 20) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT gs.id, gs.user_id, u.username, u.full_name, gs.media_type, gs.file_id, gs.caption, gs.created_at
                FROM game_submissions gs LEFT JOIN users u ON u.user_id = gs.user_id
                WHERE gs.game_type = 'arouse' AND gs.verdict IS NULL ORDER BY gs.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def claim_game_submission_verdict(game_sub_id: int, verdict: str) -> tuple[bool, int | None, str | None, str | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE game_submissions SET verdict = %s WHERE id = %s AND verdict IS NULL RETURNING user_id, media_type, file_id;", (verdict, game_sub_id))
            row = cur.fetchone()
            if not row:
                return False, None, None, None
            return True, int(row[0]), str(row[1]), str(row[2])


def get_approved_media_by_number(number: int) -> tuple[int, str, str, str | None] | None:
    if number < 1:
        return None
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, media_type, file_id, caption FROM submissions WHERE status = 'approved' AND is_vip_pool = FALSE AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE AND media_type IN ('photo', 'video') ORDER BY id ASC;"
            )
            rows = cur.fetchall()
            if not rows:
                return None
            r = rows[(number - 1) % len(rows)]
            return int(r[0]), str(r[1]), str(r[2]), r[3]


def create_media_comment(submission_id: int, user_id: int, comment_text: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO media_comments (submission_id, user_id, comment_text, is_liked) VALUES (%s, %s, %s, FALSE) RETURNING id;", (submission_id, user_id, comment_text))
            return int(cur.fetchone()[0])


def create_support_ticket(user_id: int, message_text: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO support_tickets (user_id, message_text, status) VALUES (%s, %s, 'open') RETURNING id;", (user_id, message_text))
            return int(cur.fetchone()[0])


def get_open_support_tickets(limit: int = 20) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id, t.user_id, u.username, u.full_name, t.message_text, t.created_at
                FROM support_tickets t LEFT JOIN users u ON u.user_id = t.user_id
                WHERE t.status = 'open' ORDER BY t.id ASC LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def close_support_ticket(ticket_id: int) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE support_tickets SET status = 'closed', closed_at = NOW() WHERE id = %s AND status = 'open' RETURNING user_id;", (ticket_id,))
            row = cur.fetchone()
            return (True, int(row[0])) if row else (False, None)


def get_target_channel_id() -> int | None:
    val = get_setting("channel_id")
    return _parse_channel_id(val) if val is not None else _parse_channel_id(DEFAULT_CHANNEL_ID_RAW)


def get_gallery_goal() -> int:
    val = get_setting("gallery_goal")
    return int(val) if val and val.isdigit() and int(val) > 0 else DEFAULT_GALLERY_GOAL


def set_gallery_goal(goal: int) -> None:
    set_setting("gallery_goal", str(goal))


def upsert_user(user_id: int, username: str | None, full_name: str | None) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (user_id, username, full_name, points)
                VALUES (%s, %s, %s, 0)
                ON CONFLICT (user_id) DO UPDATE
                SET username = EXCLUDED.username, full_name = EXCLUDED.full_name, updated_at = NOW();
                """,
                (user_id, username, full_name),
            )


def get_recent_users(limit: int = 8) -> list[tuple[int, str | None, str | None, float, bool, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, username, full_name, points, is_banned, is_vip FROM users ORDER BY updated_at DESC, user_id DESC LIMIT %s;", (limit,))
            return [(int(r[0]), r[1], r[2], float(r[3]), bool(r[4]), bool(r[5])) for r in cur.fetchall()]


def get_user_summary(user_id: int) -> tuple[int, str | None, str | None, float, bool, int, bool, bool, bool, int, int, float] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, full_name, points, is_banned, streak_count,
                       is_vip, is_tribute, is_commentator, tribute_rerolls_left, commentator_rerolls_left,
                       cash_balance_try
                FROM users WHERE user_id = %s;
                """,
                (user_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return (
                int(row[0]), row[1], row[2], float(row[3]), bool(row[4]), int(row[5] or 0),
                bool(row[6]), bool(row[7]), bool(row[8]), int(row[9] or 0), int(row[10] or 0), float(row[11] or 0.0),
            )


def resolve_user_by_query(query: str) -> tuple[int, str | None, str | None] | None:
    cleaned = query.strip()
    if not cleaned:
        return None
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if cleaned.lstrip("-").isdigit():
                uid_val = int(cleaned)
                cur.execute("SELECT user_id, username, full_name FROM users WHERE user_id = %s;", (uid_val,))
                row = cur.fetchone()
                return (int(row[0]), row[1], row[2]) if row else (uid_val, None, None)
            uname = cleaned.lstrip("@").lower()
            cur.execute("SELECT user_id, username, full_name FROM users WHERE LOWER(username) = %s LIMIT 1;", (uname,))
            row = cur.fetchone()
            return (int(row[0]), row[1], row[2]) if row else None


def get_user_db_details(user_id: int) -> dict | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, full_name, points, is_banned, is_vip, is_tribute, is_commentator,
                       tribute_rerolls_left, commentator_rerolls_left, streak_count, daily_plays, weekly_plays,
                       last_share_at, last_daily_at, updated_at, cash_balance_try
                FROM users WHERE user_id = %s;
                """,
                (user_id,),
            )
            u_row = cur.fetchone()
            cur.execute(
                """
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE status = 'approved'),
                       COUNT(*) FILTER (WHERE status IN ('pending', 'vip_pending')),
                       COUNT(*) FILTER (WHERE status = 'rejected'),
                       COUNT(*) FILTER (WHERE media_type = 'photo'),
                       COUNT(*) FILTER (WHERE media_type = 'video'),
                       COUNT(*) FILTER (WHERE is_vip_pool = TRUE),
                       COUNT(*) FILTER (WHERE is_tribute_pool = TRUE),
                       COUNT(*) FILTER (WHERE is_commentator_pool = TRUE)
                FROM submissions WHERE user_id = %s;
                """,
                (user_id,),
            )
            s_row = cur.fetchone() or (0, 0, 0, 0, 0, 0, 0, 0, 0)
            cur.execute("SELECT COUNT(*) FROM media_comments WHERE user_id = %s;", (user_id,))
            c_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM support_tickets WHERE user_id = %s;", (user_id,))
            t_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM delete_requests WHERE requester_user_id = %s;", (user_id,))
            d_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM gallery_logs WHERE recipient_user_id = %s;", (user_id,))
            g_row = cur.fetchone() or (0,)

    if not u_row and int(s_row[0]) == 0 and int(c_row[0]) == 0 and int(t_row[0]) == 0:
        return None
    return {
        "user": u_row,
        "sub_total": int(s_row[0]), "sub_approved": int(s_row[1]), "sub_pending": int(s_row[2]), "sub_rejected": int(s_row[3]),
        "sub_photo": int(s_row[4]), "sub_video": int(s_row[5]), "sub_vip": int(s_row[6]), "sub_tribute": int(s_row[7]), "sub_commentator": int(s_row[8]),
        "comments_count": int(c_row[0]), "tickets_count": int(t_row[0]), "delete_reqs_count": int(d_row[0]), "gallery_received_count": int(g_row[0]),
    }


def is_user_banned(user_id: int) -> bool:
    if is_super_admin(user_id):
        return False
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_banned FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


def set_user_ban(user_id: int, banned: bool) -> None:
    if is_super_admin(user_id):
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO users (user_id, points, is_banned) VALUES (%s, 0, %s) ON CONFLICT (user_id) DO UPDATE SET is_banned = EXCLUDED.is_banned, updated_at = NOW();", (user_id, banned))


def get_user_points(user_id: int) -> float:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT points FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return float(row[0]) if row else 0.0


def spend_points_atomic(user_id: int, cost: float) -> tuple[bool, float]:
    if cost <= 0:
        return True, get_user_points(user_id)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET points = points - %s, updated_at = NOW() WHERE user_id = %s AND points >= %s RETURNING points;", (cost, user_id, cost))
            updated = cur.fetchone()
            if updated:
                return True, float(updated[0])
            cur.execute("SELECT points FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return False, float(row[0]) if row else 0.0


def adjust_user_points(user_id: int, delta: float) -> float:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, points) VALUES (%s, %s) ON CONFLICT (user_id) DO UPDATE SET points = GREATEST(0.0, users.points + %s), updated_at = NOW() RETURNING points;",
                (user_id, max(0.0, delta), delta),
            )
            row = cur.fetchone()
            return float(row[0]) if row else 0.0


def reset_all_points() -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET points = 0, streak_count = 0, updated_at = NOW();")
            return cur.rowcount


def get_shop_products(active_only: bool = True) -> list[tuple[str, str, str, float, str, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if active_only:
                cur.execute("SELECT code, title, description, price_points, product_type, is_active FROM shop_products WHERE is_active = TRUE ORDER BY price_points, code;")
            else:
                cur.execute("SELECT code, title, description, price_points, product_type, is_active FROM shop_products ORDER BY price_points, code;")
            return [(str(r[0]), str(r[1]), str(r[2]), float(r[3]), str(r[4]), bool(r[5])) for r in cur.fetchall()]


def set_shop_product_price(code: str, price_points: float) -> bool:
    safe_price = float(price_points)
    if safe_price < 0 or safe_price > 1_000_000:
        return False
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE shop_products SET price_points = %s, updated_at = NOW() WHERE code = %s;", (safe_price, code))
            return cur.rowcount > 0


def purchase_shop_product(user_id: int, code: str) -> tuple[bool, str, float]:
    """Ürün, bakiye ve satın alma kaydını tek transaction içinde işler."""
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT title, description, price_points, product_type FROM shop_products WHERE code = %s AND is_active = TRUE FOR UPDATE;", (code,))
                product = cur.fetchone()
                if not product:
                    return False, "Bu ürün şu anda satışta değil.", 0.0
                title, _description, price, product_type = str(product[0]), str(product[1]), float(product[2]), str(product[3])
                cur.execute("SELECT points, is_vip, tribute_rerolls_left, commentator_rerolls_left FROM users WHERE user_id = %s FOR UPDATE;", (int(user_id),))
                user_row = cur.fetchone()
                if not user_row:
                    return False, "Önce botu başlatmalısın.", 0.0
                balance = float(user_row[0] or 0)
                if product_type == "vip" and bool(user_row[1]):
                    return False, "Zaten VIP üyeliğin bulunuyor.", balance
                if product_type == "tribute_reroll" and int(user_row[2] or 0) >= 10:
                    return False, "Tribute yeniden seçim hakkın zaten en yüksek seviyede.", balance
                if product_type == "commentator_reroll" and int(user_row[3] or 0) >= 10:
                    return False, "Yorumcu yeniden seçim hakkın zaten en yüksek seviyede.", balance
                if balance < price:
                    return False, f"Yetersiz puan. Gerekli: {fmt_pts(price)}p | Mevcut: {fmt_pts(balance)}p", balance
                cur.execute("UPDATE users SET points = points - %s, updated_at = NOW() WHERE user_id = %s RETURNING points;", (price, int(user_id)))
                new_balance = float(cur.fetchone()[0])
                if product_type == "vip":
                    cur.execute("UPDATE users SET is_vip = TRUE, updated_at = NOW() WHERE user_id = %s;", (int(user_id),))
                elif product_type == "tribute_reroll":
                    cur.execute("UPDATE users SET tribute_rerolls_left = LEAST(10, tribute_rerolls_left + 1), updated_at = NOW() WHERE user_id = %s;", (int(user_id),))
                elif product_type == "commentator_reroll":
                    cur.execute("UPDATE users SET commentator_rerolls_left = LEAST(10, commentator_rerolls_left + 1), updated_at = NOW() WHERE user_id = %s;", (int(user_id),))
                else:
                    cur.execute("UPDATE users SET points = points + %s WHERE user_id = %s;", (price, int(user_id)))
                    return False, "Ürün türü tanımlı değil; puan iade edildi.", balance
                cur.execute("INSERT INTO shop_purchases (user_id, product_code, product_title, price_points) VALUES (%s, %s, %s, %s);", (int(user_id), code, title, price))
                return True, f"{title} satın alındı.", new_balance


def get_shop_purchase_history(user_id: int, limit: int = 10) -> list[tuple[str, float, datetime]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT product_title, price_points, created_at FROM shop_purchases WHERE user_id = %s ORDER BY created_at DESC LIMIT %s;", (int(user_id), max(1, min(30, int(limit)))))
            return [(str(r[0]), float(r[1]), r[2]) for r in cur.fetchall()]


def backup_storage_ready() -> bool:
    return bool(BACKUP_S3_BUCKET and BACKUP_S3_ACCESS_KEY and BACKUP_S3_SECRET_KEY)


def _backup_s3_client():
    if not backup_storage_ready():
        raise RuntimeError("Yedek depolama ayarlanmamış. Render ortam değişkenlerini tanımla.")
    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError("boto3 kurulu değil; requirements dosyasını güncelle.") from exc
    return boto3.client(
        "s3",
        endpoint_url=BACKUP_S3_ENDPOINT,
        aws_access_key_id=BACKUP_S3_ACCESS_KEY,
        aws_secret_access_key=BACKUP_S3_SECRET_KEY,
        region_name=BACKUP_S3_REGION,
    )


def _record_backup_log(object_key: str, status: str, size_bytes: int = 0, details: str | None = None) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO database_backup_logs (object_key, status, size_bytes, details) VALUES (%s, %s, %s, %s);",
                (object_key, status, int(size_bytes), (details or "")[:1000] or None),
            )


def _prune_backup_objects(s3_client, preserve_keys: set[str] | None = None) -> int:
    """Son 7 yedeği ve son 4 haftanın haftalık temsilcisini tutar."""
    from datetime import date
    bucket = BACKUP_S3_BUCKET
    paginator = s3_client.get_paginator("list_objects_v2")
    objects = []
    for page in paginator.paginate(Bucket=bucket, Prefix="bot-backups/"):
        objects.extend(page.get("Contents", []))
    objects.sort(key=lambda x: x.get("LastModified"), reverse=True)
    if not objects:
        return 0
    keep = set(x["Key"] for x in objects[:7])
    weekly = {}
    for item in objects:
        stamp = item.get("LastModified")
        if not stamp:
            continue
        iso = stamp.date().isocalendar()
        week_key = (iso.year, iso.week)
        if week_key not in weekly:
            weekly[week_key] = item["Key"]
        if len(weekly) >= 4:
            break
    keep.update(weekly.values())
    keep.update(preserve_keys or set())
    removed = 0
    for item in objects:
        key = item.get("Key")
        if key and key not in keep:
            s3_client.delete_object(Bucket=bucket, Key=key)
            removed += 1
    return removed


def create_database_backup(preserve_keys: set[str] | None = None) -> tuple[bool, str, int]:
    """pg_dump ile tutarlı veritabanı yedeği alıp S3 uyumlu depoya yükler."""
    if not backup_storage_ready():
        return False, "Yedekleme kapalı: BACKUP_S3_BUCKET / ACCESS_KEY / SECRET_KEY ayarlanmalı.", 0
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    object_key = f"bot-backups/bot_{stamp}.dump"
    s3 = _backup_s3_client()
    try:
        with tempfile.TemporaryDirectory(prefix="bot-backup-") as tmpdir:
            dump_path = os.path.join(tmpdir, f"bot_{stamp}.dump")
            subprocess.run(
                ["pg_dump", "--format=custom", "--no-owner", "--no-privileges", "--file", dump_path, DATABASE_URL],
                check=True, capture_output=True, text=True, timeout=1800,
            )
            size_bytes = os.path.getsize(dump_path)
            subprocess.run(["pg_restore", "--list", dump_path], check=True, capture_output=True, text=True, timeout=120)
            s3.upload_file(
                dump_path, BACKUP_S3_BUCKET, object_key,
                ExtraArgs={"ServerSideEncryption": "AES256"},
            )
            remote_meta = s3.head_object(Bucket=BACKUP_S3_BUCKET, Key=object_key)
            if int(remote_meta.get("ContentLength", -1)) != size_bytes:
                raise RuntimeError("Yedek doğrulaması başarısız: yüklenen dosya boyutu eşleşmiyor.")
        pruned = _prune_backup_objects(s3, preserve_keys=preserve_keys)
        _record_backup_log(object_key, "success", size_bytes, f"retention_removed={pruned}")
        return True, f"Yedek başarıyla alındı: {object_key} ({size_bytes:,} bayt).", size_bytes
    except FileNotFoundError:
        msg = "pg_dump bulunamadı. Render ortamında PostgreSQL client kurulmalı."
    except subprocess.CalledProcessError as exc:
        msg = f"pg_dump hatası: {(exc.stderr or str(exc))[-700:]}"
    except Exception as exc:
        msg = f"Yedekleme hatası: {exc}"
    with suppress(Exception):
        _record_backup_log(object_key, "failed", 0, msg)
    return False, msg, 0


def list_database_backups(limit: int = 10) -> list[tuple[str, datetime | None, int]]:
    if not backup_storage_ready():
        return []
    s3 = _backup_s3_client()
    paginator = s3.get_paginator("list_objects_v2")
    objects = []
    for page in paginator.paginate(Bucket=BACKUP_S3_BUCKET, Prefix="bot-backups/"):
        objects.extend(page.get("Contents", []))
    objects.sort(key=lambda x: x.get("LastModified"), reverse=True)
    return [(str(x["Key"]), x.get("LastModified"), int(x.get("Size", 0))) for x in objects[:max(1, min(20, int(limit)))]]


def restore_database_backup(object_key: str) -> tuple[bool, str]:
    """Yalnızca adminin iki aşamalı onayından sonra çalıştırılır."""
    if not backup_storage_ready():
        return False, "Yedek depolama ayarlanmamış."
    if not object_key.startswith("bot-backups/bot_") or not object_key.endswith(".dump"):
        return False, "Geçersiz yedek anahtarı."
    # Geri yüklemeden önce mevcut DB'nin yedeği alınır.
    ok, backup_msg, _size = create_database_backup(preserve_keys={object_key})
    if not ok:
        return False, f"Geri yükleme durduruldu; mevcut veritabanı yedeği alınamadı. {backup_msg}"
    s3 = _backup_s3_client()
    try:
        restore_size = 0
        with tempfile.TemporaryDirectory(prefix="bot-restore-") as tmpdir:
            dump_path = os.path.join(tmpdir, "restore.dump")
            s3.download_file(BACKUP_S3_BUCKET, object_key, dump_path)
            restore_size = os.path.getsize(dump_path)
            subprocess.run(
                ["pg_restore", "--clean", "--if-exists", "--no-owner", "--no-privileges", "--dbname", DATABASE_URL, dump_path],
                check=True, capture_output=True, text=True, timeout=3600,
            )
        close_db_pool()
        init_pool()
        with suppress(Exception):
            _record_backup_log(object_key, "restored", restore_size, "restore completed")
        return True, f"{object_key} yedeği geri yüklendi."
    except FileNotFoundError:
        return False, "pg_restore bulunamadı. Render ortamında PostgreSQL client kurulmalı."
    except subprocess.CalledProcessError as exc:
        return False, f"Geri yükleme hatası: {(exc.stderr or str(exc))[-700:]}"
    except Exception as exc:
        return False, f"Geri yükleme hatası: {exc}"


async def backup_worker() -> None:
    """Türkiye saatine göre her gün 04:00'te otomatik yedek alır."""
    while True:
        now_local = datetime.now(timezone(timedelta(hours=3)))
        next_run = now_local.replace(hour=4, minute=0, second=0, microsecond=0)
        if next_run <= now_local:
            next_run += timedelta(days=1)
        await asyncio.sleep(max(30, (next_run - now_local).total_seconds()))
        if backup_storage_ready():
            try:
                ok, msg, _size = await run_db(create_database_backup)
                logger.info("Otomatik DB yedeği (%s): %s", "başarılı" if ok else "başarısız", msg)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Otomatik yedekleme hatası: %s", exc)


DAILY_TASKS = {
    "upload_one": {"title": "Bugün 1 medya gönder", "goal": 1, "reward": 1.5, "type": "upload"},
    "play_three": {"title": "Bugün 3 oyun oyna", "goal": 3, "reward": 2.0, "type": "game"},
    "share_once": {"title": "Bugün paylaşım ödülünü al", "goal": 1, "reward": 1.5, "type": "share"},
}


def get_daily_task_status(user_id: int) -> list[tuple[str, str, int, int, float, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT activity_type, COUNT(*)
                FROM user_daily_activity
                WHERE user_id = %s AND (created_at AT TIME ZONE 'Europe/Istanbul')::date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date
                GROUP BY activity_type;
                """,
                (int(user_id),),
            )
            counts = {str(r[0]): int(r[1]) for r in cur.fetchall()}
            cur.execute(
                "SELECT last_share_at FROM users WHERE user_id = %s;",
                (int(user_id),),
            )
            row = cur.fetchone()
            last_share = row[0] if row else None
            share_local = last_share.astimezone(timezone(timedelta(hours=3))) if last_share and last_share.tzinfo else last_share
            share_done = bool(share_local and share_local.date() == datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=3))).date())
            cur.execute(
                "SELECT task_code FROM user_daily_task_claims WHERE user_id = %s AND task_date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date;",
                (int(user_id),),
            )
            claimed = {str(r[0]) for r in cur.fetchall()}
    result = []
    for code, task in DAILY_TASKS.items():
        progress = 1 if (code == "share_once" and share_done) else counts.get(task["type"], 0)
        progress = min(int(task["goal"]), int(progress))
        result.append((code, str(task["title"]), progress, int(task["goal"]), float(task["reward"]), code in claimed))
    return result


def claim_daily_task(user_id: int, task_code: str) -> tuple[bool, str, float]:
    task = DAILY_TASKS.get(task_code)
    if not task:
        return False, "Görev bulunamadı.", 0.0
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT points, last_share_at FROM users WHERE user_id = %s FOR UPDATE;", (int(user_id),))
                user_row = cur.fetchone()
                if not user_row:
                    return False, "Kullanıcı kaydı bulunamadı.", 0.0
                if task_code == "share_once":
                    last_share = user_row[1]
                    share_local = last_share.astimezone(timezone(timedelta(hours=3))) if last_share and last_share.tzinfo else last_share
                    progress = int(bool(share_local and share_local.date() == datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=3))).date()))
                else:
                    cur.execute(
                        "SELECT COUNT(*) FROM user_daily_activity WHERE user_id = %s AND activity_type = %s AND (created_at AT TIME ZONE 'Europe/Istanbul')::date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date;",
                        (int(user_id), str(task["type"])),
                    )
                    progress = int(cur.fetchone()[0] or 0)
                if progress < int(task["goal"]):
                    return False, f"Görev henüz tamamlanmadı ({min(progress, int(task['goal']))}/{task['goal']}).", float(user_row[0] or 0)
                cur.execute(
                    "INSERT INTO user_daily_task_claims (user_id, task_date, task_code, reward_points) VALUES (%s, (NOW() AT TIME ZONE 'Europe/Istanbul')::date, %s, %s) ON CONFLICT DO NOTHING RETURNING task_code;",
                    (int(user_id), task_code, float(task["reward"])),
                )
                if not cur.fetchone():
                    return False, "Bu görevin ödülünü bugün zaten aldın.", float(user_row[0] or 0)
                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s RETURNING points;", (float(task["reward"]), int(user_id)))
                balance = float(cur.fetchone()[0])
                return True, f"{task['title']} görevi tamamlandı. +{fmt_pts(float(task['reward']))} puan kazandın.", balance


def get_bot_stats() -> dict:
    expire_due_polls_db()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE is_banned = TRUE), COUNT(*) FILTER (WHERE is_vip = TRUE), COALESCE(SUM(points), 0), COALESCE(SUM(cash_balance_try), 0) FROM users;")
            u_row = cur.fetchone() or (0, 0, 0, 0.0, 0.0)
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '24 hours'),
                    COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '7 days'),
                    COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '30 days'),
                    COUNT(*) FILTER (WHERE updated_at >= NOW() - INTERVAL '24 hours'),
                    COUNT(*) FILTER (WHERE updated_at >= NOW() - INTERVAL '7 days')
                FROM users;
                """
            )
            growth_row = cur.fetchone() or (0, 0, 0, 0, 0)
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE sent_at >= NOW() - INTERVAL '24 hours'),
                    COUNT(*) FILTER (WHERE sent_at >= NOW() - INTERVAL '7 days'),
                    COUNT(*) FILTER (WHERE sent_at >= NOW() - INTERVAL '30 days')
                FROM gallery_logs;
                """
            )
            delivery_row = cur.fetchone() or (0, 0, 0)
            cur.execute("SELECT COUNT(*), COALESCE(SUM(price_points), 0) FROM shop_purchases;")
            shop_row = cur.fetchone() or (0, 0.0)
            cur.execute(
                """
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE status = 'pending'),
                       COUNT(*) FILTER (WHERE status = 'vip_pending'),
                       COUNT(*) FILTER (WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = FALSE AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE),
                       COUNT(*) FILTER (WHERE media_type = 'video' AND status = 'approved' AND is_vip_pool = FALSE AND is_tribute_pool = FALSE AND is_commentator_pool = FALSE),
                       COUNT(*) FILTER (WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = TRUE),
                       COUNT(*) FILTER (WHERE status = 'approved' AND is_tribute_pool = TRUE),
                       COUNT(*) FILTER (WHERE status = 'approved' AND is_commentator_pool = TRUE)
                FROM submissions;
                """
            )
            s_row = cur.fetchone() or (0, 0, 0, 0, 0, 0, 0, 0)
            cur.execute("SELECT COUNT(*) FROM delete_requests WHERE status = 'pending';")
            d_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM support_tickets WHERE status = 'open';")
            t_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM game_submissions WHERE game_type = 'arouse' AND verdict IS NULL;")
            a_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM user_quests WHERE status IN ('active', 'review');")
            q_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM role_applications WHERE status = 'pending';")
            app_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM withdrawal_requests WHERE status = 'pending';")
            w_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM poll_photo_entries WHERE poll_id IS NULL;")
            pph_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM poll_pending_photos WHERE status = 'pending';")
            ppp_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM polls WHERE is_open = TRUE;")
            op_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM watched_photos;")
            wp_row = cur.fetchone() or (0,)

    return {
        "total_users": int(u_row[0]), "banned_users": int(u_row[1]), "vip_users": int(u_row[2]),
        "total_points": float(u_row[3]), "total_cash_try": float(u_row[4]),
        "total_subs": int(s_row[0]), "pending_subs": int(s_row[1]), "pending_vip_subs": int(s_row[2]),
        "approved_photos": int(s_row[3]), "approved_videos": int(s_row[4]), "vip_photos": int(s_row[5]),
        "tribute_photos": int(s_row[6]), "commentator_photos": int(s_row[7]),
        "pending_deletes": int(d_row[0]), "open_tickets": int(t_row[0]), "pending_arouse": int(a_row[0]),
        "open_quests": int(q_row[0]), "pending_applications": int(app_row[0]), "pending_withdrawals": int(w_row[0]),
        "poll_photos_waiting": int(pph_row[0]), "poll_pending_review": int(ppp_row[0]), "open_polls": int(op_row[0]),
        "watched_photos": int(wp_row[0]),
        "new_users_24h": int(growth_row[0]), "new_users_7d": int(growth_row[1]), "new_users_30d": int(growth_row[2]),
        "active_users_24h": int(growth_row[3]), "active_users_7d": int(growth_row[4]),
        "deliveries_24h": int(delivery_row[0]), "deliveries_7d": int(delivery_row[1]), "deliveries_30d": int(delivery_row[2]),
        "shop_purchases": int(shop_row[0]), "shop_points_spent": float(shop_row[1] or 0),
    }


def _claim_cooldown_reward(user_id: int, col_name: str, cooldown_hours: int, reward_points: float, already_msg_prefix: str, success_msg_prefix: str) -> tuple[bool, float, str]:
    now = datetime.now(timezone.utc)
    cooldown = timedelta(hours=cooldown_hours)
    col_ident = sql.Identifier(col_name)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("SELECT points, {col} FROM users WHERE user_id = %s;").format(col=col_ident), (user_id,))
            row = cur.fetchone()
            if not row:
                return False, 0.0, "Kullanici kaydi bulunamadi. Once baslat butonuna bas."
            current_points = float(row[0])
            last_dt = row[1]
            if last_dt is not None:
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                elapsed = now - last_dt
                if elapsed < cooldown:
                    rem = cooldown - elapsed
                    return False, current_points, f"{already_msg_prefix} {int(rem.total_seconds() // 3600)} sa {int((rem.total_seconds() % 3600) // 60)} dk bekle."
            cur.execute(
                sql.SQL("UPDATE users SET points = points + %s, {col} = %s, updated_at = NOW() WHERE user_id = %s RETURNING points;").format(col=col_ident),
                (reward_points, now, user_id),
            )
            upd = cur.fetchone()
            new_pts = float(upd[0]) if upd else current_points + reward_points
            return True, new_pts, f"{success_msg_prefix} +{fmt_pts(reward_points)} puan eklendi. Yeni puan: {fmt_pts(new_pts)}"


def claim_share_reward(user_id: int) -> tuple[bool, float, str]:
    bonus = round(SHARE_REWARD_POINTS * EVENT_BONUS_MULTIPLIER, 2) if is_event_active() else SHARE_REWARD_POINTS
    return _claim_cooldown_reward(user_id, "last_share_at", SHARE_COOLDOWN_HOURS, bonus, "Paylasim puanini zaten aldin.", "Grubu paylastigin icin")


def claim_daily_reward(user_id: int) -> tuple[bool, float, str]:
    # Gunluk hak Turkiye takvim gunune gore verilir; ayni gun tekrar alinamaz.
    now = datetime.now(timezone.utc)
    tr_tz = timezone(timedelta(hours=3))
    today_tr = now.astimezone(tr_tz).date()
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT points, last_daily_at, streak_count FROM users WHERE user_id = %s FOR UPDATE;",
                    (user_id,),
                )
                row = cur.fetchone()
                if not row:
                    return False, 0.0, "Kullanici kaydi bulunamadi. Once baslat butonuna bas."
                current_points = float(row[0])
                last_dt = row[1]
                prev_streak = int(row[2] or 0)
                if last_dt is not None:
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    last_day_tr = last_dt.astimezone(tr_tz).date()
                    if last_day_tr == today_tr:
                        next_midnight = datetime.combine(today_tr + timedelta(days=1), datetime.min.time(), tzinfo=tr_tz)
                        remaining = max(0, int((next_midnight - now.astimezone(tr_tz)).total_seconds()))
                        hours, minutes = divmod(remaining // 60, 60)
                        return False, current_points, f"Gunluk 2 puan hediyeni bugun zaten aldin. Yarin tekrar alabilirsin ({hours} sa {minutes} dk)."
                    new_streak = prev_streak + 1 if (today_tr - last_day_tr).days == 1 else 1
                else:
                    new_streak = 1
                bonus = 2.0 if new_streak >= 7 else (0.5 if new_streak >= 3 else 0.0)
                total_gain = round(DAILY_REWARD_POINTS + bonus, 4)
                if is_event_active():
                    total_gain = round(total_gain * EVENT_BONUS_MULTIPLIER, 2)
                cur.execute(
                    "UPDATE users SET points = points + %s, last_daily_at = %s, streak_count = %s, daily_plays = 0, updated_at = NOW() WHERE user_id = %s RETURNING points;",
                    (total_gain, now, new_streak, user_id),
                )
                upd = cur.fetchone()
                new_pts = float(upd[0]) if upd else current_points + total_gain
                note = f" (Seri #{new_streak} bonusu +{fmt_pts(bonus)})" if bonus > 0 else f" (Seri #{new_streak})"
                return True, new_pts, f"Gunluk odul +{fmt_pts(total_gain)} puan{note}. Yeni puan: {fmt_pts(new_pts)}"


def get_user_rank(user_id: int) -> tuple[int | None, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users;")
            total_users = int(cur.fetchone()[0])
            cur.execute("WITH ranked AS (SELECT user_id, RANK() OVER (ORDER BY points DESC, user_id ASC) AS rnk FROM users) SELECT rnk FROM ranked WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return (int(row[0]) if row else None), total_users


def get_all_user_ids() -> list[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM users;")
            return [int(r[0]) for r in cur.fetchall()]


def get_active_recipient_user_ids() -> list[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM users WHERE is_banned = FALSE ORDER BY user_id ASC;")
            return [int(r[0]) for r in cur.fetchall()]


def get_photo_submission_by_id(submission_id: int) -> tuple[int, str, str | None, str] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, file_id, caption, status FROM submissions WHERE id = %s AND media_type = 'photo';", (submission_id,))
            row = cur.fetchone()
            return (int(row[0]), str(row[1]), row[2], str(row[3])) if row else None


def get_random_approved_photos_batch(count: int) -> list[tuple[int, str, str | None]]:
    safe_count = max(1, min(MAX_RANDOM_PHOTOS, count))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT s.id, s.file_id, s.caption FROM submissions s WHERE s.media_type = 'photo' AND s.status = 'approved' AND s.is_vip_pool = FALSE AND s.is_tribute_pool = FALSE AND s.is_commentator_pool = FALSE ORDER BY RANDOM() LIMIT %s;",
                (safe_count,),
            )
            return [(int(r[0]), str(r[1]), r[2]) for r in cur.fetchall()]


def get_random_approved_media_for_recipient(recipient_user_id: int) -> tuple[int, str, str, str | None] | None:
    """Ücretsiz random dağıtımda fotoğraf/video seçer; ücretli havuzlara dokunmaz."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.media_type, s.file_id, s.caption
                FROM submissions s
                WHERE s.status = 'approved'
                  AND s.media_type IN ('photo', 'video')
                  AND s.is_vip_pool = FALSE
                  AND s.is_tribute_pool = FALSE
                  AND s.is_commentator_pool = FALSE
                  AND NOT EXISTS (SELECT 1 FROM random_broadcast_banned_media b WHERE b.submission_id = s.id)
                  AND NOT EXISTS (SELECT 1 FROM gallery_logs g WHERE g.recipient_user_id = %s AND g.submission_id = s.id)
                ORDER BY RANDOM() LIMIT 1;
                """,
                (int(recipient_user_id),),
            )
            row = cur.fetchone()
            return (int(row[0]), str(row[1]), str(row[2]), row[3]) if row else None


def add_random_banned_media(submission_id: int, admin_id: int) -> tuple[bool, str]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, media_type, status FROM submissions WHERE id = %s;", (int(submission_id),))
            row = cur.fetchone()
            if not row:
                return False, "Bu medya numarası bulunamadı."
            if row[2] != "approved":
                return False, "Yalnızca onaylanmış medya listeye eklenebilir."
            cur.execute(
                "INSERT INTO random_broadcast_banned_media (submission_id, added_by) VALUES (%s, %s) ON CONFLICT (submission_id) DO NOTHING;",
                (int(submission_id), int(admin_id)),
            )
            if cur.rowcount == 0:
                return False, f"#{submission_id} zaten yasaklı listede."
            cur.execute("INSERT INTO random_broadcast_ban_log (submission_id, admin_id, action) VALUES (%s, %s, 'ban');", (int(submission_id), int(admin_id)))
            return True, f"#{submission_id} ({row[1]}) ücretsiz random dağıtımdan çıkarıldı. Ücretli erişim etkilenmedi."


def remove_random_banned_media(submission_id: int, admin_id: int) -> bool:
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("DELETE FROM random_broadcast_banned_media WHERE submission_id = %s RETURNING submission_id;", (int(submission_id),))
                if not cur.fetchone():
                    return False
                cur.execute("INSERT INTO random_broadcast_ban_log (submission_id, admin_id, action) VALUES (%s, %s, 'unban');", (int(submission_id), int(admin_id)))
                return True


def get_random_banned_media(limit: int = 50) -> list[tuple[int, str, str | None, datetime]]:
    safe_limit = max(1, min(100, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT s.id, s.media_type, s.caption, b.created_at FROM random_broadcast_banned_media b JOIN submissions s ON s.id = b.submission_id ORDER BY b.created_at DESC LIMIT %s;",
                (safe_limit,),
            )
            return [(int(r[0]), str(r[1]), r[2], r[3]) for r in cur.fetchall()]


def get_user_submission_counts(user_id: int) -> tuple[int, int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FILTER (WHERE status IN ('pending', 'vip_pending')), COUNT(*) FILTER (WHERE status = 'approved'), COUNT(*) FILTER (WHERE status = 'rejected') FROM submissions WHERE user_id = %s;",
                (user_id,),
            )
            row = cur.fetchone() or (0, 0, 0)
            return int(row[0]), int(row[1]), int(row[2])


def get_user_submissions_detailed(user_id: int, limit: int = 10) -> list[tuple[int, str, str, str | None, str, bool, bool, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, media_type, file_id, caption, status, is_vip_pool, is_tribute_pool, is_commentator_pool FROM submissions WHERE user_id = %s AND status <> 'deleted' ORDER BY id DESC LIMIT %s;",
                (user_id, limit),
            )
            return [(int(r[0]), str(r[1]), str(r[2]), r[3], str(r[4]), bool(r[5]), bool(r[6]), bool(r[7])) for r in cur.fetchall()]


def get_submission_for_user(submission_id: int, user_id: int) -> tuple[int, str, str | None, str] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, media_type, file_id, status FROM submissions WHERE id = %s AND user_id = %s;", (submission_id, user_id))
            row = cur.fetchone()
            return (int(row[0]), str(row[1]), row[2], str(row[3])) if row else None


def create_delete_request(submission_id: int, requester_user_id: int, reason: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO delete_requests (submission_id, requester_user_id, reason, status) VALUES (%s, %s, %s, 'pending') RETURNING id;", (submission_id, requester_user_id, reason))
            return int(cur.fetchone()[0])


def get_pending_delete_photos(limit: int = 25) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dr.id, dr.submission_id, dr.requester_user_id, ru.username, ru.full_name,
                       dr.reason, s.media_type, s.file_id, s.caption, s.status
                FROM delete_requests dr JOIN submissions s ON s.id = dr.submission_id LEFT JOIN users ru ON ru.user_id = dr.requester_user_id
                WHERE dr.status = 'pending' AND s.media_type IN ('photo', 'video') ORDER BY dr.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def resolve_delete_request(request_id: int, approve_delete: bool) -> tuple[bool, str, int | None, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT submission_id, requester_user_id, status FROM delete_requests WHERE id = %s;", (request_id,))
            row = cur.fetchone()
            if not row:
                return False, "Talep bulunamadi.", None, None
            sub_id, requester_id, status = int(row[0]), int(row[1]), row[2]
            if status != "pending":
                return False, "Bu silme talebi zaten islenmis.", sub_id, requester_id
            if approve_delete:
                cur.execute("UPDATE delete_requests SET status = 'approved' WHERE id = %s;", (request_id,))
                return True, f"Silme talebi #{request_id} onaylandi, gonderi #{sub_id} siliniyor.", sub_id, requester_id
            cur.execute("UPDATE delete_requests SET status = 'rejected' WHERE id = %s;", (request_id,))
            return True, f"Silme talebi #{request_id} reddedildi.", sub_id, requester_id


def get_submission_owner_info(submission_id: int) -> tuple | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.status, s.caption, s.file_id, s.created_at, s.is_vip_pool FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id WHERE s.id = %s;", (submission_id,))
            return cur.fetchone()


def record_gallery_sent(recipient_user_id: int, submission_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO gallery_logs (recipient_user_id, submission_id) VALUES (%s, %s);", (recipient_user_id, submission_id))


def record_gifted_submission(submission_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO gift_logs (submission_id) VALUES (%s);", (submission_id,))


def create_submission(
    user_id: int, media_type: str, file_id: str, caption: str | None,
    is_vip_pool: bool = False, is_tribute_pool: bool = False, is_commentator_pool: bool = False,
    file_unique_id: str | None = None,
) -> int:
    """Medya kaydı oluşturur ve moderatör kuyruğu için basit risk puanı hesaplar."""
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                reasons: list[tuple[str, int]] = []
                cur.execute(
                    "SELECT COUNT(*) FROM submissions WHERE user_id = %s AND created_at >= NOW() - INTERVAL '10 minutes';",
                    (int(user_id),),
                )
                recent_count = int(cur.fetchone()[0] or 0)
                if recent_count >= 2:
                    reasons.append(("10 dakika içinde hızlı gönderim", min(4, recent_count * 2)))
                if file_unique_id:
                    cur.execute("SELECT 1 FROM submissions WHERE file_unique_id = %s LIMIT 1;", (file_unique_id,))
                else:
                    cur.execute("SELECT 1 FROM submissions WHERE file_id = %s LIMIT 1;", (file_id,))
                if cur.fetchone():
                    reasons.append(("Daha önce gönderilmiş aynı medya", 5))
                if caption:
                    cur.execute(
                        "SELECT 1 FROM submissions WHERE user_id = %s AND LOWER(BTRIM(caption)) = LOWER(BTRIM(%s)) AND created_at >= NOW() - INTERVAL '24 hours' LIMIT 1;",
                        (int(user_id), caption[:500]),
                    )
                    if cur.fetchone():
                        reasons.append(("Tekrarlanan açıklama", 2))
                risk_score = min(10, sum(score for _reason, score in reasons))
                risk_level = "high" if risk_score >= 6 else "medium" if risk_score >= 3 else "low"
                cur.execute(
                    """
                    INSERT INTO submissions (
                        user_id, media_type, file_id, file_unique_id, caption, status,
                        is_vip_pool, is_tribute_pool, is_commentator_pool, risk_score, risk_level
                    )
                    VALUES (%s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s, %s) RETURNING id;
                    """,
                    (user_id, media_type, file_id, file_unique_id, caption, is_vip_pool, is_tribute_pool, is_commentator_pool, risk_score, risk_level),
                )
                sub_id = int(cur.fetchone()[0])
                cur.execute("INSERT INTO user_daily_activity (user_id, activity_type) VALUES (%s, 'upload');", (int(user_id),))
                for reason, score in reasons:
                    cur.execute(
                        "INSERT INTO media_moderation_flags (submission_id, reason, score) VALUES (%s, %s, %s);",
                        (sub_id, reason, score),
                    )
                return sub_id


def get_submission_risk(submission_id: int) -> tuple[int, str, list[str]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT risk_score, risk_level FROM submissions WHERE id = %s;", (int(submission_id),))
            row = cur.fetchone()
            if not row:
                return 0, "low", []
            cur.execute("SELECT reason FROM media_moderation_flags WHERE submission_id = %s ORDER BY id;", (int(submission_id),))
            return int(row[0] or 0), str(row[1] or "low"), [str(r[0]) for r in cur.fetchall()]


def get_pending_media_for_admin(limit: int = 25) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.file_id, s.caption,
                       s.is_tribute_pool, s.is_commentator_pool, s.file_unique_id, s.risk_score, s.risk_level
                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.status = 'pending' AND s.media_type IN ('photo', 'video') ORDER BY s.risk_score DESC, s.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def approve_submission_and_get_media(
    submission_id: int, custom_reward: float | None = None, vip_pool: bool = False
) -> tuple[bool, int | None, str | None, str | None, str | None, float, bool]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, media_type, file_id, caption, status FROM submissions WHERE id = %s;", (submission_id,))
            row = cur.fetchone()
            if not row:
                return False, None, None, None, None, 0.0, False
            target_user_id, media_type, file_id, caption, current_status = int(row[0]), row[1], row[2], row[3], row[4]
            reward = get_reward_for_media(media_type) if custom_reward is None else custom_reward
            if current_status != "pending":
                return False, target_user_id, media_type, file_id, caption, reward, False
            cur.execute(
                """
                UPDATE submissions
                SET status = 'approved', is_vip_pool = %s,
                    is_tribute_pool = CASE WHEN %s = TRUE THEN FALSE ELSE is_tribute_pool END,
                    is_commentator_pool = CASE WHEN %s = TRUE THEN FALSE ELSE is_commentator_pool END
                WHERE id = %s;
                """,
                (vip_pool, vip_pool, vip_pool, submission_id),
            )
            if reward > 0:
                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (reward, target_user_id))
            cur.execute("SELECT COUNT(*) FROM submissions WHERE user_id = %s AND status = 'approved';", (target_user_id,))
            app_cnt = int(cur.fetchone()[0] or 0)
            surprise_hit = (app_cnt % SURPRISE_EVERY_N_MEDIA == 0)
            if surprise_hit:
                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (SURPRISE_BONUS_POINTS, target_user_id))
            return True, target_user_id, media_type, file_id, caption, reward, surprise_hit


def reject_submission(submission_id: int) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, status FROM submissions WHERE id = %s;", (submission_id,))
            row = cur.fetchone()
            if not row:
                return False, None
            target_user_id, current_status = int(row[0]), row[1]
            if current_status != "pending":
                return False, target_user_id
            cur.execute("UPDATE submissions SET status = 'rejected' WHERE id = %s;", (submission_id,))
            return True, target_user_id


async def publish_to_channel(bot: Bot, submission_id: int, media_type: str | None, file_id: str | None, caption: str | None) -> bool:
    channel_id = await run_db(get_target_channel_id)
    if not channel_id or not file_id:
        return False
    channel_caption = html.escape(caption or f"Gonderi #{submission_id}")
    try:
        if media_type == "video":
            sent_msg = await bot.send_video(chat_id=channel_id, video=file_id, caption=channel_caption, parse_mode="HTML", protect_content=True, request_timeout=180)
        else:
            sent_msg = await bot.send_photo(chat_id=channel_id, photo=file_id, caption=channel_caption, parse_mode="HTML", protect_content=True)
        await run_db(record_delivery_message, submission_id, channel_id, getattr(sent_msg, "message_id", None))
        return True
    except Exception as exc:
        logger.warning("Kanala paylasim hatasi (#%s): %s", submission_id, exc)
        return False


async def _send_media_by_type(
    bot: Bot, chat_id: int, media_type: str | None, file_id: str,
    caption: str | None = None, reply_markup: InlineKeyboardMarkup | None = None,
    protect_content: bool = False, track_submission_id: int | None = None,
) -> Message:
    if media_type == "video":
        sent = await bot.send_video(chat_id=chat_id, video=file_id, caption=caption, parse_mode="HTML" if caption else None, protect_content=protect_content, reply_markup=reply_markup, request_timeout=180)
    else:
        sent = await bot.send_photo(chat_id=chat_id, photo=file_id, caption=caption, parse_mode="HTML" if caption else None, protect_content=protect_content, reply_markup=reply_markup)
    if track_submission_id is not None:
        await run_db(record_delivery_message, track_submission_id, chat_id, getattr(sent, "message_id", None))
    return sent


def build_application_review_keyboard(app_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Onayla (Yetki Ver)", callback_data=f"app_rev:app:{app_id}"), InlineKeyboardButton(text="Reddet", callback_data=f"app_rev:rej:{app_id}")],
            [InlineKeyboardButton(text="Mesaj At", callback_data=f"app_dm:{app_id}")],
        ]
    )


def build_application_type_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Tribute Basvurusu (Foto/Video)", callback_data="apply_role:tribute")],
        [InlineKeyboardButton(text="Yorumcu Basvurusu (Foto + Yorum)", callback_data="apply_role:commentator")],
        [InlineKeyboardButton(text="VIP Basvurusu", callback_data="apply_role:vip"), InlineKeyboardButton(text="Moderatör Başvurusu", callback_data="apply_role:admin")],
    ]
    return with_back(rows, "menu:profile_sup")


def build_moderation_keyboard(submission_id: int, media_type: str = "photo", owner_user_id: int | None = None, moderator_only: bool = False) -> InlineKeyboardMarkup:
    pts_str = fmt_pts(get_reward_for_media(media_type))
    if moderator_only:
        return InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(text=f"Onayla (+{pts_str})", callback_data=f"approve:{submission_id}:{pts_str}"),
                InlineKeyboardButton(text="Reddet", callback_data=f"reject:{submission_id}"),
            ]]
        )
    trib_pts_str = fmt_pts(TRIBUTE_REWARD_POINTS)
    comm_pts_str = fmt_pts(COMMENTATOR_REWARD_POINTS)
    rows = [
        [
            InlineKeyboardButton(text=f"Onayla (+{pts_str})", callback_data=f"approve:{submission_id}:{pts_str}"),
            InlineKeyboardButton(text="VIP", callback_data=f"approve_vip:{submission_id}:{pts_str}"),
            InlineKeyboardButton(text="Reddet", callback_data=f"reject:{submission_id}"),
        ],
        [
            InlineKeyboardButton(text=f"Tribute Havuzu (+{trib_pts_str})", callback_data=f"approve_tribute:{submission_id}:{trib_pts_str}"),
            InlineKeyboardButton(text=f"Yorumcu Havuzu (+{comm_pts_str})", callback_data=f"approve_commentator:{submission_id}:{comm_pts_str}"),
        ],
        [InlineKeyboardButton(text="Havuz ve Sohbetlerden Sil", callback_data=f"purge_sub:{submission_id}")],
    ]
    if owner_user_id is not None:
        rows.append([
            InlineKeyboardButton(text="Kim Atti", callback_data=f"who:{submission_id}"),
            InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{owner_user_id}"),
            InlineKeyboardButton(text="Yasakla", callback_data=f"banu:{owner_user_id}"),
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_vip_moderation_keyboard(submission_id: int, owner_user_id: int) -> InlineKeyboardMarkup:
    score_row = [InlineKeyboardButton(text=f"+{pts}p", callback_data=f"vip_app:{submission_id}:{pts}") for pts in VIP_REWARD_CHOICES]
    rows = [
        score_row,
        [InlineKeyboardButton(text="Reddet (Normal Onaya At)", callback_data=f"vip_rej:{submission_id}")],
        [
            InlineKeyboardButton(text="Kim Atti", callback_data=f"who:{submission_id}"),
            InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{owner_user_id}"),
            InlineKeyboardButton(text="Yasakla", callback_data=f"banu:{owner_user_id}"),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_won_media_keyboard(submission_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)}p)", callback_data="pick_media:photo"), InlineKeyboardButton(text=f"Video ({fmt_pts(VIDEO_COST_POINTS)}p)", callback_data="pick_media:video")],
            [InlineKeyboardButton(text="Medyayi Yorumla", callback_data=f"mcomment:{submission_id}")],
            [InlineKeyboardButton(text="Geri", callback_data="menu:main")],
        ]
    )


def build_role_choice_keyboard(role: str, sub_id: int, rerolls_left: int, accepted: bool = False, source_msg_id: int = 0) -> InlineKeyboardMarkup:
    prefix = "tribute" if role == "tribute" else "commentator"
    send_label = _role_meta(role)["send_btn"]
    if accepted:
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=send_label, callback_data=f"{prefix}:send_done:{sub_id}:{source_msg_id}")]])
    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(text="Kabul Et", callback_data=f"{prefix}:accept:{sub_id}"),
            InlineKeyboardButton(text=f"Baska Sec ({rerolls_left})", callback_data=f"{prefix}:reroll:{sub_id}"),
        ]]
    )


def build_user_main_menu_keyboard(is_admin: bool = False, can_tribute: bool = False, can_commentator: bool = False, is_mod: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Oyunlar", callback_data="menu:games"), InlineKeyboardButton(text="Galeri ve Nadir", callback_data="menu:gallery")],
        [InlineKeyboardButton(text="Medya Gonder", callback_data="menu:send_media"), InlineKeyboardButton(text="Gorevler ve Puan", callback_data="menu:rewards")],
        [InlineKeyboardButton(text="Anketler", callback_data="menu:polls")],
    ]
    role_row: list[InlineKeyboardButton] = []
    if can_tribute:
        role_row.append(InlineKeyboardButton(text="Tribute Yap", callback_data="tribute:start"))
    if can_commentator:
        role_row.append(InlineKeyboardButton(text="Yorumcu Yap", callback_data="commentator:start"))
    if role_row:
        rows.append(role_row)
    rows.append([InlineKeyboardButton(text="Profil ve Destek", callback_data="menu:profile_sup")])
    if is_mod:
        rows.append([InlineKeyboardButton(text="🛡 Moderatör Paneli", callback_data="menu:mod")])
    if is_admin:
        rows.append([InlineKeyboardButton(text="Admin Paneli", callback_data="menu:admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_send_media_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Medya Gonder Puan Kazan", callback_data="upload_mode:standard"), InlineKeyboardButton(text="VIP Medya Gonder", callback_data="upload_mode:vip")],
        [InlineKeyboardButton(text="Tribute Yaptir", callback_data="upload_mode:tribute"), InlineKeyboardButton(text="Yorumcu Yaptir", callback_data="upload_mode:commentator")],
    ]
    return with_back(rows, "menu:main")


def build_gallery_history_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Havuza Eklenenler", callback_data="gal_hist:added"), InlineKeyboardButton(text="Havuzdan Cikanlar", callback_data="gal_hist:removed")],
        [InlineKeyboardButton(text="Günlük Havuzdan Çıkanlar (Max 100)", callback_data="gal_hist:daily_removed")],
        [InlineKeyboardButton(text="VIP Havuzu", callback_data="gal_hist:vip"), InlineKeyboardButton(text="Tribute Havuzu", callback_data="gal_hist:tribute")],
        [InlineKeyboardButton(text="Yorumcu Havuzu", callback_data="gal_hist:commentator")],
    ]
    return with_back(rows, "menu:admin")


def build_pool_history_role_keyboard(pool_type: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="Yapan", callback_data=f"pool_hist_role:{pool_type}:yapan"), InlineKeyboardButton(text="Yaptiran", callback_data=f"pool_hist_role:{pool_type}:yaptiran")]]
    return with_back(rows, "apanel:gallery_hist")


def build_games_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"Sans Kutusu ({fmt_pts(BOX_COST_POINTS)}p)", callback_data="game:box"), InlineKeyboardButton(text=f"Cark / Carpan ({fmt_pts(WHEEL_COST_POINTS)}p)", callback_data="game:wheel")],
        [InlineKeyboardButton(text=f"Yuksek / Dusuk ({fmt_pts(HIGHLOW_COST_POINTS)}p)", callback_data="game:highlow"), InlineKeyboardButton(text=f"Zar At ({fmt_pts(DICE_COST_POINTS)}p)", callback_data="game:dice")],
        [InlineKeyboardButton(text=f"Hizli Tepki ({fmt_pts(REFLEX_COST_POINTS)}p)", callback_data="game:reflex"), InlineKeyboardButton(text=f"Sayi Sec ({fmt_pts(NUMBER_PICK_COST_POINTS)}p)", callback_data="game:numpick")],
        [InlineKeyboardButton(text=f"Botu Azdir ({fmt_pts(AROUSE_GAME_COST_POINTS)}p)", callback_data="game:arouse")],
    ]
    return with_back(rows, "menu:main")


def build_gallery_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)}p)", callback_data="pick_media:photo"), InlineKeyboardButton(text=f"Video ({fmt_pts(VIDEO_COST_POINTS)}p)", callback_data="pick_media:video")],
        [InlineKeyboardButton(text=f"Nadir ({fmt_pts(VIP_COST_POINTS)}p)", callback_data="vip:rare_open"), InlineKeyboardButton(text="Hedef", callback_data="gal:goal")],
        [InlineKeyboardButton(text="Gonderilerim", callback_data="gal:mysubs"), InlineKeyboardButton(text="Galeri Gecmisim", callback_data="gal:myhist")],
    ]
    return with_back(rows, "menu:main")


def build_rewards_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Gorevler", callback_data="rew:quests"), InlineKeyboardButton(text=f"Gunluk (+{fmt_pts(DAILY_REWARD_POINTS)}p)", callback_data="rew:daily")],
        [InlineKeyboardButton(text=f"Paylas (+{fmt_pts(SHARE_REWARD_POINTS)}p)", callback_data="rew:share"), InlineKeyboardButton(text="Puanim", callback_data="rew:my_points")],
        [InlineKeyboardButton(text="Davet Linkim", callback_data="rew:referral"), InlineKeyboardButton(text="Etkinlik Durumu", callback_data="rew:event")],
        [InlineKeyboardButton(text="🛒 Puan Mağazası", callback_data="shop:open"), InlineKeyboardButton(text="Satın Alma Geçmişim", callback_data="shop:history")],
        [InlineKeyboardButton(text="Puani Paraya Cevir", callback_data="rew:convert_cash"), InlineKeyboardButton(text="Bakiye Cekim Talebi", callback_data="rew:withdraw_cash")],
        [InlineKeyboardButton(text="Galeriye Git", callback_data="menu:gallery")],
    ]
    return with_back(rows, "menu:main")


def build_profile_support_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Profilim / Özetim", callback_data="psup:profile"), InlineKeyboardButton(text="Kurallar", callback_data="psup:rules")],
        [InlineKeyboardButton(text="Davet Linkim", callback_data="rew:referral"), InlineKeyboardButton(text="Basvuru Yap", callback_data="menu:apply")],
        [InlineKeyboardButton(text="Destek / Yorum", callback_data="psup:support")],
    ]
    return with_back(rows, "menu:main")


def build_admin_panel_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Istatistikler", callback_data="apanel:stats"), InlineKeyboardButton(text="Durum Tazele", callback_data="apanel:refresh")],
        [InlineKeyboardButton(text="📊 Günlük Rapor", callback_data="apanel:daily_report"), InlineKeyboardButton(text="🩺 Sistem Durumu", callback_data="apanel:health")],
        [InlineKeyboardButton(text="Bekleyen Icerikler", callback_data="apanel:pending_media"), InlineKeyboardButton(text="Bekleyen VIP", callback_data="apanel:pending_vip")],
        [InlineKeyboardButton(text="Bekleyen Basvurular", callback_data="apanel:pending_apps"), InlineKeyboardButton(text="Bekleyen Silmeler", callback_data="apanel:pending_del")],
        [InlineKeyboardButton(text="Destek Talepleri", callback_data="apanel:tickets"), InlineKeyboardButton(text="Cekim Talepleri", callback_data="apanel:withdrawals")],
        [InlineKeyboardButton(text="Anket Yönet", callback_data="apanel:poll_manage"), InlineKeyboardButton(text="Azdirici", callback_data="apanel:arouse_list")],
        [InlineKeyboardButton(text="Kullanici ve VIP", callback_data="apanel:users"), InlineKeyboardButton(text="Kullanici Bilgi", callback_data="apanel:user_info")],
        [InlineKeyboardButton(text="Gorev Ver", callback_data="apanel:quest_menu"), InlineKeyboardButton(text="Banlilar", callback_data="apanel:banned_list")],
        [InlineKeyboardButton(text="Galeri Gecmisi", callback_data="apanel:gallery_hist"), InlineKeyboardButton(text="Foto No Gecmisi", callback_data="apanel:photo_lookup")],
        [InlineKeyboardButton(text="İzlemedeki Fotolar", callback_data="apanel:watched_photos"), InlineKeyboardButton(text="Random Dagitim", callback_data="apanel:random_dist")],
        [InlineKeyboardButton(text="🎯 Kişiye Özel Medya Havuzu", callback_data="apanel:personal_media"), InlineKeyboardButton(text="Özel Havuzu Kaldır", callback_data="apanel:personal_clear")],
        [InlineKeyboardButton(text="Hediye Gonder (6 Yeni)", callback_data="apanel:gift_menu"), InlineKeyboardButton(text="Hedef Ayarla", callback_data="apanel:goal_menu")],
        [InlineKeyboardButton(text="Duyuru", callback_data="apanel:sys_menu"), InlineKeyboardButton(text="Saatlik Etkinlik", callback_data="apanel:event_menu")],
        [InlineKeyboardButton(text="Puanlari Sifirla?", callback_data="apanel:reset_ask")],
        [InlineKeyboardButton(text="🛒 Puan Mağazası Yönetimi", callback_data="apanel:shop"), InlineKeyboardButton(text="💾 Veritabanı Yedeği", callback_data="apanel:backup")],
        [InlineKeyboardButton(text="🛡 Moderatör Yönetimi", callback_data="apanel:mods")],
    ]
    return with_back(rows, "menu:main")


def build_poll_manage_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Bekleyen Fotoğraflar", callback_data="pmng:pending_photos"), InlineKeyboardButton(text="Anket Geçmişi", callback_data="pmng:history")],
        [InlineKeyboardButton(text="Anketi Erken Başlat", callback_data="pmng:start_early"), InlineKeyboardButton(text="Anket Bitir", callback_data="pmng:finish_menu")],
    ]
    return with_back(rows, "menu:admin")


def build_poll_keyboard(poll_id: int, options: list[str], is_open: bool, is_admin: bool = False, back_cb: str = "poll:join_list") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if is_open:
        rows.append([InlineKeyboardButton(text="Ankete Katıl (Eleme Turu)", callback_data=f"poll_open_pair:{poll_id}")])
    rows.append([InlineKeyboardButton(text="Fotoğraf Ekle", callback_data="poll:add_photo")])
    if is_admin:
        if is_open:
            rows.append([InlineKeyboardButton(text="Anket Bitir", callback_data=f"poll_close:{poll_id}")])
        rows.append([InlineKeyboardButton(text="Anketi Sil", callback_data=f"poll_del:{poll_id}")])
    rows.append([InlineKeyboardButton(text="Geri", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_poll_text(poll_id: int, question: str, options: list[str], counts: dict[int, int], is_open: bool, expires_at: datetime | None = None) -> str:
    total = sum(counts.values())
    status_lbl = "ACIK" if is_open else "BITTI"
    lines = [f"<b>Anket #{poll_id}</b> [{status_lbl}]", html.escape(question)]
    if expires_at is not None:
        exp_dt = expires_at.replace(tzinfo=timezone.utc) if expires_at.tzinfo is None else expires_at
        rem = exp_dt - datetime.now(timezone.utc)
        if is_open and rem.total_seconds() > 0:
            hrs = int(rem.total_seconds() // 3600)
            mins = int((rem.total_seconds() % 3600) // 60)
            lines.append(f"Kalan Süre: <b>{hrs} sa {mins} dk</b> (24 saatlik süre)")
        else:
            lines.append(f"Bitiş Zamanı: {html.escape(exp_dt.strftime('%d.%m.%Y %H:%M'))}")
    lines.append("")
    for idx, opt in enumerate(options):
        c = counts.get(idx, 0)
        pct = round((c / total) * 100, 1) if total > 0 else 0.0
        lines.append(f"• {html.escape(opt)}: <b>{c}</b> oy (%{pct})")
    lines.append(f"\nToplam Oy: <b>{total}</b>")
    return "\n".join(lines)


async def _send_poll_history_detail(bot: Bot, chat_id: int, poll_id: int) -> None:
    summary = await run_db(get_poll_summary_db, poll_id)
    if not summary:
        await bot.send_message(chat_id=chat_id, text=f"#{poll_id} numarali anket bulunamadi.", reply_markup=with_back([], "pmng:history"))
        return

    q_txt, opts, counts, is_open, expires_at = summary
    total_votes = sum(counts.values())
    photos = await run_db(get_poll_photos_for_poll, poll_id)

    header_txt = _format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at)
    await bot.send_message(chat_id=chat_id, text=f"<b>Anket Geçmişi Detayı (Tekli Görünüm)</b>\n\n{header_txt}", parse_mode="HTML")

    if not photos:
        await bot.send_message(chat_id=chat_id, text="Bu ankete bağlı kayıtlı fotoğraf bulunmuyor.", reply_markup=with_back([], "pmng:history"))
        return

    for idx, (entry_id, p_uid, p_uname, p_fname, file_id, cap) in enumerate(photos):
        votes_cnt = counts.get(idx, 0)
        like_pct = round((votes_cnt / total_votes) * 100, 1) if total_votes > 0 else 0.0
        opt_label = opts[idx] if idx < len(opts) else f"Seçenek {idx + 1}"
        sender_html = fmt_copyable_user(p_uid, p_uname, p_fname)
        cap_html = (
            f"<b>Anket #{poll_id} — Tekli Foto #{entry_id}</b>\n"
            f"Seçenek: {html.escape(opt_label)}\n"
            f"Atan Kişi: {sender_html}\n"
            f"Sevilme / Oy Oranı: <b>%{like_pct}</b> ({votes_cnt}/{total_votes} oy)"
            + (f"\nNot: {html.escape(cap)}" if cap else "")
        )
        is_last = idx == (len(photos) - 1)
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML", reply_markup=with_back([], "pmng:history") if is_last else None)
        await asyncio.sleep(0.15)


def build_quest_target_keyboard(users: list[tuple[int, str | None, str | None, float, bool, bool]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for uid, uname, fname, pts, _, _ in users:
        short_name = uname or fname or str(uid)
        rows.append([InlineKeyboardButton(text=f"Gorev Ver: {short_name} ({fmt_pts(pts)}p)", callback_data=f"qpick_uid:{uid}")])
    rows.append([InlineKeyboardButton(text="ID / @Kullanici Adi Yaz", callback_data="qpick_lookup")])
    return with_back(rows, "menu:admin")


def build_quest_points_keyboard(target_uid: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="+1 Puan", callback_data=f"qpts:{target_uid}:1"), InlineKeyboardButton(text="+2 Puan", callback_data=f"qpts:{target_uid}:2"), InlineKeyboardButton(text="+5 Puan", callback_data=f"qpts:{target_uid}:5")],
        [InlineKeyboardButton(text="Ozel Puan Yaz", callback_data=f"qpts_custom:{target_uid}")],
    ]
    return with_back(rows, "apanel:quest_menu")


def build_user_manage_keyboard(target_uid: int, is_banned: bool, is_vip: bool, is_tribute: bool, is_commentator: bool) -> InlineKeyboardMarkup:
    ban_btn = InlineKeyboardButton(text="Yasak Kaldir", callback_data=f"umg:unban:{target_uid}") if is_banned else InlineKeyboardButton(text="Yasakla", callback_data=f"umg:ban:{target_uid}")
    vip_btn = InlineKeyboardButton(text="VIP Cikar", callback_data=f"umg:unvip:{target_uid}") if is_vip else InlineKeyboardButton(text="VIP Yap", callback_data=f"umg:vip:{target_uid}")
    trib_btn = InlineKeyboardButton(text="Tribute Yetki Al", callback_data=f"umg:trib_off:{target_uid}") if is_tribute else InlineKeyboardButton(text="Tribute Yetki Ver", callback_data=f"umg:trib_on:{target_uid}")
    comm_btn = InlineKeyboardButton(text="Yorumcu Yetki Al", callback_data=f"umg:comm_off:{target_uid}") if is_commentator else InlineKeyboardButton(text="Yorumcu Yetki Ver", callback_data=f"umg:comm_on:{target_uid}")
    rows = [
        [InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{target_uid}"), ban_btn],
        [vip_btn],
        [trib_btn, comm_btn],
        [InlineKeyboardButton(text="+1 Puan", callback_data=f"umg:padd:{target_uid}:1"), InlineKeyboardButton(text="+5 Puan", callback_data=f"umg:padd:{target_uid}:5"), InlineKeyboardButton(text="-1 Puan", callback_data=f"umg:psub:{target_uid}:1")],
    ]
    return with_back(rows, "apanel:users")


def build_random_dist_keyboard(is_running: bool) -> InlineKeyboardMarkup:
    toggle_btn = InlineKeyboardButton(text="Durdur", callback_data="rand_dist:stop") if is_running else InlineKeyboardButton(text="Baslat", callback_data="rand_dist:start")
    rows = [
        [toggle_btn],
        [InlineKeyboardButton(text="Dakika Ayarla", callback_data="rand_dist:set_min"), InlineKeyboardButton(text="Kisi Sayisi Ayarla", callback_data="rand_dist:set_count")],
        [InlineKeyboardButton(text="🚫 Yasakli Medya Listesi", callback_data="rand_dist:banned")],
    ]
    return with_back(rows, "menu:admin")


def build_support_category_keyboard() -> InlineKeyboardMarkup:
    return with_back([[InlineKeyboardButton(text="Sikayet", callback_data="supcat:sikayet"), InlineKeyboardButton(text="Destek", callback_data="supcat:destek"), InlineKeyboardButton(text="Yorum / Oneri", callback_data="supcat:yorum")]], "menu:profile_sup")


def build_delete_reason_keyboard(submission_id: int) -> InlineKeyboardMarkup:
    return with_back(
        [
            [InlineKeyboardButton(text="Hatali yukledim", callback_data=f"delreason:{submission_id}:hatali"), InlineKeyboardButton(text="Kaldirilmasini istiyorum", callback_data=f"delreason:{submission_id}:kaldir")],
            [InlineKeyboardButton(text="Ozel sebep yaz", callback_data=f"delreason:{submission_id}:custom")],
        ],
        "gal:mysubs",
    )


def build_arouse_verdict_keyboard(game_sub_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(text="Azdirici", callback_data=f"averdict:{game_sub_id}:azdirici"),
            InlineKeyboardButton(text="Memnun Edici", callback_data=f"averdict:{game_sub_id}:memnun"),
            InlineKeyboardButton(text="Cok Kotu", callback_data=f"averdict:{game_sub_id}:kotu"),
        ]]
    )


def build_reset_confirm_keyboard() -> InlineKeyboardMarkup:
    return with_back([[InlineKeyboardButton(text="Evet, Sifirla", callback_data="apanel:reset_yes"), InlineKeyboardButton(text="Vazgec", callback_data="apanel:reset_no")]], "menu:admin")


def build_broadcast_menu_keyboard() -> InlineKeyboardMarkup:
    return with_back(
        [
            [InlineKeyboardButton(text="Yeni Icerikler Havuzda!", callback_data="bcast:havuz")],
            [InlineKeyboardButton(text="Odul Hatirlatmasi", callback_data="bcast:odul")],
            [InlineKeyboardButton(text="Bakim / Guncelleme", callback_data="bcast:bakim")],
            [InlineKeyboardButton(text="Ozel Duyuru Yaz", callback_data="bcast:custom")],
        ],
        "menu:admin",
    )


def build_recent_users_keyboard(users: list[tuple[int, str | None, str | None, float, bool, bool]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for uid, uname, fname, pts, banned, is_vip in users:
        tags = (" [VIP]" if is_vip else "") + (" [YASAKLI]" if banned else "")
        short_name = uname or fname or str(uid)
        rows.append([InlineKeyboardButton(text=f"{short_name} ({fmt_pts(pts)}p){tags}"[:48], callback_data=f"uact:{uid}")])
    rows.append([InlineKeyboardButton(text="ID / @Kullanici Adi ile Ara", callback_data="uact_lookup")])
    return with_back(rows, "menu:admin")


def build_share_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if GROUP_INVITE_LINK.startswith(("http://", "https://", "tg://")):
        rows.append([InlineKeyboardButton(text="Gruba Git / Davet Linki", url=GROUP_INVITE_LINK)])
    rows.append([InlineKeyboardButton(text=f"Grubu Paylastim (+{fmt_pts(SHARE_REWARD_POINTS)} Puan)", callback_data="claim_share")])
    return with_back(rows, "menu:rewards")


def _format_user_manage_text(summary: tuple) -> str:
    u_id, u_un, u_fn, pts, banned, streak, is_vip, is_trib, is_comm, _, _, cash_try = summary
    return (
        f"<b>Kullanici:</b> {fmt_copyable_user(u_id, u_un, u_fn)}\n"
        f"Puan: {fmt_pts(pts)} | Bakiye: {cash_try:.2f} TL | Seri: {streak}g\n"
        f"VIP: {'Evet' if is_vip else 'Hayir'} | Tribute: {'Evet' if is_trib else 'Hayir'} | "
        f"Yorumcu: {'Evet' if is_comm else 'Hayir'} | Ban: {'Evet' if banned else 'Hayir'}"
    )


async def _render_main_menu(bot: Bot, chat_id: int, user_id: int, full_name: str | None, edit_msg: Message | None = None) -> None:
    is_adm = is_admin_user(user_id)
    summary = await run_db(get_user_summary, user_id)
    can_trib = bool(summary[7]) if summary else False
    can_comm = bool(summary[8]) if summary else False
    mod_profile = await run_db(_MODERATOR_NS["get_user_profile"], user_id)
    is_mod = bool(mod_profile and mod_profile.get("mod"))
    ev_tag = f"\n⚡ Aktif Etkinlik: <b>{EVENT_BONUS_MULTIPLIER}x Puan</b>" if is_event_active() else ""
    txt = f"Selam {html.escape(full_name or 'Kullanici')}!{ev_tag}\nAsagidaki butonlardan devam edebilirsin."
    kb = build_user_main_menu_keyboard(is_admin=is_adm, can_tribute=can_trib, can_commentator=can_comm, is_mod=is_mod)
    if edit_msg:
        try:
            await edit_msg.edit_text(txt, parse_mode="HTML", reply_markup=kb)
            return
        except Exception:
            pass
    await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)


async def _send_open_support_tickets(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_open_support_tickets, 20)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Acik destek talebi bulunmuyor.", reply_markup=with_back([], "menu:admin"))
        return
    for ticket_id, t_uid, t_uname, t_fname, msg_text, created_at in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        txt = f"<b>Destek Talebi #{ticket_id}</b> [ACIK]\nKullanici: {fmt_copyable_user(int(t_uid), t_uname, t_fname)}\nTarih: {html.escape(ts)}\nMesaj: {html.escape(msg_text)}"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{int(t_uid)}"), InlineKeyboardButton(text="Kapat", callback_data=f"tclose:{int(ticket_id)}")],
                [InlineKeyboardButton(text="Yasakla", callback_data=f"banu:{int(t_uid)}")],
            ]
        )
        await bot.send_message(chat_id=chat_id, text=txt[:4000], parse_mode="HTML", reply_markup=kb)
        await asyncio.sleep(0.15)


async def _send_pending_poll_photos_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_poll_photos, 25)
    stats = await run_db(get_bot_stats)
    quota_cnt = int(stats.get("poll_photos_waiting", 0))
    if not rows:
        await bot.send_message(chat_id=chat_id, text=f"Onay bekleyen anket fotoğrafı bulunmuyor.\nMevcut onaylı kota: <b>{quota_cnt}/{POLL_PHOTO_BATCH_SIZE}</b>", parse_mode="HTML", reply_markup=with_back([], "apanel:poll_manage"))
        return
    for p_id, p_uid, p_uname, p_fname, file_id, caption, created_at, f_unique_id in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        dup = await run_db(find_existing_media_duplicate, file_id, f_unique_id)
        dup_warn = _format_duplicate_warning_html(dup)
        info = f"<b>Anket Fotoğraf Adayı #{p_id}</b>\nGönderen: {fmt_copyable_user(int(p_uid), p_uname, p_fname)}\nTarih: {html.escape(ts)}\nNot: {html.escape(caption or '-')}\nMevcut Kota: <b>{quota_cnt}/{POLL_PHOTO_BATCH_SIZE}</b>{dup_warn}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Ankete Ekle", callback_data=f"pphoto:add:{p_id}"), InlineKeyboardButton(text="İptal Et", callback_data=f"pphoto:cancel:{p_id}")]])
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=info[:1024], parse_mode="HTML", reply_markup=kb)
        await asyncio.sleep(0.2)


async def _send_user_gallery_history(bot: Bot, chat_id: int, user_id: int) -> None:
    rows = await run_db(get_user_gallery_history, user_id, 10)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Galeri gecmisinde kayitli gonderim bulunmuyor.", reply_markup=with_back([], "menu:gallery"))
        return
    lines = ["<b>Galeri Gecmisim (Son 10)</b>"]
    for log_id, sub_id, m_type, _, cap, is_vip, sent_at in rows:
        ts = sent_at.strftime("%d.%m.%Y %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
        lines.append(f"• Kayit #{log_id} | Medya #{sub_id} [{html.escape(str(m_type))} / {'VIP' if is_vip else 'Standart'}] | {html.escape(ts)} | {html.escape((cap or '-')[:35])}")
    await bot.send_message(chat_id=chat_id, text="\n".join(lines)[:4000], parse_mode="HTML", reply_markup=with_back([], "menu:gallery"))


async def _send_pending_applications_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_role_applications, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen basvuru bulunmuyor.", reply_markup=with_back([], "menu:admin"))
        return
    for app_id, uid, uname, fname, role_type, m_type, file_id, comment_text, created_at in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        role_title = _role_meta(role_type)["apply_label"]
        info = f"<b>Bekleyen Basvuru #{app_id}</b> [{html.escape(role_title)}]\nBasvuran: {fmt_copyable_user(int(uid), uname, fname)}\nMedya Turu: {html.escape(str(m_type))}\nYorum / Not: {html.escape(comment_text or '-')}\nTarih: {html.escape(ts)}"
        await _send_media_by_type(bot, chat_id, m_type, file_id, info[:1024], reply_markup=build_application_review_keyboard(int(app_id)))
        await asyncio.sleep(0.25)


async def _collect_and_report_user_info(bot: Bot, chat_id: int, query_text: str) -> None:
    resolved = await run_db(resolve_user_by_query, query_text)
    cleaned_q = query_text.strip()
    target_uid: int | None = resolved[0] if resolved else (int(cleaned_q) if cleaned_q.lstrip("-").isdigit() else None)
    db_info = await run_db(get_user_db_details, target_uid) if target_uid is not None else None
    lines = [f"<b>Kullanici Bilgi Raporu</b> (Arama: <code>{html.escape(cleaned_q)}</code>)"]
    if db_info and db_info["user"]:
        _, db_uname, db_fname, db_pts, db_ban, db_vip, db_trib, db_comm, t_rerolls, c_rerolls, streak, d_plays, w_plays, _, _, upd_at, cash_try = db_info["user"]
        lines.append(f"• ID: {fmt_copyable_id(target_uid)} | Ad: {html.escape(db_fname or '-')} | {fmt_copyable_username(db_uname)}")
        lines.append(f"• Puan: {fmt_pts(float(db_pts))} | Bakiye: {float(cash_try or 0):.2f} TL | Seri: {int(streak or 0)}")
        lines.append(f"• VIP: {'Evet' if db_vip else 'Hayir'} | Ban: {'Evet' if db_ban else 'Hayir'} | Tribute: {'Evet' if db_trib else 'Hayir'} ({t_rerolls}) | Yorumcu: {'Evet' if db_comm else 'Hayir'} ({c_rerolls})")
        lines.append(f"• Oyun: Gunluk {d_plays} / Haftalik {w_plays} | Son Islem: {upd_at}")
    else:
        lines.append("• Kullanici tablosunda kayit yok.")
    report_html = "\n".join(lines)
    await run_db(record_user_intelligence_log, target_uid, cleaned_q, report_html[:4000])
    await bot.send_message(chat_id=chat_id, text=report_html[:4000], parse_mode="HTML", reply_markup=with_back([], "menu:admin"))


async def _send_random_role_candidate(bot: Bot, chat_id: int, role: str, rerolls_left: int, exclude_sub_id: int | None = None) -> bool:
    item = await run_db(get_random_role_pool_media, role, exclude_sub_id=exclude_sub_id)
    pool_label = _role_meta(role)["pool_label"]
    if not item:
        await bot.send_message(chat_id=chat_id, text=f"{pool_label} havuzunda onaylanmis medya bulunmuyor.", reply_markup=with_back([], "menu:main"))
        return False
    sub_id, _, m_type, file_id, caption = item
    cap_html = f"<b>{pool_label} Havuzu — Aday #{sub_id}</b>\nKalan Baska Sec Hakki: <b>{rerolls_left}</b>\nGönderen: Anonim"
    await _send_media_by_type(bot, chat_id, m_type, file_id, cap_html[:1024], reply_markup=build_role_choice_keyboard(role, sub_id, rerolls_left, accepted=False), protect_content=True, track_submission_id=sub_id)
    return True


async def random_broadcast_worker(bot: Bot) -> None:
    while True:
        await run_db(expire_due_polls_db)
        is_running, interval_minutes, target_count = await run_db(get_random_dist_state)
        if is_running:
            try:
                recipients = await run_db(get_active_recipient_user_ids)
                if recipients:
                    chosen_users = rng.sample(recipients, k=min(target_count, len(recipients)))
                    for uid in chosen_users:
                        item = await run_db(get_random_approved_media_for_recipient, uid)
                        if not item:
                            continue
                        sub_id, media_type, file_id, caption = item
                        try:
                            cap_html = f"Galeri #{sub_id}\nGönderen: Anonim"
                            sent = await _send_media_by_type(bot, uid, media_type, file_id, cap_html[:1024], protect_content=True, track_submission_id=sub_id)
                            await run_db(record_gallery_sent, recipient_user_id=uid, submission_id=sub_id)
                            await asyncio.sleep(0.25)
                        except Exception as exc:
                            logger.warning("Random dagitim gonderilemedi (%s, #%s): %s", uid, sub_id, exc)
            except Exception as exc:
                logger.warning("Random dagitim dongusu hatasi: %s", exc)
        await asyncio.sleep(max(10, interval_minutes * 60))


async def _run_mystery_box(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    paid, rem_pts = await run_db(spend_points_atomic, user_id, BOX_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"Sans Kutusu: {fmt_pts(BOX_COST_POINTS)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    await run_db(increment_game_plays, user_id)
    delta = rng.choice([-1.0, -0.5, 0.0, 0.5, 1.0, 1.5])
    if delta > 0 and is_event_active():
        delta = round(delta * EVENT_BONUS_MULTIPLIER, 2)
    pts = await run_db(adjust_user_points, user_id, delta)
    sonuc = f"+{fmt_pts(delta)} puan geldi" if delta > 0 else (f"{fmt_pts(delta)} puan degisim" if delta < 0 else "0 puan degisim")
    await bot.send_message(chat_id=chat_id, text=f"Sans Kutusu (-{fmt_pts(BOX_COST_POINTS)}p): {sonuc}. Guncel puan: {fmt_pts(pts)}", reply_markup=continue_games_keyboard("game:box"))


async def _run_wheel_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    paid, rem_pts = await run_db(spend_points_atomic, user_id, WHEEL_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"Cark: {fmt_pts(WHEEL_COST_POINTS)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    await run_db(increment_game_plays, user_id)
    mult = rng.choice([0.0, 0.5, 0.75, 1.0, 1.25])
    gain = round(WHEEL_COST_POINTS * mult, 2)
    if gain > 0 and is_event_active():
        gain = round(gain * EVENT_BONUS_MULTIPLIER, 2)
    pts = await run_db(adjust_user_points, user_id, gain)
    await bot.send_message(chat_id=chat_id, text=f"Cark ({mult:g}x, giris -{fmt_pts(WHEEL_COST_POINTS)}p): +{fmt_pts(gain)} puan. Guncel puan: {fmt_pts(pts)}", reply_markup=continue_games_keyboard("game:wheel", "Tekrar Cevir"))


async def _start_highlow_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    paid, rem_pts = await run_db(spend_points_atomic, user_id, HIGHLOW_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"Yuksek/Dusuk: {fmt_pts(HIGHLOW_COST_POINTS)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    current_num = rng.randint(15, 85)
    pending_highlow_game[user_id] = current_num
    await run_db(increment_game_plays, user_id)
    kb = with_back([[InlineKeyboardButton(text="Yuksek", callback_data="hl:high"), InlineKeyboardButton(text="Dusuk", callback_data="hl:low")]], "menu:games")
    await bot.send_message(chat_id=chat_id, text=f"Yuksek / Dusuk (-{fmt_pts(HIGHLOW_COST_POINTS)}p)\nMevcut sayi: {current_num}\nSonraki sayi (1-100) nasil olur?", reply_markup=kb)


async def _resolve_highlow_choice(callback: CallbackQuery, bot: Bot, choice: str) -> None:
    uid = callback.from_user.id
    chat_id = callback.message.chat.id if callback.message else uid
    base_num = pending_highlow_game.pop(uid, None)
    await safe_delete_message(callback.message)
    if base_num is None:
        await callback.answer("Aktif oyun bulunamadi.", show_alert=True)
        return
    next_num = rng.randint(1, 100)
    matched = (choice == "high" and next_num > base_num) or (choice == "low" and next_num < base_num)
    gain = round(HIGHLOW_COST_POINTS * (EVENT_BONUS_MULTIPLIER if is_event_active() else 1.0), 2) if matched else 0.0
    pts = await run_db(adjust_user_points, uid, gain)
    await callback.answer()
    await bot.send_message(chat_id=chat_id, text=f"{base_num} -> {next_num} | +{fmt_pts(gain)} puan (giris -{fmt_pts(HIGHLOW_COST_POINTS)}p). Guncel puan: {fmt_pts(pts)}", reply_markup=continue_games_keyboard("game:highlow"))


async def _run_dice_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    paid, rem_pts = await run_db(spend_points_atomic, user_id, DICE_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"Zar At: {fmt_pts(DICE_COST_POINTS)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    await run_db(increment_game_plays, user_id)
    dice = rng.randint(1, 6)
    gain = round(DICE_COST_POINTS * (EVENT_BONUS_MULTIPLIER if is_event_active() else 1.0), 2) if dice in (2, 4, 6) else 0.0
    pts = await run_db(adjust_user_points, user_id, gain)
    await bot.send_message(chat_id=chat_id, text=f"Zar: {dice} | +{fmt_pts(gain)} puan (giris -{fmt_pts(DICE_COST_POINTS)}p). Guncel puan: {fmt_pts(pts)}", reply_markup=continue_games_keyboard("game:dice", "Tekrar Zar At"))


async def _start_reflex_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    paid, rem_pts = await run_db(spend_points_atomic, user_id, REFLEX_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"Hizli Tepki: {fmt_pts(REFLEX_COST_POINTS)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    await run_db(increment_game_plays, user_id)
    pending_reflex_game[user_id] = time.monotonic()
    kb = with_back([[InlineKeyboardButton(text="SIMDI BAS!", callback_data="reflex:hit")]], "menu:games")
    await bot.send_message(chat_id=chat_id, text=f"Hizli Tepki (-{fmt_pts(REFLEX_COST_POINTS)}p): Butona bas!", reply_markup=kb)


async def _resolve_reflex_hit(callback: CallbackQuery, bot: Bot) -> None:
    uid = callback.from_user.id
    chat_id = callback.message.chat.id if callback.message else uid
    started_at = pending_reflex_game.pop(uid, None)
    await safe_delete_message(callback.message)
    if started_at is None:
        await callback.answer("Aktif tepki turu bulunamadi.", show_alert=True)
        return
    elapsed = time.monotonic() - started_at
    gain = round(REFLEX_COST_POINTS * (EVENT_BONUS_MULTIPLIER if is_event_active() else 1.0), 2) if elapsed <= 2.5 else 0.0
    pts = await run_db(adjust_user_points, uid, gain)
    await callback.answer()
    await bot.send_message(chat_id=chat_id, text=f"Sure: {elapsed:.2f} sn | +{fmt_pts(gain)} puan (giris -{fmt_pts(REFLEX_COST_POINTS)}p). Guncel puan: {fmt_pts(pts)}", reply_markup=continue_games_keyboard("game:reflex"))


async def _start_number_pick_flow(bot: Bot, chat_id: int, user_id: int) -> None:
    total = await run_db(get_approved_standard_media_count, "photo") + await run_db(get_approved_standard_media_count, "video")
    if total == 0:
        await bot.send_message(chat_id=chat_id, text="Galeride onayli medya yok.", reply_markup=recovery_keyboard("menu:send_media", "Medya Gönder"))
        return
    paid, rem_pts = await run_db(spend_points_atomic, user_id, NUMBER_PICK_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"Sayi Sec: {fmt_pts(NUMBER_PICK_COST_POINTS)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    clear_pending_for_user(user_id)
    pending_number_pick_user.add(user_id)
    await run_db(increment_game_plays, user_id)
    await bot.send_message(chat_id=chat_id, text=f"{fmt_pts(NUMBER_PICK_COST_POINTS)} puan alindi. 1 ile {total} arasinda bir sayi yaz:", reply_markup=with_back([], "menu:games"))


async def _start_arouse_game_flow(bot: Bot, chat_id: int, user_id: int) -> None:
    paid, rem_pts = await run_db(spend_points_atomic, user_id, AROUSE_GAME_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"{AROUSE_GAME_DESCRIPTION}\nGiris: {fmt_pts(AROUSE_GAME_COST_POINTS)} puan. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    clear_pending_for_user(user_id)
    pending_arouse_media_user.add(user_id)
    await run_db(increment_game_plays, user_id)
    await bot.send_message(chat_id=chat_id, text=f"{AROUSE_GAME_DESCRIPTION}\n\n{fmt_pts(AROUSE_GAME_COST_POINTS)} puan alindi. Fotograf veya video gonder:", reply_markup=with_back([], "menu:games"))


async def _deliver_rare_vip_photo(bot: Bot, chat_id: int, user_id: int) -> None:
    if not await run_db(is_user_vip, user_id):
        await bot.send_message(chat_id=chat_id, text=RARE_BUTTON_DESCRIPTION, reply_markup=recovery_keyboard("menu:rewards"))
        return
    vip_cnt = await run_db(get_approved_vip_photo_count)
    if vip_cnt == 0:
        await bot.send_message(chat_id=chat_id, text="Nadir (VIP) havuzda henuz onaylanmis ozel fotograf yok.", reply_markup=with_back([], "menu:gallery"))
        return
    paid, rem_pts = await run_db(spend_points_atomic, user_id, VIP_COST_POINTS)
    if not paid:
        await bot.send_message(chat_id=chat_id, text=f"Nadir foto icin {fmt_pts(VIP_COST_POINTS)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}", reply_markup=recovery_keyboard("menu:rewards"))
        return
    item = await run_db(get_random_vip_photo, user_id)
    if not item:
        await run_db(adjust_user_points, user_id, VIP_COST_POINTS)
        await bot.send_message(chat_id=chat_id, text="Nadir foto alinamadi, puan iade edildi.")
        return
    sub_id, file_id, caption = item
    cap_html = f"Nadir / VIP Foto #{sub_id}\nGönderen: Anonim"
    try:
        sent = await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML", protect_content=True, reply_markup=build_won_media_keyboard(sub_id))
        await run_db(record_delivery_message, sub_id, chat_id, getattr(sent, "message_id", None))
        await run_db(record_gallery_sent, recipient_user_id=user_id, submission_id=sub_id)
    except Exception:
        await run_db(adjust_user_points, user_id, VIP_COST_POINTS)
        raise


async def _deliver_standard_media(bot: Bot, user_id: int, chat_id: int, media_type: str) -> tuple[bool, str]:
    if await run_db(is_user_banned, user_id):
        return False, "Hesabin bot kullanimina kapatilmistir."
    label = "fotograf" if media_type == "photo" else "video"
    cost = get_cost_for_media(media_type)
    if await run_db(get_approved_standard_media_count, media_type) == 0:
        return False, f"Standart havuzda onayli {label} yok."
    paid, rem_pts = await run_db(spend_points_atomic, user_id, cost)
    if not paid:
        return False, f"{label.capitalize()} icin {fmt_pts(cost)} puan gerekli. Mevcut: {fmt_pts(rem_pts)}"
    item = await run_db(get_random_standard_media, user_id, media_type)
    if not item:
        await run_db(adjust_user_points, user_id, cost)
        return False, f"Standart havuzda onayli {label} yok."
    sub_id, file_id, caption = item
    cap_html = f"{label.capitalize()} #{sub_id}\nGönderen: Anonim"
    try:
        await _send_media_by_type(bot, chat_id, media_type, file_id, cap_html[:1024], reply_markup=build_won_media_keyboard(sub_id), protect_content=True, track_submission_id=sub_id)
        await run_db(record_gallery_sent, recipient_user_id=user_id, submission_id=sub_id)
        return True, ""
    except Exception:
        await run_db(adjust_user_points, user_id, cost)
        raise


async def _show_photo_history_by_number(bot: Bot, chat_id: int, sub_id: int) -> None:
    res = await run_db(get_photo_history_by_number, sub_id)
    if not res:
        await bot.send_message(chat_id=chat_id, text=f"#{sub_id} numarali fotograf bulunamadi.", reply_markup=with_back([], "menu:admin"))
        return
    sub_row, deliveries = res
    _, file_id, caption, status, is_vip_pool, o_uid, o_uname, o_fname, created_at = sub_row
    owner_html = fmt_copyable_user(int(o_uid), o_uname, o_fname) if o_uid else "-"
    eklenme_saati = created_at.strftime("%d.%m.%Y %H:%M:%S") if hasattr(created_at, "strftime") else str(created_at)
    lines = [
        f"<b>Fotograf Gecmisi - No: #{sub_id}</b>",
        f"Durum: {html.escape(str(status))} | Havuz: {'VIP' if is_vip_pool else 'Standart'}",
        f"Ekleyen: {owner_html} | Eklenme: {html.escape(eklenme_saati)}",
        f"Not: {html.escape(caption or '-')} | Atildigi Kisi: {len(deliveries)}",
    ]
    for r_uid, r_uname, r_fname, sent_at in deliveries:
        ts = sent_at.strftime("%d.%m.%Y %H:%M:%S") if hasattr(sent_at, "strftime") else str(sent_at)
        lines.append(f"• {fmt_copyable_user(int(r_uid), r_uname, r_fname)} | Saat: {html.escape(ts)}")
    action_kb = with_back(
        [
            [InlineKeyboardButton(text="İzlemeye Al", callback_data=f"watch_photo:{sub_id}")],
            [InlineKeyboardButton(text="Fotoyu Herkesten Sil", callback_data=f"del_photo_all:{sub_id}")],
        ],
        "menu:admin",
    )
    full_html = "\n".join(lines)
    if len(full_html) <= 1024:
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=full_html, parse_mode="HTML", reply_markup=action_kb)
    else:
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=f"Fotograf No: #{sub_id}", parse_mode="HTML")
        await bot.send_message(chat_id=chat_id, text=full_html[:4000], parse_mode="HTML", reply_markup=action_kb)


async def _send_watched_photos_report(bot: Bot, chat_id: int) -> None:
    items = await run_db(get_watched_photos_with_recipients, 25)
    if not items:
        await bot.send_message(
            chat_id=chat_id,
            text="İzlemede kayıtlı fotoğraf bulunmuyor.\nFoto No Geçmişi üzerinden veya ID yazarak ekleyebilirsin.",
            reply_markup=with_back(
                [[InlineKeyboardButton(text="ID Yazarak İzlemeye Al", callback_data="watch_photo_lookup")]],
                "menu:admin",
            ),
        )
        return

    for idx, item in enumerate(items):
        sub_id = item["submission_id"]
        m_type = item["media_type"]
        f_id = item["file_id"]
        cap = item["caption"]
        status = item["status"]
        is_vip = item["is_vip"]
        was_gifted = item["was_gifted"]
        recips = item["recipients"]

        lines = [
            f"<b>İzlemedeki Foto #{sub_id}</b> [{html.escape(status)}{' / VIP' if is_vip else ''}]",
            f"Not: {html.escape(cap or '-')}",
            f"Toplu Hediye: {'Evet (Toplu atıldı)' if was_gifted else 'Hayır'}",
            f"Gönderilen Kişi Sayısı: <b>{len(recips)}</b>",
        ]
        for r_uid, r_un, r_fn, sent_at in recips[:10]:
            ts = sent_at.strftime("%d.%m.%Y %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
            lines.append(f"• {fmt_copyable_user(int(r_uid), r_un, r_fn)} | {html.escape(ts)}")
        if len(recips) > 10:
            lines.append(f"... ve {len(recips) - 10} kişi daha.")

        rows = [[InlineKeyboardButton(text="İzlemeden Çıkar", callback_data=f"unwatch_photo:{sub_id}")]]
        if idx == len(items) - 1:
            rows.append([InlineKeyboardButton(text="ID Yazarak İzlemeye Al", callback_data="watch_photo_lookup")])
        kb = with_back(rows, "menu:admin")
        await _send_media_by_type(bot, chat_id, m_type, f_id, "\n".join(lines)[:1024], reply_markup=kb)
        await asyncio.sleep(0.2)


async def _send_banned_users_screen(bot: Bot, chat_id: int, page: int = 0, edit_msg: Message | None = None) -> None:
    rows, total_cnt = await run_db(get_banned_users_page, page=page, page_size=8)
    btns: list[list[InlineKeyboardButton]] = []
    if not rows:
        txt = "Toplu Banli Listesi: Yasakli kullanici yok."
    else:
        lines = [f"<b>Toplu Banli Kullanicilar</b> (Toplam: {total_cnt})"]
        for uid, uname, fname, pts in rows:
            lines.append(f"• {fmt_copyable_user(uid, uname, fname)} ({fmt_pts(pts)}p)")
            btns.append([InlineKeyboardButton(text=f"Yasak Kaldir ({uid})", callback_data=f"unban_user:{uid}:{page}")])
        txt = "\n".join(lines)
    kb = with_back(btns, "menu:admin")
    if edit_msg:
        await edit_msg.edit_text(txt, parse_mode="HTML", reply_markup=kb)
    else:
        await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)


async def _send_role_delivery_history_items(bot: Bot, chat_id: int, pool_type: str, role_mode: str, count: int) -> None:
    logs = await run_db(get_role_delivery_logs, pool_type, count)
    pool_title = "Tribute Havuzu" if pool_type == "tribute" else "Yorumcu Havuzu"
    role_title = "Yapan" if role_mode == "yapan" else "Yaptiran"
    if not logs:
        await bot.send_message(chat_id=chat_id, text=f"{pool_title} ({role_title}) icin kayit bulunamadi.", reply_markup=with_back([], "apanel:gallery_hist"))
        return
    await bot.send_message(chat_id=chat_id, text=f"<b>{pool_title} — {role_title} Gecmisi</b> ({len(logs)} kayit):", parse_mode="HTML")
    for item in logs:
        log_id, src_sub_id, req_uid, req_uname, req_fname, exec_uid, exec_uname, exec_fname, deliv_type, deliv_file_id, deliv_cap, created_at = item
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        yaptiran_html = fmt_copyable_user(int(req_uid), req_uname, req_fname)
        yapan_html = fmt_copyable_user(int(exec_uid), exec_uname, exec_fname)
        p_line = f"Yapan: {yapan_html}\nYaptiran: {yaptiran_html}" if role_mode == "yapan" else f"Yaptiran: {yaptiran_html}\nYapan: {yapan_html}"
        if deliv_type == "comment_text" or not deliv_file_id:
            await bot.send_message(chat_id=chat_id, text=f"<b>[{pool_title} / {role_title}] #{log_id}</b>\n{p_line}\nTarih: {html.escape(ts)}\nYorum: {html.escape(deliv_cap or '-')}"[:4000], parse_mode="HTML")
        else:
            await _send_media_by_type(bot, chat_id, deliv_type, deliv_file_id, f"<b>[{pool_title} / {role_title}] #{log_id}</b>\n{p_line}\nTarih: {html.escape(ts)}"[:1024])
        await asyncio.sleep(0.25)


async def _send_pool_history_items(bot: Bot, chat_id: int, hist_type: str, count: int) -> None:
    rows = await run_db(get_pool_photos, hist_type, count)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Havuzda gosterilecek kayit bulunamadi.", reply_markup=with_back([], "apanel:gallery_hist"))
        return
    for sub_id, file_id, caption, status, o_uid, o_user, o_name, extra in rows:
        owner_html = fmt_copyable_user(int(o_uid), o_user, o_name) if o_uid else "-"
        ts = extra.strftime("%d.%m.%Y %H:%M") if hasattr(extra, "strftime") else str(extra)
        cap_html = f"<b>[{hist_type.upper()}] #{sub_id}</b> ({html.escape(str(status))})\nKisi: {owner_html}\nDetay: {html.escape(ts)}" + (f"\nNot: {html.escape(caption)}" if caption else "")
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML")
        await asyncio.sleep(0.25)


async def _send_gallery_hist_by_count(bot: Bot, chat_id: int, hist_type: str, count: int, role_mode: str | None = None) -> None:
    if hist_type in ("tribute", "commentator") and role_mode in ("yapan", "yaptiran"):
        await _send_role_delivery_history_items(bot, chat_id, hist_type, role_mode, count)
        return
    if hist_type in ("vip", "tribute", "commentator"):
        await _send_pool_history_items(bot, chat_id, hist_type, count)
        return
    if hist_type == "added":
        rows = await run_db(get_unique_added_photos, count)
        if not rows:
            await bot.send_message(chat_id=chat_id, text="Havuza eklenen resim bulunamadi.", reply_markup=with_back([], "apanel:gallery_hist"))
            return
        for sub_id, file_id, caption, status, is_vip, o_uid, o_user, o_name, created_at in rows:
            ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            cap_html = f"<b>[Havuza Eklenen] #{sub_id}</b> ({status}{' / VIP' if is_vip else ''})\nEkleyen: {fmt_copyable_user(int(o_uid), o_user, o_name)}\nTarih: {html.escape(ts)}" + (f"\nNot: {html.escape(caption)}" if caption else "")
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML")
            await asyncio.sleep(0.25)
    else:
        today_only = hist_type == "daily_removed"
        rows = await run_db(get_removed_pool_photos, count, today_only=today_only)
        if not rows:
            msg_txt = "Bugün havuzdan çıkan resim bulunmuyor." if today_only else "Havuzdan cikan onayli medya bulunamadi."
            await bot.send_message(chat_id=chat_id, text=msg_txt, reply_markup=with_back([], "apanel:gallery_hist"))
            return
        title = "Günlük Havuzdan Çıkanlar" if today_only else "Havuzdan Cikanlar"
        await bot.send_message(chat_id=chat_id, text=f"<b>{title}</b> ({len(rows)} kayıt):", parse_mode="HTML")
        for row in rows:
            sub_id = row["submission_id"]
            m_type = row["media_type"]
            file_id = row["file_id"]
            caption = row["caption"]
            is_vip = row["is_vip"]
            rec_uid = row["recipient_uid"]
            rec_user = row["recipient_user"]
            rec_name = row["recipient_name"]
            sent_time = row["sent_time"]
            log_id = row["log_id"]
            is_gifted = row["is_gifted"]
            ts = sent_time.strftime("%d.%m.%Y %H:%M") if hasattr(sent_time, "strftime") else str(sent_time)
            if is_gifted:
                alan_line = "Durum: <b>Toplu atıldı</b> (Tüm kullanıcılara hediye)"
            else:
                alan_line = f"Alan: {fmt_copyable_user(int(rec_uid), rec_user, rec_name)}" if rec_uid else "Alan: -"
            cap_html = (
                f"<b>[{title}] #{sub_id}</b> (Kayit #{log_id}{' / VIP' if is_vip else ''})\n"
                f"{alan_line}\nSaat: {html.escape(ts)}"
                + (f"\nNot: {html.escape(caption)}" if caption else "")
            )
            await _send_media_by_type(bot, chat_id, m_type, file_id, cap_html[:1024])
            await asyncio.sleep(0.2)


async def _send_gift_batch_6(bot: Bot, chat_id: int) -> None:
    photos = await run_db(get_gift_batch_head_and_tail, 3)
    if not photos:
        await bot.send_message(chat_id=chat_id, text="Hediye edilecek onayli foto kalmadi.", reply_markup=with_back([], "menu:admin"))
        return
    last_id: int | None = None
    for sub_id, file_id, caption, taraf in photos:
        last_id = sub_id
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"#{sub_id} Tum Uyeleri Hediye Et", callback_data=f"giftnow:{sub_id}")]])
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=f"<b>Hediye Adayi #{sub_id}</b> ({html.escape(taraf)})\nNot: {html.escape(caption or '-')}"[:1024], parse_mode="HTML", reply_markup=kb)
        await run_db(record_gifted_submission, sub_id)
        await asyncio.sleep(0.25)
    if last_id is not None:
        await bot.send_message(chat_id=chat_id, text=f"#{last_id} icin mesaj yazmak ister misin?", reply_markup=with_back([[InlineKeyboardButton(text="Mesaj Yaz", callback_data=f"giftask:write:{last_id}"), InlineKeyboardButton(text="Hemen Gonder", callback_data=f"giftask:skip:{last_id}")]], "menu:admin"))


async def gift_photo_to_all_users(bot: Bot, chat_id: int, sub_id: int, custom_note: str | None = None) -> None:
    photo_row = await run_db(get_photo_submission_by_id, sub_id)
    if not photo_row or photo_row[3] != "approved":
        await bot.send_message(chat_id=chat_id, text=f"#{sub_id} onayli foto bulunamadi.")
        return
    _, file_id, orig_cap, _ = photo_row
    user_ids = await run_db(get_active_recipient_user_ids)
    cap_html = "\n".join([x for x in [f"<b>Hediye #{sub_id}</b>", html.escape(custom_note or orig_cap or "")] if x])[:1024]
    sent = 0
    for uid in user_ids:
        try:
            sent_msg = await bot.send_photo(chat_id=uid, photo=file_id, caption=cap_html, parse_mode="HTML", protect_content=True)
            await run_db(record_delivery_message, sub_id, uid, getattr(sent_msg, "message_id", None))
            await run_db(record_gallery_sent, uid, sub_id)
            sent += 1
            await asyncio.sleep(0.08)
        except Exception:
            continue
    await run_db(record_gifted_submission, sub_id)
    await bot.send_message(chat_id=chat_id, text=f"Hediye #{sub_id} {sent}/{len(user_ids)} kisiye gonderildi.", reply_markup=with_back([], "menu:admin"))


async def broadcast_text_to_all(bot: Bot, chat_id: int, announcement: str) -> None:
    user_ids = await run_db(get_all_user_ids)
    sent = 0
    for uid in user_ids:
        try:
            await bot.send_message(chat_id=uid, text=f"Duyuru:\n{announcement}")
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            continue
    await bot.send_message(chat_id=chat_id, text=f"Duyuru {sent}/{len(user_ids)} kisiye gonderildi.", reply_markup=with_back([], "menu:admin"))


async def _start_admin_dm_session(bot: Bot, chat_id: int, target_uid: int) -> None:
    clear_pending_for_user(ADMIN_ID)
    pending_admin_dm_user[ADMIN_ID] = target_uid
    summary = await run_db(get_user_summary, target_uid)
    lbl = fmt_copyable_user(summary[0], summary[1], summary[2]) if summary else f"ID: {fmt_copyable_id(target_uid)}"
    await bot.send_message(chat_id=chat_id, text=f"{lbl} icin tek mesajlik sohbet ekranini actim.", parse_mode="HTML", reply_markup=with_back([], "menu:admin"))


async def _send_random_dist_menu(bot: Bot, chat_id: int, edit_msg: Message | None = None) -> None:
    is_running, interval_min, target_cnt = await run_db(get_random_dist_state)
    banned_rows = await run_db(get_random_banned_media, 100)
    txt = f"<b>Random Dagitim Paneli</b>\n• Durum: <b>{'CALISIYOR' if is_running else 'DURDURULDU'}</b>\n• Aralik: Her <b>{interval_min}</b> dk\n• Kisi: <b>{target_cnt}</b>\n• Medya: Fotoğraf + video (karışık)\n• Yasakli medya: <b>{len(banned_rows)}</b>\n\nYasak listesi yalnızca ücretsiz toplu dağıtımı etkiler; puanla satın alma ve diğer ücretli erişimler açıktır."
    kb = build_random_dist_keyboard(is_running)
    if edit_msg:
        await edit_msg.edit_text(txt, parse_mode="HTML", reply_markup=kb)
    else:
        await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)


def get_admin_daily_report() -> dict:
    """Bugünün medya akışını ve son 7 günün moderatör performansını döndürür."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE (created_at AT TIME ZONE 'Europe/Istanbul')::date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date),
                    COUNT(*) FILTER (WHERE status = 'pending'),
                    COUNT(*) FILTER (WHERE status = 'approved'),
                    COUNT(*) FILTER (WHERE status = 'rejected')
                FROM submissions;
                """
            )
            submitted_today, pending, approved, rejected = [int(v or 0) for v in cur.fetchone()]
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE action = 'approve'),
                    COUNT(*) FILTER (WHERE action = 'reject')
                FROM mod_media_actions
                WHERE (created_at AT TIME ZONE 'Europe/Istanbul')::date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date;
                """
            )
            mod_approved_today, mod_rejected_today = [int(v or 0) for v in cur.fetchone()]
            cur.execute(
                """
                SELECT u.user_id, COALESCE(u.full_name, u.username, u.user_id::text),
                       COUNT(*) FILTER (WHERE a.action = 'approve') AS approved_count,
                       COUNT(*) FILTER (WHERE a.action = 'reject') AS rejected_count
                FROM mod_media_actions a
                JOIN users u ON u.user_id = a.mod_user_id
                WHERE a.created_at >= NOW() - INTERVAL '7 days'
                GROUP BY u.user_id, u.full_name, u.username
                ORDER BY approved_count DESC, rejected_count DESC, u.user_id
                LIMIT 5;
                """
            )
            top_mods = cur.fetchall()
    return {
        'submitted_today': submitted_today, 'pending': pending, 'approved': approved,
        'rejected': rejected, 'mod_approved_today': mod_approved_today,
        'mod_rejected_today': mod_rejected_today, 'top_mods': top_mods,
    }


def get_system_health() -> tuple[bool, str, int]:
    """Database reachability and pending queue check; does not modify data."""
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
                cur.execute("SELECT COUNT(*) FROM submissions WHERE status = 'pending';")
                pending = int(cur.fetchone()[0] or 0)
        return True, 'Veritabanı bağlantısı başarılı', pending
    except Exception as exc:
        logger.exception("Sistem sağlık kontrolü başarısız")
        return False, str(exc)[:240], -1


async def _build_stats_html() -> str:
    s = await run_db(get_bot_stats)
    goal = await run_db(get_gallery_goal)
    ev_txt = "AKTİF" if is_event_active() else "Kapalı"
    return (
        "<b>Bot Istatistikleri</b>\n"
        f"• Etkinlik: <b>{ev_txt}</b> ({EVENT_BONUS_MULTIPLIER}x)\n"
        f"• Kullanici: {s['total_users']} (Yasakli: {s['banned_users']}, VIP: {s['vip_users']})\n"
        f"• Toplam puan: {fmt_pts(s['total_points'])} | Bakiye: {s['total_cash_try']:.2f} TL\n"
        f"• Standart onayli: {s['approved_photos']} foto, {s['approved_videos']} video | VIP: {s['vip_photos']} | Tribute: {s['tribute_photos']} | Yorumcu: {s['commentator_photos']}\n"
        f"• Bekleyen: {s['pending_subs']} | VIP: {s['pending_vip_subs']} | Basvuru: {s['pending_applications']} | Cekim: {s['pending_withdrawals']}\n"
        f"• Anketler: Açık {s['open_polls']} | Onay Bekleyen Foto {s['poll_pending_review']} | Kota {s['poll_photos_waiting']}/{POLL_PHOTO_BATCH_SIZE}\n"
        f"• İzlemedeki Foto: {s['watched_photos']} | Galeri hedefi: {s['approved_photos'] + s['vip_photos']}/{goal}\n"
        f"• Yeni kullanıcı: 24s {s['new_users_24h']} | 7g {s['new_users_7d']} | 30g {s['new_users_30d']}\n"
        f"• Aktif kullanıcı: 24s {s['active_users_24h']} | 7g {s['active_users_7d']}\n"
        f"• Galeri teslimi: 24s {s['deliveries_24h']} | 7g {s['deliveries_7d']} | 30g {s['deliveries_30d']}\n"
        f"• Mağaza: {s['shop_purchases']} satın alma | Harcanan {fmt_pts(s['shop_points_spent'])} puan"
    )


async def _send_pending_vip_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_vip_submissions, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Onay bekleyen VIP medya bulunmuyor.", reply_markup=with_back([], "menu:admin"))
        return
    for sub_id, uid, uname, fname, m_type, file_id, caption, f_unique_id in rows:
        dup = await run_db(find_existing_media_duplicate, file_id, f_unique_id)
        info = f"<b>Bekleyen VIP Medya #{sub_id}</b> [{m_type}]\nGonderen: {fmt_copyable_user(int(uid), uname, fname)}\nNot: {html.escape(caption or '-')}{_format_duplicate_warning_html(dup)}"
        await _send_media_by_type(bot, chat_id, m_type, file_id, info[:1024], reply_markup=build_vip_moderation_keyboard(int(sub_id), int(uid)))
        await asyncio.sleep(0.25)


async def _send_pending_arouse_to_admin(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_arouse_submissions, 20)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen azdirici oyun medyasi yok.", reply_markup=with_back([], "menu:admin"))
        return
    for game_sub_id, uid, uname, fname, m_type, file_id, caption, created_at in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        info = f"<b>Azdirici #{game_sub_id}</b> ({m_type})\nGonderen: {fmt_copyable_user(int(uid), uname, fname)}\nTarih: {html.escape(ts)}\nNot: {html.escape(caption or '-')}"
        await _send_media_by_type(bot, chat_id, m_type, file_id, info[:1024], reply_markup=build_arouse_verdict_keyboard(int(game_sub_id)))
        await asyncio.sleep(0.25)


async def _send_pending_media_batch(bot: Bot, chat_id: int, moderator_only: bool = False) -> None:
    rows = await run_db(get_pending_media_for_admin, 25)
    back_cb = "menu:main" if moderator_only else "menu:admin"
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Onay bekleyen icerik yok.", reply_markup=with_back([], back_cb))
        return
    for sub_id, uid, username, full_name, media_type, file_id, caption, is_trib, is_comm, f_unique_id, risk_score, risk_level in rows:
        tags = (" [TRIBUTE]" if is_trib else "") + (" [YORUMCU]" if is_comm else "")
        dup = await run_db(find_existing_media_duplicate, file_id, f_unique_id)
        risk_label = {"low": "DÜŞÜK", "medium": "ORTA", "high": "YÜKSEK"}.get(str(risk_level), "DÜŞÜK")
        risk_reasons = await run_db(get_submission_risk, int(sub_id))
        risk_detail = f"\n⚑ Risk: <b>{risk_label} ({int(risk_score)}/10)</b>" + (" — " + html.escape(", ".join(risk_reasons[2])) if risk_reasons[2] else "")
        info = f"<b>Bekleyen #{sub_id}</b> [{media_type}]{tags}{risk_detail}\nGonderen: {fmt_copyable_user(int(uid), username, full_name)}\nNot: {html.escape(caption or '-')}{_format_duplicate_warning_html(dup)}"
        await _send_media_by_type(bot, chat_id, media_type, file_id, info[:1024], reply_markup=build_moderation_keyboard(int(sub_id), media_type, owner_user_id=int(uid), moderator_only=moderator_only))
        await asyncio.sleep(0.25)


async def _send_pending_delete_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_delete_photos, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen silme talebi yok.", reply_markup=with_back([], "menu:admin"))
        return
    for req_id, sub_id, req_uid, req_user, req_name, reason, media_type, file_id, caption, sub_status in rows:
        info = f"<b>Silme Talebi #{req_id}</b> | Gonderi #{sub_id} ({sub_status})\nTalep Eden: {fmt_copyable_user(int(req_uid), req_user, req_name)}\nSebep: {html.escape(reason)}\nNot: {html.escape(caption or '-')}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Silmeyi Onayla", callback_data=f"delapprove:{req_id}"), InlineKeyboardButton(text="Reddet", callback_data=f"delreject:{req_id}")]])
        await _send_media_by_type(bot, chat_id, media_type, file_id, info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_user_submissions_visual(bot: Bot, chat_id: int, user_id: int) -> None:
    rows = await run_db(get_user_submissions_detailed, user_id, 10)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Henuz gonderin yok.", reply_markup=with_back([], "menu:gallery"))
        return
    for sub_id, media_type, file_id, caption, status, is_vip, is_trib, is_comm in rows:
        pool_tag = (" [VIP]" if is_vip else "") + (" [TRIBUTE]" if is_trib else "") + (" [YORUMCU]" if is_comm else "")
        cap_html = f"<b>{media_type.upper()} #{sub_id}</b> | {html.escape(status)}{pool_tag}" + (f"\n{html.escape(caption)}" if caption else "")
        await _send_media_by_type(bot, chat_id, media_type, file_id, cap_html[:1024], reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Silme Talebi", callback_data=f"delpick:{sub_id}")]]))
        await asyncio.sleep(0.2)


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    if await run_db(is_user_banned, uid):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, uid, message.from_user.username, message.from_user.full_name)
    raw_text = (message.text or "").strip()
    parts = raw_text.split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_") and parts[1][4:].isdigit():
        ref_uid = int(parts[1][4:])
        await run_db(attach_referrer_if_new, uid, ref_uid)
    clear_pending_for_user(uid)
    await _render_main_menu(bot, message.chat.id, uid, message.from_user.full_name)


@router.callback_query()
async def handle_all_callbacks(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user:
        return
    uid = callback.from_user.id
    data = callback.data or ""
    chat_id = callback.message.chat.id if callback.message else uid
    msg = callback.message

    if await run_db(is_user_banned, uid):
        await callback.answer("Hesabin bot kullanimina kapatilmistir.", show_alert=True)
        return

    await run_db(upsert_user, uid, callback.from_user.username, callback.from_user.full_name)

    # Moderatör callback'leri kendi prefix'lerinde işlenir; ana botun diğer
    # callback alanları (anket, oyun, galeri ve gelişmiş admin paneli) korunur.
    mod_route = (
        data == "menu:mod"
        or data.startswith(("mpanel:", "mticket:", "mev:", "media:"))
        or data == "apanel:mods"
        or data.startswith(("apanel:mod:", "apanel:mrv:", "apanel:mrvok:", "apanel:mh:"))
    )
    if mod_route:
        mod_profile = await run_db(_MODERATOR_NS["get_user_profile"], uid)
        is_mod = bool(mod_profile and mod_profile.get("mod"))
        await _MODERATOR_NS["handle_callbacks"](callback, bot, is_mod)
        return

    if data == "menu:main":
        clear_pending_for_user(uid)
        await callback.answer()
        await _render_main_menu(bot, chat_id, uid, callback.from_user.full_name, edit_msg=msg)
        return

    if data in ("simup:confirm", "simup:cancel"):
        draft = pending_similar_upload.pop(uid, None)
        await safe_delete_message(msg)
        if not draft:
            await callback.answer("Bekleyen yukleme bulunamadi.", show_alert=True)
            return
        if data == "simup:cancel":
            await callback.answer("Yukleme iptal edildi.", show_alert=True)
            await bot.send_message(chat_id=chat_id, text="Medya yukleme iptal edildi.", reply_markup=with_back([], "menu:send_media"))
            return
        up_mode, m_type, f_id, f_uid, cap = draft["mode"], draft["media_type"], draft["file_id"], draft.get("file_unique_id"), draft["caption"]
        dup_warn = _format_duplicate_warning_html(await run_db(find_existing_media_duplicate, f_id, f_uid))
        if up_mode == "vip":
            sub_id = await run_db(create_vip_pending_submission, uid, m_type, f_id, cap, f_uid)
            try:
                await _send_media_by_type(bot, ADMIN_ID, m_type, f_id, f"<b>Yeni VIP Medya #{sub_id}</b> [{m_type}]\nGonderen: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\nNot: {html.escape(cap or '-')}{dup_warn}"[:1024], reply_markup=build_vip_moderation_keyboard(sub_id, uid))
            except Exception:
                pass
            await callback.answer("VIP onay sirasina alindi.", show_alert=True)
            await bot.send_message(chat_id=chat_id, text=f"VIP medyan #{sub_id} alindi.", reply_markup=with_back([], "menu:send_media"))
            return
        sub_id = await run_db(create_submission, uid, m_type, f_id, cap, False, up_mode == "tribute", up_mode == "commentator", f_uid)
        await _MODERATOR_NS["notify_staff_media"](bot, sub_id, m_type, f_id, uid, callback.from_user.username, callback.from_user.full_name)
        await callback.answer("Gonderildi.", show_alert=True)
        await bot.send_message(chat_id=chat_id, text=f"Gonderin #{sub_id} alindi.", reply_markup=with_back([], "menu:send_media"))
        return

    if data == "menu:polls":
        clear_pending_for_user(uid)
        stats = await run_db(get_bot_stats)
        await callback.answer()
        txt = (
            "<b>Anketler</b>\n"
            f"• Açık Anket: <b>{stats.get('open_polls', 0)}</b> ({POLL_DURATION_HOURS} saat)\n"
            f"• Kota: <b>{stats.get('poll_photos_waiting', 0)}/{POLL_PHOTO_BATCH_SIZE}</b>\n"
            "• Eleme usulü: 2 resim gelir, seçtiğin kalır, seçilmeyen silinir."
        )
        rows = [[InlineKeyboardButton(text="Ankete Katıl", callback_data="poll:join_list")], [InlineKeyboardButton(text="Fotoğraf Ekle", callback_data="poll:add_photo")]]
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back(rows, "menu:main"))
        return

    if data == "poll:join_list":
        clear_pending_for_user(uid)
        open_polls = await run_db(get_recent_polls_db, 12, True)
        await callback.answer()
        if not open_polls:
            txt = "<b>Hazır Anketler</b>\nŞu an açık anket bulunmuyor."
            rows = [[InlineKeyboardButton(text="Fotoğraf Ekle", callback_data="poll:add_photo")]]
        else:
            txt = "<b>Hazır Anketler</b>\nKatılmak istediğin anketi seç:"
            rows = [[InlineKeyboardButton(text=f"#{pid} {q_txt[:38]}", callback_data=f"poll_view:{pid}:join")] for pid, q_txt, _, _ in open_polls]
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back(rows, "menu:polls"))
        return

    if data == "poll:add_photo":
        clear_pending_for_user(uid)
        pending_poll_photo_user.add(uid)
        stats = await run_db(get_bot_stats)
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>Anket İçin Fotoğraf Ekle</b>\nKota: <b>{stats.get('poll_photos_waiting', 0)}/{POLL_PHOTO_BATCH_SIZE}</b>\nFotoğrafını gönder:", parse_mode="HTML", reply_markup=with_back([], "menu:polls"))
        return

    if data.startswith("poll_view:"):
        parts = data.split(":")
        if len(parts) < 2 or not parts[1].isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        poll_id = int(parts[1])
        src_mode = parts[2] if len(parts) > 2 else "join"
        summary = await run_db(get_poll_summary_db, poll_id)
        await callback.answer()
        if not summary:
            if msg:
                await msg.edit_text("Anket bulunamadi.", reply_markup=with_back([], "poll:join_list"))
            return
        q_txt, opts, counts, is_open, expires_at = summary
        back_target = "pmng:history" if src_mode == "hist" else "poll:join_list"
        if msg:
            await msg.edit_text(_format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at), parse_mode="HTML", reply_markup=build_poll_keyboard(poll_id, opts, is_open, is_admin=is_admin_user(uid), back_cb=back_target))
        return

    if data.startswith("poll_open_pair:"):
        raw_pid = data.split(":", 1)[1]
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        poll_id = int(raw_pid)
        ok, err_msg = await _start_or_continue_bracket_poll(bot, chat_id, uid, poll_id)
        if not ok:
            await callback.answer(err_msg, show_alert=True)
            return
        await callback.answer()
        return

    if data.startswith("poll_cancel_view:"):
        parts = data.split(":", 2)
        raw_pid = parts[1] if len(parts) > 1 else ""
        raw_ids = parts[2] if len(parts) > 2 else ""
        await callback.answer()
        for token in raw_ids.split("_"):
            if token.isdigit():
                await safe_delete_by_id(bot, chat_id, int(token))
        if raw_pid.isdigit():
            poll_id = int(raw_pid)
            active_poll_brackets.pop((uid, poll_id), None)
            summary = await run_db(get_poll_summary_db, poll_id)
            if summary:
                q_txt, opts, counts, is_open, expires_at = summary
                await bot.send_message(chat_id=chat_id, text=_format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at), parse_mode="HTML", reply_markup=build_poll_keyboard(poll_id, opts, is_open, is_admin=is_admin_user(uid), back_cb="poll:join_list"))
                return
        await _render_main_menu(bot, chat_id, uid, callback.from_user.full_name)
        return

    if data.startswith("pbr_pick:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        poll_id, picked_idx = int(parts[1]), int(parts[2])
        key = (uid, poll_id)
        state = active_poll_brackets.get(key)
        if not state or not state.get("current_pair"):
            await callback.answer("Aktif eleme turu bulunamadi.", show_alert=True)
            return

        idx_a, idx_b = state["current_pair"]
        if picked_idx not in (idx_a, idx_b):
            await callback.answer("Bu turda geçerli bir seçim değil.", show_alert=True)
            return

        loser_idx = idx_b if picked_idx == idx_a else idx_a
        state["survivors"].append(picked_idx)
        state["eliminated"].append(loser_idx)
        state["round_num"] = int(state.get("round_num", 1)) + 1
        state["current_pair"] = None

        msg_ids = list(state.get("current_msg_ids") or [])
        if msg and getattr(msg, "message_id", None):
            mid = int(msg.message_id)
            msg_ids.extend([mid - 2, mid - 1, mid, mid + 1, mid + 2])
        for mid in set(msg_ids):
            if mid > 0:
                await safe_delete_by_id(bot, chat_id, mid)
        state["current_msg_ids"] = []

        # Mevcut tur bittiyse kalan survivor'larla yeni eleme turu başlat
        if not state["queue"]:
            if len(state["survivors"]) == 1:
                champion_idx = state["survivors"][0]
                active_poll_brackets.pop(key, None)
                ok, vote_msg = await run_db(cast_poll_vote_db, poll_id, uid, champion_idx)
                await callback.answer(vote_msg, show_alert=not ok)
                if ok:
                    photos = state["photos"]
                    champ_entry_id, _, _, _, champ_file_id, champ_cap = photos[champion_idx]
                    summary = await run_db(get_poll_summary_db, poll_id)
                    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Anketler Menüsü", callback_data="menu:polls")]])
                    champ_cap_html = (
                        f"<b>🏆 Anket #{poll_id} Şampiyonun!</b>\n"
                        f"Kazanan Foto: <b>#{champ_entry_id}</b> | Elendi: {len(state['eliminated'])} resim"
                        + (f"\n{html.escape(champ_cap)}" if champ_cap else "")
                    )
                    await bot.send_photo(chat_id=chat_id, photo=champ_file_id, caption=champ_cap_html[:1024], parse_mode="HTML", reply_markup=kb)
                    if summary:
                        q_txt, opts, counts, is_open, expires_at = summary
                        await bot.send_message(chat_id=chat_id, text=_format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at), parse_mode="HTML", reply_markup=build_poll_keyboard(poll_id, opts, is_open, is_admin=is_admin_user(uid), back_cb="poll:join_list"))
                return
            state["queue"] = list(state["survivors"])
            rng.shuffle(state["queue"])
            state["survivors"] = []

        ok_next, err_next = await _send_bracket_round_pair(bot, chat_id, uid, poll_id, state)
        await callback.answer("Seçildi, elenen silindi." if ok_next else err_next, show_alert=not ok_next)
        return

    if data.startswith("poll_pick:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        poll_id, opt_idx = int(parts[1]), int(parts[2])
        ok, vote_msg = await run_db(cast_poll_vote_db, poll_id, uid, opt_idx)
        await callback.answer(vote_msg, show_alert=not ok)
        if ok and msg:
            mid = int(msg.message_id)
            for cand_id in (mid - 2, mid - 1, mid, mid + 1, mid + 2):
                if cand_id > 0:
                    await safe_delete_by_id(bot, chat_id, cand_id)
            summary = await run_db(get_poll_summary_db, poll_id)
            if summary:
                q_txt, opts, counts, is_open, expires_at = summary
                await bot.send_message(chat_id=chat_id, text=_format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at), parse_mode="HTML", reply_markup=build_poll_keyboard(poll_id, opts, is_open, is_admin=is_admin_user(uid), back_cb="poll:join_list"))
        return

    if data.startswith("poll_close:"):
        if not is_admin_user(uid):
            await callback.answer("Sadece admin anket bitirebilir.", show_alert=True)
            return
        raw_pid = data.split(":", 1)[1]
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        await callback.answer()
        await _send_winner_to_admin_for_scoring(bot, chat_id, int(raw_pid))
        return

    if data.startswith("poll_del:"):
        if not is_admin_user(uid):
            await callback.answer("Sadece admin anket silebilir.", show_alert=True)
            return
        raw_pid = data.split(":", 1)[1]
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        poll_id = int(raw_pid)
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE poll_photo_entries SET poll_id = NULL WHERE poll_id = %s;", (poll_id,))
                cur.execute("DELETE FROM polls WHERE id = %s;", (poll_id,))
        await callback.answer("Anket silindi.", show_alert=True)
        if msg:
            await msg.edit_text(f"Anket #{poll_id} silindi.", reply_markup=with_back([], "apanel:poll_manage"))
        return

    if data.startswith("pphoto:"):
        if not is_admin_user(uid):
            await callback.answer("Sadece admin onaylayabilir.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz islem.", show_alert=True)
            return
        action, p_id = parts[1], int(parts[2])
        if action == "cancel":
            ok, sub_uid = await run_db(reject_poll_pending_photo, p_id)
            await callback.answer("İptal edildi." if ok else "Zaten işlenmiş.", show_alert=True)
            if ok and sub_uid:
                try:
                    await bot.send_message(chat_id=sub_uid, text=f"Anket için gönderdiğin fotoğraf (#{p_id}) iptal edildi.")
                except Exception:
                    pass
            await safe_delete_message(msg)
            return
        ok, status_msg, sub_uid, _, new_poll_id = await run_db(approve_poll_photo_and_maybe_open_poll, p_id)
        await callback.answer(status_msg, show_alert=True)
        if ok and sub_uid:
            try:
                await bot.send_message(chat_id=sub_uid, text=f"Anket fotoğrafın (#{p_id}) onaylandı! {status_msg}")
            except Exception:
                pass
        if ok and new_poll_id is not None:
            summary = await run_db(get_poll_summary_db, new_poll_id)
            if summary:
                q_txt, opts, counts, is_open, expires_at = summary
                await bot.send_message(chat_id=chat_id, text=_format_poll_text(new_poll_id, q_txt, opts, counts, is_open, expires_at), parse_mode="HTML", reply_markup=build_poll_keyboard(new_poll_id, opts, is_open, is_admin=True, back_cb="apanel:poll_manage"))
        await safe_delete_message(msg)
        return

    if data == "menu:send_media":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Gondermek istedigin medya turunu sec:", reply_markup=build_send_media_menu_keyboard())
        return

    if data.startswith("upload_mode:"):
        mode = data.split(":", 1)[1]
        if mode not in ("standard", "vip", "tribute", "commentator"):
            await callback.answer("Gecersiz mod.", show_alert=True)
            return
        if mode == "vip" and not await run_db(is_user_vip, uid):
            await callback.answer(RARE_BUTTON_DESCRIPTION, show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_user_upload_mode[uid] = mode
        labels = {
            "standard": f"Standart Medya (Onayda foto +{fmt_pts(PHOTO_REWARD_POINTS)}, video +{fmt_pts(VIDEO_REWARD_POINTS)}p)",
            "vip": "VIP Medya (VIP havuzuna gider, admin 1-5p verir)",
            "tribute": f"Tribute Yaptir (Tribute havuzuna gider, onayda +{fmt_pts(TRIBUTE_REWARD_POINTS)}p)",
            "commentator": f"Yorumcu Yaptir (Yorumcu havuzuna gider, onayda +{fmt_pts(COMMENTATOR_REWARD_POINTS)}p)",
        }
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>{labels[mode]}</b>\nSimdi fotograf veya video gonder:", parse_mode="HTML", reply_markup=with_back([], "menu:send_media"))
        return

    if data in ("tribute:start", "commentator:start"):
        role = "tribute" if data.startswith("tribute:") else "commentator"
        if not await run_db(has_role_access, uid, role):
            await callback.answer(f"{_role_meta(role)['label']} yetkin yok. Basvuru Yap menusunden basvurabilirsin.", show_alert=True)
            return
        clear_pending_for_user(uid)
        rerolls_left = await run_db(get_or_init_role_rerolls, uid, role)
        await callback.answer()
        await _send_random_role_candidate(bot, chat_id, role, rerolls_left)
        return

    if data.startswith(("tribute:reroll:", "commentator:reroll:")):
        parts = data.split(":")
        role = parts[0]
        if len(parts) != 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz istek.", show_alert=True)
            return
        curr_sub_id = int(parts[2])
        ok, left = await run_db(consume_role_reroll, uid, role)
        if not ok:
            await callback.answer("Baska Sec hakkin kalmadi. Kabul Et ile devam et.", show_alert=True)
            return
        await callback.answer(f"Kalan hak: {left}")
        await safe_delete_message(msg)
        await _send_random_role_candidate(bot, chat_id, role, left, exclude_sub_id=curr_sub_id)
        return

    if data.startswith(("tribute:accept:", "commentator:accept:")):
        parts = data.split(":")
        role = parts[0]
        if len(parts) != 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz istek.", show_alert=True)
            return
        sub_id = int(parts[2])
        src_item = await run_db(get_role_pool_source_by_id, role, sub_id)
        if not src_item:
            await callback.answer("Bu icerik artik havuzda yok.", show_alert=True)
            return
        _, req_uid, _, _, _ = src_item
        source_msg_id = int(msg.message_id) if msg else 0
        if role == "tribute":
            pending_tribute_delivery[uid] = (sub_id, req_uid, source_msg_id)
        else:
            pending_commentator_delivery[uid] = (sub_id, req_uid, source_msg_id)
        left = await run_db(get_or_init_role_rerolls, uid, role)
        if msg:
            try:
                await msg.edit_reply_markup(reply_markup=build_role_choice_keyboard(role, sub_id, left, accepted=True, source_msg_id=source_msg_id))
            except Exception:
                pass
        await callback.answer("Kabul edildi! Simdi gonderimini yap ve alttaki butona bas.", show_alert=True)
        return

    if data.startswith(("tribute:send_done:", "commentator:send_done:")):
        parts = data.split(":")
        role = parts[0]
        if len(parts) < 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz istek.", show_alert=True)
            return
        sub_id = int(parts[2])
        src_msg_id = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        pending_map = pending_tribute_delivery if role == "tribute" else pending_commentator_delivery
        if uid not in pending_map or pending_map[uid][0] != sub_id:
            await callback.answer("Once tributeyi/yorumu gonder.", show_alert=True)
            return
        _, req_uid, stored_src_id = pending_map.pop(uid)
        await run_db(grant_role_rerolls_after_completion, uid, role)
        await safe_delete_by_id(bot, chat_id, src_msg_id or stored_src_id)
        await safe_delete_message(msg)
        await callback.answer("Tamamlandi!", show_alert=True)
        await bot.send_message(chat_id=chat_id, text="Gonderimin tamamlandi! Haklarin yenilendi.", reply_markup=with_back([], "menu:main"))
        return

    if data == "menu:apply":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Basvuru Yap</b>\nHangi yetki/rol icin basvurmak istiyorsun?", parse_mode="HTML", reply_markup=build_application_type_keyboard())
        return

    if data.startswith("apply_role:"):
        role_type = data.split(":", 1)[1]
        if role_type not in ROLE_CONFIG:
            await callback.answer("Gecersiz basvuru turu.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_role_application_mode[uid] = role_type
        guide = "Foto + yorum yaz" if role_type == "commentator" else "Foto veya video gonder"
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>{_role_meta(role_type)['apply_label']}</b>\n{guide}:", parse_mode="HTML", reply_markup=with_back([], "menu:apply"))
        return

    if data.startswith("app_rev:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        action, app_id = parts[1], int(parts[2])
        approve = action == "app"
        ok, target_uid, role_type = await run_db(resolve_role_application, app_id, approve)
        if not ok or target_uid is None or role_type is None:
            await callback.answer("Basvuru zaten islenmis.", show_alert=True)
            return
        lbl = _role_meta(role_type)["label"]
        try:
            await bot.send_message(chat_id=target_uid, text=f"{lbl} basvurun (#{app_id}) {'ONAYLANDI!' if approve else 'REDDEDILDI.'}")
        except Exception:
            pass
        await callback.answer("Islem tamam.", show_alert=True)
        await safe_delete_message(msg)
        return

    if data.startswith("app_dm:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_id = data.split(":", 1)[1]
        if not raw_id.isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        app_row = await run_db(get_role_application_by_id, int(raw_id))
        if not app_row:
            await callback.answer("Basvuru bulunamadi.", show_alert=True)
            return
        await callback.answer()
        await _start_admin_dm_session(bot, chat_id, int(app_row[1]))
        return

    if data == "menu:games":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>Oyunlar Menusu</b>\n{AROUSE_GAME_DESCRIPTION}", parse_mode="HTML", reply_markup=build_games_menu_keyboard())
        return

    if data == "menu:gallery":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Galeri ve Nadir</b>", parse_mode="HTML", reply_markup=build_gallery_menu_keyboard())
        return

    if data == "menu:rewards":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Gorevler ve Puan</b>", parse_mode="HTML", reply_markup=build_rewards_menu_keyboard())
        return

    if data == "menu:profile_sup":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Profil ve Destek</b>", parse_mode="HTML", reply_markup=build_profile_support_keyboard())
        return

    if data == "menu:admin":
        if not is_admin_user(uid):
            await callback.answer("Bu panel sadece admine ozeldir.", show_alert=True)
            return
        clear_pending_for_user(uid)
        await callback.answer()
        stats_html = await _build_stats_html()
        if msg:
            await msg.edit_text(f"{stats_html}\n\n<b>Admin Paneli</b>", parse_mode="HTML", reply_markup=build_admin_panel_keyboard())
        return

    if data == "apanel:refresh":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer("Tazelendi.")
        stats_html = await _build_stats_html()
        if msg:
            try:
                await msg.edit_text(f"{stats_html}\n\n<b>Admin Paneli</b>", parse_mode="HTML", reply_markup=build_admin_panel_keyboard())
            except Exception:
                pass
        return

    if data in ("apanel:personal_media", "apanel:personal_clear"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        pending_admin_personal_media[uid] = {"step": "target", "mode": "set" if data.endswith("personal_media") else "clear"}
        await callback.answer()
        if msg:
            await msg.edit_text(
                "🎯 <b>Kişiye Özel Medya Havuzu</b>\n\n"
                "İşlem yapılacak kullanıcının Telegram ID numarasını yaz.",
                parse_mode="HTML", reply_markup=with_back([], "menu:admin")
            )
        return

    if data == "apanel:daily_report":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer("Rapor hazırlanıyor...")
        report = await run_db(get_admin_daily_report)
        top_lines = []
        for idx, row in enumerate(report['top_mods'], 1):
            mod_id, name, approved_cnt, rejected_cnt = row
            top_lines.append(
                f"{idx}. {html.escape(str(name))} (<code>{int(mod_id)}</code>) — "
                f"✅ {int(approved_cnt)} / ❌ {int(rejected_cnt)}"
            )
        top_text = "\n".join(top_lines) if top_lines else "Henüz moderatör işlemi kaydedilmemiş."
        report_text = (
            "<b>📊 Günlük Yönetim Raporu</b>\n"
            f"• Bugün gelen medya: <b>{report['submitted_today']}</b>\n"
            f"• Şu an bekleyen: <b>{report['pending']}</b>\n"
            f"• Toplam onaylı: <b>{report['approved']}</b> | Reddedilen: <b>{report['rejected']}</b>\n\n"
            "<b>Bugünkü moderatör işlemleri</b>\n"
            f"• Onay: <b>{report['mod_approved_today']}</b> | Red: <b>{report['mod_rejected_today']}</b>\n\n"
            "<b>Son 7 günün en aktif moderatörleri</b>\n" + top_text
        )
        if msg:
            await msg.edit_text(report_text, parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        else:
            await bot.send_message(chat_id=chat_id, text=report_text, parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:health":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer("Kontrol ediliyor...")
        healthy, detail, pending = await run_db(get_system_health)
        uptime_seconds = max(0, int(time.monotonic() - BOT_STARTED_MONOTONIC))
        hours, rem = divmod(uptime_seconds, 3600)
        minutes, seconds = divmod(rem, 60)
        status = "🟢 Sağlıklı" if healthy else "🔴 Sorun var"
        health_text = (
            "<b>🩺 Sistem Durumu</b>\n"
            f"• Bot: <b>{status}</b>\n"
            f"• Veritabanı: {html.escape(detail)}\n"
            f"• Bekleyen medya: <b>{pending if pending >= 0 else 'Kontrol edilemedi'}</b>\n"
            f"• Bu çalışma oturumundaki süre: <b>{hours}s {minutes}d {seconds}sn</b>\n"
            f"• Barındırma sağlık adresi: {'Etkin' if RENDER_EXTERNAL_URL else 'Ayarlanmamış'}"
        )
        if msg:
            await msg.edit_text(health_text, parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        else:
            await bot.send_message(chat_id=chat_id, text=health_text, parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:stats":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        if msg:
            await msg.edit_text(await _build_stats_html(), parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:pending_media":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_pending_media_batch(bot, chat_id, moderator_only=False)
        return

    if data == "apanel:pending_vip":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_pending_vip_batch(bot, chat_id)
        return

    if data == "apanel:pending_apps":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_pending_applications_batch(bot, chat_id)
        return

    if data == "apanel:pending_del":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_pending_delete_batch(bot, chat_id)
        return

    if data == "apanel:tickets":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_open_support_tickets(bot, chat_id)
        return

    if data == "apanel:withdrawals":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        rows = await run_db(get_pending_withdrawals, 20)
        await callback.answer()
        if not rows:
            await bot.send_message(chat_id=chat_id, text="Bekleyen cekim talebi yok.", reply_markup=with_back([], "menu:admin"))
            return
        for req_id, t_uid, t_uname, t_fname, pts_spent, amt_try, created_at in rows:
            ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            txt = f"<b>Cekim Talebi #{req_id}</b>\nKullanici: {fmt_copyable_user(int(t_uid), t_uname, t_fname)}\nTutar: <b>{float(amt_try):.2f} TL</b> ({fmt_pts(float(pts_spent))}p)\nTarih: {html.escape(ts)}"
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Onayla", callback_data=f"wres:app:{req_id}"), InlineKeyboardButton(text="Reddet (Iade)", callback_data=f"wres:rej:{req_id}")]])
            await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)
            await asyncio.sleep(0.15)
        return

    if data.startswith("wres:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        approve = parts[1] == "app"
        req_id = int(parts[2])
        ok, t_uid, amt = await run_db(resolve_withdrawal_request, req_id, approve)
        await callback.answer("Islem tamam." if ok else "Zaten islenmis.", show_alert=True)
        if ok and t_uid is not None:
            try:
                await bot.send_message(chat_id=t_uid, text=f"Cekim talebin (#{req_id}, {amt:.2f} TL) {'ONAYLANDI!' if approve else 'REDDEDILDI ve bakiyene iade edildi.'}")
            except Exception:
                pass
        await safe_delete_message(msg)
        return

    if data == "apanel:poll_manage":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        stats = await run_db(get_bot_stats)
        await callback.answer()
        txt = f"<b>Anket Yönetimi</b>\n• Açık Anket: <b>{stats.get('open_polls', 0)}</b>\n• Onay Bekleyen Foto: <b>{stats.get('poll_pending_review', 0)}</b>\n• Kota: <b>{stats.get('poll_photos_waiting', 0)}/{POLL_PHOTO_BATCH_SIZE}</b>"
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=build_poll_manage_keyboard())
        return

    if data == "pmng:pending_photos":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_pending_poll_photos_batch(bot, chat_id)
        return

    if data == "pmng:start_early":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        ok, status_msg, new_poll_id = await run_db(start_poll_early_db, uid)
        await callback.answer(status_msg, show_alert=True)
        if ok and new_poll_id is not None:
            summary = await run_db(get_poll_summary_db, new_poll_id)
            if summary:
                q_txt, opts, counts, is_open, expires_at = summary
                await bot.send_message(chat_id=chat_id, text=_format_poll_text(new_poll_id, q_txt, opts, counts, is_open, expires_at), parse_mode="HTML", reply_markup=build_poll_keyboard(new_poll_id, opts, is_open, is_admin=True, back_cb="apanel:poll_manage"))
        return

    if data == "pmng:history":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        recent_polls = await run_db(get_recent_polls_db, 12, False)
        await callback.answer()
        rows = [[InlineKeyboardButton(text=f"#{'ACIK' if is_open else 'BITTI'} {pid} {q_txt[:34]}", callback_data=f"phist_pick:{pid}")] for pid, q_txt, is_open, _ in recent_polls]
        rows.append([InlineKeyboardButton(text="Anket No Yazarak Gör", callback_data="pmng:hist_lookup")])
        if msg:
            await msg.edit_text("<b>Anket Geçmişi</b>\nİncelemek istediğin anketi seç:", parse_mode="HTML", reply_markup=with_back(rows, "apanel:poll_manage"))
        return

    if data == "pmng:hist_lookup":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_poll_history_lookup.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Geçmişini görmek istediğin anket numarasını yaz:", reply_markup=with_back([], "pmng:history"))
        return

    if data.startswith("phist_pick:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_pid = data.split(":", 1)[1]
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        await callback.answer()
        await _send_poll_history_detail(bot, chat_id, int(raw_pid))
        return

    if data == "pmng:finish_menu":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        open_polls = await run_db(get_recent_polls_db, 12, True)
        await callback.answer()
        rows = [[InlineKeyboardButton(text=f"Bitir: #{pid} {q_txt[:34]}", callback_data=f"poll_close:{pid}")] for pid, q_txt, _, _ in open_polls]
        rows.append([InlineKeyboardButton(text="Anket No Yazarak Bitir", callback_data="pmng:finish_lookup")])
        if msg:
            await msg.edit_text("<b>Anket Bitir</b>", parse_mode="HTML", reply_markup=with_back(rows, "apanel:poll_manage"))
        return

    if data == "pmng:finish_lookup":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_poll_finish_lookup.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Bitirmek istediğin anket numarasını yaz:", reply_markup=with_back([], "pmng:finish_menu"))
        return

    if data == "apanel:arouse_list":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_pending_arouse_to_admin(bot, chat_id)
        return

    if data == "apanel:users":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        users = await run_db(get_recent_users, 8)
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Kullanici ve VIP Yonetimi</b>", parse_mode="HTML", reply_markup=build_recent_users_keyboard(users))
        return

    if data == "uact_lookup":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_admin_dm_lookup.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Kullanici ID veya @kullanici_adi yaz:", reply_markup=with_back([], "apanel:users"))
        return

    if data.startswith("uact:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_t = data.split(":", 1)[1]
        if not raw_t.lstrip("-").isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        target_uid = int(raw_t)
        summary = await run_db(get_user_summary, target_uid)
        await callback.answer()
        if not summary:
            if msg:
                await msg.edit_text("Kullanici bulunamadi.", reply_markup=with_back([], "apanel:users"))
            return
        _, _, _, _, banned, _, is_vip, is_trib, is_comm, _, _, _ = summary
        if msg:
            await msg.edit_text(_format_user_manage_text(summary), parse_mode="HTML", reply_markup=build_user_manage_keyboard(target_uid, banned, is_vip, is_trib, is_comm))
        return

    if data.startswith("umg:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        if action == "dm" and len(parts) == 3 and parts[2].lstrip("-").isdigit():
            await callback.answer()
            await _start_admin_dm_session(bot, chat_id, int(parts[2]))
            return
        if len(parts) < 3 or not parts[2].lstrip("-").isdigit():
            await callback.answer("Gecersiz islem.", show_alert=True)
            return
        target_uid = int(parts[2])
        if action == "ban":
            await run_db(set_user_ban, target_uid, True)
        elif action == "unban":
            await run_db(set_user_ban, target_uid, False)
        elif action == "vip":
            await run_db(set_user_vip, target_uid, True)
        elif action == "unvip":
            await run_db(set_user_vip, target_uid, False)
        elif action == "trib_on":
            await run_db(set_user_role_flag, target_uid, "tribute", True)
        elif action == "trib_off":
            await run_db(set_user_role_flag, target_uid, "tribute", False)
        elif action == "comm_on":
            await run_db(set_user_role_flag, target_uid, "commentator", True)
        elif action == "comm_off":
            await run_db(set_user_role_flag, target_uid, "commentator", False)
        elif action in ("padd", "psub") and len(parts) == 4:
            amt = _parse_float(parts[3]) or 0.0
            await run_db(adjust_user_points, target_uid, amt if action == "padd" else -amt)
        summary = await run_db(get_user_summary, target_uid)
        await callback.answer("Guncellendi.")
        if summary and msg:
            _, _, _, _, banned, _, is_vip, is_trib, is_comm, _, _, _ = summary
            try:
                await msg.edit_text(_format_user_manage_text(summary), parse_mode="HTML", reply_markup=build_user_manage_keyboard(target_uid, banned, is_vip, is_trib, is_comm))
            except Exception:
                pass
        return

    if data == "apanel:user_info":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_admin_user_info_lookup.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Bilgisini gormek istedigin kullanicinin ID veya @kullanici_adi yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:quest_menu":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        users = await run_db(get_recent_users, 8)
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Kullaniciya Gorev Ver</b>", parse_mode="HTML", reply_markup=build_quest_target_keyboard(users))
        return

    if data == "qpick_lookup":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_quest_target_lookup.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Gorev verilecek kullanicinin ID veya @kullanici_adi yaz:", reply_markup=with_back([], "apanel:quest_menu"))
        return

    if data.startswith("qpick_uid:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_t = data.split(":", 1)[1]
        if not raw_t.lstrip("-").isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        target_uid = int(raw_t)
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>Gorev Puanini Sec</b> (Hedef: {fmt_copyable_id(target_uid)})", parse_mode="HTML", reply_markup=build_quest_points_keyboard(target_uid))
        return

    if data.startswith("qpts:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].lstrip("-").isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        target_uid = int(parts[1])
        pts_val = _parse_float(parts[2]) or 1.0
        clear_pending_for_user(uid)
        pending_quest_draft[uid] = {"target_uid": target_uid, "points": pts_val}
        pending_quest_title.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text(f"Hedef: {fmt_copyable_id(target_uid)} | Odul: +{fmt_pts(pts_val)}p\nGorev aciklamasini yaz:", parse_mode="HTML", reply_markup=with_back([], "apanel:quest_menu"))
        return

    if data.startswith("qpts_custom:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_t = data.split(":", 1)[1]
        if not raw_t.lstrip("-").isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_quest_draft[uid] = {"target_uid": int(raw_t), "points": 1.0}
        pending_quest_custom_pts.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Verilecek gorev puanini yaz:", reply_markup=with_back([], "apanel:quest_menu"))
        return

    if data == "apanel:banned_list":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_banned_users_screen(bot, chat_id, page=0, edit_msg=msg)
        return

    if data.startswith("unban_user:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].lstrip("-").isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        t_uid, page = int(parts[1]), int(parts[2]) if parts[2].isdigit() else 0
        await run_db(set_user_ban, t_uid, False)
        await callback.answer("Yasak kaldirildi.")
        await _send_banned_users_screen(bot, chat_id, page=page, edit_msg=msg)
        return

    if data == "apanel:gallery_hist":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Galeri Gecmisi</b>", parse_mode="HTML", reply_markup=build_gallery_history_menu_keyboard())
        return

    if data.startswith("gal_hist:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        hist_type = data.split(":", 1)[1]
        clear_pending_for_user(uid)
        pending_gallery_hist_type[uid] = hist_type
        await callback.answer()
        if hist_type in ("tribute", "commentator") and msg:
            await msg.edit_text(f"<b>{hist_type.capitalize()} Havuzu Gecmisi</b>\nKim icin bakmak istiyorsun?", parse_mode="HTML", reply_markup=build_pool_history_role_keyboard(hist_type))
            return
        pending_gallery_hist_count_admin.add(uid)
        max_hint = "100" if hist_type in ("removed", "daily_removed") else "50"
        if msg:
            await msg.edit_text(f"Kac tane gosterilsin? (1-{max_hint} arasi sayi yaz):", reply_markup=with_back([], "apanel:gallery_hist"))
        return

    if data.startswith("pool_hist_role:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3:
            await callback.answer("Gecersiz.", show_alert=True)
            return
        pool_type, role_mode = parts[1], parts[2]
        clear_pending_for_user(uid)
        pending_gallery_hist_type[uid] = pool_type
        pending_gallery_hist_sub_mode[uid] = role_mode
        pending_gallery_hist_count_admin.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Kac tane gosterilsin? (1-50 arasi sayi yaz):", reply_markup=with_back([], "apanel:gallery_hist"))
        return

    if data == "apanel:photo_lookup":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_photo_lookup_admin.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Gecmisini gormek istedigin fotografin numarasini yaz:", reply_markup=with_back([], "menu:admin"))
        return

    # --- 3. İZLEMEDEKİ FOTOLAR CALLBACK'LERİ ---
    if data == "apanel:watched_photos":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_watched_photos_report(bot, chat_id)
        return

    if data == "watch_photo_lookup":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_watch_photo_admin.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("İzlemeye almak istediğin fotoğrafın ID numarasını yaz:", reply_markup=with_back([], "apanel:watched_photos"))
        return

    if data.startswith("watch_photo:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_sid = data.split(":", 1)[1]
        if not raw_sid.isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        ok, res_msg = await run_db(add_watched_photo, int(raw_sid), uid)
        await callback.answer(res_msg, show_alert=True)
        return

    if data.startswith("unwatch_photo:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_sid = data.split(":", 1)[1]
        if not raw_sid.isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        removed = await run_db(remove_watched_photo, int(raw_sid))
        await callback.answer("İzlemeden çıkarıldı." if removed else "Kayıt bulunamadı.", show_alert=True)
        await safe_delete_message(msg)
        return

    if data.startswith("del_photo_all:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_sid = data.split(":", 1)[1]
        if not raw_sid.isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        sub_id = int(raw_sid)
        deleted_cnt = await purge_submission_everywhere(bot, sub_id)
        await callback.answer(f"#{sub_id} silindi ({deleted_cnt} mesaj).", show_alert=True)
        await safe_delete_message(msg)
        return

    if data == "apanel:random_dist":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_random_dist_menu(bot, chat_id, edit_msg=msg)
        return

    if data.startswith("rand_dist:") and data != "rand_dist:banned":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        act = data.split(":", 1)[1]
        if act == "start":
            await run_db(set_random_dist_running, True)
            await callback.answer("Random dagitim baslatildi.")
            await _send_random_dist_menu(bot, chat_id, edit_msg=msg)
        elif act == "stop":
            await run_db(set_random_dist_running, False)
            await callback.answer("Random dagitim durduruldu.")
            await _send_random_dist_menu(bot, chat_id, edit_msg=msg)
        elif act == "set_min":
            clear_pending_for_user(uid)
            pending_rand_interval_admin.add(uid)
            await callback.answer()
            if msg:
                await msg.edit_text("Kac dakikada bir dagitilsin? (1-1440):", reply_markup=with_back([], "apanel:random_dist"))
        elif act == "set_count":
            clear_pending_for_user(uid)
            pending_rand_count_admin.add(uid)
            await callback.answer()
            if msg:
                await msg.edit_text("Kac kisiye dagitilsin? (1-50):", reply_markup=with_back([], "apanel:random_dist"))
        return

    if data == "rand_dist:banned":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        rows = await run_db(get_random_banned_media, 50)
        kb_rows = [[InlineKeyboardButton(text=f"#{sid} ({mtype}) — Listeden çıkar", callback_data=f"rand_ban:remove:{sid}")] for sid, mtype, _cap, _created in rows]
        kb_rows.append([InlineKeyboardButton(text="➕ Medya ID'si ekle", callback_data="rand_ban:add")])
        lines = ["<b>Ücretsiz Random Dağıtım Yasaklı Listesi</b>", "Bu liste puanla satın almayı, VIP erişimini veya galeriyi engellemez."]
        lines.extend([f"• #{sid} — {mtype}" for sid, mtype, _cap, _created in rows] if rows else ["\nListe boş."])
        await callback.answer()
        if msg:
            await msg.edit_text("\n".join(lines)[:4000], parse_mode="HTML", reply_markup=with_back(kb_rows, "apanel:random_dist"))
        return

    if data == "rand_ban:add":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_random_ban_media_admin.add(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Ücretsiz random dağıtımından çıkarmak istediğin onaylı medya ID'sini yaz. Ücretli erişim etkilenmez.", reply_markup=with_back([], "rand_dist:banned"))
        return

    if data.startswith("rand_ban:remove:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_id = data.rsplit(":", 1)[-1]
        if not raw_id.isdigit():
            await callback.answer("Geçersiz medya ID.", show_alert=True)
            return
        removed = await run_db(remove_random_banned_media, int(raw_id), uid)
        await callback.answer("Yasak kaldırıldı." if removed else "Kayıt bulunamadı.", show_alert=True)
        rows = await run_db(get_random_banned_media, 50)
        kb_rows = [[InlineKeyboardButton(text=f"#{sid} ({mtype}) — Listeden çıkar", callback_data=f"rand_ban:remove:{sid}")] for sid, mtype, _cap, _created in rows]
        kb_rows.append([InlineKeyboardButton(text="➕ Medya ID'si ekle", callback_data="rand_ban:add")])
        if msg:
            await msg.edit_text("<b>Ücretsiz Random Dağıtım Yasaklı Listesi</b>\nYasaklanan içerikler ücretli erişime açık kalır.", parse_mode="HTML", reply_markup=with_back(kb_rows, "apanel:random_dist"))
        return

    if data == "apanel:gift_menu":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        await _send_gift_batch_6(bot, chat_id)
        return

    if data.startswith("giftnow:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        raw_sid = data.split(":", 1)[1]
        if not raw_sid.isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        await callback.answer("Hediye gonderiliyor...")
        await gift_photo_to_all_users(bot, chat_id, int(raw_sid), None)
        return

    if data.startswith("giftask:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        act, sub_id = parts[1], int(parts[2])
        if act == "skip":
            await callback.answer("Gonderiliyor...")
            await gift_photo_to_all_users(bot, chat_id, sub_id, None)
            return
        clear_pending_for_user(uid)
        pending_admin_gift_note_sub[uid] = sub_id
        await callback.answer()
        if msg:
            await msg.edit_text(f"#{sub_id} hediyesi icin mesaj yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:goal_menu":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_admin_goal_set.add(uid)
        cur_goal = await run_db(get_gallery_goal)
        await callback.answer()
        if msg:
            await msg.edit_text(f"Mevcut hedef: <b>{cur_goal}</b>\nYeni hedefi yaz:", parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:sys_menu":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Duyuru Menusu</b>", parse_mode="HTML", reply_markup=build_broadcast_menu_keyboard())
        return

    if data == "apanel:event_menu":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        active = is_event_active()
        await callback.answer()
        rows = [
            [InlineKeyboardButton(text="1 Saatlik Etkinlik Başlat", callback_data="ev_start:1"), InlineKeyboardButton(text="3 Saatlik Etkinlik Başlat", callback_data="ev_start:3")],
            [InlineKeyboardButton(text="Özel Saat Yaz", callback_data="ev_start:custom"), InlineKeyboardButton(text="Etkinliği Kapat", callback_data="ev_stop")],
        ]
        if msg:
            await msg.edit_text(f"<b>Saatlik Etkinlik</b>\nDurum: <b>{'AKTİF' if active else 'Kapalı'}</b> ({EVENT_BONUS_MULTIPLIER}x puan)", parse_mode="HTML", reply_markup=with_back(rows, "menu:admin"))
        return

    if data.startswith("ev_start:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        val = data.split(":", 1)[1]
        if val == "custom":
            clear_pending_for_user(uid)
            pending_event_hours_admin.add(uid)
            await callback.answer()
            if msg:
                await msg.edit_text("Etkinlik kaç saat sürsün? (1-72):", reply_markup=with_back([], "apanel:event_menu"))
            return
        hrs = int(val) if val.isdigit() else 1
        ends_dt = activate_timed_event(hrs)
        await callback.answer(f"{hrs} saatlik etkinlik başlatıldı!", show_alert=True)
        if msg:
            await msg.edit_text(f"Etkinlik aktif! Bitiş: <b>{ends_dt.strftime('%d.%m.%Y %H:%M UTC')}</b>", parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        return

    if data == "ev_stop":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        set_setting("event_active", "0")
        await callback.answer("Etkinlik kapatıldı.", show_alert=True)
        if msg:
            await msg.edit_text("Saatlik etkinlik kapatıldı.", reply_markup=with_back([], "menu:admin"))
        return

    if data.startswith("bcast:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        key = data.split(":", 1)[1]
        if key == "custom":
            clear_pending_for_user(uid)
            pending_admin_broadcast.add(uid)
            await callback.answer()
            if msg:
                await msg.edit_text("Duyuru metnini yaz:", reply_markup=with_back([], "apanel:sys_menu"))
            return
        text_map = QUICK_ANNOUNCEMENTS.get(key)
        if not text_map:
            await callback.answer("Gecersiz.", show_alert=True)
            return
        await callback.answer("Gonderiliyor...")
        await broadcast_text_to_all(bot, chat_id, text_map)
        return

    if data == "apanel:reset_ask":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer()
        if msg:
            await msg.edit_text("<b>DIKKAT:</b> Tum puanlar sifirlansin mi?", parse_mode="HTML", reply_markup=build_reset_confirm_keyboard())
        return

    if data == "apanel:reset_yes":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        cnt = await run_db(reset_all_points)
        await callback.answer("Sifirlandi.", show_alert=True)
        if msg:
            await msg.edit_text(f"{cnt} kullanicinin puani sifirlandi.", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:reset_no":
        await callback.answer("Vazgecildi.")
        if msg:
            await msg.edit_text("Sifirlama iptal edildi.", reply_markup=with_back([], "menu:admin"))
        return

    if data.startswith("game:"):
        g = data.split(":", 1)[1]
        await callback.answer()
        if g == "box":
            await _run_mystery_box(bot, chat_id, uid, prev_msg=msg)
        elif g == "wheel":
            await _run_wheel_game(bot, chat_id, uid, prev_msg=msg)
        elif g == "highlow":
            await _start_highlow_game(bot, chat_id, uid, prev_msg=msg)
        elif g == "dice":
            await _run_dice_game(bot, chat_id, uid, prev_msg=msg)
        elif g == "reflex":
            await _start_reflex_game(bot, chat_id, uid, prev_msg=msg)
        elif g == "numpick":
            await _start_number_pick_flow(bot, chat_id, uid)
        elif g == "arouse":
            await _start_arouse_game_flow(bot, chat_id, uid)
        return

    if data.startswith("hl:"):
        await _resolve_highlow_choice(callback, bot, data.split(":", 1)[1])
        return

    if data == "reflex:hit":
        await _resolve_reflex_hit(callback, bot)
        return

    if data.startswith("pick_media:"):
        m_type = data.split(":", 1)[1]
        ok, err_msg = await _deliver_standard_media(bot, uid, chat_id, m_type)
        if not ok:
            await callback.answer(err_msg, show_alert=True)
            return
        await callback.answer()
        return

    if data == "vip:rare_open":
        await callback.answer()
        await _deliver_rare_vip_photo(bot, chat_id, uid)
        return

    if data == "gal:goal":
        goal = await run_db(get_gallery_goal)
        stats = await run_db(get_bot_stats)
        cur_cnt = stats["approved_photos"] + stats["vip_photos"]
        pct = min(100.0, round((cur_cnt / goal) * 100, 1)) if goal > 0 else 0.0
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>Galeri Hedefi</b>\nMevcut: <b>{cur_cnt}</b> / {goal} (%{pct})", parse_mode="HTML", reply_markup=with_back([], "menu:gallery"))
        return

    if data == "gal:mysubs":
        await callback.answer()
        await _send_user_submissions_visual(bot, chat_id, uid)
        return

    if data == "gal:myhist":
        await callback.answer()
        await _send_user_gallery_history(bot, chat_id, uid)
        return

    if data.startswith("delpick:"):
        raw_sid = data.split(":", 1)[1]
        if not raw_sid.isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        sub_id = int(raw_sid)
        sub_row = await run_db(get_submission_for_user, sub_id, uid)
        if not sub_row:
            await callback.answer("Gonderi bulunamadi.", show_alert=True)
            return
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text=f"Gonderi #{sub_id} icin silme sebebi sec:", reply_markup=build_delete_reason_keyboard(sub_id))
        return

    if data.startswith("delreason:"):
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        sub_id, reason_key = int(parts[1]), parts[2]
        if reason_key == "custom":
            clear_pending_for_user(uid)
            pending_custom_delete_sub[uid] = sub_id
            await callback.answer()
            if msg:
                await msg.edit_text(f"Gonderi #{sub_id} icin silme sebebini yaz:", reply_markup=with_back([], "gal:mysubs"))
            return
        reason_txt = DELETE_REASONS.get(reason_key, "Kaldirilmasini istiyorum")
        req_id = await run_db(create_delete_request, sub_id, uid, reason_txt)
        try:
            await bot.send_message(chat_id=ADMIN_ID, text=f"Yeni silme talebi #{req_id} (Gonderi #{sub_id}) — Sebep: {reason_txt}")
        except Exception:
            pass
        await callback.answer("Silme talebi alindi.", show_alert=True)
        if msg:
            await msg.edit_text(f"Silme talebin #{req_id} admin onayina gonderildi.", reply_markup=with_back([], "gal:mysubs"))
        return

    if data.startswith("mcomment:"):
        raw_sid = data.split(":", 1)[1]
        if not raw_sid.isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_user_media_comment_sub[uid] = int(raw_sid)
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text=f"Medya #{raw_sid} icin yorumunu yaz:", reply_markup=with_back([], "menu:main"))
        return

    if data == "shop:open":
        products = await run_db(get_shop_products, True)
        rows = [[InlineKeyboardButton(text=f"{title} — {fmt_pts(price)}p", callback_data=f"shop:buy:{code}")] for code, title, _desc, price, _kind, _active in products]
        lines = ["<b>🛒 Puan Mağazası</b>", "Puanlarınla ürün satın alabilirsin."]
        lines.extend([f"• <b>{html.escape(title)}</b> — {fmt_pts(price)}p\n  {html.escape(desc)}" for _code, title, desc, price, _kind, _active in products])
        await callback.answer()
        if msg:
            await msg.edit_text("\n".join(lines)[:4000], parse_mode="HTML", reply_markup=with_back(rows, "menu:rewards"))
        return

    if data.startswith("shop:buy:"):
        code = data.split(":", 2)[2]
        ok, result_text, balance = await run_db(purchase_shop_product, uid, code)
        await callback.answer(result_text, show_alert=True)
        if msg:
            await msg.edit_text(f"{html.escape(result_text)}\nGüncel puan: <b>{fmt_pts(balance)}</b>", parse_mode="HTML", reply_markup=with_back([[InlineKeyboardButton(text="Mağazaya dön", callback_data="shop:open")]], "menu:rewards"))
        return

    if data == "shop:history":
        rows = await run_db(get_shop_purchase_history, uid, 10)
        lines = ["<b>Satın Alma Geçmişim</b>"]
        lines.extend([f"• {html.escape(title)} — {fmt_pts(price)}p — {created.strftime('%d.%m.%Y %H:%M') if hasattr(created, 'strftime') else html.escape(str(created))}" for title, price, created in rows] if rows else ["Henüz satın alma bulunmuyor."])
        await callback.answer()
        if msg:
            await msg.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=with_back([], "menu:rewards"))
        return

    if data == "apanel:backup":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        if not backup_storage_ready():
            await callback.answer("Yedek depolama ayarlanmamış.", show_alert=True)
            if msg:
                await msg.edit_text(
                    "<b>Veritabanı Yedekleme</b>\nHenüz aktif değil. Render ortam değişkenlerine BACKUP_S3_BUCKET, BACKUP_S3_ACCESS_KEY ve BACKUP_S3_SECRET_KEY eklenmeli. İsteğe bağlı BACKUP_S3_ENDPOINT ve BACKUP_S3_REGION tanımlanabilir. Ayrıca pg_dump / pg_restore kurulu olmalı.",
                    parse_mode="HTML", reply_markup=with_back([], "menu:admin"),
                )
            return
        backups = await run_db(list_database_backups, 10)
        rows = [[InlineKeyboardButton(text=f"Geri yükle: {key.split('/')[-1]} ({size // 1024} KB)", callback_data=f"backup:restore:{key}")] for key, _dt, size in backups]
        rows.insert(0, [InlineKeyboardButton(text="Şimdi yedek al", callback_data="backup:now")])
        lines = ["<b>Veritabanı Yedekleme</b>", "Otomatik yedek: Her gün 04:00 (Türkiye saati). Son 7 günlük ve 4 haftalık yedek korunur."]
        lines.extend([f"• {key.split('/')[-1]} — {dt.strftime('%d.%m.%Y %H:%M') if hasattr(dt, 'strftime') else 'tarih yok'}" for key, dt, _size in backups] if backups else ["Henüz yedek bulunmuyor."])
        await callback.answer()
        if msg:
            await msg.edit_text("\n".join(lines)[:4000], parse_mode="HTML", reply_markup=with_back(rows, "menu:admin"))
        return

    if data == "backup:now":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        await callback.answer("Yedek alınıyor...", show_alert=True)
        ok, msg_text, _size = await run_db(create_database_backup)
        if msg:
            await msg.edit_text(html.escape(msg_text), reply_markup=with_back([], "apanel:backup"))
        return

    if data.startswith("backup:restore:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        key = data[len("backup:restore:"):]
        pending_restore_backup_admin[uid] = key
        await callback.answer("Onay bekleniyor.", show_alert=True)
        if msg:
            await msg.edit_text(
                f"<b>DİKKAT: Veritabanı geri yüklenecek.</b>\nSeçilen yedek: <code>{html.escape(key)}</code>\nÖnce mevcut veritabanının yeni bir yedeği alınacak. Ardından mevcut veriler seçilen yedekle değiştirilecek. Devam etmek istiyor musun?",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Evet, geri yükle", callback_data="backup:confirm"), InlineKeyboardButton(text="İptal", callback_data="apanel:backup")]]),
            )
        return

    if data == "backup:confirm":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        key = pending_restore_backup_admin.pop(uid, None)
        if not key:
            await callback.answer("Bekleyen geri yükleme bulunamadı.", show_alert=True)
            return
        await callback.answer("Geri yükleme başlatıldı...", show_alert=True)
        ok, msg_text = await run_db(restore_database_backup, key)
        if msg:
            await msg.edit_text(html.escape(msg_text), reply_markup=with_back([], "menu:admin" if ok else "apanel:backup"))
        return

    if data == "apanel:shop":
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        products = await run_db(get_shop_products, False)
        rows = [[InlineKeyboardButton(text=f"{title}: {fmt_pts(price)}p — fiyatı değiştir", callback_data=f"shopadmin:price:{code}")] for code, title, _desc, price, _kind, _active in products]
        await callback.answer()
        if msg:
            await msg.edit_text("<b>Puan Mağazası Yönetimi</b>\nFiyatını değiştirmek istediğin ürünü seç.", parse_mode="HTML", reply_markup=with_back(rows, "menu:admin"))
        return

    if data.startswith("shopadmin:price:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        code = data.split(":", 2)[2]
        if not any(p[0] == code for p in await run_db(get_shop_products, False)):
            await callback.answer("Ürün bulunamadı.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_shop_price_admin[uid] = code
        await callback.answer()
        if msg:
            await msg.edit_text("Yeni puan fiyatını yaz (0-1000000).", reply_markup=with_back([], "apanel:shop"))
        return

    if data == "rew:quests":
        stats = await run_db(get_quest_stats, uid)
        custom_quests = await run_db(get_active_quests_for_user, uid)
        d_plays, w_plays, w_subs, p_votes = stats
        lines = [
            "<b>Gorevler</b>",
            f"• Gunluk oyun: {d_plays}/5 | Haftalik oyun: {w_plays}/20",
            f"• Haftalik onayli medya: {w_subs}/3 | Anket oyu: {p_votes}/3",
        ]
        rows: list[list[InlineKeyboardButton]] = []
        daily_tasks = await run_db(get_daily_task_status, uid)
        lines.append("\n<b>Günlük Görevler:</b>")
        for code, title, progress, goal, reward, claimed in daily_tasks:
            state_text = "Ödül alındı" if claimed else f"{progress}/{goal}"
            lines.append(f"• {html.escape(title)} — {state_text} (+{fmt_pts(reward)}p)")
            if progress >= goal and not claimed:
                rows.append([InlineKeyboardButton(text=f"Ödülü Al: {title[:25]}", callback_data=f"task:claim:{code}")])
        if custom_quests:
            lines.append("\n<b>Sana Atanan Gorevler:</b>")
            for qid, qtitle, qpts in custom_quests:
                lines.append(f"• #{qid} {html.escape(qtitle)} (+{fmt_pts(qpts)}p)")
                rows.append([InlineKeyboardButton(text=f"Gorev #{qid} Tamamladim", callback_data=f"qdone:{qid}")])
        await callback.answer()
        if msg:
            await msg.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=with_back(rows, "menu:rewards"))
        return

    if data.startswith("task:claim:"):
        task_code = data.split(":", 2)[2]
        ok, result_text, balance = await run_db(claim_daily_task, uid, task_code)
        await callback.answer(result_text, show_alert=True)
        daily_tasks = await run_db(get_daily_task_status, uid)
        lines = ["<b>Günlük Görevler</b>"]
        rows = []
        for code, title, progress, goal, reward, claimed in daily_tasks:
            lines.append(f"• {html.escape(title)} — {'Ödül alındı' if claimed else f'{progress}/{goal}'} (+{fmt_pts(reward)}p)")
            if progress >= goal and not claimed:
                rows.append([InlineKeyboardButton(text=f"Ödülü Al: {title[:25]}", callback_data=f"task:claim:{code}")])
        lines.append(f"\nGüncel puan: <b>{fmt_pts(balance)}</b>")
        if msg:
            await msg.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=with_back(rows, "rew:quests"))
        return

    if data.startswith("qdone:"):
        raw_qid = data.split(":", 1)[1]
        if not raw_qid.isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        qid = int(raw_qid)
        ok, qtitle, qpts = await run_db(mark_quest_pending_review, qid, uid)
        if not ok:
            await callback.answer("Gorev bulunamadi.", show_alert=True)
            return
        try:
            await bot.send_message(chat_id=ADMIN_ID, text=f"Gorev Tamamlandi Bildirimi #{qid} — Kullanici: {fmt_copyable_id(uid)} | Odul: +{fmt_pts(qpts)}p", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Onayla", callback_data=f"qrev:app:{qid}"), InlineKeyboardButton(text="Reddet", callback_data=f"qrev:rej:{qid}")]]))
        except Exception:
            pass
        await callback.answer("Admin onayina gonderildi.", show_alert=True)
        return

    if data.startswith("qrev:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            await callback.answer("Gecersiz.", show_alert=True)
            return
        approve, qid = parts[1] == "app", int(parts[2])
        ok, q_uid, q_title, q_pts = await run_db(resolve_user_quest, qid, approve)
        if not ok or q_uid is None:
            await callback.answer("Gorev bulunamadi.", show_alert=True)
            return
        try:
            await bot.send_message(chat_id=q_uid, text=f"Gorev #{qid} {'ONAYLANDI! +' + fmt_pts(q_pts) + ' puan eklendi.' if approve else 'REDDEDILDI.'}")
        except Exception:
            pass
        await callback.answer("Islem tamam.", show_alert=True)
        await safe_delete_message(msg)
        return

    if data == "rew:daily":
        ok, _, status_msg = await run_db(claim_daily_reward, uid)
        await callback.answer(status_msg, show_alert=True)
        return

    if data == "rew:share":
        await callback.answer()
        if msg:
            await msg.edit_text("Grubu paylastiktan sonra asagidaki butona bas:", reply_markup=build_share_keyboard())
        return

    if data == "claim_share":
        ok, _, status_msg = await run_db(claim_share_reward, uid)
        await callback.answer(status_msg, show_alert=True)
        return

    if data == "rew:my_points":
        pts = await run_db(get_user_points, uid)
        summary = await run_db(get_user_summary, uid)
        cash_try = float(summary[11]) if summary else 0.0
        rank, total = await run_db(get_user_rank, uid)
        await callback.answer(f"Puan: {fmt_pts(pts)} | Bakiye: {cash_try:.2f} TL | Sira: #{rank or '-'} / {total}", show_alert=True)
        return

    if data == "rew:referral":
        me = await bot.get_me()
        ref_link = f"https://t.me/{me.username}?start=ref_{uid}" if me.username else f"ID: {uid}"
        ref_cnt = await run_db(get_referral_count, uid)
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>Davet Linkin</b>\n<code>{html.escape(ref_link)}</code>\nDavet edilen: <b>{ref_cnt}</b> | Odul: <b>+{fmt_pts(REFERRAL_REWARD_POINTS)}p</b>", parse_mode="HTML", reply_markup=with_back([], "menu:rewards"))
        return

    if data == "rew:event":
        active = is_event_active()
        ends_raw = get_setting("event_ends_at") if active else None
        txt = f"Saatlik Etkinlik: <b>{'AKTİF' if active else 'Kapalı'}</b> ({EVENT_BONUS_MULTIPLIER}x puan)" + (f"\nBitiş: {html.escape(ends_raw)}" if ends_raw else "")
        await callback.answer()
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back([], "menu:rewards"))
        return

    if data == "rew:convert_cash":
        clear_pending_for_user(uid)
        pending_points_convert.add(uid)
        pts = await run_db(get_user_points, uid)
        await callback.answer()
        if msg:
            await msg.edit_text(f"<b>Puanı Paraya Çevir</b>\nKur: <b>{fmt_pts(POINTS_PER_TRY)} puan = 1.00 TL</b>\nMevcut puan: <b>{fmt_pts(pts)}</b>\nÇevirmek istediğin puanı yaz:", parse_mode="HTML", reply_markup=with_back([], "menu:rewards"))
        return

    if data == "rew:withdraw_cash":
        ok, status_msg, _ = await run_db(create_withdrawal_request_from_balance, uid)
        await callback.answer(status_msg, show_alert=True)
        if ok:
            try:
                await bot.send_message(chat_id=ADMIN_ID, text=f"Yeni bakiye cekim talebi — Kullanici: {fmt_copyable_id(uid)} | {html.escape(status_msg)}", parse_mode="HTML")
            except Exception:
                pass
        return

    if data == "psup:profile":
        summary = await run_db(get_user_summary, uid)
        pending_c, approved_c, rejected_c = await run_db(get_user_submission_counts, uid)
        rank, total = await run_db(get_user_rank, uid)
        pts = float(summary[3]) if summary else 0.0
        cash_try = float(summary[11]) if summary else 0.0
        streak = int(summary[5]) if summary else 0
        is_vip = bool(summary[6]) if summary else False
        is_trib = bool(summary[7]) if summary else False
        is_comm = bool(summary[8]) if summary else False
        txt = (
            f"<b>Profilim</b>\n• Puan: {fmt_pts(pts)} | Bakiye: {cash_try:.2f} TL | Sira: #{rank or '-'} / {total}\n"
            f"• Seri: {streak}g | VIP: {'Evet' if is_vip else 'Hayir'} | Tribute: {'Evet' if is_trib else 'Hayir'} | Yorumcu: {'Evet' if is_comm else 'Hayir'}\n"
            f"• Gonderiler: Onayli {approved_c}, Bekleyen {pending_c}, Red {rejected_c}"
        )
        await callback.answer()
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back([], "menu:profile_sup"))
        return

    if data == "psup:rules":
        txt = (
            f"<b>Kurallar ve Puanlar</b>\n"
            f"• Foto +{fmt_pts(PHOTO_REWARD_POINTS)}p, Video +{fmt_pts(VIDEO_REWARD_POINTS)}p | Nadir foto: {fmt_pts(VIP_COST_POINTS)}p\n"
            f"• Anketler {POLL_DURATION_HOURS} saatlik eleme usulüdür; katılım +{fmt_pts(POLL_PARTICIPATION_POINTS)}p\n"
            f"• {fmt_pts(POINTS_PER_TRY)} puan = 1 TL | Min çekim: {MIN_WITHDRAW_TRY:.2f} TL"
        )
        await callback.answer()
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back([], "menu:profile_sup"))
        return

    if data == "psup:support":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Kategori sec:", reply_markup=build_support_category_keyboard())
        return

    if data.startswith("supcat:"):
        cat = data.split(":", 1)[1]
        if cat not in SUPPORT_CATEGORIES:
            await callback.answer("Gecersiz kategori.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_support_category[uid] = cat
        await callback.answer()
        if msg:
            await msg.edit_text(f"{SUPPORT_CATEGORIES[cat]} mesajini yaz:", reply_markup=with_back([], "psup:support"))
        return

    if data.startswith(("delapprove:", "delreject:")):
        if not is_admin_user(uid):
            await callback.answer("Bu işlem yalnızca yönetici tarafından yapılabilir.", show_alert=True)
            return
        request_id = int(data.split(":", 1)[1])
        approve_delete = data.startswith("delapprove:")
        ok, result_text, sub_id, requester_id = await run_db(resolve_delete_request, request_id, approve_delete)
        if not ok:
            await callback.answer(result_text, show_alert=True)
            return
        if approve_delete and sub_id is not None:
            removed = await purge_submission_everywhere(bot, sub_id)
            result_text = f"Silme talebi #{request_id} onaylandı. Medya #{sub_id} kaldırıldı ({removed} dağıtım mesajı silindi)."
        if requester_id:
            with suppress(Exception):
                user_text = (f"Silme talebin #{request_id} onaylandı; medya kaldırıldı." if approve_delete
                             else f"Silme talebin #{request_id} reddedildi; medyan galeride kalmaya devam ediyor.")
                await bot.send_message(chat_id=requester_id, text=user_text)
        if msg:
            with suppress(Exception):
                status_line = "\n\n<b>İŞLEM: SİLME ONAYLANDI</b>" if approve_delete else "\n\n<b>İŞLEM: TALEP REDDEDİLDİ</b>"
                await msg.edit_caption(caption=((msg.caption or "") + status_line)[:1024], parse_mode="HTML", reply_markup=None)
        await callback.answer("Silme talebi onaylandı." if approve_delete else "Silme talebi reddedildi.", show_alert=True)
        return

    if data.startswith(("approve:", "approve_vip:", "approve_tribute:", "approve_commentator:")):
        if not can_moderate_media(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        action, sub_id = parts[0], int(parts[1])
        if is_moderator_only(uid) and action != "approve":
            await callback.answer("Moderatörlerin yalnızca normal onay yetkisi vardır.", show_alert=True)
            return
        custom_pts = _parse_float(parts[2]) if len(parts) > 2 else None
        vip_pool = action == "approve_vip"
        ok, target_uid, m_type, f_id, cap, reward, surprise_hit = await run_db(approve_submission_and_get_media, sub_id, custom_pts, vip_pool)
        if not ok or target_uid is None:
            await callback.answer("Zaten islenmis.", show_alert=True)
            return
        if action == "approve_commentator":
            await run_db(mark_submission_commentator_pool, sub_id)
        if action == "approve":
            await publish_to_channel(bot, sub_id, m_type, f_id, cap)
        try:
            extra = f" (+{fmt_pts(SURPRISE_BONUS_POINTS)} sürpriz!)" if surprise_hit else ""
            await bot.send_message(chat_id=target_uid, text=f"Gonderin #{sub_id} onaylandi! +{fmt_pts(reward)} puan{extra}")
        except Exception:
            pass
        await callback.answer("Onaylandi.")
        if msg:
            with suppress(Exception):
                await msg.edit_caption(caption=((msg.caption or "") + "\n\n<b>İŞLEM: ONAYLANDI</b>")[:1024], parse_mode="HTML", reply_markup=None)
        return

    if data.startswith("reject:"):
        if not can_moderate_media(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        sub_id = int(data.split(":", 1)[1])
        ok, target_uid = await run_db(reject_submission, sub_id)
        if not ok:
            await callback.answer("Zaten islenmis.", show_alert=True)
            return
        if target_uid:
            try:
                await bot.send_message(chat_id=target_uid, text=f"Gonderin #{sub_id} reddedildi.")
            except Exception:
                pass
        await callback.answer("Reddedildi.")
        if msg:
            with suppress(Exception):
                await msg.edit_caption(caption=((msg.caption or "") + "\n\n<b>İŞLEM: REDDEDİLDİ</b>")[:1024], parse_mode="HTML", reply_markup=None)
        return

    if data.startswith("purge_sub:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        sub_id = int(data.split(":", 1)[1])
        deleted_cnt = await purge_submission_everywhere(bot, sub_id)
        await callback.answer(f"#{sub_id} silindi ({deleted_cnt} mesaj).", show_alert=True)
        await safe_delete_message(msg)
        return

    if data.startswith("vip_app:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        sub_id, pts = int(parts[1]), int(parts[2])
        ok, target_uid, _, _, _, surprise_vip = await run_db(approve_vip_submission_with_score, sub_id, pts)
        if not ok or target_uid is None:
            await callback.answer("Zaten islenmis.", show_alert=True)
            return
        try:
            await bot.send_message(chat_id=target_uid, text=f"VIP medyan #{sub_id} onaylandi! +{pts} puan" + (f" (+{fmt_pts(SURPRISE_BONUS_POINTS)} sürpriz!)" if surprise_vip else ""))
        except Exception:
            pass
        await callback.answer("VIP onaylandi.")
        if msg:
            with suppress(Exception):
                await msg.edit_caption(caption=((msg.caption or "") + "\n\n<b>İŞLEM: VIP ONAYLANDI</b>")[:1024], parse_mode="HTML", reply_markup=None)
        return

    if data.startswith("vip_rej:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        sub_id = int(data.split(":", 1)[1])
        ok, target_uid, m_type, f_id, cap = await run_db(reject_vip_to_normal_pending, sub_id)
        if not ok or target_uid is None:
            await callback.answer("Zaten islenmis.", show_alert=True)
            return
        try:
            await _send_media_by_type(bot, ADMIN_ID, m_type, f_id, f"<b>VIP'ten Normal Onaya Dustu #{sub_id}</b>\nNot: {html.escape(cap or '-')}"[:1024], reply_markup=build_moderation_keyboard(sub_id, m_type, owner_user_id=target_uid))
        except Exception:
            pass
        await callback.answer("Normal onaya alindi.")
        if msg:
            with suppress(Exception):
                await msg.edit_caption(caption=((msg.caption or "") + "\n\n<b>İŞLEM: NORMAL ONAYA AKTARILDI</b>")[:1024], parse_mode="HTML", reply_markup=None)
        return

    if data.startswith("who:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        sub_id = int(data.split(":", 1)[1])
        info = await run_db(get_submission_owner_info, sub_id)
        if not info:
            await callback.answer("Bulunamadi.", show_alert=True)
            return
        await callback.answer(f"Gonderen ID: {info[1]}", show_alert=True)
        return

    if data.startswith("banu:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        t_uid = int(data.split(":", 1)[1])
        await run_db(set_user_ban, t_uid, True)
        await callback.answer("Yasaklandi.", show_alert=True)
        return

    if data.startswith("averdict:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkisiz.", show_alert=True)
            return
        parts = data.split(":")
        game_sub_id, verdict = int(parts[1]), parts[2]
        ok, t_uid, m_type, f_id = await run_db(claim_game_submission_verdict, game_sub_id, verdict)
        if not ok or t_uid is None:
            await callback.answer("Zaten degerlendirilmis.", show_alert=True)
            return
        if verdict == "azdirici":
            await run_db(adjust_user_points, t_uid, 4.0)
            try:
                await _send_media_by_type(bot, t_uid, m_type, f_id, "Azdirici! +4 puan ve 1 resim kazandin!")
            except Exception:
                pass
        elif verdict == "memnun":
            await run_db(adjust_user_points, t_uid, 2.0)
            try:
                await bot.send_message(chat_id=t_uid, text="Memnun edici! +2 puan kazandin!")
            except Exception:
                pass
        else:
            try:
                await bot.send_message(chat_id=t_uid, text="Cok kotu! Puan gelmedi.")
            except Exception:
                pass
        await callback.answer("Kaydedildi.")
        await safe_delete_message(msg)
        return


@router.message(F.photo | F.video)
async def handle_media_messages(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    if await run_db(is_user_banned, uid):
        return
    await run_db(upsert_user, uid, message.from_user.username, message.from_user.full_name)
    await run_db(claim_referral_reward_on_activity, uid)

    if message.photo:
        media_type, file_id, file_unique_id = "photo", message.photo[-1].file_id, message.photo[-1].file_unique_id
    elif message.video:
        media_type, file_id, file_unique_id = "video", message.video.file_id, message.video.file_unique_id
    else:
        return

    caption = (message.caption or "").strip() or None
    mod_state = _MODERATOR_NS["get_state"](uid)
    if mod_state and mod_state.get("kind") == "upload":
        _MODERATOR_NS["clear_state"](uid)
    dup = await run_db(find_existing_media_duplicate, file_id, file_unique_id)
    dup_warn = _format_duplicate_warning_html(dup)

    if uid in pending_poll_photo_user:
        pending_poll_photo_user.discard(uid)
        p_id = await run_db(create_poll_pending_photo, uid, file_id, caption, file_unique_id)
        try:
            await bot.send_photo(chat_id=ADMIN_ID, photo=file_id, caption=f"<b>Yeni Anket Fotoğrafı #{p_id}</b>\nGönderen: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\nNot: {html.escape(caption or '-')}{dup_warn}"[:1024], parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Ankete Ekle", callback_data=f"pphoto:add:{p_id}"), InlineKeyboardButton(text="İptal Et", callback_data=f"pphoto:cancel:{p_id}")]]))
        except Exception:
            pass
        await message.answer(f"Anket fotoğrafın (#{p_id}) admin onayına gönderildi.", reply_markup=with_back([], "menu:polls"))
        return

    if uid in pending_arouse_media_user:
        pending_arouse_media_user.discard(uid)
        game_sub_id = await run_db(create_game_submission, uid, media_type, file_id, caption)
        try:
            await _send_media_by_type(bot, ADMIN_ID, media_type, file_id, f"<b>Azdirici #{game_sub_id}</b>\nGonderen: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\nNot: {html.escape(caption or '-')}"[:1024], reply_markup=build_arouse_verdict_keyboard(game_sub_id))
        except Exception:
            pass
        await message.answer(f"Oyun medyan #{game_sub_id} admin degerlendirmesine gonderildi.", reply_markup=with_back([], "menu:games"))
        return

    if uid in pending_role_application_mode:
        role_type = pending_role_application_mode.pop(uid)
        app_id = await run_db(create_role_application, uid, role_type, media_type, file_id, caption)
        try:
            await _send_media_by_type(bot, ADMIN_ID, media_type, file_id, f"<b>Yeni Basvuru #{app_id}</b> [{html.escape(_role_meta(role_type)['apply_label'])}]\nBasvuran: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\nNot: {html.escape(caption or '-')}"[:1024], reply_markup=build_application_review_keyboard(app_id))
        except Exception:
            pass
        await message.answer(f"Basvurun #{app_id} alindi.", reply_markup=with_back([], "menu:main"))
        return

    if uid in pending_tribute_delivery:
        sub_id, req_uid, src_msg_id = pending_tribute_delivery[uid]
        await run_db(record_role_delivery_log, "tribute", sub_id, req_uid, uid, message.from_user.username, message.from_user.full_name, media_type, file_id, None)
        try:
            await _send_media_by_type(bot, req_uid, media_type, file_id, f"<b>Tributen Hazir!</b> (Kaynak #{sub_id})\nGönderen: Anonim", protect_content=True)
        except Exception:
            pass
        await message.answer("Tribute gonderildi! Alttaki <b>Tributeyi Gonder</b> butonuna bas.", parse_mode="HTML", reply_markup=build_role_choice_keyboard("tribute", sub_id, 0, accepted=True, source_msg_id=src_msg_id))
        return

    if uid in pending_commentator_delivery:
        sub_id, req_uid, src_msg_id = pending_commentator_delivery[uid]
        await run_db(record_role_delivery_log, "commentator", sub_id, req_uid, uid, message.from_user.username, message.from_user.full_name, media_type, file_id, None)
        try:
            await _send_media_by_type(bot, req_uid, media_type, file_id, f"<b>Yorumcu Gonderin!</b> (Kaynak #{sub_id})\nGönderen: Anonim", protect_content=True)
        except Exception:
            pass
        await message.answer("Yorumcu medyan gonderildi! Alttaki <b>Yorumu Gonder</b> butonuna bas.", parse_mode="HTML", reply_markup=build_role_choice_keyboard("commentator", sub_id, 0, accepted=True, source_msg_id=src_msg_id))
        return

    up_mode = pending_user_upload_mode.get(uid) or "standard"
    similar = await run_db(find_similar_captions, caption)
    if similar:
        pending_similar_upload[uid] = {"mode": up_mode, "media_type": media_type, "file_id": file_id, "file_unique_id": file_unique_id, "caption": caption}
        sim_lines = "\n".join([f"• #{sid} (%{pct}) — {html.escape(cap[:50])}" for sid, cap, pct in similar])
        await message.answer(f"Benzer aciklamali icerikler bulundu:\n{sim_lines}\nYine de yuklensin mi?", parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Yine de Yükle", callback_data="simup:confirm"), InlineKeyboardButton(text="İptal Et", callback_data="simup:cancel")]]))
        return

    pending_user_upload_mode.pop(uid, None)
    if up_mode == "vip":
        sub_id = await run_db(create_vip_pending_submission, uid, media_type, file_id, caption, file_unique_id)
        try:
            await _send_media_by_type(bot, ADMIN_ID, media_type, file_id, f"<b>Yeni VIP Medya #{sub_id}</b> [{media_type}]\nGonderen: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\nNot: {html.escape(caption or '-')}{dup_warn}"[:1024], reply_markup=build_vip_moderation_keyboard(sub_id, uid))
        except Exception:
            pass
        await message.answer(f"VIP medyan #{sub_id} alindi.", reply_markup=with_back([], "menu:send_media"))
        return

    sub_id = await run_db(create_submission, uid, media_type, file_id, caption, False, up_mode == "tribute", up_mode == "commentator", file_unique_id)
    await message.answer(f"Gonderin #{sub_id} alindi.", reply_markup=with_back([], "menu:send_media"))
    # Medya moderatörlere gider; admin sohbetine kopya düşmez.
    await _MODERATOR_NS["notify_staff_media"](
        bot, sub_id, media_type, file_id, uid,
        message.from_user.username, message.from_user.full_name
    )


@router.message(F.text)
async def handle_text_messages(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return
    mod_state = _MODERATOR_NS["get_state"](uid)
    if mod_state:
        mod_profile = await run_db(_MODERATOR_NS["get_user_profile"], uid)
        is_mod = bool(mod_profile and mod_profile.get("mod"))
        await _MODERATOR_NS["handle_text"](message, bot, is_mod)
        return
    if await run_db(is_user_banned, uid):
        return
    await run_db(upsert_user, uid, message.from_user.username, message.from_user.full_name)
    await run_db(claim_referral_reward_on_activity, uid)

    personal_state = pending_admin_personal_media.get(uid)
    if personal_state and is_admin_user(uid):
        if personal_state.get("step") == "target":
            if not text.lstrip("-").isdigit():
                await message.answer("Geçerli bir Telegram kullanıcı ID'si yaz.")
                return
            target_uid = int(text)
            exists = await run_db(get_user_summary, target_uid)
            if not exists:
                await message.answer("Bu kullanıcı bot veritabanında bulunamadı. ID'yi kontrol et.")
                return
            if personal_state.get("mode") == "clear":
                pending_admin_personal_media.pop(uid, None)
                removed = await run_db(clear_user_personal_media_pool, target_uid)
                await message.answer(f"Kullanıcı {target_uid} için özel havuz kaldırıldı. Silinen eşleştirme: {removed}.", reply_markup=with_back([], "menu:admin"))
                return
            personal_state.update({"step": "media_ids", "target_uid": target_uid})
            await message.answer(
                f"Hedef kullanıcı: <code>{target_uid}</code>\n\n"
                "Normal puanlı fotoğraf/video havuzundan çıkmasını istediğin onaylı medya numaralarını virgülle ayırarak yaz.\n"
                "Örnek: <code>125, 148, 203</code>\n\n"
                "Bu kullanıcıya önce seçtiğin medyalar gönderilir. Seçtiklerin bitince bot otomatik olarak normal medya havuzundan devam eder. Medya türü ve normal puan ücreti korunur.",
                parse_mode="HTML", reply_markup=with_back([], "menu:admin")
            )
            return
        if personal_state.get("step") == "media_ids":
            raw_ids = [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]
            if not raw_ids or any(not part.isdigit() for part in raw_ids):
                await message.answer("Medya numaralarını virgülle ayırarak gir. Örnek: 125, 148, 203")
                return
            ids = list(dict.fromkeys(int(part) for part in raw_ids))
            ok, result_text, count = await run_db(set_user_personal_media_pool, int(personal_state["target_uid"]), ids)
            if not ok:
                await message.answer(result_text + "\nTekrar medya numaralarını gönderebilirsin.")
                return
            target_uid = int(personal_state["target_uid"])
            pending_admin_personal_media.pop(uid, None)
            await message.answer(
                f"✅ {result_text}\nKullanıcı ID: <code>{target_uid}</code>\nMedya sayısı: <b>{count}</b>\n\n"
                "Bu kullanıcıya önce seçtiğin medyalar gönderilecek; seçtikleri bitince normal havuzdan devam edecek. Diğer kullanıcıların dağıtımı etkilenmez.",
                parse_mode="HTML", reply_markup=with_back([], "menu:admin")
            )
            return


    if uid in pending_poll_winner_bonus and is_admin_user(uid):
        draft = pending_poll_winner_bonus.pop(uid)
        poll_id = int(draft["poll_id"])
        bonus_val = _parse_float(text)
        if bonus_val is None or bonus_val < 0:
            pending_poll_winner_bonus[uid] = draft
            await message.answer("Geçerli bir sayı gir (örnek: <code>10</code> veya <code>0</code>).", parse_mode="HTML")
            return
        ok, status_msg, result_data = await run_db(finalize_poll_and_distribute_rewards, poll_id, bonus_val)
        await message.answer(status_msg, reply_markup=with_back([], "apanel:poll_manage"))
        if ok and result_data:
            await _notify_users_after_poll_finalized(bot, result_data)
        return

    if uid in pending_poll_history_lookup and is_admin_user(uid):
        pending_poll_history_lookup.discard(uid)
        if not text.isdigit():
            await message.answer("Geçerli anket numarası gir.", reply_markup=with_back([], "pmng:history"))
            return
        await _send_poll_history_detail(bot, message.chat.id, int(text))
        return

    if uid in pending_poll_finish_lookup and is_admin_user(uid):
        pending_poll_finish_lookup.discard(uid)
        if not text.isdigit():
            await message.answer("Geçerli anket numarası gir.", reply_markup=with_back([], "pmng:finish_menu"))
            return
        await _send_winner_to_admin_for_scoring(bot, message.chat.id, int(text))
        return

    if uid in pending_event_hours_admin and is_admin_user(uid):
        pending_event_hours_admin.discard(uid)
        if not text.isdigit():
            await message.answer("1-72 arası saat gir.", reply_markup=with_back([], "apanel:event_menu"))
            return
        ends_dt = activate_timed_event(int(text))
        await message.answer(f"Etkinlik aktif! Bitiş: <b>{ends_dt.strftime('%d.%m.%Y %H:%M UTC')}</b>", parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
        return

    if uid in pending_points_convert:
        pending_points_convert.discard(uid)
        pts_amt = _parse_float(text)
        if pts_amt is None:
            await message.answer("Gecerli puan gir.", reply_markup=with_back([], "menu:rewards"))
            return
        ok, status_msg, new_pts, new_bal = await run_db(convert_points_to_cash_try, uid, pts_amt)
        await message.answer(f"{status_msg}\nPuan: {fmt_pts(new_pts)} | Bakiye: {new_bal:.2f} TL", reply_markup=with_back([], "menu:rewards"))
        return

    if uid in pending_commentator_delivery:
        sub_id, req_uid, src_msg_id = pending_commentator_delivery[uid]
        await run_db(record_role_delivery_log, "commentator", sub_id, req_uid, uid, message.from_user.username, message.from_user.full_name, "comment_text", "", text)
        try:
            await bot.send_message(chat_id=req_uid, text=f"<b>Yeni Yorum!</b> (Kaynak #{sub_id})\n{html.escape(text)}", parse_mode="HTML")
        except Exception:
            pass
        await message.answer("Yorum gonderildi! Alttaki <b>Yorumu Gonder</b> butonuna bas.", parse_mode="HTML", reply_markup=build_role_choice_keyboard("commentator", sub_id, 0, accepted=True, source_msg_id=src_msg_id))
        return

    if uid in pending_admin_dm_user and is_admin_user(uid):
        target_uid = pending_admin_dm_user.pop(uid)
        try:
            await bot.send_message(chat_id=target_uid, text=f"Admin Mesaji:\n{text}")
            await message.answer("Mesaj gonderildi.", reply_markup=with_back([], "menu:admin"))
        except Exception as exc:
            await message.answer(f"Gonderilemedi: {exc}", reply_markup=with_back([], "menu:admin"))
        return

    if uid in pending_admin_dm_lookup and is_admin_user(uid):
        pending_admin_dm_lookup.discard(uid)
        resolved = await run_db(resolve_user_by_query, text)
        if not resolved:
            await message.answer("Kullanici bulunamadi.", reply_markup=with_back([], "apanel:users"))
            return
        t_uid = resolved[0]
        summary = await run_db(get_user_summary, t_uid)
        if summary:
            _, _, _, _, banned, _, is_vip, is_trib, is_comm, _, _, _ = summary
            await message.answer(_format_user_manage_text(summary), parse_mode="HTML", reply_markup=build_user_manage_keyboard(t_uid, banned, is_vip, is_trib, is_comm))
        return

    if uid in pending_admin_user_info_lookup and is_admin_user(uid):
        pending_admin_user_info_lookup.discard(uid)
        await _collect_and_report_user_info(bot, message.chat.id, text)
        return

    if uid in pending_quest_target_lookup and is_admin_user(uid):
        pending_quest_target_lookup.discard(uid)
        resolved = await run_db(resolve_user_by_query, text)
        if not resolved:
            await message.answer("Kullanici bulunamadi.", reply_markup=with_back([], "apanel:quest_menu"))
            return
        t_uid = resolved[0]
        await message.answer(f"Hedef: {fmt_copyable_id(t_uid)}", parse_mode="HTML", reply_markup=build_quest_points_keyboard(t_uid))
        return

    if uid in pending_quest_custom_pts and is_admin_user(uid):
        pending_quest_custom_pts.discard(uid)
        val = _parse_float(text)
        if val is None or val <= 0:
            await message.answer("Pozitif puan gir.", reply_markup=with_back([], "apanel:quest_menu"))
            return
        draft = pending_quest_draft.get(uid) or {}
        draft["points"] = val
        pending_quest_draft[uid] = draft
        pending_quest_title.add(uid)
        await message.answer("Gorev aciklamasini yaz:", reply_markup=with_back([], "apanel:quest_menu"))
        return

    if uid in pending_quest_title and is_admin_user(uid):
        pending_quest_title.discard(uid)
        draft = pending_quest_draft.pop(uid, None) or {}
        t_uid = int(draft.get("target_uid", 0))
        q_pts = float(draft.get("points", 1.0))
        qid = await run_db(assign_user_quest, t_uid, text, q_pts)
        try:
            await bot.send_message(chat_id=t_uid, text=f"Yeni gorev #{qid}: {text} (+{fmt_pts(q_pts)}p)")
        except Exception:
            pass
        await message.answer(f"Gorev #{qid} atandi.", reply_markup=with_back([], "menu:admin"))
        return

    if uid in pending_admin_gift_note_sub and is_admin_user(uid):
        sub_id = pending_admin_gift_note_sub.pop(uid)
        await gift_photo_to_all_users(bot, message.chat.id, sub_id, text)
        return

    if uid in pending_admin_goal_set and is_admin_user(uid):
        pending_admin_goal_set.discard(uid)
        if not text.isdigit() or int(text) < 1:
            await message.answer("Pozitif sayi gir.", reply_markup=with_back([], "menu:admin"))
            return
        await run_db(set_gallery_goal, int(text))
        await message.answer(f"Hedef {int(text)} olarak guncellendi.", reply_markup=with_back([], "menu:admin"))
        return

    if uid in pending_admin_broadcast and is_admin_user(uid):
        pending_admin_broadcast.discard(uid)
        await broadcast_text_to_all(bot, message.chat.id, text)
        return

    if uid in pending_photo_lookup_admin and is_admin_user(uid):
        pending_photo_lookup_admin.discard(uid)
        if not text.isdigit():
            await message.answer("Gecerli foto numarasi gir.", reply_markup=with_back([], "menu:admin"))
            return
        await _show_photo_history_by_number(bot, message.chat.id, int(text))
        return

    if uid in pending_watch_photo_admin and is_admin_user(uid):
        pending_watch_photo_admin.discard(uid)
        if not text.isdigit():
            await message.answer("Gecerli fotoğraf ID numarası gir.", reply_markup=with_back([], "apanel:watched_photos"))
            return
        ok, res_msg = await run_db(add_watched_photo, int(text), uid)
        await message.answer(res_msg, reply_markup=with_back([], "apanel:watched_photos"))
        if ok:
            await _send_watched_photos_report(bot, message.chat.id)
        return

    if uid in pending_gallery_hist_count_admin and is_admin_user(uid):
        hist_type = pending_gallery_hist_type.get(uid, "added")
        role_mode = pending_gallery_hist_sub_mode.pop(uid, None)
        max_cnt = 100 if hist_type in ("removed", "daily_removed") else 50
        if not text.isdigit() or not (1 <= int(text) <= max_cnt):
            await message.answer(f"1-{max_cnt} arasi sayi gir.", reply_markup=with_back([], "apanel:gallery_hist"))
            return
        pending_gallery_hist_count_admin.discard(uid)
        pending_gallery_hist_type.pop(uid, None)
        await _send_gallery_hist_by_count(bot, message.chat.id, hist_type, int(text), role_mode=role_mode)
        return

    if uid in pending_shop_price_admin and is_admin_user(uid):
        code = pending_shop_price_admin.get(uid)
        price = _parse_float(text)
        if price is None or price < 0 or price > 1_000_000:
            await message.answer("0 ile 1000000 arasında geçerli bir fiyat gir.")
            return
        pending_shop_price_admin.pop(uid, None)
        changed = await run_db(set_shop_product_price, code, price)
        await message.answer("Ürün fiyatı güncellendi." if changed else "Ürün bulunamadı.", reply_markup=with_back([], "apanel:shop"))
        return

    if uid in pending_random_ban_media_admin and is_admin_user(uid):
        if not text.isdigit() or int(text) <= 0:
            await message.answer("Geçerli bir medya ID'si gir.", reply_markup=with_back([], "rand_dist:banned"))
            return
        pending_random_ban_media_admin.discard(uid)
        _ok, result_text = await run_db(add_random_banned_media, int(text), uid)
        await message.answer(result_text, reply_markup=with_back([], "rand_dist:banned"))
        return

    if uid in pending_rand_interval_admin and is_admin_user(uid):
        pending_rand_interval_admin.discard(uid)
        if not text.isdigit():
            await message.answer("1-1440 arasi dakika gir.", reply_markup=with_back([], "apanel:random_dist"))
            return
        await run_db(set_random_dist_interval, int(text))
        await _send_random_dist_menu(bot, message.chat.id)
        return

    if uid in pending_rand_count_admin and is_admin_user(uid):
        pending_rand_count_admin.discard(uid)
        if not text.isdigit():
            await message.answer("1-50 arasi kisi sayisi gir.", reply_markup=with_back([], "apanel:random_dist"))
            return
        await run_db(set_random_dist_count, int(text))
        await _send_random_dist_menu(bot, message.chat.id)
        return

    if uid in pending_user_media_comment_sub:
        sub_id = pending_user_media_comment_sub.pop(uid)
        await run_db(create_media_comment, sub_id, uid, text)
        await message.answer(f"Medya #{sub_id} icin yorumun kaydedildi.", reply_markup=with_back([], "menu:main"))
        return

    if uid in pending_custom_delete_sub:
        sub_id = pending_custom_delete_sub.pop(uid)
        req_id = await run_db(create_delete_request, sub_id, uid, text)
        try:
            await bot.send_message(chat_id=ADMIN_ID, text=f"Yeni ozel silme talebi #{req_id} (Gonderi #{sub_id}) — Sebep: {text}")
        except Exception:
            pass
        await message.answer(f"Silme talebin #{req_id} alindi.", reply_markup=with_back([], "gal:mysubs"))
        return

    if uid in pending_support_category:
        cat = pending_support_category.pop(uid)
        cat_label = SUPPORT_CATEGORIES.get(cat, "Destek")
        ticket_id = await run_db(create_support_ticket, uid, f"[{cat_label}] {text}")
        try:
            await bot.send_message(chat_id=ADMIN_ID, text=f"Yeni Destek Talebi #{ticket_id} [{cat_label}] — {fmt_copyable_id(uid)}\n{html.escape(text)}", parse_mode="HTML")
        except Exception:
            pass
        await message.answer(f"Talebin #{ticket_id} alindi.", reply_markup=with_back([], "menu:profile_sup"))
        return

    if uid in pending_number_pick_user:
        pending_number_pick_user.discard(uid)
        if not text.isdigit() or int(text) < 1:
            await run_db(adjust_user_points, uid, NUMBER_PICK_COST_POINTS)
            await message.answer("Gecersiz sayi, puanin iade edildi.", reply_markup=with_back([], "menu:games"))
            return
        item = await run_db(get_approved_media_by_number, int(text))
        if not item:
            await run_db(adjust_user_points, uid, NUMBER_PICK_COST_POINTS)
            await message.answer("Medya bulunamadi, puanin iade edildi.", reply_markup=with_back([], "menu:games"))
            return
        sub_id, m_type, file_id, cap = item
        await _send_media_by_type(bot, message.chat.id, m_type, file_id, f"Secilen #{sub_id}\nGönderen: Anonim", reply_markup=build_won_media_keyboard(sub_id), protect_content=True, track_submission_id=sub_id)
        await run_db(record_gallery_sent, uid, sub_id)
        return

    await _render_main_menu(bot, message.chat.id, uid, message.from_user.full_name)


# --- GOMULU MODERATOR SISTEMI ---
# Ikinci surum ayri namespace icinde calisir; ana botun ayni isimli fonksiyonlarini ezmez.
_MODERATOR_SOURCE = 'import asyncio\nimport html\nimport logging\nimport os\nimport threading\nimport time\nfrom contextlib import suppress\nfrom datetime import datetime, timedelta, timezone\nfrom http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\nfrom typing import Any\n\nimport aiohttp\nimport psycopg\nfrom aiogram import BaseMiddleware, Bot, Dispatcher, F, Router\nfrom aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter\nfrom aiogram.filters import CommandStart\nfrom aiogram.types import (\n    CallbackQuery,\n    ErrorEvent,\n    InlineKeyboardButton,\n    InlineKeyboardMarkup,\n    Message,\n)\nfrom psycopg import sql\n\ntry:\n    from psycopg_pool import ConnectionPool\nexcept ImportError:  # psycopg_pool kurulu degilse tekil baglantiya duser\n    ConnectionPool = None\n\nlogging.basicConfig(level=logging.INFO)\nlogger = logging.getLogger(__name__)\n\n# --- AYARLAR ---\nBOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()\nADMIN_ID_RAW = os.environ.get("ADMIN_ID", "").strip()\nDATABASE_URL = os.environ.get("DATABASE_URL", "").strip()\nDEFAULT_CHANNEL_ID_RAW = os.environ.get("CHANNEL_ID", "").strip()\nGROUP_INVITE_LINK = os.environ.get("GROUP_LINK", "").strip()\nRENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")\n\nif not BOT_TOKEN:\n    raise RuntimeError("BOT_TOKEN ortam degiskeni eksik.")\nif not ADMIN_ID_RAW.isdigit():\n    raise RuntimeError("ADMIN_ID sayisal bir Telegram kullanici ID olmalidir.")\nif not DATABASE_URL:\n    raise RuntimeError("DATABASE_URL ortam degiskeni eksik.")\n\nADMIN_ID = int(ADMIN_ID_RAW)\n\nPHOTO_REWARD_POINTS = 0.5\nVIDEO_REWARD_POINTS = 1.0\nEVENT_BONUS_MULTIPLIER = 1.5\nSURPRISE_EVERY_N_MEDIA = 5\nSURPRISE_BONUS_POINTS = 1.0\nDEFAULT_GALLERY_GOAL = 500\nKEEP_ALIVE_INTERVAL_SECONDS = 600\n\nMAX_OPEN_TICKETS_PER_USER = 3\nSTATE_TTL_SECONDS = 900\nBLOCK_SELF_APPROVE = False  # True yaparsan moderatorler kendi medyasini onaylayamaz\n\nMOD_DAILY_GIFT_LIMIT = 2\nMOD_GIFT_MAX_POINTS = 100\nMOD_QUOTA_DAYS = 3\nMOD_MIN_MEDIA_IN_3_DAYS = 10\nMOD_DAILY_PAY_MESSAGE = (\n    f"Moderatör kalabilmek için son {MOD_QUOTA_DAYS} günde en az {MOD_MIN_MEDIA_IN_3_DAYS} "\n    "medya paylaşmalı veya onaylamalısın."\n)\n\nTR_TZ = timezone(timedelta(hours=3))\n\n# komut adi -> (users tablosundaki kolon, gorunen ad)\nROLE_ALIASES: dict[str, tuple[str, str]] = {\n    "mod": ("is_admin_role", "Moderatör"),\n    "vip": ("is_vip", "VIP"),\n    "tribute": ("is_tribute", "Tribute"),\n    "yorumcu": ("is_commentator", "Yorumcu"),\n}\n\nrouter = Router()\n\n# Tek kullanici icin tek bekleyen durum (destek, yukleme, yanit, hediye, duyuru, hedef)\nuser_state: dict[int, dict[str, Any]] = {}\n\n\n# --- DURUM YONETIMI ---\ndef set_state(uid: int, kind: str, **data: Any) -> None:\n    user_state[uid] = {"kind": kind, "data": data, "ts": time.monotonic()}\n\n\ndef get_state(uid: int) -> dict[str, Any] | None:\n    st = user_state.get(uid)\n    if not st:\n        return None\n    if time.monotonic() - st["ts"] > STATE_TTL_SECONDS:\n        user_state.pop(uid, None)\n        return None\n    return st\n\n\ndef clear_state(uid: int) -> None:\n    user_state.pop(uid, None)\n\n\ndef cleanup_states() -> None:\n    now = time.monotonic()\n    for uid in [u for u, s in user_state.items() if now - s["ts"] > STATE_TTL_SECONDS]:\n        user_state.pop(uid, None)\n\n\n# --- GENEL YARDIMCILAR ---\n_pool = None\n\n\ndef init_pool() -> None:\n    global _pool\n    if ConnectionPool is None:\n        logger.warning("psycopg_pool bulunamadi, her sorguda yeni baglanti acilacak (pip install psycopg_pool).")\n        return\n    _pool = ConnectionPool(\n        DATABASE_URL,\n        min_size=1,\n        max_size=5,\n        kwargs={"autocommit": True, "connect_timeout": 10},\n        open=False,\n    )\n    _pool.open(wait=True, timeout=30)\n\n\ndef get_db_connection():\n    if _pool is not None:\n        return _pool.connection()\n    return psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=10)\n\n\nasync def run_db(func, *args, **kwargs):\n    return await asyncio.to_thread(func, *args, **kwargs)\n\n\ndef is_super_admin(user_id: int | None) -> bool:\n    return user_id is not None and int(user_id) == ADMIN_ID\n\n\ndef fmt_pts(value: float) -> str:\n    val = round(float(value), 2)\n    return str(int(val)) if val.is_integer() else f"{val:g}"\n\n\ndef _parse_float(raw: str) -> float | None:\n    try:\n        val = float(raw.replace(",", "."))\n        if val != val or val in (float("inf"), float("-inf")):\n            return None\n        return val\n    except ValueError:\n        return None\n\n\ndef _parse_channel_id(raw: str | None) -> int | None:\n    if not raw:\n        return None\n    cleaned = raw.strip()\n    return int(cleaned) if cleaned.lstrip("-").isdigit() else None\n\n\ndef fmt_copyable_user(user_id: int, username: str | None, full_name: str | None) -> str:\n    safe_name = html.escape(full_name or f"ID:{user_id}")\n    uname = f"<code>@{html.escape(username.lstrip(\'@\'))}</code>" if username else "kullanıcı adı yok"\n    return f"{safe_name} | {uname} | ID: <code>{int(user_id)}</code>"\n\n\ndef with_back(rows: list[list[InlineKeyboardButton]], back_cb: str) -> InlineKeyboardMarkup:\n    copied = [list(r) for r in rows]\n    copied.append([InlineKeyboardButton(text="⬅️ Geri", callback_data=back_cb)])\n    return InlineKeyboardMarkup(inline_keyboard=copied)\n\n\nasync def safe_delete_message(msg: Message | None) -> None:\n    if not msg:\n        return\n    with suppress(Exception):\n        await msg.delete()\n\n\nasync def safe_edit(msg: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None, parse_mode: str | None = "HTML") -> None:\n    """edit_text; \'message is not modified\' hatasini yutar, duzenlenemezse yeni mesaj atar."""\n    try:\n        await msg.edit_text(text, parse_mode=parse_mode, reply_markup=reply_markup)\n    except TelegramBadRequest as exc:\n        if "message is not modified" in str(exc).lower():\n            return\n        try:\n            await msg.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)\n        except Exception as exc2:\n            logger.warning("Mesaj duzenlenemedi/gonderilemedi: %s", exc2)\n\n\n# --- HEALTH & KEEP-ALIVE ---\nclass _HealthHandler(BaseHTTPRequestHandler):\n    def do_GET(self):\n        self.send_response(200)\n        self.end_headers()\n        self.wfile.write(b"OK")\n\n    def log_message(self, format, *args):\n        return\n\n\ndef _start_health_server() -> None:\n    port = int(os.environ.get("PORT", "10000"))\n    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)\n    server.serve_forever()\n\n\nasync def keep_alive_loop() -> None:\n    if not RENDER_EXTERNAL_URL:\n        return\n    ping_url = f"{RENDER_EXTERNAL_URL}/"\n    timeout = aiohttp.ClientTimeout(total=20)\n    async with aiohttp.ClientSession(timeout=timeout) as session:\n        while True:\n            await asyncio.sleep(KEEP_ALIVE_INTERVAL_SECONDS)\n            try:\n                async with session.get(ping_url) as resp:\n                    logger.info("Keep-alive (%s) -> HTTP %s", ping_url, resp.status)\n            except asyncio.CancelledError:\n                raise\n            except Exception as exc:\n                logger.warning("Keep-alive hatasi: %s", exc)\n\n\n# --- VERITABANI ---\ndef init_db() -> None:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                CREATE TABLE IF NOT EXISTS users (\n                    user_id BIGINT PRIMARY KEY,\n                    username TEXT,\n                    full_name TEXT,\n                    points DOUBLE PRECISION NOT NULL DEFAULT 0,\n                    is_banned BOOLEAN NOT NULL DEFAULT FALSE,\n                    is_vip BOOLEAN NOT NULL DEFAULT FALSE,\n                    is_tribute BOOLEAN NOT NULL DEFAULT FALSE,\n                    is_commentator BOOLEAN NOT NULL DEFAULT FALSE,\n                    is_admin_role BOOLEAN NOT NULL DEFAULT FALSE,\n                    mod_assigned_at TIMESTAMPTZ,\n                    tribute_rerolls_left INTEGER NOT NULL DEFAULT 3,\n                    commentator_rerolls_left INTEGER NOT NULL DEFAULT 3,\n                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()\n                );\n                """\n            )\n            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS mod_assigned_at TIMESTAMPTZ;")\n            cur.execute(\n                """\n                CREATE TABLE IF NOT EXISTS mod_gift_logs (\n                    id SERIAL PRIMARY KEY,\n                    mod_user_id BIGINT NOT NULL REFERENCES users(user_id),\n                    target_user_id BIGINT NOT NULL REFERENCES users(user_id),\n                    gift_label TEXT NOT NULL,\n                    points DOUBLE PRECISION NOT NULL DEFAULT 0,\n                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()\n                );\n                """\n            )\n            cur.execute(\n                """\n                CREATE TABLE IF NOT EXISTS mod_activity_log (\n                    id SERIAL PRIMARY KEY,\n                    mod_user_id BIGINT NOT NULL REFERENCES users(user_id),\n                    action TEXT NOT NULL,\n                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()\n                );\n                """\n            )\n            cur.execute("CREATE INDEX IF NOT EXISTS idx_mod_activity_uid_time ON mod_activity_log (mod_user_id, created_at);")\n            cur.execute(\n                """\n                CREATE TABLE IF NOT EXISTS mod_media_actions (\n                    id SERIAL PRIMARY KEY,\n                    mod_user_id BIGINT NOT NULL REFERENCES users(user_id),\n                    submission_id INTEGER NOT NULL,\n                    action TEXT NOT NULL,\n                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()\n                );\n                """\n            )\n            cur.execute("CREATE INDEX IF NOT EXISTS idx_mod_media_actions_mod ON mod_media_actions (mod_user_id, id);")\n            cur.execute(\n                """\n                CREATE TABLE IF NOT EXISTS submissions (\n                    id SERIAL PRIMARY KEY,\n                    user_id BIGINT NOT NULL REFERENCES users(user_id),\n                    media_type TEXT NOT NULL,\n                    file_id TEXT NOT NULL,\n                    file_unique_id TEXT,\n                    caption TEXT,\n                    status TEXT NOT NULL DEFAULT \'pending\',\n                    is_vip_pool BOOLEAN NOT NULL DEFAULT FALSE,\n                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()\n                );\n                """\n            )\n            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_unique ON submissions (file_unique_id);")\n            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_user_status ON submissions (user_id, status);")\n            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_status_id ON submissions (status, id);")\n            cur.execute(\n                """\n                CREATE TABLE IF NOT EXISTS support_tickets (\n                    id SERIAL PRIMARY KEY,\n                    user_id BIGINT NOT NULL REFERENCES users(user_id),\n                    message_text TEXT NOT NULL,\n                    status TEXT NOT NULL DEFAULT \'open\',\n                    reply_text TEXT,\n                    answered_by BIGINT,\n                    answered_at TIMESTAMPTZ,\n                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),\n                    closed_at TIMESTAMPTZ\n                );\n                """\n            )\n            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS reply_text TEXT;")\n            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS answered_by BIGINT;")\n            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS answered_at TIMESTAMPTZ;")\n            cur.execute(\n                """\n                CREATE TABLE IF NOT EXISTS bot_settings (\n                    key TEXT PRIMARY KEY,\n                    value TEXT NOT NULL\n                );\n                """\n            )\n            env_ch = _parse_channel_id(DEFAULT_CHANNEL_ID_RAW)\n            if env_ch is not None:\n                cur.execute(\n                    "INSERT INTO bot_settings (key, value) VALUES (\'channel_id\', %s) ON CONFLICT (key) DO NOTHING;",\n                    (str(env_ch),),\n                )\n            cur.execute(\n                "INSERT INTO bot_settings (key, value) VALUES (\'gallery_goal\', %s) ON CONFLICT (key) DO NOTHING;",\n                (str(DEFAULT_GALLERY_GOAL),),\n            )\n            cur.execute("INSERT INTO bot_settings (key, value) VALUES (\'event_active\', \'0\') ON CONFLICT (key) DO NOTHING;")\n\n\ndef upsert_user(user_id: int, username: str | None, full_name: str | None) -> tuple[bool, bool]:\n    """Kullaniciyi kaydeder/gunceller; (engelli_mi, moderator_mu) dondurur."""\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                INSERT INTO users (user_id, username, full_name)\n                VALUES (%s, %s, %s)\n                ON CONFLICT (user_id) DO UPDATE\n                SET username = EXCLUDED.username,\n                    full_name = COALESCE(EXCLUDED.full_name, users.full_name),\n                    updated_at = NOW()\n                RETURNING is_banned, is_admin_role;\n                """,\n                (int(user_id), username, full_name),\n            )\n            row = cur.fetchone()\n            return bool(row[0]), bool(row[1])\n\n\ndef get_user_profile(user_id: int) -> dict[str, Any] | None:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                SELECT u.points, u.is_vip, u.is_tribute, u.is_commentator, u.is_admin_role, u.is_banned,\n                       u.username, u.full_name,\n                       (SELECT COUNT(*) FROM submissions s WHERE s.user_id = u.user_id AND s.status = \'approved\'),\n                       (SELECT COUNT(*) FROM submissions s WHERE s.user_id = u.user_id AND s.status = \'pending\'),\n                       (SELECT COUNT(*) + 1 FROM users o WHERE o.points > u.points AND o.is_banned = FALSE)\n                FROM users u WHERE u.user_id = %s;\n                """,\n                (int(user_id),),\n            )\n            r = cur.fetchone()\n            if not r:\n                return None\n            return {\n                "points": float(r[0]), "vip": bool(r[1]), "tribute": bool(r[2]), "commentator": bool(r[3]),\n                "mod": bool(r[4]), "banned": bool(r[5]), "username": r[6], "full_name": r[7],\n                "approved": int(r[8]), "pending": int(r[9]), "rank": int(r[10]),\n            }\n\n\ndef get_setting(key: str) -> str | None:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("SELECT value FROM bot_settings WHERE key = %s;", (key,))\n            row = cur.fetchone()\n            return row[0] if row else None\n\n\ndef set_setting(key: str, value: str | None) -> None:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            if value is None:\n                cur.execute("DELETE FROM bot_settings WHERE key = %s;", (key,))\n            else:\n                cur.execute(\n                    """\n                    INSERT INTO bot_settings (key, value) VALUES (%s, %s)\n                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;\n                    """,\n                    (key, value),\n                )\n\n\ndef is_event_active() -> bool:\n    if get_setting("event_active") != "1":\n        return False\n    ends_raw = get_setting("event_ends_at")\n    if not ends_raw:\n        return True\n    try:\n        ends_dt = datetime.fromisoformat(ends_raw)\n        if ends_dt.tzinfo is None:\n            ends_dt = ends_dt.replace(tzinfo=timezone.utc)\n        if datetime.now(timezone.utc) >= ends_dt:\n            set_setting("event_active", "0")\n            return False\n        return True\n    except Exception:\n        return True\n\n\ndef describe_event() -> str:\n    if not is_event_active():\n        return "Kapalı"\n    ends_raw = get_setting("event_ends_at")\n    if ends_raw:\n        try:\n            ends_dt = datetime.fromisoformat(ends_raw)\n            if ends_dt.tzinfo is None:\n                ends_dt = ends_dt.replace(tzinfo=timezone.utc)\n            return f"AKTİF (bitiş: {ends_dt.astimezone(TR_TZ):%d.%m %H:%M})"\n        except Exception:\n            pass\n    return "AKTİF"\n\n\ndef activate_timed_event(hours: int) -> datetime:\n    safe_h = max(1, min(72, int(hours)))\n    ends_dt = datetime.now(timezone.utc) + timedelta(hours=safe_h)\n    set_setting("event_active", "1")\n    set_setting("event_ends_at", ends_dt.isoformat())\n    return ends_dt\n\n\ndef stop_event() -> None:\n    set_setting("event_active", "0")\n    set_setting("event_ends_at", None)\n\n\ndef set_user_role_flag(user_id: int, flag_col: str, enabled: bool) -> bool:\n    """Rolu acar/kapatir. Kullanici kayitli degilse False dondurur."""\n    allowed = {v[0] for v in ROLE_ALIASES.values()}\n    if flag_col not in allowed:\n        return False\n    with get_db_connection() as conn:\n        with conn.transaction():\n            with conn.cursor() as cur:\n                cur.execute("SELECT 1 FROM users WHERE user_id = %s FOR UPDATE;", (int(user_id),))\n                if not cur.fetchone():\n                    return False\n                cur.execute(\n                    sql.SQL("UPDATE users SET {col} = %s, updated_at = NOW() WHERE user_id = %s;").format(col=sql.Identifier(flag_col)),\n                    (enabled, int(user_id)),\n                )\n                if flag_col == "is_admin_role":\n                    cur.execute(\n                        """\n                        UPDATE users\n                        SET mod_assigned_at = CASE WHEN %s::boolean THEN COALESCE(mod_assigned_at, NOW()) ELSE NULL END\n                        WHERE user_id = %s;\n                        """,\n                        (enabled, int(user_id)),\n                    )\n    return True\n\n\ndef set_ban(user_id: int, banned: bool) -> bool:\n    if int(user_id) == ADMIN_ID:\n        return False\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("UPDATE users SET is_banned = %s, updated_at = NOW() WHERE user_id = %s RETURNING user_id;", (banned, int(user_id)))\n            return cur.fetchone() is not None\n\n\ndef add_points(user_id: int, delta: float) -> float | None:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                "UPDATE users SET points = GREATEST(0, points + %s), updated_at = NOW() WHERE user_id = %s RETURNING points;",\n                (float(delta), int(user_id)),\n            )\n            row = cur.fetchone()\n            return float(row[0]) if row else None\n\n\ndef get_moderator_ids() -> list[int]:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("SELECT user_id FROM users WHERE is_admin_role = TRUE AND is_banned = FALSE AND user_id <> %s;", (ADMIN_ID,))\n            return [int(r[0]) for r in cur.fetchall()]\n\n\ndef get_broadcast_targets() -> list[int]:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("SELECT user_id FROM users WHERE is_banned = FALSE;")\n            return [int(r[0]) for r in cur.fetchall()]\n\n\ndef get_leaderboard(limit: int = 10):\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                SELECT user_id, full_name, username, points FROM users\n                WHERE is_banned = FALSE AND points > 0 ORDER BY points DESC, user_id ASC LIMIT %s;\n                """,\n                (limit,),\n            )\n            return cur.fetchall()\n\n\ndef log_mod_activity(mod_user_id: int, action: str) -> None:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, %s);", (int(mod_user_id), action))\n\n\ndef get_mod_daily_gifts_used(mod_user_id: int) -> int:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            return _count_gifts_today(cur, mod_user_id)\n\n\ndef _count_gifts_today(cur, mod_user_id: int) -> int:\n    cur.execute(\n        """\n        SELECT COUNT(*) FROM mod_gift_logs\n        WHERE mod_user_id = %s\n          AND (created_at AT TIME ZONE \'Europe/Istanbul\')::date = (NOW() AT TIME ZONE \'Europe/Istanbul\')::date;\n        """,\n        (int(mod_user_id),),\n    )\n    row = cur.fetchone()\n    return int(row[0] if row else 0)\n\n\ndef _count_mod_media_activity(cur, mod_user_id: int) -> int:\n    """Son 3 gunde: kendi paylastigi (reddedilmemis) medya + onayladigi medya."""\n    cur.execute(\n        """\n        SELECT\n          (SELECT COUNT(*) FROM mod_activity_log\n            WHERE mod_user_id = %s AND action = \'media_approve\' AND created_at >= NOW() - INTERVAL \'3 days\')\n          +\n          (SELECT COUNT(*) FROM submissions\n            WHERE user_id = %s AND status <> \'rejected\' AND created_at >= NOW() - INTERVAL \'3 days\');\n        """,\n        (int(mod_user_id), int(mod_user_id)),\n    )\n    row = cur.fetchone()\n    return int(row[0] if row else 0)\n\n\ndef count_mod_media_last_3_days(mod_user_id: int) -> int:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            return _count_mod_media_activity(cur, mod_user_id)\n\n\ndef enforce_moderator_quota_db(mod_user_id: int) -> tuple[bool, int]:\n    if int(mod_user_id) == ADMIN_ID:\n        return False, 0\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("SELECT is_admin_role, mod_assigned_at FROM users WHERE user_id = %s;", (int(mod_user_id),))\n            row = cur.fetchone()\n            if not row or not bool(row[0]):\n                return False, 0\n            assigned_at = row[1]\n            if assigned_at is None:\n                cur.execute("UPDATE users SET mod_assigned_at = NOW() WHERE user_id = %s;", (int(mod_user_id),))\n                return False, 0\n            if assigned_at.tzinfo is None:\n                assigned_at = assigned_at.replace(tzinfo=timezone.utc)\n            if (datetime.now(timezone.utc) - assigned_at) < timedelta(days=MOD_QUOTA_DAYS):\n                return False, 0\n            media_cnt = _count_mod_media_activity(cur, mod_user_id)\n            if media_cnt < MOD_MIN_MEDIA_IN_3_DAYS:\n                cur.execute(\n                    "UPDATE users SET is_admin_role = FALSE, mod_assigned_at = NULL, updated_at = NOW() WHERE user_id = %s;",\n                    (int(mod_user_id),),\n                )\n                return True, media_cnt\n            return False, media_cnt\n\n\ndef enforce_all_moderators_quota_db() -> list[tuple[int, int]]:\n    revoked: list[tuple[int, int]] = []\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("SELECT user_id FROM users WHERE is_admin_role = TRUE AND user_id <> %s;", (ADMIN_ID,))\n            mod_ids = [int(r[0]) for r in cur.fetchall()]\n    for m_uid in mod_ids:\n        dropped, cnt = enforce_moderator_quota_db(m_uid)\n        if dropped:\n            revoked.append((m_uid, cnt))\n    return revoked\n\n\ndef send_mod_gift_db(mod_user_id: int, target_user_id: int, points: float, gift_label: str) -> tuple[bool, str, int]:\n    if int(mod_user_id) == int(target_user_id):\n        return False, "Kendine hediye gönderemezsin.", 0\n    with get_db_connection() as conn:\n        with conn.transaction():\n            with conn.cursor() as cur:\n                # Ayni moderatorun eszamanli isteklerini sirala (limit asimini onler)\n                cur.execute("SELECT pg_advisory_xact_lock(%s);", (int(mod_user_id),))\n                used = _count_gifts_today(cur, mod_user_id)\n                if used >= MOD_DAILY_GIFT_LIMIT:\n                    return False, f"Günlük hediye limitin doldu ({MOD_DAILY_GIFT_LIMIT}/{MOD_DAILY_GIFT_LIMIT}).", used\n                cur.execute("SELECT is_banned FROM users WHERE user_id = %s;", (int(target_user_id),))\n                row = cur.fetchone()\n                if not row:\n                    return False, "Bu ID ile kayıtlı kullanıcı yok (kullanıcı botu en az bir kez başlatmış olmalı).", used\n                if row[0]:\n                    return False, "Bu kullanıcı engelli.", used\n                cur.execute(\n                    "UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;",\n                    (float(points), int(target_user_id)),\n                )\n                cur.execute(\n                    "INSERT INTO mod_gift_logs (mod_user_id, target_user_id, gift_label, points) VALUES (%s, %s, %s, %s);",\n                    (int(mod_user_id), int(target_user_id), gift_label, float(points)),\n                )\n                cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, \'gift_send\');", (int(mod_user_id),))\n                return True, "Hediye gönderildi.", used + 1\n\n\ndef create_submission(user_id: int, media_type: str, file_id: str, file_unique_id: str | None, caption: str | None) -> int:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                INSERT INTO submissions (user_id, media_type, file_id, file_unique_id, caption, status)\n                VALUES (%s, %s, %s, %s, %s, \'pending\') RETURNING id;\n                """,\n                (int(user_id), media_type, file_id, file_unique_id, caption),\n            )\n            return int(cur.fetchone()[0])\n\n\ndef approve_submission_db(submission_id: int, approver_uid: int) -> dict[str, Any]:\n    event = is_event_active()\n    with get_db_connection() as conn:\n        with conn.transaction():\n            with conn.cursor() as cur:\n                cur.execute("SELECT user_id, status FROM submissions WHERE id = %s FOR UPDATE;", (submission_id,))\n                row = cur.fetchone()\n                if not row or row[1] != "pending":\n                    return {"ok": False, "reason": "Bu medya zaten işlenmiş.", "stale": True}\n                target_uid = int(row[0])\n                if BLOCK_SELF_APPROVE and target_uid == int(approver_uid) and int(approver_uid) != ADMIN_ID:\n                    return {"ok": False, "reason": "Kendi medyanı onaylayamazsın.", "stale": False}\n                cur.execute(\n                    "UPDATE submissions SET status = \'approved\' WHERE id = %s RETURNING media_type, file_id, caption;",\n                    (submission_id,),\n                )\n                m_type, f_id, cap = cur.fetchone()\n                base = VIDEO_REWARD_POINTS if m_type == "video" else PHOTO_REWARD_POINTS\n                reward = round(base * EVENT_BONUS_MULTIPLIER, 2) if event else base\n                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (reward, target_uid))\n                cur.execute("SELECT COUNT(*) FROM submissions WHERE user_id = %s AND status = \'approved\';", (target_uid,))\n                cnt = int(cur.fetchone()[0] or 0)\n                surprise = cnt % SURPRISE_EVERY_N_MEDIA == 0\n                if surprise:\n                    cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (SURPRISE_BONUS_POINTS, target_uid))\n                if int(approver_uid) != ADMIN_ID:\n                    cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, \'media_approve\');", (int(approver_uid),))\n                    cur.execute(\n                        "INSERT INTO mod_media_actions (mod_user_id, submission_id, action) VALUES (%s, %s, \'approve\');",\n                        (int(approver_uid), submission_id),\n                    )\n                return {\n                    "ok": True, "target_uid": target_uid, "media_type": m_type, "file_id": f_id,\n                    "caption": cap, "reward": reward, "surprise": surprise,\n                }\n\n\ndef reject_submission_db(submission_id: int, rejecter_uid: int | None = None) -> int | None:\n    with get_db_connection() as conn:\n        with conn.transaction():\n            with conn.cursor() as cur:\n                cur.execute(\n                    "UPDATE submissions SET status = \'rejected\' WHERE id = %s AND status = \'pending\' RETURNING user_id;",\n                    (submission_id,),\n                )\n                row = cur.fetchone()\n                if not row:\n                    return None\n                if rejecter_uid is not None and int(rejecter_uid) != ADMIN_ID:\n                    cur.execute(\n                        "INSERT INTO mod_media_actions (mod_user_id, submission_id, action) VALUES (%s, %s, \'reject\');",\n                        (int(rejecter_uid), submission_id),\n                    )\n                return int(row[0])\n\n\n_TODAY_SQL = "(%s AT TIME ZONE \'Europe/Istanbul\')::date = (NOW() AT TIME ZONE \'Europe/Istanbul\')::date"\n\n\ndef get_moderators_overview():\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                SELECT u.user_id, u.full_name, u.username,\n                  (SELECT COUNT(*) FROM mod_media_actions a\n                    WHERE a.mod_user_id = u.user_id\n                      AND (a.created_at AT TIME ZONE \'Europe/Istanbul\')::date = (NOW() AT TIME ZONE \'Europe/Istanbul\')::date)\n                FROM users u\n                WHERE u.is_admin_role = TRUE AND u.user_id <> %s\n                ORDER BY u.full_name NULLS LAST, u.user_id LIMIT 40;\n                """,\n                (ADMIN_ID,),\n            )\n            return cur.fetchall()\n\n\ndef get_mod_detail(mod_id: int) -> dict[str, Any] | None:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                "SELECT full_name, username, is_admin_role, mod_assigned_at FROM users WHERE user_id = %s;",\n                (int(mod_id),),\n            )\n            u = cur.fetchone()\n            if not u:\n                return None\n            cur.execute(\n                f"""\n                SELECT\n                  COUNT(*) FILTER (WHERE action = \'approve\' AND {_TODAY_SQL % \'created_at\'}),\n                  COUNT(*) FILTER (WHERE action = \'reject\' AND {_TODAY_SQL % \'created_at\'}),\n                  COUNT(*) FILTER (WHERE action = \'approve\'),\n                  COUNT(*) FILTER (WHERE action = \'reject\')\n                FROM mod_media_actions WHERE mod_user_id = %s;\n                """,\n                (int(mod_id),),\n            )\n            ap_t, rj_t, ap_all, rj_all = [int(x or 0) for x in cur.fetchone()]\n            cur.execute(\n                f"SELECT COUNT(*) FROM submissions WHERE user_id = %s AND {_TODAY_SQL % \'created_at\'};",\n                (int(mod_id),),\n            )\n            own_today = int(cur.fetchone()[0] or 0)\n            cur.execute(\n                f"SELECT COUNT(*) FROM mod_activity_log WHERE mod_user_id = %s AND action = \'ticket_reply\' AND {_TODAY_SQL % \'created_at\'};",\n                (int(mod_id),),\n            )\n            tickets_today = int(cur.fetchone()[0] or 0)\n            cur.execute(\n                f"""\n                SELECT g.gift_label, g.points, g.target_user_id, g.created_at\n                FROM mod_gift_logs g WHERE g.mod_user_id = %s AND {_TODAY_SQL % \'g.created_at\'}\n                ORDER BY g.id DESC;\n                """,\n                (int(mod_id),),\n            )\n            gifts = cur.fetchall()\n            cur.execute(\n                """\n                SELECT GREATEST(\n                  (SELECT MAX(created_at) FROM mod_activity_log WHERE mod_user_id = %s),\n                  (SELECT MAX(created_at) FROM mod_media_actions WHERE mod_user_id = %s)\n                );\n                """,\n                (int(mod_id), int(mod_id)),\n            )\n            last_act = cur.fetchone()[0]\n            quota_cnt = _count_mod_media_activity(cur, mod_id)\n    return {\n        "full_name": u[0], "username": u[1], "is_mod": bool(u[2]), "assigned_at": u[3],\n        "approved_today": ap_t, "rejected_today": rj_t, "approved_all": ap_all, "rejected_all": rj_all,\n        "own_today": own_today, "tickets_today": tickets_today, "gifts": gifts,\n        "last_activity": last_act, "quota": quota_cnt,\n    }\n\n\ndef get_mod_media_history(mod_id: int, today_only: bool, offset: int, limit: int):\n    cond = f" AND {_TODAY_SQL % \'a.created_at\'}" if today_only else ""\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                f"""\n                SELECT a.submission_id, a.action, a.created_at, s.media_type, s.file_id, s.caption,\n                       s.user_id, u.username, u.full_name\n                FROM mod_media_actions a\n                JOIN submissions s ON s.id = a.submission_id\n                LEFT JOIN users u ON u.user_id = s.user_id\n                WHERE a.mod_user_id = %s{cond}\n                ORDER BY a.id DESC OFFSET %s LIMIT %s;\n                """,\n                (int(mod_id), int(offset), int(limit)),\n            )\n            return cur.fetchall()\n\n\ndef get_pending_submissions(limit: int = 10):\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.file_id, s.caption, s.risk_score, s.risk_level\n                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id\n                WHERE s.status = \'pending\' ORDER BY s.risk_score DESC, s.id ASC LIMIT %s;\n                """,\n                (limit,),\n            )\n            return cur.fetchall()\n\n\ndef get_gallery_progress() -> tuple[int, int]:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute("SELECT COUNT(*) FROM submissions WHERE status = \'approved\';")\n            total = int(cur.fetchone()[0] or 0)\n    goal_raw = get_setting("gallery_goal")\n    goal = int(goal_raw) if goal_raw and goal_raw.isdigit() and int(goal_raw) > 0 else DEFAULT_GALLERY_GOAL\n    return total, goal\n\n\ndef check_gallery_goal() -> tuple[bool, int, int]:\n    total, goal = get_gallery_progress()\n    if total >= goal and get_setting("goal_notified") != str(goal):\n        set_setting("goal_notified", str(goal))\n        return True, total, goal\n    return False, total, goal\n\n\ndef create_support_ticket(user_id: int, message_text: str) -> tuple[int | None, str | None]:\n    with get_db_connection() as conn:\n        with conn.transaction():\n            with conn.cursor() as cur:\n                cur.execute("SELECT pg_advisory_xact_lock(%s);", (int(user_id),))\n                cur.execute("SELECT COUNT(*) FROM support_tickets WHERE user_id = %s AND status = \'open\';", (int(user_id),))\n                if int(cur.fetchone()[0]) >= MAX_OPEN_TICKETS_PER_USER:\n                    return None, "ticket_limit"\n                cur.execute(\n                    "INSERT INTO support_tickets (user_id, message_text, status) VALUES (%s, %s, \'open\') RETURNING id;",\n                    (int(user_id), message_text),\n                )\n                return int(cur.fetchone()[0]), None\n\n\ndef get_open_support_tickets(limit: int = 15):\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                SELECT t.id, t.user_id, u.username, u.full_name, t.message_text, t.created_at\n                FROM support_tickets t LEFT JOIN users u ON u.user_id = t.user_id\n                WHERE t.status = \'open\' ORDER BY t.id ASC LIMIT %s;\n                """,\n                (limit,),\n            )\n            return cur.fetchall()\n\n\ndef answer_support_ticket_db(ticket_id: int, answerer_uid: int, reply_text: str) -> tuple[bool, int | None]:\n    with get_db_connection() as conn:\n        with conn.transaction():\n            with conn.cursor() as cur:\n                cur.execute(\n                    """\n                    UPDATE support_tickets\n                    SET status = \'answered\', reply_text = %s, answered_by = %s, answered_at = NOW(), closed_at = NOW()\n                    WHERE id = %s AND status = \'open\' RETURNING user_id;\n                    """,\n                    (reply_text, int(answerer_uid), int(ticket_id)),\n                )\n                row = cur.fetchone()\n                if not row:\n                    return False, None\n                if int(answerer_uid) != ADMIN_ID:\n                    cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, \'ticket_reply\');", (int(answerer_uid),))\n                return True, int(row[0])\n\n\ndef close_support_ticket_db(ticket_id: int) -> bool:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                "UPDATE support_tickets SET status = \'closed\', closed_at = NOW() WHERE id = %s AND status = \'open\';",\n                (int(ticket_id),),\n            )\n            return cur.rowcount > 0\n\n\ndef get_bot_stats() -> dict[str, int]:\n    with get_db_connection() as conn:\n        with conn.cursor() as cur:\n            cur.execute(\n                """\n                SELECT\n                  (SELECT COUNT(*) FROM users),\n                  (SELECT COUNT(*) FROM users WHERE is_banned),\n                  (SELECT COUNT(*) FROM users WHERE is_admin_role AND user_id <> %s),\n                  (SELECT COUNT(*) FROM submissions WHERE status = \'pending\'),\n                  (SELECT COUNT(*) FROM submissions WHERE status = \'approved\'),\n                  (SELECT COUNT(*) FROM support_tickets WHERE status = \'open\');\n                """,\n                (ADMIN_ID,),\n            )\n            r = cur.fetchone()\n    return {\n        "users": int(r[0]), "banned": int(r[1]), "mods": int(r[2]),\n        "pending_subs": int(r[3]), "approved_subs": int(r[4]), "open_tickets": int(r[5]),\n    }\n\n\n# --- MENULER ---\ndef _group_link_ok() -> bool:\n    return GROUP_INVITE_LINK.startswith("http") and GROUP_INVITE_LINK.rstrip("/") not in ("https://t.me", "http://t.me")\n\n\ndef build_main_menu_kb(is_mod: bool, is_admin: bool) -> InlineKeyboardMarkup:\n    rows: list[list[InlineKeyboardButton]] = [\n        [\n            InlineKeyboardButton(text="📤 Medya Gönder", callback_data="menu:send_media"),\n            InlineKeyboardButton(text="🆘 Destek Talebi", callback_data="menu:support"),\n        ],\n        [\n            InlineKeyboardButton(text="👤 Profilim", callback_data="menu:profile"),\n            InlineKeyboardButton(text="🏆 Sıralama", callback_data="menu:leaderboard"),\n        ],\n    ]\n    if _group_link_ok():\n        rows.append([InlineKeyboardButton(text="👥 Gruba Katıl", url=GROUP_INVITE_LINK)])\n    if is_mod:\n        rows.append([InlineKeyboardButton(text="🛡 Moderatör Paneli", callback_data="menu:mod")])\n    if is_admin:\n        rows.append([InlineKeyboardButton(text="⚙️ Admin Paneli", callback_data="menu:admin")])\n    return InlineKeyboardMarkup(inline_keyboard=rows)\n\n\ndef build_mod_panel_kb() -> InlineKeyboardMarkup:\n    return InlineKeyboardMarkup(\n        inline_keyboard=[\n            [InlineKeyboardButton(text="⏱ Saatlik Etkinlik", callback_data="mpanel:hourly")],\n            [InlineKeyboardButton(text="🖼 Resim/Video Onayı", callback_data="mpanel:media")],\n            [InlineKeyboardButton(text="📩 Destek Talepleri", callback_data="mpanel:tickets")],\n            [InlineKeyboardButton(text=f"🎁 Hediye Gönder ({MOD_DAILY_GIFT_LIMIT}/gün)", callback_data="mpanel:gift")],\n            [InlineKeyboardButton(text="💰 Günlük Ödemen", callback_data="mpanel:daily_pay")],\n            [InlineKeyboardButton(text="⬅️ Geri", callback_data="menu:main")],\n        ]\n    )\n\n\ndef build_admin_panel_kb() -> InlineKeyboardMarkup:\n    return InlineKeyboardMarkup(\n        inline_keyboard=[\n            [\n                InlineKeyboardButton(text="Bekleyen Medyalar", callback_data="apanel:media"),\n                InlineKeyboardButton(text="Destek Talepleri", callback_data="apanel:tickets"),\n            ],\n            [\n                InlineKeyboardButton(text="Saatlik Etkinlik", callback_data="apanel:hourly"),\n                InlineKeyboardButton(text="Duyuru Gönder", callback_data="apanel:broadcast"),\n            ],\n            [InlineKeyboardButton(text="🛡 Moderatörler", callback_data="apanel:mods")],\n            [\n                InlineKeyboardButton(text="👥 Kullanıcı Yönetimi", callback_data="apanel:users"),\n                InlineKeyboardButton(text="📡 Kanal Ayarı", callback_data="apanel:channel"),\n            ],\n            [\n                InlineKeyboardButton(text="Galeri Hedefi", callback_data="apanel:goal"),\n                InlineKeyboardButton(text="⬅️ Geri", callback_data="menu:main"),\n            ],\n        ]\n    )\n\n\ndef build_event_kb(prefix: str, back_cb: str) -> InlineKeyboardMarkup:\n    rows = [\n        [\n            InlineKeyboardButton(text="1 Saat", callback_data=f"{prefix}:start:1"),\n            InlineKeyboardButton(text="3 Saat", callback_data=f"{prefix}:start:3"),\n        ],\n        [\n            InlineKeyboardButton(text="6 Saat", callback_data=f"{prefix}:start:6"),\n            InlineKeyboardButton(text="12 Saat", callback_data=f"{prefix}:start:12"),\n        ],\n        [InlineKeyboardButton(text="⏹ Etkinliği Kapat", callback_data=f"{prefix}:stop")],\n    ]\n    return with_back(rows, back_cb)\n\n\nasync def send_main_menu(bot: Bot, chat_id: int, user_id: int, full_name: str | None, is_mod: bool, edit_msg: Message | None = None) -> None:\n    ev_on = await run_db(is_event_active)\n    total, goal = await run_db(get_gallery_progress)\n    ev = f"\\n⚡ Aktif Etkinlik: <b>{EVENT_BONUS_MULTIPLIER}x Puan</b>" if ev_on else ""\n    txt = (\n        f"Selam {html.escape(full_name or \'Kullanıcı\')}!{ev}\\n"\n        f"🖼 Galeri hedefi: <b>{total}/{goal}</b>\\n"\n        "Aşağıdaki butonlardan devam edebilirsin."\n    )\n    kb = build_main_menu_kb(is_mod, is_super_admin(user_id))\n    if edit_msg:\n        await safe_edit(edit_msg, txt, kb)\n        return\n    await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)\n\n\nasync def send_mod_panel(bot: Bot, chat_id: int, mod_uid: int, edit_msg: Message | None = None) -> None:\n    dropped, cnt = await run_db(enforce_moderator_quota_db, mod_uid)\n    if dropped:\n        txt = (\n            f"⚠️ Son {MOD_QUOTA_DAYS} günde toplam {cnt}/{MOD_MIN_MEDIA_IN_3_DAYS} medya "\n            "paylaşımı/onayı yapmadığın için moderatör yetkin otomatik alındı."\n        )\n        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Ana Menü", callback_data="menu:main")]])\n        if edit_msg:\n            await safe_edit(edit_msg, txt, kb, parse_mode=None)\n        else:\n            await bot.send_message(chat_id=chat_id, text=txt, reply_markup=kb)\n        return\n\n    gifts_used = await run_db(get_mod_daily_gifts_used, mod_uid)\n    media_3d = await run_db(count_mod_media_last_3_days, mod_uid)\n    stats = await run_db(get_bot_stats)\n    ev_status = await run_db(describe_event)\n    txt = (\n        "<b>🛡 Moderatör Paneli</b>\\n"\n        f"• Saatlik Etkinlik: <b>{html.escape(ev_status)}</b>\\n"\n        f"• Bekleyen Resim/Video: <b>{stats[\'pending_subs\']}</b>\\n"\n        f"• Açık Destek Talebi: <b>{stats[\'open_tickets\']}</b>\\n"\n        f"• Hediye Hakkı (Bugün): <b>{gifts_used}/{MOD_DAILY_GIFT_LIMIT}</b>\\n"\n        f"• Son {MOD_QUOTA_DAYS} Gün Medya: <b>{media_3d}/{MOD_MIN_MEDIA_IN_3_DAYS}</b>"\n    )\n    kb = build_mod_panel_kb()\n    if edit_msg:\n        await safe_edit(edit_msg, txt, kb)\n        return\n    await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)\n\n\nasync def render_admin_home(msg: Message) -> None:\n    stats = await run_db(get_bot_stats)\n    ev_status = await run_db(describe_event)\n    txt = (\n        "<b>Admin Paneli</b>\\n"\n        f"Kullanıcı: {stats[\'users\']} (engelli: {stats[\'banned\']}) | Moderatör: {stats[\'mods\']}\\n"\n        f"Bekleyen Medya: {stats[\'pending_subs\']} | Onaylı Medya: {stats[\'approved_subs\']} | Açık Talep: {stats[\'open_tickets\']}\\n"\n        f"Etkinlik: {html.escape(ev_status)}"\n    )\n    await safe_edit(msg, txt, build_admin_panel_kb())\n\n\nasync def send_pending_media_batch(bot: Bot, chat_id: int, mod_only: bool = False) -> None:\n    rows = await run_db(get_pending_submissions, 10)\n    back_cb = "menu:mod" if mod_only else "menu:admin"\n    if not rows:\n        await bot.send_message(chat_id=chat_id, text="Bekleyen resim/video bulunmuyor.", reply_markup=with_back([], back_cb))\n        return\n    for sub_id, u_id, uname, fname, m_type, f_id, cap, risk_score, risk_level in rows:\n        kb = InlineKeyboardMarkup(\n            inline_keyboard=[\n                [\n                    InlineKeyboardButton(text="✅ Onayla", callback_data=f"media:app:{sub_id}"),\n                    InlineKeyboardButton(text="❌ Reddet", callback_data=f"media:rej:{sub_id}"),\n                ]\n            ]\n        )\n        risk_label = {"low": "DÜŞÜK", "medium": "ORTA", "high": "YÜKSEK"}.get(str(risk_level), "DÜŞÜK")\n        caption = f"Medya #{sub_id} | Gönderen: Anonim | Risk: {risk_label} ({int(risk_score)}/10)"\n        try:\n            if m_type == "video":\n                await bot.send_video(chat_id=chat_id, video=f_id, caption=caption[:1024], parse_mode="HTML", reply_markup=kb)\n            else:\n                await bot.send_photo(chat_id=chat_id, photo=f_id, caption=caption[:1024], parse_mode="HTML", reply_markup=kb)\n        except Exception as exc:\n            logger.warning("Bekleyen medya #%s gonderilemedi: %s", sub_id, exc)\n        await asyncio.sleep(0.15)\n    await bot.send_message(chat_id=chat_id, text="Liste sonu (en eski 10 medya gösterildi).", reply_markup=with_back([], back_cb))\n\n\nasync def send_tickets_batch(bot: Bot, chat_id: int, mod_only: bool = False) -> None:\n    rows = await run_db(get_open_support_tickets, 15)\n    back_cb = "menu:mod" if mod_only else "menu:admin"\n    if not rows:\n        await bot.send_message(chat_id=chat_id, text="Açık destek talebi bulunmuyor.", reply_markup=with_back([], back_cb))\n        return\n    prefix = "mticket" if mod_only else "aticket"\n    for ticket_id, t_uid, t_uname, t_fname, msg_text, created_at in rows:\n        ts = created_at.astimezone(TR_TZ).strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "astimezone") else str(created_at)\n        txt = (\n            f"<b>Destek Talebi #{ticket_id}</b> [AÇIK]\\n"\n            "Kullanıcı: Anonim\\n" if mod_only else f"Kullanıcı: {fmt_copyable_user(int(t_uid), t_uname, t_fname)}\\n"\n            f"Tarih: {html.escape(ts)}\\n"\n            f"Mesaj: {html.escape(msg_text[:1500])}"\n        )\n        kb = InlineKeyboardMarkup(\n            inline_keyboard=[\n                [\n                    InlineKeyboardButton(text="💬 Yanıtla", callback_data=f"{prefix}:reply:{ticket_id}"),\n                    InlineKeyboardButton(text="🗑 Kapat", callback_data=f"{prefix}:close:{ticket_id}"),\n                ]\n            ]\n        )\n        await bot.send_message(chat_id=chat_id, text=txt[:4000], parse_mode="HTML", reply_markup=kb)\n        await asyncio.sleep(0.15)\n    await bot.send_message(chat_id=chat_id, text="Liste sonu.", reply_markup=with_back([], back_cb))\n\n\nasync def notify_staff(bot: Bot, text: str, exclude: int | None = None) -> None:\n    ids = {ADMIN_ID}\n    with suppress(Exception):\n        ids.update(await run_db(get_moderator_ids))\n    if exclude is not None:\n        ids.discard(int(exclude))\n    for target in ids:\n        with suppress(Exception):\n            await bot.send_message(chat_id=target, text=text, parse_mode="HTML")\n\n\nasync def notify_staff_media(bot: Bot, sub_id: int, media_type: str, file_id: str, uid: int, username: str | None, full_name: str | None) -> None:\n    """Admin kimliği görür; moderatörlere anonim medya kartı gider."""\n    mods: set[int] = set()\n    with suppress(Exception):\n        mods.update(await run_db(get_moderator_ids))\n    mods.discard(int(uid))\n    kb = InlineKeyboardMarkup(inline_keyboard=[[\n        InlineKeyboardButton(text="✅ Onayla", callback_data=f"media:app:{sub_id}"),\n        InlineKeyboardButton(text="❌ Reddet", callback_data=f"media:rej:{sub_id}"),\n    ]])\n    risk_score, risk_level, risk_reasons = await run_db(get_submission_risk, sub_id)\n    risk_label = {"low": "DÜŞÜK", "medium": "ORTA", "high": "YÜKSEK"}.get(risk_level, "DÜŞÜK")\n    risk_text = f"\\nRisk: {risk_label} ({risk_score}/10)" + (" — " + ", ".join(risk_reasons) if risk_reasons else "")\n    # Admin-only message includes identifying details and original caption.\n    admin_cap = f"Yeni {media_type} #{sub_id} | {fmt_copyable_user(uid, username, full_name)}{risk_text}"\n    try:\n        if media_type == "video":\n            await bot.send_video(chat_id=ADMIN_ID, video=file_id, caption=admin_cap[:1024], parse_mode="HTML", reply_markup=kb)\n        else:\n            await bot.send_photo(chat_id=ADMIN_ID, photo=file_id, caption=admin_cap[:1024], parse_mode="HTML", reply_markup=kb)\n    except Exception as exc:\n        logger.warning("Admin medya bildirimi gonderilemedi: %s", exc)\n    # Moderators receive no user ID, name, username, or user-provided caption.\n    mod_cap = f"Yeni {media_type} #{sub_id} | Gönderen: Anonim{risk_text}"\n    for target in mods:\n        try:\n            if media_type == "video":\n                await bot.send_video(chat_id=target, video=file_id, caption=mod_cap[:1024], parse_mode="HTML", reply_markup=kb)\n            else:\n                await bot.send_photo(chat_id=target, photo=file_id, caption=mod_cap[:1024], parse_mode="HTML", reply_markup=kb)\n        except Exception as exc:\n            logger.warning("Anonim moderator medya bildirimi %s kisisine gonderilemedi: %s", target, exc)\n\n\n# --- ENGEL / KAYIT MIDDLEWARE ---\nclass UserGuardMiddleware(BaseMiddleware):\n    """Her guncellemede kullaniciyi kaydeder, engelliyse durdurur, moderator bilgisini handler\'a verir."""\n\n    async def __call__(self, handler, event, data):\n        user = data.get("event_from_user")\n        if user is None or user.is_bot:\n            return await handler(event, data)\n        try:\n            banned, is_mod = await run_db(upsert_user, user.id, user.username, user.full_name)\n        except Exception:\n            logger.exception("Kullanici kaydi basarisiz")\n            banned, is_mod = False, False\n        if is_super_admin(user.id):\n            banned, is_mod = False, False\n        if banned:\n            with suppress(Exception):\n                if isinstance(event, CallbackQuery):\n                    await event.answer("Hesabın engellendi.", show_alert=True)\n                elif isinstance(event, Message):\n                    await event.answer("Hesabın engellendi.")\n            return None\n        data["is_mod"] = is_mod\n        return await handler(event, data)\n\n\n# --- KOMUTLAR ---\n@router.message(CommandStart())\nasync def cmd_start(message: Message, bot: Bot, is_mod: bool) -> None:\n    user = message.from_user\n    if not user:\n        return\n    clear_state(user.id)\n    await send_main_menu(bot, message.chat.id, user.id, user.full_name, is_mod)\n\n\n# --- KULLANICI KARTI (admin, butonlu yonetim) ---\nasync def build_user_card(target_uid: int) -> tuple[str | None, InlineKeyboardMarkup | None]:\n    prof = await run_db(get_user_profile, target_uid)\n    if not prof:\n        return None, None\n    roles = [name for key, name in (("mod", "Moderatör"), ("vip", "VIP"), ("tribute", "Tribute"), ("commentator", "Yorumcu")) if prof[key]]\n    txt = (\n        "<b>👤 Kullanıcı Yönetimi</b>\\n"\n        f"{fmt_copyable_user(target_uid, prof[\'username\'], prof[\'full_name\'])}\\n"\n        f"Puan: <b>{fmt_pts(prof[\'points\'])}</b> | Sıra: <b>#{prof[\'rank\']}</b>\\n"\n        f"Onaylı medya: {prof[\'approved\']} | Bekleyen: {prof[\'pending\']}\\n"\n        f"Roller: {\', \'.join(roles) if roles else \'yok\'}\\n"\n        f"Durum: <b>{\'ENGELLİ\' if prof[\'banned\'] else \'Aktif\'}</b>"\n    )\n\n    def mark(on: bool) -> str:\n        return "✅" if on else "▫️"\n\n    kb = InlineKeyboardMarkup(\n        inline_keyboard=[\n            [\n                InlineKeyboardButton(text=f"{mark(prof[\'mod\'])} Moderatör", callback_data=f"apanel:ut:{target_uid}:mod"),\n                InlineKeyboardButton(text=f"{mark(prof[\'vip\'])} VIP", callback_data=f"apanel:ut:{target_uid}:vip"),\n            ],\n            [\n                InlineKeyboardButton(text=f"{mark(prof[\'tribute\'])} Tribute", callback_data=f"apanel:ut:{target_uid}:tribute"),\n                InlineKeyboardButton(text=f"{mark(prof[\'commentator\'])} Yorumcu", callback_data=f"apanel:ut:{target_uid}:yorumcu"),\n            ],\n            [\n                InlineKeyboardButton(text="🚫 Engeli Kaldır" if prof["banned"] else "⛔ Engelle", callback_data=f"apanel:ub:{target_uid}"),\n                InlineKeyboardButton(text="➕➖ Puan", callback_data=f"apanel:up:{target_uid}"),\n            ],\n            [InlineKeyboardButton(text="⬅️ Geri", callback_data="apanel:users")],\n        ]\n    )\n    return txt, kb\n\n\n# --- CALLBACK YONETIMI ---\n@router.callback_query()\nasync def handle_callbacks(callback: CallbackQuery, bot: Bot, is_mod: bool) -> None:\n    user = callback.from_user\n    data = callback.data or ""\n    msg = callback.message if isinstance(callback.message, Message) else None\n    if not user or not msg:\n        await callback.answer()\n        return\n\n    uid = user.id\n    chat_id = msg.chat.id\n    is_admin = is_super_admin(uid)\n    head = data.split(":")[0]\n\n    # Yetki kontrolleri (tum admin / moderator / medya callback\'leri)\n    if head in ("apanel", "aticket", "aev") or data == "menu:admin":\n        if not is_admin:\n            await callback.answer("Bu panel sadece admine özeldir.", show_alert=True)\n            return\n    if head in ("mpanel", "mticket", "mev") or data == "menu:mod":\n        if not is_mod:\n            await callback.answer("Bu panel moderatörlere özeldir.", show_alert=True)\n            return\n    if head == "media" and not (is_admin or is_mod):\n        await callback.answer("Yetkisiz.", show_alert=True)\n        return\n\n    # --- Moderator paneli ---\n    if data in ("menu:mod", "mpanel:home"):\n        clear_state(uid)\n        await callback.answer()\n        await send_mod_panel(bot, chat_id, uid, edit_msg=msg)\n        return\n\n    if data == "mpanel:daily_pay":\n        media_3d = await run_db(count_mod_media_last_3_days, uid)\n        await callback.answer()\n        txt = (\n            "<b>Günlük Ödemen</b>\\n\\n"\n            f"{html.escape(MOD_DAILY_PAY_MESSAGE)}\\n\\n"\n            f"• Son {MOD_QUOTA_DAYS} Gün Medya (paylaştığın + onayladığın): <b>{media_3d}/{MOD_MIN_MEDIA_IN_3_DAYS}</b>\\n"\n            f"• Kural: {MOD_QUOTA_DAYS} günde toplam {MOD_MIN_MEDIA_IN_3_DAYS} medya yapmazsan yetkin otomatik alınır."\n        )\n        await safe_edit(msg, txt, build_mod_panel_kb())\n        return\n\n    if data == "mpanel:hourly":\n        await callback.answer()\n        ev = await run_db(describe_event)\n        await safe_edit(\n            msg,\n            f"<b>Saatlik Etkinlik</b>\\nDurum: <b>{html.escape(ev)}</b> ({EVENT_BONUS_MULTIPLIER}x puan)",\n            build_event_kb("mev", "menu:mod"),\n        )\n        return\n\n    if data == "mpanel:media":\n        await callback.answer()\n        await send_pending_media_batch(bot, chat_id, mod_only=True)\n        return\n\n    if data == "mpanel:tickets":\n        await callback.answer()\n        await send_tickets_batch(bot, chat_id, mod_only=True)\n        return\n\n    if data == "mpanel:gift":\n        used = await run_db(get_mod_daily_gifts_used, uid)\n        if used >= MOD_DAILY_GIFT_LIMIT:\n            await callback.answer(f"Günlük hediye limitin doldu ({MOD_DAILY_GIFT_LIMIT}/{MOD_DAILY_GIFT_LIMIT}).", show_alert=True)\n            return\n        clear_state(uid)\n        set_state(uid, "gift")\n        await callback.answer()\n        await bot.send_message(\n            chat_id=chat_id,\n            text=(\n                f"Hediye göndermek için şu formatta yaz (Kalan: {MOD_DAILY_GIFT_LIMIT - used}, en fazla {MOD_GIFT_MAX_POINTS} puan):\\n"\n                "<code>kullanici_id puan hediye_adi</code>\\nÖrnek: <code>123456789 50 Gül</code>"\n            ),\n            parse_mode="HTML",\n            reply_markup=with_back([], "menu:mod"),\n        )\n        return\n\n    # --- Etkinlik (moderator ve admin ortak) ---\n    if head in ("mev", "aev"):\n        parts = data.split(":")\n        action = parts[1] if len(parts) > 1 else ""\n        if action == "start":\n            hrs = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1\n            await run_db(activate_timed_event, hrs)\n            if head == "mev":\n                await run_db(log_mod_activity, uid, "event_start")\n            await callback.answer(f"{hrs} saatlik etkinlik başlatıldı.", show_alert=True)\n        elif action == "stop":\n            await run_db(stop_event)\n            if head == "mev":\n                await run_db(log_mod_activity, uid, "event_stop")\n            await callback.answer("Etkinlik kapatıldı.", show_alert=True)\n        else:\n            await callback.answer()\n            return\n        if head == "mev":\n            await send_mod_panel(bot, chat_id, uid, edit_msg=msg)\n        else:\n            await render_admin_home(msg)\n        return\n\n    # --- Destek talebi islemleri (moderator ve admin ortak) ---\n    if head in ("mticket", "aticket"):\n        parts = data.split(":")\n        action = parts[1] if len(parts) > 1 else ""\n        tid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0\n        if action == "close":\n            ok = await run_db(close_support_ticket_db, tid)\n            await callback.answer("Kapatıldı." if ok else "Zaten kapalı.", show_alert=True)\n            await safe_delete_message(msg)\n        elif action == "reply" and tid:\n            clear_state(uid)\n            set_state(uid, "ticket_reply", tid=tid)\n            await callback.answer()\n            back = "menu:admin" if head == "aticket" else "menu:mod"\n            await bot.send_message(chat_id=chat_id, text=f"Destek talebi #{tid} için yanıtını yaz:", reply_markup=with_back([], back))\n        else:\n            await callback.answer()\n        return\n\n    # --- Medya onay / red ---\n    if head == "media":\n        parts = data.split(":")\n        action = parts[1] if len(parts) > 1 else ""\n        sub_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0\n        if action == "app":\n            res = await run_db(approve_submission_db, sub_id, uid)\n            if not res["ok"]:\n                await callback.answer(res["reason"], show_alert=True)\n                if res.get("stale"):\n                    await safe_delete_message(msg)\n                return\n            await callback.answer("Onaylandı.")\n            await safe_delete_message(msg)\n            target_uid = res["target_uid"]\n            extra = f"\\nSürpriz bonus: +{fmt_pts(SURPRISE_BONUS_POINTS)} puan!" if res["surprise"] else ""\n            with suppress(Exception):\n                await bot.send_message(chat_id=target_uid, text=f"✅ Medyan onaylandı! +{fmt_pts(res[\'reward\'])} puan eklendi.{extra}")\n            channel = _parse_channel_id(await run_db(get_setting, "channel_id"))\n            if channel is not None:\n                cap = (res["caption"] or "")[:1024] or None\n                try:\n                    if res["media_type"] == "video":\n                        await bot.send_video(chat_id=channel, video=res["file_id"], caption=cap)\n                    else:\n                        await bot.send_photo(chat_id=channel, photo=res["file_id"], caption=cap)\n                except Exception as exc:\n                    logger.warning("Kanala yayin basarisiz: %s", exc)\n                    with suppress(Exception):\n                        await bot.send_message(chat_id=ADMIN_ID, text=f"⚠️ Medya #{sub_id} kanala gönderilemedi: {exc}")\n            reached, total, goal = await run_db(check_gallery_goal)\n            if reached:\n                with suppress(Exception):\n                    await bot.send_message(chat_id=ADMIN_ID, text=f"🎉 Galeri hedefi tamamlandı! ({total}/{goal})")\n        elif action == "rej":\n            owner = await run_db(reject_submission_db, sub_id, uid)\n            if owner is None:\n                await callback.answer("Bu medya zaten işlenmiş.", show_alert=True)\n                await safe_delete_message(msg)\n                return\n            await callback.answer("Reddedildi.")\n            await safe_delete_message(msg)\n            with suppress(Exception):\n                await bot.send_message(chat_id=owner, text=f"❌ Medyan (#{sub_id}) reddedildi.")\n        else:\n            await callback.answer()\n        return\n\n    # --- Admin paneli ---\n    if data == "menu:admin":\n        clear_state(uid)\n        await callback.answer()\n        await render_admin_home(msg)\n        return\n\n    if data == "apanel:users":\n        clear_state(uid)\n        set_state(uid, "user_lookup")\n        await callback.answer()\n        await safe_edit(msg, "Yönetmek istediğin kullanıcının ID\'sini yaz (kullanıcı botu en az bir kez başlatmış olmalı):", with_back([], "menu:admin"))\n        return\n\n    _p = data.split(":")\n    if len(_p) >= 3 and _p[0] == "apanel" and _p[1] in ("u", "ut", "ub", "up") and _p[2].isdigit():\n        t_uid = int(_p[2])\n        action = _p[1]\n        if action == "up":\n            clear_state(uid)\n            set_state(uid, "points", target=t_uid)\n            await callback.answer()\n            await bot.send_message(\n                chat_id=chat_id,\n                text="Eklenecek veya düşülecek puanı yaz (örn: 25 veya -10):",\n                reply_markup=with_back([], f"apanel:u:{t_uid}"),\n            )\n            return\n        if action == "u":\n            await callback.answer()\n        elif action == "ut":\n            key = _p[3] if len(_p) > 3 else ""\n            if key not in ROLE_ALIASES:\n                await callback.answer()\n                return\n            if t_uid == ADMIN_ID:\n                await callback.answer("Admin zaten tüm yetkilere sahip.", show_alert=True)\n                return\n            prof = await run_db(get_user_profile, t_uid)\n            if not prof:\n                await callback.answer("Kullanıcı bulunamadı.", show_alert=True)\n                return\n            flag_col, label = ROLE_ALIASES[key]\n            prof_key = {"mod": "mod", "vip": "vip", "tribute": "tribute", "yorumcu": "commentator"}[key]\n            new_val = not prof[prof_key]\n            await run_db(set_user_role_flag, t_uid, flag_col, new_val)\n            await callback.answer(f"{label} {\'verildi\' if new_val else \'alındı\'}.")\n            if new_val:\n                with suppress(Exception):\n                    if key == "mod":\n                        await bot.send_message(chat_id=t_uid, text=f"🛡 Moderatör yetkisi verildi.\\n{MOD_DAILY_PAY_MESSAGE}\\nMenü için /start yaz.")\n                    else:\n                        await bot.send_message(chat_id=t_uid, text=f"Hesabına <b>{label}</b> rolü tanımlandı.", parse_mode="HTML")\n            elif key == "mod":\n                with suppress(Exception):\n                    await bot.send_message(chat_id=t_uid, text="Moderatör yetkin admin tarafından alındı.")\n        elif action == "ub":\n            if t_uid == ADMIN_ID:\n                await callback.answer("Admin engellenemez.", show_alert=True)\n                return\n            prof = await run_db(get_user_profile, t_uid)\n            if not prof:\n                await callback.answer("Kullanıcı bulunamadı.", show_alert=True)\n                return\n            new_ban = not prof["banned"]\n            await run_db(set_ban, t_uid, new_ban)\n            await callback.answer("Kullanıcı engellendi." if new_ban else "Engel kaldırıldı.")\n        txt, kb = await build_user_card(t_uid)\n        if txt:\n            await safe_edit(msg, txt, kb)\n        else:\n            await safe_edit(msg, "Kullanıcı bulunamadı.", with_back([], "apanel:users"))\n        return\n\n    if data in ("apanel:channel", "apanel:choff"):\n        if data == "apanel:choff":\n            await run_db(set_setting, "channel_id", None)\n            await callback.answer("Kanal yayını kapatıldı.", show_alert=True)\n        else:\n            await callback.answer()\n        cur_ch = await run_db(get_setting, "channel_id")\n        rows = [\n            [InlineKeyboardButton(text="✏️ Kanal ID Gir", callback_data="apanel:chset")],\n            [InlineKeyboardButton(text="⏹ Yayını Kapat", callback_data="apanel:choff")],\n        ]\n        await safe_edit(\n            msg,\n            f"<b>📡 Kanal Ayarı</b>\\nMevcut kanal: <code>{html.escape(cur_ch)}</code>" if cur_ch else "<b>📡 Kanal Ayarı</b>\\nMevcut kanal: ayarlı değil (onaylanan medya kanala gönderilmiyor).",\n            with_back(rows, "menu:admin"),\n        )\n        return\n\n    if data == "apanel:chset":\n        clear_state(uid)\n        set_state(uid, "channel")\n        await callback.answer()\n        await bot.send_message(\n            chat_id=chat_id,\n            text="Kanal ID\'sini yaz (örn: -1001234567890). Bot kanalda yönetici olmalı:",\n            reply_markup=with_back([], "apanel:channel"),\n        )\n        return\n\n    if data == "apanel:mods":\n        rows = await run_db(get_moderators_overview)\n        await callback.answer()\n        if not rows:\n            await safe_edit(msg, "Henüz moderatör yok. Kullanıcı Yönetimi bölümünden ekleyebilirsin.", with_back([], "menu:admin"))\n            return\n        kb_rows = [\n            [InlineKeyboardButton(text=f"{(fname or uname or str(m_uid))[:22]} • bugün {today_cnt}", callback_data=f"apanel:mod:{m_uid}")]\n            for m_uid, fname, uname, today_cnt in rows\n        ]\n        await safe_edit(\n            msg,\n            "<b>🛡 Moderatörler</b>\\nBir moderatöre basarak detayını gör.\\n(Butondaki sayı: bugün baktığı medya)",\n            with_back(kb_rows, "menu:admin"),\n        )\n        return\n\n    if data.startswith("apanel:mod:") or data.startswith("apanel:mrv:") or data.startswith("apanel:mrvok:"):\n        parts = data.split(":")\n        m_uid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0\n        if parts[1] == "mrv":\n            await callback.answer()\n            await safe_edit(\n                msg,\n                f"<code>{m_uid}</code> kullanıcısının moderatör yetkisi alınsın mı?",\n                InlineKeyboardMarkup(inline_keyboard=[[\n                    InlineKeyboardButton(text="Evet, al", callback_data=f"apanel:mrvok:{m_uid}"),\n                    InlineKeyboardButton(text="Vazgeç", callback_data=f"apanel:mod:{m_uid}"),\n                ]]),\n            )\n            return\n        if parts[1] == "mrvok":\n            ok = await run_db(set_user_role_flag, m_uid, "is_admin_role", False)\n            await callback.answer("Yetki alındı." if ok else "Kullanıcı bulunamadı.", show_alert=True)\n            if ok:\n                with suppress(Exception):\n                    await bot.send_message(chat_id=m_uid, text="Moderatör yetkin admin tarafından alındı.")\n            await safe_edit(msg, "Moderatör yetkisi alındı.", with_back([], "apanel:mods"))\n            return\n        d = await run_db(get_mod_detail, m_uid)\n        await callback.answer()\n        if not d:\n            await safe_edit(msg, "Moderatör bulunamadı.", with_back([], "apanel:mods"))\n            return\n\n        def _dt(v) -> str:\n            return v.astimezone(TR_TZ).strftime("%d.%m.%Y %H:%M") if v else "-"\n\n        gift_lines = "".join(\n            f"\\n   • {html.escape(g[0])} (+{fmt_pts(g[1])}) → <code>{g[2]}</code> ({_dt(g[3])[-5:]})" for g in d["gifts"]\n        )\n        txt = (\n            "<b>🛡 Moderatör Detayı</b>\\n"\n            f"{fmt_copyable_user(m_uid, d[\'username\'], d[\'full_name\'])}\\n"\n            f"Durum: <b>{\'Moderatör\' if d[\'is_mod\'] else \'Yetkisi alınmış\'}</b> | Yetki tarihi: {_dt(d[\'assigned_at\'])}\\n"\n            f"Son işlem: {_dt(d[\'last_activity\'])}\\n\\n"\n            f"<b>Bugün</b>\\n"\n            f"• Onayladığı: <b>{d[\'approved_today\']}</b> | Reddettiği: <b>{d[\'rejected_today\']}</b> "\n            f"(baktığı toplam: <b>{d[\'approved_today\'] + d[\'rejected_today\']}</b>)\\n"\n            f"• Kendi paylaştığı medya: <b>{d[\'own_today\']}</b>\\n"\n            f"• Yanıtladığı destek talebi: <b>{d[\'tickets_today\']}</b>\\n"\n            f"• Gönderdiği hediye: <b>{len(d[\'gifts\'])}/{MOD_DAILY_GIFT_LIMIT}</b>{gift_lines}\\n\\n"\n            f"<b>Genel</b>\\n"\n            f"• Tüm zamanlar: {d[\'approved_all\']} onay | {d[\'rejected_all\']} red\\n"\n            f"• Son {MOD_QUOTA_DAYS} gün kota: <b>{d[\'quota\']}/{MOD_MIN_MEDIA_IN_3_DAYS}</b>"\n        )\n        kb = InlineKeyboardMarkup(\n            inline_keyboard=[\n                [\n                    InlineKeyboardButton(text="📅 Bugünkü Medyalar", callback_data=f"apanel:mh:{m_uid}:t:0"),\n                    InlineKeyboardButton(text="🗂 Tüm Geçmiş", callback_data=f"apanel:mh:{m_uid}:a:0"),\n                ],\n                [InlineKeyboardButton(text="🚫 Yetkiyi Al", callback_data=f"apanel:mrv:{m_uid}")],\n                [InlineKeyboardButton(text="⬅️ Geri", callback_data="apanel:mods")],\n            ]\n        )\n        await safe_edit(msg, txt, kb)\n        return\n\n    if data.startswith("apanel:mh:"):\n        parts = data.split(":")\n        if len(parts) != 5 or not parts[2].isdigit() or not parts[4].isdigit():\n            await callback.answer()\n            return\n        m_uid, today_only, offset = int(parts[2]), parts[3] == "t", int(parts[4])\n        page = 5\n        rows = await run_db(get_mod_media_history, m_uid, today_only, offset, page)\n        await callback.answer()\n        scope_txt = "bugün" if today_only else "tüm zamanlar"\n        back_kb = with_back([], f"apanel:mod:{m_uid}")\n        if not rows:\n            await bot.send_message(\n                chat_id=chat_id,\n                text="Kayıt yok." if offset == 0 else "Liste sonu.",\n                reply_markup=back_kb,\n            )\n            return\n        await bot.send_message(chat_id=chat_id, text=f"<b>Medya geçmişi</b> ({scope_txt}) — <code>{m_uid}</code>, {offset + 1}-{offset + len(rows)}", parse_mode="HTML")\n        for sub_id, action, created_at, m_type, f_id, cap, s_uid, s_uname, s_fname in rows:\n            when = created_at.astimezone(TR_TZ).strftime("%d.%m %H:%M")\n            verdict = "✅ Onayladı" if action == "approve" else "❌ Reddetti"\n            caption = (\n                f"#{sub_id} | {verdict} | {when}\\n"\n                "Gönderen: Anonim\\n"\n            )\n            try:\n                if m_type == "video":\n                    await bot.send_video(chat_id=chat_id, video=f_id, caption=caption[:1024], parse_mode="HTML")\n                else:\n                    await bot.send_photo(chat_id=chat_id, photo=f_id, caption=caption[:1024], parse_mode="HTML")\n            except Exception as exc:\n                logger.warning("Gecmis medya #%s gonderilemedi: %s", sub_id, exc)\n                with suppress(Exception):\n                    await bot.send_message(chat_id=chat_id, text=f"#{sub_id} | {verdict} | {when} (medya gönderilemedi)")\n            await asyncio.sleep(0.15)\n        nav = []\n        if len(rows) == page:\n            nav.append([InlineKeyboardButton(text="➡️ Daha fazla", callback_data=f"apanel:mh:{m_uid}:{\'t\' if today_only else \'a\'}:{offset + page}")])\n        await bot.send_message(\n            chat_id=chat_id,\n            text="Devamı var." if nav else "Liste sonu.",\n            reply_markup=with_back(nav, f"apanel:mod:{m_uid}"),\n        )\n        return\n\n    if data == "apanel:media":\n        await callback.answer()\n        await send_pending_media_batch(bot, chat_id, mod_only=False)\n        return\n\n    if data == "apanel:tickets":\n        await callback.answer()\n        await send_tickets_batch(bot, chat_id, mod_only=False)\n        return\n\n    if data == "apanel:hourly":\n        await callback.answer()\n        ev = await run_db(describe_event)\n        await safe_edit(\n            msg,\n            f"<b>Saatlik Etkinlik</b>\\nDurum: <b>{html.escape(ev)}</b> ({EVENT_BONUS_MULTIPLIER}x puan)",\n            build_event_kb("aev", "menu:admin"),\n        )\n        return\n\n    if data == "apanel:broadcast":\n        clear_state(uid)\n        set_state(uid, "broadcast")\n        await callback.answer()\n        await bot.send_message(chat_id=chat_id, text="Duyuru metnini yaz:", reply_markup=with_back([], "menu:admin"))\n        return\n\n    if data == "apanel:goal":\n        clear_state(uid)\n        set_state(uid, "goal")\n        await callback.answer()\n        total, goal = await run_db(get_gallery_progress)\n        await bot.send_message(\n            chat_id=chat_id,\n            text=f"Mevcut hedef: {goal} (onaylı: {total}).\\nYeni galeri hedefini sayısal gir:",\n            reply_markup=with_back([], "menu:admin"),\n        )\n        return\n\n    # --- Kullanici menuleri ---\n    if data == "menu:main":\n        clear_state(uid)\n        await callback.answer()\n        await send_main_menu(bot, chat_id, uid, user.full_name, is_mod, edit_msg=msg)\n        return\n\n    if data == "menu:profile":\n        prof = await run_db(get_user_profile, uid)\n        await callback.answer()\n        if not prof:\n            await safe_edit(msg, "Profil bulunamadı.", with_back([], "menu:main"))\n            return\n        role_txt = "Admin" if is_admin else ("Moderatör" if prof["mod"] else "Kullanıcı")\n        extras = [name for key, name in (("vip", "VIP"), ("tribute", "Tribute"), ("commentator", "Yorumcu")) if prof[key]]\n        txt = (\n            "<b>Profilim</b>\\n"\n            f"Rol: <b>{role_txt}</b>{\' + \' + \', \'.join(extras) if extras else \'\'}\\n"\n            f"Puan: <b>{fmt_pts(prof[\'points\'])}</b>\\n"\n            f"Sıralama: <b>#{prof[\'rank\']}</b>\\n"\n            f"Onaylı medya: <b>{prof[\'approved\']}</b> | Bekleyen: <b>{prof[\'pending\']}</b>"\n        )\n        await safe_edit(msg, txt, with_back([], "menu:main"))\n        return\n\n    if data == "menu:leaderboard":\n        rows = await run_db(get_leaderboard, 10)\n        await callback.answer()\n        if not rows:\n            txt = "<b>🏆 Sıralama</b>\\nHenüz puanı olan kullanıcı yok."\n        else:\n            medals = ["🥇", "🥈", "🥉"]\n            lines = ["<b>🏆 Sıralama</b>"]\n            for i, (r_uid, fname, uname, pts) in enumerate(rows):\n                label = f"Anonim Kullanıcı {i + 1}"\n                lines.append(f"{medals[i] if i < 3 else f\'{i + 1}.\'} {label} — <b>{fmt_pts(pts)}</b>")\n            txt = "\\n".join(lines)\n        await safe_edit(msg, txt, with_back([], "menu:main"))\n        return\n\n    if data == "menu:send_media":\n        clear_state(uid)\n        set_state(uid, "upload")\n        await callback.answer()\n        await safe_edit(\n            msg,\n            "Onaya göndermek için bir foto veya video gönder.",\n            with_back([], "menu:main"),\n        )\n        return\n\n    if data == "menu:support":\n        clear_state(uid)\n        set_state(uid, "support")\n        await callback.answer()\n        await safe_edit(msg, "Destek mesajını yaz:", with_back([], "menu:main"))\n        return\n\n    await callback.answer()\n\n\n# --- METIN & MEDYA ---\n@router.message(F.text)\nasync def handle_text(message: Message, bot: Bot, is_mod: bool) -> None:\n    user = message.from_user\n    if not user or not message.text:\n        return\n    uid = user.id\n    text = message.text.strip()\n    is_admin = is_super_admin(uid)\n    st = get_state(uid)\n\n    if st:\n        kind = st["kind"]\n\n        if kind == "ticket_reply" and (is_admin or is_mod):\n            tid = st["data"]["tid"]\n            clear_state(uid)\n            reply = text[:3000]\n            ok, target_uid = await run_db(answer_support_ticket_db, tid, uid, reply)\n            back = with_back([], "menu:admin" if is_admin else "menu:mod")\n            if ok and target_uid:\n                with suppress(Exception):\n                    await bot.send_message(chat_id=target_uid, text=f"📩 Destek talebin #{tid} yanıtlandı:\\n\\n{html.escape(reply)}", parse_mode="HTML")\n                await message.answer(f"Talep #{tid} yanıtlandı.", reply_markup=back)\n            else:\n                await message.answer("Talep zaten kapalı veya yanıtlanmış.", reply_markup=back)\n            return\n\n        if kind == "gift" and is_mod:\n            parts = text.split(maxsplit=2)\n            parsed = _parse_float(parts[1]) if len(parts) >= 3 else None\n            if len(parts) < 3 or not parts[0].isdigit() or parsed is None or parsed <= 0 or parsed > MOD_GIFT_MAX_POINTS:\n                await message.answer(\n                    f"Format hatalı. Örnek: <code>123456789 50 Gül</code> (en fazla {MOD_GIFT_MAX_POINTS} puan)",\n                    parse_mode="HTML",\n                    reply_markup=with_back([], "menu:mod"),\n                )\n                return\n            target_uid = int(parts[0])\n            gift_label = parts[2].strip()[:40]\n            clear_state(uid)\n            ok, status_msg, used = await run_db(send_mod_gift_db, uid, target_uid, float(parsed), gift_label)\n            if ok:\n                with suppress(Exception):\n                    await bot.send_message(\n                        chat_id=target_uid,\n                        text=f"🎁 Moderatörden hediye aldın: <b>{html.escape(gift_label)}</b> (+{fmt_pts(float(parsed))} puan)",\n                        parse_mode="HTML",\n                    )\n                await message.answer(f"{status_msg} ({used}/{MOD_DAILY_GIFT_LIMIT})", reply_markup=with_back([], "menu:mod"))\n            else:\n                await message.answer(status_msg, reply_markup=with_back([], "menu:mod"))\n            return\n\n        if kind == "broadcast" and is_admin:\n            clear_state(uid)\n            uids = await run_db(get_broadcast_targets)\n            await message.answer(f"Duyuru {len(uids)} kişiye gönderiliyor...")\n            sent = blocked = failed = 0\n            body = f"<b>📢 Duyuru</b>\\n{html.escape(text)}"\n            for target in uids:\n                try:\n                    await bot.send_message(chat_id=target, text=body, parse_mode="HTML")\n                    sent += 1\n                except TelegramRetryAfter as exc:\n                    await asyncio.sleep(exc.retry_after + 1)\n                    try:\n                        await bot.send_message(chat_id=target, text=body, parse_mode="HTML")\n                        sent += 1\n                    except Exception:\n                        failed += 1\n                except TelegramForbiddenError:\n                    blocked += 1\n                except Exception:\n                    failed += 1\n                await asyncio.sleep(0.05)\n            await message.answer(\n                f"Duyuru tamamlandı. Gönderilen: {sent} | Botu engelleyen: {blocked} | Hata: {failed}",\n                reply_markup=with_back([], "menu:admin"),\n            )\n            return\n\n        if kind == "goal" and is_admin:\n            if text.isdigit() and 0 < int(text) <= 10_000_000:\n                clear_state(uid)\n                await run_db(set_setting, "gallery_goal", str(int(text)))\n                await message.answer(f"Galeri hedefi {int(text)} olarak güncellendi.", reply_markup=with_back([], "menu:admin"))\n            else:\n                await message.answer("Geçerli bir pozitif sayı gir.")\n            return\n\n        if kind == "user_lookup" and is_admin:\n            if not text.isdigit():\n                await message.answer("Geçerli bir kullanıcı ID\'si yaz (sadece rakam).")\n                return\n            card_txt, card_kb = await build_user_card(int(text))\n            if not card_txt:\n                await message.answer("Kullanıcı bulunamadı (botu en az bir kez başlatmış olmalı).")\n                return\n            clear_state(uid)\n            await message.answer(card_txt, parse_mode="HTML", reply_markup=card_kb)\n            return\n\n        if kind == "points" and is_admin:\n            delta = _parse_float(text)\n            if delta is None or delta == 0 or abs(delta) > 100000:\n                await message.answer("Geçerli bir sayı yaz (örn: 25 veya -10).")\n                return\n            t_uid = st["data"]["target"]\n            clear_state(uid)\n            new_pts = await run_db(add_points, t_uid, delta)\n            if new_pts is None:\n                await message.answer("Kullanıcı bulunamadı.", reply_markup=with_back([], "apanel:users"))\n                return\n            card_txt, card_kb = await build_user_card(t_uid)\n            await message.answer(f"Güncel puan: <b>{fmt_pts(new_pts)}</b>", parse_mode="HTML")\n            if card_txt:\n                await message.answer(card_txt, parse_mode="HTML", reply_markup=card_kb)\n            return\n\n        if kind == "channel" and is_admin:\n            ch = _parse_channel_id(text)\n            if ch is None:\n                await message.answer("Geçerli bir kanal ID yaz (örn: -1001234567890).")\n                return\n            try:\n                chat = await bot.get_chat(ch)\n            except Exception as exc:\n                await message.answer(f"Kanala erişilemedi (bot kanalda yönetici mi?): {html.escape(str(exc))}", parse_mode="HTML")\n                return\n            clear_state(uid)\n            await run_db(set_setting, "channel_id", str(ch))\n            await message.answer(f"Kanal ayarlandı: {html.escape(chat.title or str(ch))}", parse_mode="HTML", reply_markup=with_back([], "menu:admin"))\n            return\n\n        if kind == "support":\n            clear_state(uid)\n            body = text[:1000]\n            tid, err = await run_db(create_support_ticket, uid, body)\n            if err == "ticket_limit":\n                await message.answer(\n                    f"En fazla {MAX_OPEN_TICKETS_PER_USER} açık destek talebin olabilir. Yanıt gelmesini bekle.",\n                    reply_markup=with_back([], "menu:main"),\n                )\n                return\n            await message.answer(f"Destek talebin #{tid} oluşturuldu.", reply_markup=with_back([], "menu:main"))\n            admin_notice = f"🆘 Yeni destek talebi #{tid} | {fmt_copyable_user(uid, user.username, user.full_name)}\\n{html.escape(body)}"\n            with suppress(Exception):\n                await bot.send_message(chat_id=ADMIN_ID, text=admin_notice, parse_mode="HTML")\n            mod_ids = await run_db(get_moderator_ids)\n            for mod_uid in mod_ids:\n                if int(mod_uid) in (uid, ADMIN_ID):\n                    continue\n                with suppress(Exception):\n                    await bot.send_message(chat_id=int(mod_uid), text=f"🆘 Yeni destek talebi #{tid} | Kullanıcı: Anonim\\n{html.escape(body)}", parse_mode="HTML")\n            return\n\n    await send_main_menu(bot, message.chat.id, uid, user.full_name, is_mod)\n\n\n@router.message(F.photo | F.video)\nasync def handle_media(message: Message, bot: Bot, is_mod: bool) -> None:\n    user = message.from_user\n    if not user:\n        return\n    uid = user.id\n\n    if message.photo:\n        media_type = "photo"\n        item = message.photo[-1]\n    elif message.video:\n        media_type = "video"\n        item = message.video\n    else:\n        return\n\n    sub_id = await run_db(create_submission, uid, media_type, item.file_id, item.file_unique_id, (message.caption or "")[:500] or None)\n    st = get_state(uid)\n    if st and st["kind"] == "upload":\n        clear_state(uid)\n    await message.answer(f"Medyan (#{sub_id}) onay kuyruğuna alındı.")\n    await notify_staff_media(bot, sub_id, media_type, item.file_id, uid, user.username, user.full_name)\n\n\n# --- HATA YONETIMI ---\nasync def on_error(event: ErrorEvent) -> bool:\n    exc = event.exception\n    if isinstance(exc, TelegramBadRequest) and "message is not modified" in str(exc).lower():\n        return True\n    logger.error("Islenmeyen hata: %s", exc, exc_info=exc)\n    cb = event.update.callback_query\n    if cb:\n        with suppress(Exception):\n            await cb.answer("Bir hata oluştu, lütfen tekrar dene.", show_alert=True)\n    return True\n\n\n# --- ARKA PLAN KOTA KONTROLU ---\nasync def moderator_quota_worker(bot: Bot) -> None:\n    while True:\n        await asyncio.sleep(3600)\n        cleanup_states()\n        try:\n            revoked = await run_db(enforce_all_moderators_quota_db)\n            for m_uid, cnt in revoked:\n                with suppress(Exception):\n                    await bot.send_message(\n                        chat_id=m_uid,\n                        text=(\n                            f"Son {MOD_QUOTA_DAYS} günde toplam {cnt}/{MOD_MIN_MEDIA_IN_3_DAYS} medya "\n                            "paylaşımı/onayı yaptığın için moderatör yetkin otomatik alındı."\n                        ),\n                    )\n                with suppress(Exception):\n                    await bot.send_message(\n                        chat_id=ADMIN_ID,\n                        text=f"Moderatör kota ihlali: ID <code>{m_uid}</code> ({cnt}/{MOD_MIN_MEDIA_IN_3_DAYS}) yetkisi alındı.",\n                        parse_mode="HTML",\n                    )\n        except asyncio.CancelledError:\n            raise\n        except Exception as exc:\n            logger.warning("Kota kontrol hatasi: %s", exc)\n\n\nasync def main() -> None:\n    await run_db(init_pool)\n    await run_db(init_db)\n    threading.Thread(target=_start_health_server, daemon=True).start()\n\n    bot = Bot(token=BOT_TOKEN)\n    dp = Dispatcher()\n    dp.message.outer_middleware(UserGuardMiddleware())\n    dp.callback_query.outer_middleware(UserGuardMiddleware())\n    dp.errors.register(on_error)\n    dp.include_router(router)\n\n    tasks = [asyncio.create_task(moderator_quota_worker(bot))]\n    if RENDER_EXTERNAL_URL:\n        tasks.append(asyncio.create_task(keep_alive_loop()))\n\n    try:\n        await dp.start_polling(bot)\n    finally:\n        for t in tasks:\n            t.cancel()\n        with suppress(Exception):\n            await bot.session.close()\n        if _pool is not None:\n            with suppress(Exception):\n                _pool.close()\n\n\nif __name__ == "__main__":\n    asyncio.run(main())\n'
_MODERATOR_NS = {'__name__': '_embedded_moderator_system'}
exec(compile(_MODERATOR_SOURCE, '<embedded-moderator-system>', 'exec'), _MODERATOR_NS)
# Moderatör alt sistemi ana uygulamanın ortak PostgreSQL havuzunu kullanır.
_MODERATOR_NS['get_db_connection'] = get_db_connection
_MODERATOR_NS['run_db'] = run_db
_MODERATOR_NS['get_submission_risk'] = get_submission_risk


async def main() -> None:
    # Once havuzu ac, sonra sema/tablolarin hazirligini yap.
    await run_db(init_pool)
    await run_db(init_db)
    threading.Thread(target=_start_health_server, daemon=True).start()
    # Telegram istekleri icin asiri uzun bekleme botun kuyrukta takilmasina yol acmasin.
    session = AiohttpSession(timeout=30)
    bot = Bot(token=BOT_TOKEN, session=session)
    dp = Dispatcher()
    dp.include_router(router)
    worker_task = asyncio.create_task(random_broadcast_worker(bot))
    moderator_worker_task = asyncio.create_task(_MODERATOR_NS["moderator_quota_worker"](bot))
    keep_alive_task = asyncio.create_task(keep_alive_loop())
    backup_task = asyncio.create_task(backup_worker())
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        worker_task.cancel()
        moderator_worker_task.cancel()
        keep_alive_task.cancel()
        backup_task.cancel()
        await asyncio.gather(
            worker_task, moderator_worker_task, keep_alive_task, backup_task,
            return_exceptions=True,
        )
        await bot.session.close()
        await run_db(close_db_pool)


if __name__ == "__main__":
    asyncio.run(main())
