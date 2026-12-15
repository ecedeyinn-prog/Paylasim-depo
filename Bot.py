import asyncio
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import logging
import os
import threading
import time

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
import aiohttp
import psycopg
from psycopg import sql

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.environ.get("ADMIN_ID", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DEFAULT_CHANNEL_ID_RAW = os.environ.get("CHANNEL_ID", "").strip()
GROUP_INVITE_LINK = os.environ.get("GROUP_LINK", "https://t.me/").strip()
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")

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
DAILY_REWARD_POINTS = 1.0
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
pending_gallery_hist_type: dict[int, str] = {}
pending_gallery_hist_sub_mode: dict[int, str] = {}
pending_gallery_hist_count_admin: set[int] = set()
pending_rand_interval_admin: set[int] = set()
pending_rand_count_admin: set[int] = set()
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
    if uid == ADMIN_ID:
        pending_admin_dm_user.pop(ADMIN_ID, None)
        pending_admin_dm_lookup.discard(ADMIN_ID)
        pending_admin_user_info_lookup.discard(ADMIN_ID)
        pending_admin_gift_note_sub.pop(ADMIN_ID, None)
        pending_admin_broadcast.discard(ADMIN_ID)
        pending_admin_goal_set.discard(ADMIN_ID)
        pending_photo_lookup_admin.discard(ADMIN_ID)
        pending_gallery_hist_type.pop(ADMIN_ID, None)
        pending_gallery_hist_sub_mode.pop(ADMIN_ID, None)
        pending_gallery_hist_count_admin.discard(ADMIN_ID)
        pending_rand_interval_admin.discard(ADMIN_ID)
        pending_rand_count_admin.discard(ADMIN_ID)
        pending_quest_target_lookup.discard(ADMIN_ID)
        pending_quest_draft.pop(ADMIN_ID, None)
        pending_quest_custom_pts.discard(ADMIN_ID)
        pending_quest_title.discard(ADMIN_ID)
        pending_poll_creation.discard(ADMIN_ID)
        pending_poll_history_lookup.discard(ADMIN_ID)
        pending_poll_finish_lookup.discard(ADMIN_ID)
        pending_poll_winner_bonus.pop(ADMIN_ID, None)


def get_db_connection():
    return psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=10)


def is_admin_user(user_id: int | None) -> bool:
    if user_id is None:
        return False
    if int(user_id) == ADMIN_ID:
        return True
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT is_admin_role FROM users WHERE user_id = %s;", (int(user_id),))
                row = cur.fetchone()
                return bool(row[0]) if row else False
    except Exception:
        return False


def with_back(rows: list[list[InlineKeyboardButton]], back_cb: str) -> InlineKeyboardMarkup:
    copied = [list(r) for r in rows]
    copied.append([InlineKeyboardButton(text="Geri", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=copied)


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
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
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
    return VIDEO_REWARD_POINTS if media_type == "video" else PHOTO_REWARD_POINTS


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
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_gallery_deliveries_sub
                ON gallery_deliveries (submission_id);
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
            cur.execute(
                """
                UPDATE polls
                SET expires_at = created_at + INTERVAL '24 hours'
                WHERE expires_at IS NULL;
                """
            )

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
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_gallery_logs_recipient_sub
                ON gallery_logs (recipient_user_id, submission_id);
                """
            )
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
    return (
        f"\n⚠️ <b>Bu resim 2. kez atılıyor!</b> İlk atılan resmin ID'si: <b>#{first_id}</b> "
        f"(Gönderen: {fmt_copyable_user(first_uid, first_uname, first_fname)} | Durum: {html.escape(first_status)})"
    )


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
        f"Foto #{eid}" + (f" ({str(cap)[:24]})" if cap else f" — Kullanici {uid}")
        for eid, uid, cap in batch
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
    """
    Anketi kapatır ve puanları dağıtır:
    - Ankete katılan (oy veren) her kullanıcıya +2 puan (POLL_PARTICIPATION_POINTS)
    - Kendi resminin sevilme oranına göre puan (round(like_pct / 20.0, 2))
    - 1. olan resmin sahibine ekstra admin puanı (winner_bonus_points)
    - Ayrıca ankete resim yükleyen her fotoğraf için detaylı sevilme puanı/oranı bilgisini döndürür.
    """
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
                user_breakdown[v_uid] = {
                    "total": POLL_PARTICIPATION_POINTS,
                    "participation": POLL_PARTICIPATION_POINTS,
                    "like_pts": 0.0,
                    "like_pct": 0.0,
                    "bonus": 0.0,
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
                return False, "Bu ankette zaten oy kullandiniz."
            cur.execute(
                """
                INSERT INTO poll_votes (poll_id, user_id, option_index)
                VALUES (%s, %s, %s);
                """,
                (poll_id, user_id, option_index),
            )
            return True, "Oyunuz kaydedildi."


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


def close_poll_db(poll_id: int) -> bool:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE polls SET is_open = FALSE WHERE id = %s RETURNING id;", (poll_id,))
            return cur.fetchone() is not None


async def _send_two_poll_photos_for_voting(bot: Bot, chat_id: int, poll_id: int) -> bool:
    """
    Kullanıcıya anketteki seçeneklerden 2 resim gönderir; her resmin altında 'Seç' butonu bulunur
    ve yanında 'hangisini sevdiysen onu seç' bilgi mesajı gönderilir.
    """
    summary = await run_db(get_poll_summary_db, poll_id)
    if not summary:
        return False
    _, opts, _, is_open, _ = summary
    if not is_open:
        return False

    photos = await run_db(get_poll_photos_for_poll, poll_id)
    if len(photos) < 2:
        return False

    indexed_pairs: list[tuple[int, tuple]] = [
        (idx, photos[idx]) for idx in range(len(opts)) if idx < len(photos)
    ]
    if len(indexed_pairs) < 2:
        return False

    chosen_two = rng.sample(indexed_pairs, 2)
    sent_msg_ids: list[int] = []

    for opt_idx, (entry_id, _, _, _, file_id, cap) in chosen_two:
        select_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Seç", callback_data=f"poll_pick:{poll_id}:{opt_idx}")]
            ]
        )
        p_cap = f"Anket #{poll_id} — Foto #{entry_id}" + (f"\n{html.escape(cap)}" if cap else "")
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
            await asyncio.sleep(0.15)
        except Exception:
            continue

    if len(sent_msg_ids) < 2:
        for mid in sent_msg_ids:
            await safe_delete_by_id(bot, chat_id, mid)
        return False

    joined_ids = "_".join(str(m) for m in sent_msg_ids)
    info_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Geri", callback_data=f"poll_cancel_view:{poll_id}:{joined_ids}")]
        ]
    )
    info_msg = await bot.send_message(
        chat_id=chat_id,
        text="hangisini sevdiysen onu seç",
        reply_markup=info_kb,
    )
    if getattr(info_msg, "message_id", None):
        all_ids = joined_ids + f"_{int(info_msg.message_id)}"
        try:
            await info_msg.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="Geri", callback_data=f"poll_cancel_view:{poll_id}:{all_ids}")]
                    ]
                )
            )
        except Exception:
            pass

    return True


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
            + f"\nLütfen 1. resim için <b>ekstra puan</b> yaz (örnek: <code>10</code> veya <code>0</code>).\n"
            f"Puanı girdiğinde anket tamamen bitecek; katılanlara +{fmt_pts(POLL_PARTICIPATION_POINTS)}p + sevilme oranı puanı, 1. resme ise ekstra puanın gönderilecek ve yükleyenlere resimleri geri gönderilecek!"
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

    # 1) Ankete resim yükleyen herkese ekledikleri resmi sevilme puanı ve detaylarıyla geri gönder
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
            f"<b>Anket #{poll_id} Bitti — Senin Resmin (#{entry_id})</b>",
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
            await bot.send_photo(
                chat_id=owner_uid,
                photo=file_id,
                caption="\n".join(lines)[:1024],
                parse_mode="HTML",
            )
            await asyncio.sleep(0.15)
        except Exception:
            continue

    # 2) Ankete katılan ve/veya puan kazanan kullanıcılara özet puan bildirimi gönder
    notified_owners = {int(p["owner_uid"]) for p in photo_results}
    for target_uid, info in breakdown.items():
        part_pts = float(info.get("participation", 0.0))
        like_pts = float(info.get("like_pts", 0.0))
        like_pct = float(info.get("like_pct", 0.0))
        bonus_pts = float(info.get("bonus", 0.0))
        total_pts = float(info.get("total", 0.0))

        if target_uid in notified_owners and part_pts <= 0:
            continue

        lines = [f"<b>Anket #{poll_id} Tamamlandı!</b>"]
        if part_pts > 0:
            lines.append(f"• Ankete katılım puanı: <b>+{fmt_pts(part_pts)}</b>")
        if target_uid not in notified_owners and (like_pts > 0 or like_pct > 0):
            lines.append(f"• Sevilme oranı (<b>%{like_pct}</b>): <b>+{fmt_pts(like_pts)}</b>")
        if bonus_pts > 0 and winner_uid == target_uid:
            lines.append(f"• <b>1. Resim Extra Admin Puanı:</b> <b>+{fmt_pts(bonus_pts)}</b>")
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
                SET is_vip = EXCLUDED.is_vip,
                    updated_at = NOW();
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
    if is_admin_user(user_id):
        return True
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_vip FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


def has_role_access(user_id: int, role: str) -> bool:
    if role == "admin":
        return is_admin_user(user_id)
    if role == "vip":
        return is_user_vip(user_id)
    col = sql.Identifier(_role_meta(role)["flag_col"])
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("SELECT {col} FROM users WHERE user_id = %s;").format(col=col), (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


def create_role_application(
    user_id: int,
    role_type: str,
    media_type: str,
    file_id: str,
    comment_text: str | None,
) -> int:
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
            cur.execute(
                """
                SELECT user_id, role_type, status
                FROM role_applications
                WHERE id = %s;
                """,
                (app_id,),
            )
            row = cur.fetchone()
            if not row or row[2] != "pending":
                return False, None, None
            target_uid = int(row[0])
            role_type = str(row[1])
            new_status = "approved" if approve else "rejected"
            cur.execute(
                """
                UPDATE role_applications
                SET status = %s, reviewed_at = NOW()
                WHERE id = %s;
                """,
                (new_status, app_id),
            )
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
            cur.execute(
                sql.SQL("SELECT {reroll_col} FROM users WHERE user_id = %s;").format(reroll_col=reroll_col),
                (user_id,),
            )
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
                    sql.SQL(
                        "UPDATE users SET {reroll_col} = %s, updated_at = NOW() WHERE user_id = %s RETURNING {reroll_col};"
                    ).format(reroll_col=reroll_col),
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
                        WHERE status = 'approved'
                          AND {pool_col} = TRUE
                          {excl}
                          AND media_type IN ('photo', 'video')
                          AND id <> %s
                        ORDER BY RANDOM()
                        LIMIT 1;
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
                    WHERE status = 'approved'
                      AND {pool_col} = TRUE
                      {excl}
                      AND media_type IN ('photo', 'video')
                    ORDER BY RANDOM()
                    LIMIT 1;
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
                sql.SQL(
                    """
                    SELECT id, user_id, media_type, file_id, caption
                    FROM submissions
                    WHERE id = %s AND status = 'approved' AND {pool_col} = TRUE;
                    """
                ).format(pool_col=pool_col),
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
            cur.execute(
                "SELECT username, full_name FROM users WHERE user_id = %s;",
                (requester_user_id,),
            )
            req_row = cur.fetchone()
            req_uname = req_row[0] if req_row else None
            req_fname = req_row[1] if req_row else None

            cur.execute(
                """
                INSERT INTO tribute_delivery_logs (
                    pool_type,
                    source_submission_id,
                    requester_user_id,
                    requester_username,
                    requester_full_name,
                    executor_user_id,
                    executor_username,
                    executor_full_name,
                    delivered_media_type,
                    delivered_file_id,
                    delivered_caption
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id;
                """,
                (
                    pool_type,
                    source_submission_id,
                    requester_user_id,
                    req_uname,
                    req_fname,
                    executor_user_id,
                    executor_username,
                    executor_full_name,
                    delivered_media_type,
                    delivered_file_id,
                    delivered_caption,
                ),
            )
            return int(cur.fetchone()[0])


def record_user_intelligence_log(target_user_id: int | None, query_input: str, raw_summary: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO user_intelligence_logs (target_user_id, query_input, raw_summary)
                VALUES (%s, %s, %s)
                RETURNING id;
                """,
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
                    l.id,
                    l.source_submission_id,
                    l.requester_user_id,
                    COALESCE(ru.username, l.requester_username) AS req_uname,
                    COALESCE(ru.full_name, l.requester_full_name) AS req_fname,
                    l.executor_user_id,
                    COALESCE(eu.username, l.executor_username) AS exec_uname,
                    COALESCE(eu.full_name, l.executor_full_name) AS exec_fname,
                    l.delivered_media_type,
                    l.delivered_file_id,
                    l.delivered_caption,
                    l.created_at
                FROM tribute_delivery_logs l
                LEFT JOIN users ru ON ru.user_id = l.requester_user_id
                LEFT JOIN users eu ON eu.user_id = l.executor_user_id
                WHERE l.pool_type = %s
                ORDER BY l.id DESC
                LIMIT %s;
                """,
                (pool_type, safe_lim),
            )
            return cur.fetchall()


def assign_user_quest(user_id: int, title: str, reward_points: float = 1.0) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (user_id, points)
                VALUES (%s, 0)
                ON CONFLICT (user_id) DO NOTHING;
                """,
                (user_id,),
            )
            cur.execute(
                """
                INSERT INTO user_quests (user_id, title, reward_points, status)
                VALUES (%s, %s, %s, 'active')
                RETURNING id;
                """,
                (user_id, title.strip(), float(reward_points)),
            )
            return int(cur.fetchone()[0])


def get_active_quests_for_user(user_id: int) -> list[tuple[int, str, float]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, reward_points
                FROM user_quests
                WHERE user_id = %s AND status = 'active'
                ORDER BY id ASC;
                """,
                (user_id,),
            )
            return [(int(r[0]), str(r[1]), float(r[2])) for r in cur.fetchall()]


def mark_quest_pending_review(quest_id: int, user_id: int) -> tuple[bool, str | None, float]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_quests
                SET status = 'review'
                WHERE id = %s AND user_id = %s AND status = 'active'
                RETURNING title, reward_points;
                """,
                (quest_id, user_id),
            )
            row = cur.fetchone()
            if not row:
                return False, None, 0.0
            return True, str(row[0]), float(row[1])


def resolve_user_quest(quest_id: int, approved: bool) -> tuple[bool, int | None, str | None, float]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, title, reward_points, status
                FROM user_quests
                WHERE id = %s;
                """,
                (quest_id,),
            )
            row = cur.fetchone()
            if not row or row[3] not in ("active", "review"):
                return False, None, None, 0.0
            q_uid, q_title, q_pts = int(row[0]), str(row[1]), float(row[2])
            if approved:
                cur.execute(
                    """
                    UPDATE user_quests
                    SET status = 'completed', completed_at = NOW()
                    WHERE id = %s;
                    """,
                    (quest_id,),
                )
                cur.execute(
                    "UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;",
                    (q_pts, q_uid),
                )
                return True, q_uid, q_title, q_pts
            cur.execute(
                """
                UPDATE user_quests
                SET status = 'active'
                WHERE id = %s;
                """,
                (quest_id,),
            )
            return True, q_uid, q_title, 0.0


def create_tribute_pending_submission(
    user_id: int,
    media_type: str,
    file_id: str,
    caption: str | None,
    file_unique_id: str | None = None,
) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (
                    user_id, media_type, file_id, file_unique_id, caption, status,
                    is_vip_pool, is_tribute_pool, is_commentator_pool
                )
                VALUES (%s, %s, %s, %s, %s, 'pending', FALSE, TRUE, FALSE)
                RETURNING id;
                """,
                (user_id, media_type, file_id, file_unique_id, caption),
            )
            return int(cur.fetchone()[0])


def create_commentator_pending_submission(
    user_id: int,
    media_type: str,
    file_id: str,
    caption: str | None,
    file_unique_id: str | None = None,
) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (
                    user_id, media_type, file_id, file_unique_id, caption, status,
                    is_vip_pool, is_tribute_pool, is_commentator_pool
                )
                VALUES (%s, %s, %s, %s, %s, 'pending', FALSE, FALSE, TRUE)
                RETURNING id;
                """,
                (user_id, media_type, file_id, file_unique_id, caption),
            )
            return int(cur.fetchone()[0])


def approve_to_tribute_pool(submission_id: int, reward: float = TRIBUTE_REWARD_POINTS) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE submissions
                SET status = 'approved',
                    is_tribute_pool = TRUE,
                    is_vip_pool = FALSE,
                    is_commentator_pool = FALSE
                WHERE id = %s AND status = 'pending'
                RETURNING user_id;
                """,
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None
            t_uid = int(row[0])
            if reward > 0:
                cur.execute(
                    "UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;",
                    (float(reward), t_uid),
                )
            return True, t_uid


def approve_to_commentator_pool(submission_id: int, reward: float = COMMENTATOR_REWARD_POINTS) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE submissions
                SET status = 'approved',
                    is_commentator_pool = TRUE,
                    is_vip_pool = FALSE,
                    is_tribute_pool = FALSE
                WHERE id = %s AND status = 'pending'
                RETURNING user_id;
                """,
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None
            c_uid = int(row[0])
            if reward > 0:
                cur.execute(
                    "UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;",
                    (float(reward), c_uid),
                )
            return True, c_uid


def create_vip_pending_submission(
    user_id: int,
    media_type: str,
    file_id: str,
    caption: str | None,
    file_unique_id: str | None = None,
) -> int:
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
                ORDER BY s.id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def approve_vip_submission_with_score(
    submission_id: int,
    reward_points: int,
) -> tuple[bool, int | None, str | None, str | None, str | None]:
    safe_pts = max(1, min(5, int(reward_points)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE submissions
                SET status = 'approved',
                    is_vip_pool = TRUE,
                    is_tribute_pool = FALSE,
                    is_commentator_pool = FALSE
                WHERE id = %s AND status = 'vip_pending'
                RETURNING user_id, media_type, file_id, caption;
                """,
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None, None, None, None
            target_uid, m_type, f_id, cap = int(row[0]), str(row[1]), str(row[2]), row[3]
            cur.execute(
                "UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;",
                (float(safe_pts), target_uid),
            )
            return True, target_uid, m_type, f_id, cap


def reject_vip_to_normal_pending(submission_id: int) -> tuple[bool, int | None, str | None, str | None, str | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE submissions
                SET status = 'pending',
                    is_vip_pool = FALSE,
                    is_tribute_pool = FALSE,
                    is_commentator_pool = FALSE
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
            cur.execute(
                """
                UPDATE submissions
                SET is_commentator_pool = TRUE,
                    is_vip_pool = FALSE,
                    is_tribute_pool = FALSE
                WHERE id = %s;
                """,
                (submission_id,),
            )


def get_pool_photos(pool_type: str, limit: int = 20) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if pool_type == "vip":
                cur.execute(
                    """
                    SELECT s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name, s.created_at
                    FROM submissions s
                    LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo'
                      AND s.status = 'approved'
                      AND s.is_vip_pool = TRUE
                      AND s.is_tribute_pool = FALSE
                      AND s.is_commentator_pool = FALSE
                    ORDER BY s.id DESC
                    LIMIT %s;
                    """,
                    (safe_lim,),
                )
                return cur.fetchall()

            if pool_type == "tribute":
                cur.execute(
                    """
                    SELECT s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name, s.created_at
                    FROM submissions s
                    LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo'
                      AND s.status = 'approved'
                      AND s.is_tribute_pool = TRUE
                      AND s.is_vip_pool = FALSE
                      AND s.is_commentator_pool = FALSE
                    ORDER BY s.id DESC
                    LIMIT %s;
                    """,
                    (safe_lim,),
                )
                return cur.fetchall()

            cur.execute(
                """
                SELECT
                    s.id,
                    s.file_id,
                    s.caption,
                    s.status,
                    s.user_id,
                    u.username,
                    u.full_name,
                    COALESCE(
                        STRING_AGG(
                            COALESCE(cu.username, cu.full_name, mc.user_id::text) || ': ' || mc.comment_text,
                            ' | ' ORDER BY mc.id DESC
                        ),
                        '-'
                    ) AS comments_summary
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                LEFT JOIN media_comments mc ON mc.submission_id = s.id
                LEFT JOIN users cu ON cu.user_id = mc.user_id
                WHERE s.media_type = 'photo'
                  AND s.is_vip_pool = FALSE
                  AND s.is_tribute_pool = FALSE
                  AND (s.is_commentator_pool = TRUE OR mc.id IS NOT NULL)
                GROUP BY s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name
                ORDER BY s.id DESC
                LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def get_banned_users_page(page: int = 0, page_size: int = 8) -> tuple[list[tuple[int, str | None, str | None, float]], int]:
    offset = max(0, page) * page_size
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users WHERE is_banned = TRUE;")
            total_row = cur.fetchone()
            total_cnt = int(total_row[0]) if total_row else 0

            cur.execute(
                """
                SELECT user_id, username, full_name, points
                FROM users
                WHERE is_banned = TRUE
                ORDER BY updated_at DESC, user_id ASC
                LIMIT %s OFFSET %s;
                """,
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
                """
                INSERT INTO random_broadcast_state (id, is_running, interval_minutes, target_count, updated_at)
                VALUES (1, %s, 15, 5, NOW())
                ON CONFLICT (id) DO UPDATE
                SET is_running = EXCLUDED.is_running,
                    updated_at = NOW();
                """,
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
                FROM submissions s
                LEFT JOIN users ou ON ou.user_id = s.user_id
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
                FROM gallery_logs g
                LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                WHERE g.submission_id = %s
                ORDER BY g.sent_at DESC, g.id DESC;
                """,
                (submission_id,),
            )
            deliveries = cur.fetchall()
            return sub_row, deliveries


def get_unique_added_photos(limit: int) -> list[tuple]:
    safe_lim = max(1, min(50, limit))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption, s.status, s.is_vip_pool,
                       s.user_id, u.username, u.full_name, s.created_at
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.media_type = 'photo' AND s.status <> 'deleted'
                ORDER BY s.id DESC
                LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def get_removed_pool_photos(limit: int = 20) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.id,
                    s.media_type,
                    s.file_id,
                    s.caption,
                    'sent_to_user' AS event_status,
                    s.is_vip_pool,
                    g.recipient_user_id AS ref_uid,
                    ru.username AS ref_uname,
                    ru.full_name AS ref_fname,
                    g.sent_at AS event_time,
                    g.id AS sort_key
                FROM gallery_logs g
                JOIN submissions s ON s.id = g.submission_id
                LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                WHERE s.status = 'approved'
                  AND s.media_type IN ('photo', 'video')
                ORDER BY g.sent_at DESC, g.id DESC
                LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def get_gift_batch_head_and_tail(per_side: int = 3) -> list[tuple[int, str, str | None, str]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, file_id, caption
                FROM submissions
                WHERE media_type = 'photo'
                  AND status = 'approved'
                  AND is_vip_pool = FALSE
                  AND is_tribute_pool = FALSE
                  AND is_commentator_pool = FALSE
                ORDER BY id ASC
                LIMIT 25;
                """
            )
            head_rows = cur.fetchall()

            cur.execute(
                """
                SELECT id, file_id, caption
                FROM submissions
                WHERE media_type = 'photo'
                  AND status = 'approved'
                  AND is_vip_pool = FALSE
                  AND is_tribute_pool = FALSE
                  AND is_commentator_pool = FALSE
                ORDER BY id DESC
                LIMIT 25;
                """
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
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption
                FROM submissions s
                WHERE s.media_type = 'photo'
                  AND s.status = 'approved'
                  AND s.is_vip_pool = TRUE
                  AND s.is_tribute_pool = FALSE
                  AND s.is_commentator_pool = FALSE
                  AND NOT EXISTS (
                      SELECT 1 FROM gallery_logs g
                      WHERE g.recipient_user_id = %s AND g.submission_id = s.id
                  )
                ORDER BY RANDOM()
                LIMIT 1;
                """,
                (recipient_user_id,),
            )
            row = cur.fetchone()
            if not row:
                cur.execute(
                    """
                    DELETE FROM gallery_logs g
                    USING submissions s
                    WHERE g.submission_id = s.id
                      AND g.recipient_user_id = %s
                      AND s.media_type = 'photo'
                      AND s.is_vip_pool = TRUE;
                    """,
                    (recipient_user_id,),
                )
                cur.execute(
                    """
                    SELECT s.id, s.file_id, s.caption
                    FROM submissions s
                    WHERE s.media_type = 'photo'
                      AND s.status = 'approved'
                      AND s.is_vip_pool = TRUE
                      AND s.is_tribute_pool = FALSE
                      AND s.is_commentator_pool = FALSE
                    ORDER BY RANDOM()
                    LIMIT 1;
                    """,
                )
                row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), str(row[1]), row[2]


def get_random_standard_media(recipient_user_id: int, media_type: str) -> tuple[int, str, str | None] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption
                FROM submissions s
                WHERE s.media_type = %s
                  AND s.status = 'approved'
                  AND s.is_vip_pool = FALSE
                  AND s.is_tribute_pool = FALSE
                  AND s.is_commentator_pool = FALSE
                  AND NOT EXISTS (
                      SELECT 1 FROM gallery_logs g
                      WHERE g.recipient_user_id = %s AND g.submission_id = s.id
                  )
                ORDER BY RANDOM()
                LIMIT 1;
                """,
                (media_type, recipient_user_id),
            )
            row = cur.fetchone()
            if not row:
                cur.execute(
                    """
                    DELETE FROM gallery_logs g
                    USING submissions s
                    WHERE g.submission_id = s.id
                      AND g.recipient_user_id = %s
                      AND s.media_type = %s
                      AND s.is_vip_pool = FALSE
                      AND s.is_tribute_pool = FALSE
                      AND s.is_commentator_pool = FALSE;
                    """,
                    (recipient_user_id, media_type),
                )
                cur.execute(
                    """
                    SELECT s.id, s.file_id, s.caption
                    FROM submissions s
                    WHERE s.media_type = %s
                      AND s.status = 'approved'
                      AND s.is_vip_pool = FALSE
                      AND s.is_tribute_pool = FALSE
                      AND s.is_commentator_pool = FALSE
                    ORDER BY RANDOM()
                    LIMIT 1;
                    """,
                    (media_type,),
                )
                row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), str(row[1]), row[2]


def get_approved_standard_media_count(media_type: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM submissions
                WHERE media_type = %s
                  AND status = 'approved'
                  AND is_vip_pool = FALSE
                  AND is_tribute_pool = FALSE
                  AND is_commentator_pool = FALSE;
                """,
                (media_type,),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def get_approved_vip_photo_count() -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM submissions
                WHERE media_type = 'photo'
                  AND status = 'approved'
                  AND is_vip_pool = TRUE
                  AND is_tribute_pool = FALSE
                  AND is_commentator_pool = FALSE;
                """,
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def increment_game_plays(user_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE users
                SET daily_plays = daily_plays + 1,
                    weekly_plays = weekly_plays + 1,
                    updated_at = NOW()
                WHERE user_id = %s;
                """,
                (user_id,),
            )


def get_quest_stats(user_id: int) -> tuple[int, int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT daily_plays, weekly_plays FROM users WHERE user_id = %s;", (user_id,))
            u_row = cur.fetchone() or (0, 0)
            cur.execute(
                """
                SELECT COUNT(*) FROM submissions
                WHERE user_id = %s AND status = 'approved' AND created_at >= NOW() - INTERVAL '7 days';
                """,
                (user_id,),
            )
            s_row = cur.fetchone() or (0,)
            return int(u_row[0] or 0), int(u_row[1] or 0), int(s_row[0] or 0)


def create_game_submission(user_id: int, media_type: str, file_id: str, caption: str | None) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO game_submissions (user_id, game_type, media_type, file_id, caption, verdict)
                VALUES (%s, 'arouse', %s, %s, %s, NULL)
                RETURNING id;
                """,
                (user_id, media_type, file_id, caption),
            )
            return int(cur.fetchone()[0])


def get_pending_arouse_submissions(limit: int = 20) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT gs.id, gs.user_id, u.username, u.full_name, gs.media_type, gs.file_id, gs.caption, gs.created_at
                FROM game_submissions gs
                LEFT JOIN users u ON u.user_id = gs.user_id
                WHERE gs.game_type = 'arouse' AND gs.verdict IS NULL
                ORDER BY gs.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def claim_game_submission_verdict(game_sub_id: int, verdict: str) -> tuple[bool, int | None, str | None, str | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE game_submissions
                SET verdict = %s
                WHERE id = %s AND verdict IS NULL
                RETURNING user_id, media_type, file_id;
                """,
                (verdict, game_sub_id),
            )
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
                """
                SELECT id, media_type, file_id, caption
                FROM submissions
                WHERE status = 'approved'
                  AND is_vip_pool = FALSE
                  AND is_tribute_pool = FALSE
                  AND is_commentator_pool = FALSE
                  AND media_type IN ('photo', 'video')
                ORDER BY id ASC;
                """
            )
            rows = cur.fetchall()
            if not rows:
                return None
            r = rows[(number - 1) % len(rows)]
            return int(r[0]), str(r[1]), str(r[2]), r[3]


def create_media_comment(submission_id: int, user_id: int, comment_text: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO media_comments (submission_id, user_id, comment_text, is_liked)
                VALUES (%s, %s, %s, FALSE)
                RETURNING id;
                """,
                (submission_id, user_id, comment_text),
            )
            return int(cur.fetchone()[0])


def create_support_ticket(user_id: int, message_text: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO support_tickets (user_id, message_text, status) VALUES (%s, %s, 'open') RETURNING id;",
                (user_id, message_text),
            )
            return int(cur.fetchone()[0])


def get_open_support_tickets(limit: int = 20) -> list[tuple]:
    safe_lim = max(1, min(50, int(limit)))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id, t.user_id, u.username, u.full_name, t.message_text, t.created_at
                FROM support_tickets t
                LEFT JOIN users u ON u.user_id = t.user_id
                WHERE t.status = 'open'
                ORDER BY t.id ASC
                LIMIT %s;
                """,
                (safe_lim,),
            )
            return cur.fetchall()


def close_support_ticket(ticket_id: int) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE support_tickets
                SET status = 'closed', closed_at = NOW()
                WHERE id = %s AND status = 'open'
                RETURNING user_id;
                """,
                (ticket_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None
            return True, int(row[0])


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


def get_target_channel_id() -> int | None:
    val = get_setting("channel_id")
    if val is not None:
        return _parse_channel_id(val)
    return _parse_channel_id(DEFAULT_CHANNEL_ID_RAW)


def get_gallery_goal() -> int:
    val = get_setting("gallery_goal")
    if val and val.isdigit() and int(val) > 0:
        return int(val)
    return DEFAULT_GALLERY_GOAL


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
            cur.execute(
                """
                SELECT user_id, username, full_name, points, is_banned, is_vip
                FROM users
                ORDER BY updated_at DESC, user_id DESC LIMIT %s;
                """,
                (limit,),
            )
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
                int(row[0]),
                row[1],
                row[2],
                float(row[3]),
                bool(row[4]),
                int(row[5] or 0),
                bool(row[6]),
                bool(row[7]),
                bool(row[8]),
                int(row[9] or 0),
                int(row[10] or 0),
                float(row[11] or 0.0),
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
                if row:
                    return int(row[0]), row[1], row[2]
                return uid_val, None, None
            uname = cleaned.lstrip("@").lower()
            cur.execute("SELECT user_id, username, full_name FROM users WHERE LOWER(username) = %s LIMIT 1;", (uname,))
            row = cur.fetchone()
            if row:
                return int(row[0]), row[1], row[2]
            return None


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
        "sub_total": int(s_row[0]),
        "sub_approved": int(s_row[1]),
        "sub_pending": int(s_row[2]),
        "sub_rejected": int(s_row[3]),
        "sub_photo": int(s_row[4]),
        "sub_video": int(s_row[5]),
        "sub_vip": int(s_row[6]),
        "sub_tribute": int(s_row[7]),
        "sub_commentator": int(s_row[8]),
        "comments_count": int(c_row[0]),
        "tickets_count": int(t_row[0]),
        "delete_reqs_count": int(d_row[0]),
        "gallery_received_count": int(g_row[0]),
    }


def is_user_banned(user_id: int) -> bool:
    if is_admin_user(user_id):
        return False
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_banned FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


def set_user_ban(user_id: int, banned: bool) -> None:
    if is_admin_user(user_id):
        return
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (user_id, points, is_banned) VALUES (%s, 0, %s)
                ON CONFLICT (user_id) DO UPDATE SET is_banned = EXCLUDED.is_banned, updated_at = NOW();
                """,
                (user_id, banned),
            )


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
            cur.execute(
                """
                UPDATE users SET points = points - %s, updated_at = NOW()
                WHERE user_id = %s AND points >= %s RETURNING points;
                """,
                (cost, user_id, cost),
            )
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
                """
                INSERT INTO users (user_id, points) VALUES (%s, %s)
                ON CONFLICT (user_id) DO UPDATE
                SET points = GREATEST(0.0, users.points + %s), updated_at = NOW()
                RETURNING points;
                """,
                (user_id, max(0.0, delta), delta),
            )
            row = cur.fetchone()
            return float(row[0]) if row else 0.0


def reset_all_points() -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET points = 0, streak_count = 0, updated_at = NOW();")
            return cur.rowcount


def get_bot_stats() -> dict:
    expire_due_polls_db()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE is_banned = TRUE),
                       COUNT(*) FILTER (WHERE is_vip = TRUE),
                       COALESCE(SUM(points), 0),
                       COALESCE(SUM(cash_balance_try), 0)
                FROM users;
                """
            )
            u_row = cur.fetchone() or (0, 0, 0, 0.0, 0.0)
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

    return {
        "total_users": int(u_row[0]),
        "banned_users": int(u_row[1]),
        "vip_users": int(u_row[2]),
        "total_points": float(u_row[3]),
        "total_cash_try": float(u_row[4]),
        "total_subs": int(s_row[0]),
        "pending_subs": int(s_row[1]),
        "pending_vip_subs": int(s_row[2]),
        "approved_photos": int(s_row[3]),
        "approved_videos": int(s_row[4]),
        "vip_photos": int(s_row[5]),
        "tribute_photos": int(s_row[6]),
        "commentator_photos": int(s_row[7]),
        "pending_deletes": int(d_row[0]),
        "open_tickets": int(t_row[0]),
        "pending_arouse": int(a_row[0]),
        "open_quests": int(q_row[0]),
        "pending_applications": int(app_row[0]),
        "pending_withdrawals": int(w_row[0]),
        "poll_photos_waiting": int(pph_row[0]),
        "poll_pending_review": int(ppp_row[0]),
        "open_polls": int(op_row[0]),
    }


def _claim_cooldown_reward(
    user_id: int,
    col_name: str,
    cooldown_hours: int,
    reward_points: float,
    already_msg_prefix: str,
    success_msg_prefix: str,
) -> tuple[bool, float, str]:
    now = datetime.now(timezone.utc)
    cooldown = timedelta(hours=cooldown_hours)
    col_ident = sql.Identifier(col_name)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("SELECT points, {col} FROM users WHERE user_id = %s;").format(col=col_ident),
                (user_id,),
            )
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
                    return (
                        False,
                        current_points,
                        f"{already_msg_prefix} {int(rem.total_seconds() // 3600)} sa {int((rem.total_seconds() % 3600) // 60)} dk bekle.",
                    )
            cur.execute(
                sql.SQL(
                    "UPDATE users SET points = points + %s, {col} = %s, updated_at = NOW() WHERE user_id = %s RETURNING points;"
                ).format(col=col_ident),
                (reward_points, now, user_id),
            )
            upd = cur.fetchone()
            new_pts = float(upd[0]) if upd else current_points + reward_points
            return True, new_pts, f"{success_msg_prefix} +{fmt_pts(reward_points)} puan eklendi. Yeni puan: {fmt_pts(new_pts)}"


def claim_share_reward(user_id: int) -> tuple[bool, float, str]:
    return _claim_cooldown_reward(
        user_id=user_id,
        col_name="last_share_at",
        cooldown_hours=SHARE_COOLDOWN_HOURS,
        reward_points=SHARE_REWARD_POINTS,
        already_msg_prefix="Paylasim puanini zaten aldin.",
        success_msg_prefix="Grubu paylastigin icin",
    )


def claim_daily_reward(user_id: int) -> tuple[bool, float, str]:
    now = datetime.now(timezone.utc)
    cooldown = timedelta(hours=DAILY_COOLDOWN_HOURS)
    streak_window = timedelta(hours=48)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT points, last_daily_at, streak_count FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            if not row:
                return False, 0.0, "Kullanici kaydi bulunamadi. Once baslat butonuna bas."
            current_points = float(row[0])
            last_dt = row[1]
            prev_streak = int(row[2] or 0)
            if last_dt is not None:
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                elapsed = now - last_dt
                if elapsed < cooldown:
                    rem = cooldown - elapsed
                    return (
                        False,
                        current_points,
                        f"Gunluk odulunu zaten aldin. {int(rem.total_seconds() // 3600)} sa {int((rem.total_seconds() % 3600) // 60)} dk bekle.",
                    )
                new_streak = (prev_streak + 1) if elapsed <= streak_window else 1
            else:
                new_streak = 1
            bonus = 2.0 if new_streak >= 7 else (0.5 if new_streak >= 3 else 0.0)
            total_gain = round(DAILY_REWARD_POINTS + bonus, 4)
            cur.execute(
                """
                UPDATE users SET points = points + %s, last_daily_at = %s, streak_count = %s, daily_plays = 0, updated_at = NOW()
                WHERE user_id = %s RETURNING points;
                """,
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
            cur.execute(
                """
                WITH ranked AS (
                    SELECT user_id, RANK() OVER (ORDER BY points DESC, user_id ASC) AS rnk FROM users
                )
                SELECT rnk FROM ranked WHERE user_id = %s;
                """,
                (user_id,),
            )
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
                """
                SELECT s.id, s.file_id, s.caption
                FROM submissions s
                WHERE s.media_type = 'photo'
                  AND s.status = 'approved'
                  AND s.is_vip_pool = FALSE
                  AND s.is_tribute_pool = FALSE
                  AND s.is_commentator_pool = FALSE
                ORDER BY RANDOM() LIMIT %s;
                """,
                (safe_count,),
            )
            return [(int(r[0]), str(r[1]), r[2]) for r in cur.fetchall()]


def get_user_submission_counts(user_id: int) -> tuple[int, int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FILTER (WHERE status IN ('pending', 'vip_pending')),
                       COUNT(*) FILTER (WHERE status = 'approved'),
                       COUNT(*) FILTER (WHERE status = 'rejected')
                FROM submissions WHERE user_id = %s;
                """,
                (user_id,),
            )
            row = cur.fetchone() or (0, 0, 0)
            return int(row[0]), int(row[1]), int(row[2])


def get_user_submissions_detailed(user_id: int, limit: int = 10) -> list[tuple[int, str, str, str | None, str, bool, bool, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, media_type, file_id, caption, status, is_vip_pool, is_tribute_pool, is_commentator_pool
                FROM submissions WHERE user_id = %s AND status <> 'deleted' ORDER BY id DESC LIMIT %s;
                """,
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
            cur.execute(
                """
                INSERT INTO delete_requests (submission_id, requester_user_id, reason, status)
                VALUES (%s, %s, %s, 'pending') RETURNING id;
                """,
                (submission_id, requester_user_id, reason),
            )
            return int(cur.fetchone()[0])


def get_pending_delete_photos(limit: int = 25) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dr.id, dr.submission_id, dr.requester_user_id, ru.username, ru.full_name,
                       dr.reason, s.file_id, s.caption, s.status
                FROM delete_requests dr
                JOIN submissions s ON s.id = dr.submission_id
                LEFT JOIN users ru ON ru.user_id = dr.requester_user_id
                WHERE dr.status = 'pending' AND s.media_type = 'photo'
                ORDER BY dr.id ASC LIMIT %s;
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
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.status, s.caption, s.file_id, s.created_at, s.is_vip_pool
                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id WHERE s.id = %s;
                """,
                (submission_id,),
            )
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
    user_id: int,
    media_type: str,
    file_id: str,
    caption: str | None,
    is_vip_pool: bool = False,
    is_tribute_pool: bool = False,
    is_commentator_pool: bool = False,
    file_unique_id: str | None = None,
) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (
                    user_id, media_type, file_id, file_unique_id, caption, status,
                    is_vip_pool, is_tribute_pool, is_commentator_pool
                )
                VALUES (%s, %s, %s, %s, %s, 'pending', %s, %s, %s)
                RETURNING id;
                """,
                (
                    user_id,
                    media_type,
                    file_id,
                    file_unique_id,
                    caption,
                    is_vip_pool,
                    is_tribute_pool,
                    is_commentator_pool,
                ),
            )
            return int(cur.fetchone()[0])


def get_pending_media_for_admin(limit: int = 25) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.file_id, s.caption,
                       s.is_tribute_pool, s.is_commentator_pool, s.file_unique_id
                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.status = 'pending' AND s.media_type IN ('photo', 'video')
                ORDER BY s.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def approve_submission_and_get_media(
    submission_id: int,
    custom_reward: float | None = None,
    vip_pool: bool = False,
) -> tuple[bool, int | None, str | None, str | None, str | None, float]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, media_type, file_id, caption, status FROM submissions WHERE id = %s;", (submission_id,))
            row = cur.fetchone()
            if not row:
                return False, None, None, None, None, 0.0
            target_user_id, media_type, file_id, caption, current_status = int(row[0]), row[1], row[2], row[3], row[4]
            reward = get_reward_for_media(media_type) if custom_reward is None else custom_reward
            if current_status != "pending":
                return False, target_user_id, media_type, file_id, caption, reward
            cur.execute(
                """
                UPDATE submissions
                SET status = 'approved',
                    is_vip_pool = %s,
                    is_tribute_pool = CASE WHEN %s = TRUE THEN FALSE ELSE is_tribute_pool END,
                    is_commentator_pool = CASE WHEN %s = TRUE THEN FALSE ELSE is_commentator_pool END
                WHERE id = %s;
                """,
                (vip_pool, vip_pool, vip_pool, submission_id),
            )
            if reward > 0:
                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (reward, target_user_id))
            return True, target_user_id, media_type, file_id, caption, reward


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


async def publish_to_channel(
    bot: Bot,
    submission_id: int,
    media_type: str | None,
    file_id: str | None,
    caption: str | None,
) -> bool:
    channel_id = await run_db(get_target_channel_id)
    if not channel_id or not file_id:
        return False
    channel_caption = html.escape(caption or f"Gonderi #{submission_id}")
    try:
        if media_type == "video":
            sent_msg = await bot.send_video(
                chat_id=channel_id,
                video=file_id,
                caption=channel_caption,
                parse_mode="HTML",
                protect_content=True,
                request_timeout=180,
            )
        else:
            sent_msg = await bot.send_photo(
                chat_id=channel_id,
                photo=file_id,
                caption=channel_caption,
                parse_mode="HTML",
                protect_content=True,
            )
        await run_db(record_delivery_message, submission_id, channel_id, getattr(sent_msg, "message_id", None))
        return True
    except Exception as exc:
        logger.warning("Kanala paylasim hatasi (#%s): %s", submission_id, exc)
        return False


async def _send_media_by_type(
    bot: Bot,
    chat_id: int,
    media_type: str | None,
    file_id: str,
    caption: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None,
    protect_content: bool = False,
    track_submission_id: int | None = None,
) -> Message:
    if media_type == "video":
        sent = await bot.send_video(
            chat_id=chat_id,
            video=file_id,
            caption=caption,
            parse_mode="HTML" if caption else None,
            protect_content=protect_content,
            reply_markup=reply_markup,
            request_timeout=180,
        )
    else:
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=caption,
            parse_mode="HTML" if caption else None,
            protect_content=protect_content,
            reply_markup=reply_markup,
        )
    if track_submission_id is not None:
        await run_db(record_delivery_message, track_submission_id, chat_id, getattr(sent, "message_id", None))
    return sent


def build_application_review_keyboard(app_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Onayla (Yetki Ver)", callback_data=f"app_rev:app:{app_id}"),
                InlineKeyboardButton(text="Reddet", callback_data=f"app_rev:rej:{app_id}"),
            ],
            [InlineKeyboardButton(text="Mesaj At", callback_data=f"app_dm:{app_id}")],
        ]
    )


def build_application_type_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="Tribute Basvurusu (Foto/Video)", callback_data="apply_role:tribute")],
        [InlineKeyboardButton(text="Yorumcu Basvurusu (Foto + Yorum)", callback_data="apply_role:commentator")],
        [
            InlineKeyboardButton(text="VIP Basvurusu", callback_data="apply_role:vip"),
            InlineKeyboardButton(text="Moderatör Başvurusu", callback_data="apply_role:admin"),
        ],
    ]
    return with_back(rows, "menu:profile_sup")


def build_moderation_keyboard(
    submission_id: int,
    media_type: str = "photo",
    owner_user_id: int | None = None,
) -> InlineKeyboardMarkup:
    pts_str = fmt_pts(get_reward_for_media(media_type))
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
        rows.append(
            [
                InlineKeyboardButton(text="Kim Atti", callback_data=f"who:{submission_id}"),
                InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{owner_user_id}"),
                InlineKeyboardButton(text="Yasakla", callback_data=f"banu:{owner_user_id}"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_vip_moderation_keyboard(submission_id: int, owner_user_id: int) -> InlineKeyboardMarkup:
    score_row = [
        InlineKeyboardButton(text=f"+{pts}p", callback_data=f"vip_app:{submission_id}:{pts}")
        for pts in VIP_REWARD_CHOICES
    ]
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
            [
                InlineKeyboardButton(text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)}p)", callback_data="pick_media:photo"),
                InlineKeyboardButton(text=f"Video ({fmt_pts(VIDEO_COST_POINTS)}p)", callback_data="pick_media:video"),
            ],
            [InlineKeyboardButton(text="Medyayi Yorumla", callback_data=f"mcomment:{submission_id}")],
            [InlineKeyboardButton(text="Geri", callback_data="menu:main")],
        ]
    )


def build_role_choice_keyboard(role: str, sub_id: int, rerolls_left: int, accepted: bool = False, source_msg_id: int = 0) -> InlineKeyboardMarkup:
    prefix = "tribute" if role == "tribute" else "commentator"
    send_label = _role_meta(role)["send_btn"]
    if accepted:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=send_label, callback_data=f"{prefix}:send_done:{sub_id}:{source_msg_id}")],
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Kabul Et", callback_data=f"{prefix}:accept:{sub_id}"),
                InlineKeyboardButton(text=f"Baska Sec ({rerolls_left})", callback_data=f"{prefix}:reroll:{sub_id}"),
            ],
        ]
    )


def build_user_main_menu_keyboard(
    is_admin: bool = False,
    can_tribute: bool = False,
    can_commentator: bool = False,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Oyunlar", callback_data="menu:games"),
            InlineKeyboardButton(text="Galeri ve Nadir", callback_data="menu:gallery"),
        ],
        [
            InlineKeyboardButton(text="Medya Gonder", callback_data="menu:send_media"),
            InlineKeyboardButton(text="Gorevler ve Puan", callback_data="menu:rewards"),
        ],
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
    if is_admin:
        rows.append([InlineKeyboardButton(text="Admin Paneli", callback_data="menu:admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_send_media_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Medya Gonder Puan Kazan", callback_data="upload_mode:standard"),
            InlineKeyboardButton(text="VIP Medya Gonder", callback_data="upload_mode:vip"),
        ],
        [
            InlineKeyboardButton(text="Tribute Yaptir", callback_data="upload_mode:tribute"),
            InlineKeyboardButton(text="Yorumcu Yaptir", callback_data="upload_mode:commentator"),
        ],
    ]
    return with_back(rows, "menu:main")


def build_gallery_history_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Havuza Eklenenler", callback_data="gal_hist:added"),
            InlineKeyboardButton(text="Havuzdan Cikanlar", callback_data="gal_hist:removed"),
        ],
        [
            InlineKeyboardButton(text="VIP Havuzu", callback_data="gal_hist:vip"),
            InlineKeyboardButton(text="Tribute Havuzu", callback_data="gal_hist:tribute"),
        ],
        [
            InlineKeyboardButton(text="Yorumcu Havuzu", callback_data="gal_hist:commentator"),
        ],
    ]
    return with_back(rows, "menu:admin")


def build_pool_history_role_keyboard(pool_type: str) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Yapan", callback_data=f"pool_hist_role:{pool_type}:yapan"),
            InlineKeyboardButton(text="Yaptiran", callback_data=f"pool_hist_role:{pool_type}:yaptiran"),
        ],
    ]
    return with_back(rows, "apanel:gallery_hist")


def build_games_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=f"Sans Kutusu ({fmt_pts(BOX_COST_POINTS)}p)", callback_data="game:box"),
            InlineKeyboardButton(text=f"Cark / Carpan ({fmt_pts(WHEEL_COST_POINTS)}p)", callback_data="game:wheel"),
        ],
        [
            InlineKeyboardButton(text=f"Yuksek / Dusuk ({fmt_pts(HIGHLOW_COST_POINTS)}p)", callback_data="game:highlow"),
            InlineKeyboardButton(text=f"Zar At ({fmt_pts(DICE_COST_POINTS)}p)", callback_data="game:dice"),
        ],
        [
            InlineKeyboardButton(text=f"Hizli Tepki ({fmt_pts(REFLEX_COST_POINTS)}p)", callback_data="game:reflex"),
            InlineKeyboardButton(text=f"Sayi Sec ({fmt_pts(NUMBER_PICK_COST_POINTS)}p)", callback_data="game:numpick"),
        ],
        [InlineKeyboardButton(text=f"Botu Azdir ({fmt_pts(AROUSE_GAME_COST_POINTS)}p)", callback_data="game:arouse")],
    ]
    return with_back(rows, "menu:main")


def build_gallery_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)}p)", callback_data="pick_media:photo"),
            InlineKeyboardButton(text=f"Video ({fmt_pts(VIDEO_COST_POINTS)}p)", callback_data="pick_media:video"),
        ],
        [
            InlineKeyboardButton(text=f"Nadir ({fmt_pts(VIP_COST_POINTS)}p)", callback_data="vip:rare_open"),
            InlineKeyboardButton(text="Hedef", callback_data="gal:goal"),
        ],
        [
            InlineKeyboardButton(text="Gonderilerim", callback_data="gal:mysubs"),
            InlineKeyboardButton(text="Galeri Gecmisim", callback_data="gal:myhist"),
        ],
    ]
    return with_back(rows, "menu:main")


def build_rewards_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Gorevler", callback_data="rew:quests"),
            InlineKeyboardButton(text=f"Gunluk (+{fmt_pts(DAILY_REWARD_POINTS)}p)", callback_data="rew:daily"),
        ],
        [
            InlineKeyboardButton(text=f"Paylas (+{fmt_pts(SHARE_REWARD_POINTS)}p)", callback_data="rew:share"),
            InlineKeyboardButton(text="Puanim", callback_data="rew:my_points"),
        ],
        [
            InlineKeyboardButton(text="Puani Paraya Cevir", callback_data="rew:convert_cash"),
            InlineKeyboardButton(text="Bakiye Cekim Talebi", callback_data="rew:withdraw_cash"),
        ],
    ]
    return with_back(rows, "menu:main")


def build_profile_support_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Profilim", callback_data="psup:profile"),
            InlineKeyboardButton(text="Kurallar", callback_data="psup:rules"),
        ],
        [
            InlineKeyboardButton(text="Basvuru Yap", callback_data="menu:apply"),
            InlineKeyboardButton(text="Destek / Yorum", callback_data="psup:support"),
        ],
    ]
    return with_back(rows, "menu:main")


def build_admin_panel_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Istatistikler", callback_data="apanel:stats"),
            InlineKeyboardButton(text="Durum Tazele", callback_data="apanel:refresh"),
        ],
        [
            InlineKeyboardButton(text="Bekleyen Icerikler", callback_data="apanel:pending_media"),
            InlineKeyboardButton(text="Bekleyen VIP", callback_data="apanel:pending_vip"),
        ],
        [
            InlineKeyboardButton(text="Bekleyen Basvurular", callback_data="apanel:pending_apps"),
            InlineKeyboardButton(text="Bekleyen Silmeler", callback_data="apanel:pending_del"),
        ],
        [
            InlineKeyboardButton(text="Destek Talepleri", callback_data="apanel:tickets"),
            InlineKeyboardButton(text="Cekim Talepleri", callback_data="apanel:withdrawals"),
        ],
        [
            InlineKeyboardButton(text="Anket Yönet", callback_data="apanel:poll_manage"),
            InlineKeyboardButton(text="Azdirici", callback_data="apanel:arouse_list"),
        ],
        [
            InlineKeyboardButton(text="Kullanici ve VIP", callback_data="apanel:users"),
            InlineKeyboardButton(text="Kullanici Bilgi", callback_data="apanel:user_info"),
        ],
        [
            InlineKeyboardButton(text="Gorev Ver", callback_data="apanel:quest_menu"),
            InlineKeyboardButton(text="Banlilar", callback_data="apanel:banned_list"),
        ],
        [
            InlineKeyboardButton(text="Galeri Gecmisi", callback_data="apanel:gallery_hist"),
            InlineKeyboardButton(text="Foto No Gecmisi", callback_data="apanel:photo_lookup"),
        ],
        [
            InlineKeyboardButton(text="Random Dagitim", callback_data="apanel:random_dist"),
            InlineKeyboardButton(text="Hediye Gonder (6 Yeni)", callback_data="apanel:gift_menu"),
        ],
        [
            InlineKeyboardButton(text="Hedef Ayarla", callback_data="apanel:goal_menu"),
            InlineKeyboardButton(text="Duyuru", callback_data="apanel:sys_menu"),
        ],
        [InlineKeyboardButton(text="Puanlari Sifirla?", callback_data="apanel:reset_ask")],
    ]
    return with_back(rows, "menu:main")


def build_poll_manage_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Bekleyen Fotoğraflar", callback_data="pmng:pending_photos"),
            InlineKeyboardButton(text="Anket Geçmişi", callback_data="pmng:history"),
        ],
        [
            InlineKeyboardButton(text="Anketi Erken Başlat", callback_data="pmng:start_early"),
            InlineKeyboardButton(text="Anket Bitir", callback_data="pmng:finish_menu"),
        ],
    ]
    return with_back(rows, "menu:admin")


def build_poll_keyboard(
    poll_id: int,
    options: list[str],
    is_open: bool,
    is_admin: bool = False,
    back_cb: str = "poll:join_list",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if is_open:
        rows.append([InlineKeyboardButton(text="Ankete Katıl (2 Resim Seç)", callback_data=f"poll_open_pair:{poll_id}")])
    rows.append([InlineKeyboardButton(text="Fotoğraf Ekle", callback_data="poll:add_photo")])
    if is_admin:
        if is_open:
            rows.append([InlineKeyboardButton(text="Anket Bitir", callback_data=f"poll_close:{poll_id}")])
        rows.append([InlineKeyboardButton(text="Anketi Sil", callback_data=f"poll_del:{poll_id}")])
    rows.append([InlineKeyboardButton(text="Geri", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_poll_text(
    poll_id: int,
    question: str,
    options: list[str],
    counts: dict[int, int],
    is_open: bool,
    expires_at: datetime | None = None,
) -> str:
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
        await bot.send_message(
            chat_id=chat_id,
            text=f"#{poll_id} numarali anket bulunamadi.",
            reply_markup=with_back([], "pmng:history"),
        )
        return

    q_txt, opts, counts, is_open, expires_at = summary
    total_votes = sum(counts.values())
    photos = await run_db(get_poll_photos_for_poll, poll_id)

    header_txt = _format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at)
    await bot.send_message(
        chat_id=chat_id,
        text=f"<b>Anket Geçmişi Detayı</b>\n\n{header_txt}",
        parse_mode="HTML",
    )

    if not photos:
        await bot.send_message(
            chat_id=chat_id,
            text="Bu ankete bağlı kayıtlı fotoğraf bulunmuyor.",
            reply_markup=with_back([], "pmng:history"),
        )
        return

    for idx, (entry_id, p_uid, p_uname, p_fname, file_id, cap) in enumerate(photos):
        votes_cnt = counts.get(idx, 0)
        like_pct = round((votes_cnt / total_votes) * 100, 1) if total_votes > 0 else 0.0
        opt_label = opts[idx] if idx < len(opts) else f"Seçenek {idx + 1}"
        sender_html = fmt_copyable_user(p_uid, p_uname, p_fname)
        cap_html = (
            f"<b>Anket #{poll_id} — Foto #{entry_id}</b>\n"
            f"Seçenek: {html.escape(opt_label)}\n"
            f"Atan Kişi: {sender_html}\n"
            f"Sevilme / Oy Oranı: <b>%{like_pct}</b> ({votes_cnt}/{total_votes} oy)"
            + (f"\nNot: {html.escape(cap)}" if cap else "")
        )
        is_last = idx == (len(photos) - 1)
        await bot.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=cap_html[:1024],
            parse_mode="HTML",
            reply_markup=with_back([], "pmng:history") if is_last else None,
        )
        await asyncio.sleep(0.2)


def build_quest_target_keyboard(users: list[tuple[int, str | None, str | None, float, bool, bool]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for uid, uname, fname, pts, _, _ in users:
        short_name = uname or fname or str(uid)
        rows.append([InlineKeyboardButton(text=f"Gorev Ver: {short_name} ({fmt_pts(pts)}p)", callback_data=f"qpick_uid:{uid}")])
    rows.append([InlineKeyboardButton(text="ID / @Kullanici Adi Yaz", callback_data="qpick_lookup")])
    return with_back(rows, "menu:admin")


def build_quest_points_keyboard(target_uid: int) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="+1 Puan", callback_data=f"qpts:{target_uid}:1"),
            InlineKeyboardButton(text="+2 Puan", callback_data=f"qpts:{target_uid}:2"),
            InlineKeyboardButton(text="+5 Puan", callback_data=f"qpts:{target_uid}:5"),
        ],
        [InlineKeyboardButton(text="Ozel Puan Yaz", callback_data=f"qpts_custom:{target_uid}")],
    ]
    return with_back(rows, "apanel:quest_menu")


def build_user_manage_keyboard(
    target_uid: int,
    is_banned: bool,
    is_vip: bool,
    is_tribute: bool,
    is_commentator: bool,
) -> InlineKeyboardMarkup:
    ban_btn = (
        InlineKeyboardButton(text="Yasak Kaldir", callback_data=f"umg:unban:{target_uid}")
        if is_banned
        else InlineKeyboardButton(text="Yasakla", callback_data=f"umg:ban:{target_uid}")
    )
    vip_btn = (
        InlineKeyboardButton(text="VIP Cikar", callback_data=f"umg:unvip:{target_uid}")
        if is_vip
        else InlineKeyboardButton(text="VIP Yap", callback_data=f"umg:vip:{target_uid}")
    )
    trib_btn = (
        InlineKeyboardButton(text="Tribute Yetki Al", callback_data=f"umg:trib_off:{target_uid}")
        if is_tribute
        else InlineKeyboardButton(text="Tribute Yetki Ver", callback_data=f"umg:trib_on:{target_uid}")
    )
    comm_btn = (
        InlineKeyboardButton(text="Yorumcu Yetki Al", callback_data=f"umg:comm_off:{target_uid}")
        if is_commentator
        else InlineKeyboardButton(text="Yorumcu Yetki Ver", callback_data=f"umg:comm_on:{target_uid}")
    )
    rows = [
        [InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{target_uid}"), ban_btn],
        [vip_btn],
        [trib_btn, comm_btn],
        [
            InlineKeyboardButton(text="+1 Puan", callback_data=f"umg:padd:{target_uid}:1"),
            InlineKeyboardButton(text="+5 Puan", callback_data=f"umg:padd:{target_uid}:5"),
            InlineKeyboardButton(text="-1 Puan", callback_data=f"umg:psub:{target_uid}:1"),
        ],
    ]
    return with_back(rows, "apanel:users")


def build_random_dist_keyboard(is_running: bool) -> InlineKeyboardMarkup:
    toggle_btn = (
        InlineKeyboardButton(text="Durdur", callback_data="rand_dist:stop")
        if is_running
        else InlineKeyboardButton(text="Baslat", callback_data="rand_dist:start")
    )
    rows = [
        [toggle_btn],
        [
            InlineKeyboardButton(text="Dakika Ayarla", callback_data="rand_dist:set_min"),
            InlineKeyboardButton(text="Kisi Sayisi Ayarla", callback_data="rand_dist:set_count"),
        ],
    ]
    return with_back(rows, "menu:admin")


def build_support_category_keyboard() -> InlineKeyboardMarkup:
    return with_back(
        [[
            InlineKeyboardButton(text="Sikayet", callback_data="supcat:sikayet"),
            InlineKeyboardButton(text="Destek", callback_data="supcat:destek"),
            InlineKeyboardButton(text="Yorum / Oneri", callback_data="supcat:yorum"),
        ]],
        "menu:profile_sup",
    )


def build_delete_reason_keyboard(submission_id: int) -> InlineKeyboardMarkup:
    return with_back(
        [
            [
                InlineKeyboardButton(text="Hatali yukledim", callback_data=f"delreason:{submission_id}:hatali"),
                InlineKeyboardButton(text="Kaldirilmasini istiyorum", callback_data=f"delreason:{submission_id}:kaldir"),
            ],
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
    return with_back(
        [[
            InlineKeyboardButton(text="Evet, Sifirla", callback_data="apanel:reset_yes"),
            InlineKeyboardButton(text="Vazgec", callback_data="apanel:reset_no"),
        ]],
        "menu:admin",
    )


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
        label = f"{short_name} ({fmt_pts(pts)}p){tags}"[:48]
        rows.append([InlineKeyboardButton(text=label, callback_data=f"uact:{uid}")])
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
    txt = f"Selam {html.escape(full_name or 'Kullanici')}!\nAsagidaki butonlardan devam edebilirsin."
    kb = build_user_main_menu_keyboard(
        is_admin=is_adm,
        can_tribute=can_trib,
        can_commentator=can_comm,
    )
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
        await bot.send_message(
            chat_id=chat_id,
            text="Acik destek talebi bulunmuyor.",
            reply_markup=with_back([], "menu:admin"),
        )
        return

    for ticket_id, t_uid, t_uname, t_fname, msg_text, created_at in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        txt = (
            f"<b>Destek Talebi #{ticket_id}</b> [ACIK]\n"
            f"Kullanici: {fmt_copyable_user(int(t_uid), t_uname, t_fname)}\n"
            f"Tarih: {html.escape(ts)}\n"
            f"Mesaj: {html.escape(msg_text)}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{int(t_uid)}"),
                    InlineKeyboardButton(text="Kapat", callback_data=f"tclose:{int(ticket_id)}"),
                ],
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
        await bot.send_message(
            chat_id=chat_id,
            text=f"Onay bekleyen anket fotoğrafı bulunmuyor.\nMevcut onaylı kota: <b>{quota_cnt}/{POLL_PHOTO_BATCH_SIZE}</b>",
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:poll_manage"),
        )
        return

    for p_id, p_uid, p_uname, p_fname, file_id, caption, created_at, f_unique_id in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        dup = await run_db(find_existing_media_duplicate, file_id, f_unique_id)
        dup_warn = _format_duplicate_warning_html(dup)
        info = (
            f"<b>Anket Fotoğraf Adayı #{p_id}</b>\n"
            f"Gönderen: {fmt_copyable_user(int(p_uid), p_uname, p_fname)}\n"
            f"Tarih: {html.escape(ts)}\n"
            f"Not: {html.escape(caption or '-')}\n"
            f"Mevcut Kota: <b>{quota_cnt}/{POLL_PHOTO_BATCH_SIZE}</b>"
            f"{dup_warn}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Ankete Ekle", callback_data=f"pphoto:add:{p_id}"),
                    InlineKeyboardButton(text="İptal Et", callback_data=f"pphoto:cancel:{p_id}"),
                ]
            ]
        )
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=info[:1024], parse_mode="HTML", reply_markup=kb)
        await asyncio.sleep(0.2)


async def _send_user_gallery_history(bot: Bot, chat_id: int, user_id: int) -> None:
    rows = await run_db(get_user_gallery_history, user_id, 10)
    if not rows:
        await bot.send_message(
            chat_id=chat_id,
            text="Galeri gecmisinde kayitli gonderim bulunmuyor.",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    lines = ["<b>Galeri Gecmisim (Son 10)</b>"]
    for log_id, sub_id, m_type, _, cap, is_vip, sent_at in rows:
        ts = sent_at.strftime("%d.%m.%Y %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
        pool_lbl = "VIP" if is_vip else "Standart"
        short_cap = html.escape((cap or "-")[:35])
        lines.append(
            f"• Kayit #{log_id} | Medya #{sub_id} [{html.escape(str(m_type))} / {pool_lbl}] "
            f"| {html.escape(ts)} | {short_cap}"
        )
    await bot.send_message(
        chat_id=chat_id,
        text="\n".join(lines)[:4000],
        parse_mode="HTML",
        reply_markup=with_back([], "menu:gallery"),
    )


async def _send_pending_applications_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_role_applications, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen basvuru bulunmuyor.", reply_markup=with_back([], "menu:admin"))
        return
    for app_id, uid, uname, fname, role_type, m_type, file_id, comment_text, created_at in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        role_title = _role_meta(role_type)["apply_label"]
        info = (
            f"<b>Bekleyen Basvuru #{app_id}</b> [{html.escape(role_title)}]\n"
            f"Basvuran: {fmt_copyable_user(int(uid), uname, fname)}\n"
            f"Medya Turu: {html.escape(str(m_type))}\n"
            f"Yorum / Not: {html.escape(comment_text or '-')}\n"
            f"Tarih: {html.escape(ts)}"
        )
        kb = build_application_review_keyboard(int(app_id))
        await _send_media_by_type(bot, chat_id, m_type, file_id, info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


def _format_attr_val(val) -> str:
    if val is None or val == "" or val == []:
        return "yok / gizli"
    if isinstance(val, bool):
        return "Evet" if val else "Hayir"
    if isinstance(val, (list, tuple)):
        return ", ".join(str(x) for x in val) if val else "yok"
    return html.escape(str(val))


async def _collect_and_report_user_info(bot: Bot, chat_id: int, query_text: str) -> None:
    resolved = await run_db(resolve_user_by_query, query_text)
    cleaned_q = query_text.strip()

    target_chat_arg: int | str | None = None
    target_uid: int | None = None
    if resolved:
        target_uid = resolved[0]
        target_chat_arg = target_uid
    elif cleaned_q.lstrip("-").isdigit():
        target_uid = int(cleaned_q)
        target_chat_arg = target_uid
    elif cleaned_q.startswith("@"):
        target_chat_arg = cleaned_q
    else:
        target_chat_arg = f"@{cleaned_q}"

    tg_chat = None
    tg_error: str | None = None
    if target_chat_arg is not None:
        try:
            tg_chat = await bot.get_chat(target_chat_arg)
            if getattr(tg_chat, "id", None) is not None:
                target_uid = int(tg_chat.id)
        except Exception as exc:
            tg_error = str(exc)

    db_info = await run_db(get_user_db_details, target_uid) if target_uid is not None else None

    chat_member_info = None
    channel_id = await run_db(get_target_channel_id)
    if channel_id and target_uid is not None:
        try:
            chat_member_info = await bot.get_chat_member(chat_id=channel_id, user_id=target_uid)
        except Exception:
            chat_member_info = None

    lines: list[str] = [f"<b>Kullanici Bilgi Raporu</b> (Arama: <code>{html.escape(cleaned_q)}</code>)"]

    lines.append("\n<b>1) Telegram API Bilgileri:</b>")
    if tg_chat:
        lines.append(f"• ID: {fmt_copyable_id(int(tg_chat.id))}")
        lines.append(f"• Tur: {_format_attr_val(getattr(tg_chat, 'type', None))}")
        lines.append(f"• Ad: {_format_attr_val(getattr(tg_chat, 'first_name', None))}")
        lines.append(f"• Soyad: {_format_attr_val(getattr(tg_chat, 'last_name', None))}")
        lines.append(f"• Tam Ad: {_format_attr_val(getattr(tg_chat, 'full_name', None))}")
        lines.append(f"• Kullanici Adi: {fmt_copyable_username(getattr(tg_chat, 'username', None))}")
        lines.append(f"• Diger Kullanici Adlari: {_format_attr_val(getattr(tg_chat, 'active_usernames', None))}")
        lines.append(f"• Telefon Numarasi: {_format_attr_val(getattr(tg_chat, 'phone_number', None))}")
        lines.append(f"• Bio / Hakkinda: {_format_attr_val(getattr(tg_chat, 'bio', None))}")
        lines.append(f"• Dogum Tarihi: {_format_attr_val(getattr(tg_chat, 'birthdate', None))}")
        lines.append(f"• Bagli Sohbet ID: {_format_attr_val(getattr(tg_chat, 'linked_chat_id', None))}")
        lines.append(f"• Isletme Adresi: {_format_attr_val(getattr(tg_chat, 'business_location', None))}")
        lines.append(f"• Isletme Calisma Saatleri: {_format_attr_val(getattr(tg_chat, 'business_opening_hours', None))}")
        lines.append(f"• Kisisel Sohbet: {_format_attr_val(getattr(tg_chat, 'personal_chat', None))}")
        lines.append(f"• Profil Fotosu Var mi: {'Evet' if getattr(tg_chat, 'photo', None) else 'Hayir / Gizli'}")
    else:
        lines.append(f"• Telegram API erisimi: Alinamadi ({html.escape(tg_error or 'Bilinmiyor')})")

    if chat_member_info:
        lines.append("\n<b>2) Kanal/Grup Uyelik Bilgisi:</b>")
        lines.append(f"• Uyelik Durumu: {_format_attr_val(getattr(chat_member_info, 'status', None))}")

    lines.append("\n<b>3) Bot Veritabani Kayitlari:</b>")
    if db_info and db_info["user"]:
        (
            _,
            db_uname,
            db_fname,
            db_pts,
            db_ban,
            db_vip,
            db_trib,
            db_comm,
            t_rerolls,
            c_rerolls,
            streak,
            d_plays,
            w_plays,
            last_share,
            last_daily,
            upd_at,
            cash_try,
        ) = db_info["user"]
        lines.append(f"• Kayitli Ad / Uname: {html.escape(db_fname or '-')} / {fmt_copyable_username(db_uname)}")
        lines.append(f"• Puan: {fmt_pts(float(db_pts))} | Bakiye: {float(cash_try or 0):.2f} TL | Seri: {int(streak or 0)}")
        lines.append(f"• Yasakli: {'Evet' if db_ban else 'Hayir'} | VIP: {'Evet' if db_vip else 'Hayir'}")
        lines.append(f"• Tribute Yetki: {'Evet' if db_trib else 'Hayir'} (Hak: {int(t_rerolls or 0)})")
        lines.append(f"• Yorumcu Yetki: {'Evet' if db_comm else 'Hayir'} (Hak: {int(c_rerolls or 0)})")
        lines.append(f"• Oyun Sayaci: Gunluk {int(d_plays or 0)} / Haftalik {int(w_plays or 0)}")
        lines.append(f"• Son Gunluk Odul: {_format_attr_val(last_daily)}")
        lines.append(f"• Son Paylasim: {_format_attr_val(last_share)}")
        lines.append(f"• Son Islem: {_format_attr_val(upd_at)}")
    else:
        lines.append("• Kullanici tablosunda kayit yok.")

    if db_info:
        lines.append(
            f"• Gonderiler: Toplam {db_info['sub_total']} "
            f"(Onayli {db_info['sub_approved']}, Bekleyen {db_info['sub_pending']}, Red {db_info['sub_rejected']})"
        )
        lines.append(
            f"• Medya Turleri: {db_info['sub_photo']} Foto, {db_info['sub_video']} Video | "
            f"Havuz: VIP {db_info['sub_vip']}, Tribute {db_info['sub_tribute']}, Yorumcu {db_info['sub_commentator']}"
        )
        lines.append(
            f"• Etkilesim: Yorum {db_info['comments_count']}, Destek Talebi {db_info['tickets_count']}, "
            f"Silme Talebi {db_info['delete_reqs_count']}, Alinan Galeri {db_info['gallery_received_count']}"
        )

    lines.append(
        "\n<i>Not: Telegram Bot API geregi telefon numarasi, gizli profil alanlari ve diger ozel veriler "
        "yalnizca kullanici izin veriyorsa veya Telegram tarafindan acik paylasiliyorsa gorunur.</i>"
    )

    report_html = "\n".join(lines)
    await run_db(record_user_intelligence_log, target_uid, cleaned_q, report_html[:4000])

    for chunk_start in range(0, len(report_html), 3900):
        chunk = report_html[chunk_start : chunk_start + 3900]
        is_last = (chunk_start + 3900) >= len(report_html)
        kb = with_back([], "menu:admin") if is_last else None
        await bot.send_message(chat_id=chat_id, text=chunk, parse_mode="HTML", reply_markup=kb)


async def _send_random_role_candidate(
    bot: Bot,
    chat_id: int,
    role: str,
    rerolls_left: int,
    exclude_sub_id: int | None = None,
) -> bool:
    item = await run_db(get_random_role_pool_media, role, exclude_sub_id=exclude_sub_id)
    pool_label = _role_meta(role)["pool_label"]
    if not item:
        await bot.send_message(
            chat_id=chat_id,
            text=f"{pool_label} havuzunda onaylanmis medya bulunmuyor.",
            reply_markup=with_back([], "menu:main"),
        )
        return False

    sub_id, _, m_type, file_id, caption = item
    cap_html = (
        f"<b>{pool_label} Havuzu — Aday #{sub_id}</b>\n"
        f"Kalan Baska Sec Hakki: <b>{rerolls_left}</b>"
        + (f"\n{html.escape(caption)}" if caption else "")
    )
    kb = build_role_choice_keyboard(role=role, sub_id=sub_id, rerolls_left=rerolls_left, accepted=False)
    await _send_media_by_type(
        bot=bot,
        chat_id=chat_id,
        media_type=m_type,
        file_id=file_id,
        caption=cap_html[:1024],
        reply_markup=kb,
        protect_content=True,
        track_submission_id=sub_id,
    )
    return True


async def random_broadcast_worker(bot: Bot) -> None:
    while True:
        await run_db(expire_due_polls_db)
        is_running, interval_minutes, target_count = await run_db(get_random_dist_state)
        if is_running:
            try:
                recipients = await run_db(get_active_recipient_user_ids)
                photos = await run_db(get_random_approved_photos_batch, max(1, target_count))
                if recipients and photos:
                    chosen_users = rng.sample(recipients, k=min(target_count, len(recipients)))
                    for idx, uid in enumerate(chosen_users):
                        sub_id, file_id, caption = photos[idx % len(photos)]
                        try:
                            cap_html = f"Galeri #{sub_id}" + (f"\n{html.escape(caption)}" if caption else "")
                            sent = await bot.send_photo(
                                chat_id=uid,
                                photo=file_id,
                                caption=cap_html[:1024],
                                parse_mode="HTML",
                                protect_content=True,
                            )
                            await run_db(record_delivery_message, sub_id, uid, getattr(sent, "message_id", None))
                            await run_db(record_gallery_sent, recipient_user_id=uid, submission_id=sub_id)
                            await asyncio.sleep(0.25)
                        except Exception as exc:
                            logger.warning("Random dagitim gonderilemedi (%s): %s", uid, exc)
            except Exception as exc:
                logger.warning("Random dagitim dongusu hatasi: %s", exc)

        await asyncio.sleep(max(10, interval_minutes * 60))


async def _run_mystery_box(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    retry_kb = with_back([[InlineKeyboardButton(text=f"Tekrar Dene ({fmt_pts(BOX_COST_POINTS)}p)", callback_data="game:box")]], "menu:games")
    paid, rem_pts = await run_db(spend_points_atomic, user_id, BOX_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Sans Kutusu: {fmt_pts(BOX_COST_POINTS)} puan ile acilir. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=retry_kb,
        )
        return

    await run_db(increment_game_plays, user_id)
    delta = rng.choice([-1.0, -0.5, 0.0, 0.5, 1.0, 1.5])
    pts = await run_db(adjust_user_points, user_id, delta)
    if delta > 0:
        sonuc = f"+{fmt_pts(delta)} puan geldi"
    elif delta < 0:
        sonuc = f"{fmt_pts(delta)} puan degisim"
    else:
        sonuc = "0 puan degisim"

    await bot.send_message(
        chat_id=chat_id,
        text=f"Sans Kutusu (-{fmt_pts(BOX_COST_POINTS)}p): {sonuc}. Guncel puan: {fmt_pts(pts)}",
        reply_markup=retry_kb,
    )


async def _run_wheel_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    retry_kb = with_back([[InlineKeyboardButton(text=f"Tekrar Cevir ({fmt_pts(WHEEL_COST_POINTS)}p)", callback_data="game:wheel")]], "menu:games")
    paid, rem_pts = await run_db(spend_points_atomic, user_id, WHEEL_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Cark / Carpan: {fmt_pts(WHEEL_COST_POINTS)} puan ile carpan dondurulur. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=retry_kb,
        )
        return

    await run_db(increment_game_plays, user_id)
    mult = rng.choice([0.0, 0.5, 0.75, 1.0, 1.25])
    gain = round(WHEEL_COST_POINTS * mult, 2)
    pts = await run_db(adjust_user_points, user_id, gain)
    await bot.send_message(
        chat_id=chat_id,
        text=f"Cark ({mult:g}x, giris -{fmt_pts(WHEEL_COST_POINTS)}p): +{fmt_pts(gain)} puan. Guncel puan: {fmt_pts(pts)}",
        reply_markup=retry_kb,
    )


async def _start_highlow_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    retry_kb = with_back([[InlineKeyboardButton(text=f"Tekrar Oyna ({fmt_pts(HIGHLOW_COST_POINTS)}p)", callback_data="game:highlow")]], "menu:games")
    paid, rem_pts = await run_db(spend_points_atomic, user_id, HIGHLOW_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Yuksek / Dusuk: {fmt_pts(HIGHLOW_COST_POINTS)} puan ile gelen sayinin sonraki sayidan yuksek veya dusuk olacagi tahmin edilir. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=retry_kb,
        )
        return

    current_num = rng.randint(15, 85)
    pending_highlow_game[user_id] = current_num
    await run_db(increment_game_plays, user_id)
    kb = with_back(
        [[
            InlineKeyboardButton(text="Yuksek", callback_data="hl:high"),
            InlineKeyboardButton(text="Dusuk", callback_data="hl:low"),
        ]],
        "menu:games",
    )
    await bot.send_message(
        chat_id=chat_id,
        text=f"Yuksek / Dusuk (-{fmt_pts(HIGHLOW_COST_POINTS)}p)\nMevcut sayi: {current_num}\nSonraki sayi (1-100) nasil olur?",
        reply_markup=kb,
    )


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
    gain = HIGHLOW_COST_POINTS if matched else 0.0
    pts = await run_db(adjust_user_points, uid, gain)
    await callback.answer()
    await bot.send_message(
        chat_id=chat_id,
        text=f"{base_num} -> {next_num} | +{fmt_pts(gain)} puan (giris -{fmt_pts(HIGHLOW_COST_POINTS)}p). Guncel puan: {fmt_pts(pts)}",
        reply_markup=with_back([[InlineKeyboardButton(text=f"Tekrar Oyna ({fmt_pts(HIGHLOW_COST_POINTS)}p)", callback_data="game:highlow")]], "menu:games"),
    )


async def _run_dice_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    retry_kb = with_back([[InlineKeyboardButton(text=f"Tekrar Zar At ({fmt_pts(DICE_COST_POINTS)}p)", callback_data="game:dice")]], "menu:games")
    paid, rem_pts = await run_db(spend_points_atomic, user_id, DICE_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Zar At: {fmt_pts(DICE_COST_POINTS)} puan ile tek zar atilir. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=retry_kb,
        )
        return

    await run_db(increment_game_plays, user_id)
    dice = rng.randint(1, 6)
    gain = DICE_COST_POINTS if dice in (2, 4, 6) else 0.0
    pts = await run_db(adjust_user_points, user_id, gain)
    await bot.send_message(
        chat_id=chat_id,
        text=f"Zar: {dice} | +{fmt_pts(gain)} puan (giris -{fmt_pts(DICE_COST_POINTS)}p). Guncel puan: {fmt_pts(pts)}",
        reply_markup=retry_kb,
    )


async def _start_reflex_game(bot: Bot, chat_id: int, user_id: int, prev_msg: Message | None = None) -> None:
    await safe_delete_message(prev_msg)
    retry_kb = with_back([[InlineKeyboardButton(text=f"Tekrar Oyna ({fmt_pts(REFLEX_COST_POINTS)}p)", callback_data="game:reflex")]], "menu:games")
    paid, rem_pts = await run_db(spend_points_atomic, user_id, REFLEX_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Hizli Tepki: {fmt_pts(REFLEX_COST_POINTS)} puan ile baslatilir, butona hizli basilir. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=retry_kb,
        )
        return

    await run_db(increment_game_plays, user_id)
    pending_reflex_game[user_id] = time.monotonic()
    kb = with_back([[InlineKeyboardButton(text="SIMDI BAS!", callback_data="reflex:hit")]], "menu:games")
    await bot.send_message(
        chat_id=chat_id,
        text=f"Hizli Tepki (-{fmt_pts(REFLEX_COST_POINTS)}p): Butona bas!",
        reply_markup=kb,
    )


async def _resolve_reflex_hit(callback: CallbackQuery, bot: Bot) -> None:
    uid = callback.from_user.id
    chat_id = callback.message.chat.id if callback.message else uid
    started_at = pending_reflex_game.pop(uid, None)
    await safe_delete_message(callback.message)
    if started_at is None:
        await callback.answer("Aktif tepki turu bulunamadi.", show_alert=True)
        return

    elapsed = time.monotonic() - started_at
    gain = REFLEX_COST_POINTS if elapsed <= 2.5 else 0.0
    pts = await run_db(adjust_user_points, uid, gain)
    await callback.answer()
    await bot.send_message(
        chat_id=chat_id,
        text=f"Sure: {elapsed:.2f} sn | +{fmt_pts(gain)} puan (giris -{fmt_pts(REFLEX_COST_POINTS)}p). Guncel puan: {fmt_pts(pts)}",
        reply_markup=with_back([[InlineKeyboardButton(text=f"Tekrar Oyna ({fmt_pts(REFLEX_COST_POINTS)}p)", callback_data="game:reflex")]], "menu:games"),
    )


async def _start_number_pick_flow(bot: Bot, chat_id: int, user_id: int) -> None:
    total = await run_db(get_approved_standard_media_count, "photo") + await run_db(get_approved_standard_media_count, "video")
    if total == 0:
        await bot.send_message(chat_id=chat_id, text="Galeride onayli medya yok.", reply_markup=with_back([], "menu:games"))
        return
    paid, rem_pts = await run_db(spend_points_atomic, user_id, NUMBER_PICK_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Sayi Sec: {fmt_pts(NUMBER_PICK_COST_POINTS)} puan ile secilen sayidaki medya gonderilir. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=with_back([], "menu:games"),
        )
        return
    clear_pending_for_user(user_id)
    pending_number_pick_user.add(user_id)
    await run_db(increment_game_plays, user_id)
    await bot.send_message(
        chat_id=chat_id,
        text=f"{fmt_pts(NUMBER_PICK_COST_POINTS)} puan alindi. 1 ile {total} arasinda bir sayi yaz:",
        reply_markup=with_back([], "menu:games"),
    )


async def _start_arouse_game_flow(bot: Bot, chat_id: int, user_id: int) -> None:
    paid, rem_pts = await run_db(spend_points_atomic, user_id, AROUSE_GAME_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"{AROUSE_GAME_DESCRIPTION}\nGiris: {fmt_pts(AROUSE_GAME_COST_POINTS)} puan. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=with_back([], "menu:games"),
        )
        return
    clear_pending_for_user(user_id)
    pending_arouse_media_user.add(user_id)
    await run_db(increment_game_plays, user_id)
    await bot.send_message(
        chat_id=chat_id,
        text=f"{AROUSE_GAME_DESCRIPTION}\n\n{fmt_pts(AROUSE_GAME_COST_POINTS)} puan alindi. Fotograf veya video gonder:",
        reply_markup=with_back([], "menu:games"),
    )


async def _deliver_rare_vip_photo(bot: Bot, chat_id: int, user_id: int) -> None:
    if not await run_db(is_user_vip, user_id):
        await bot.send_message(
            chat_id=chat_id,
            text=RARE_BUTTON_DESCRIPTION,
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    vip_cnt = await run_db(get_approved_vip_photo_count)
    if vip_cnt == 0:
        await bot.send_message(
            chat_id=chat_id,
            text="Nadir (VIP) havuzda henuz onaylanmis ozel fotograf yok.",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    paid, rem_pts = await run_db(spend_points_atomic, user_id, VIP_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Nadir foto icin {fmt_pts(VIP_COST_POINTS)} puan gerekli. Mevcut puan: {fmt_pts(rem_pts)}",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    item = await run_db(get_random_vip_photo, user_id)
    if not item:
        await run_db(adjust_user_points, user_id, VIP_COST_POINTS)
        await bot.send_message(chat_id=chat_id, text="Nadir foto alinamadi, puan iade edildi.")
        return

    sub_id, file_id, caption = item
    cap_html = f"Nadir / VIP Foto #{sub_id}" + (f"\n{html.escape(caption)}" if caption else "")
    try:
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=cap_html[:1024],
            parse_mode="HTML",
            protect_content=True,
            reply_markup=build_won_media_keyboard(sub_id),
        )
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
        return False, f"{label.capitalize()} icin {fmt_pts(cost)} puan gerekli. Mevcut puan: {fmt_pts(rem_pts)}"
    item = await run_db(get_random_standard_media, user_id, media_type)
    if not item:
        await run_db(adjust_user_points, user_id, cost)
        return False, f"Standart havuzda onayli {label} yok."
    sub_id, file_id, caption = item
    cap_html = f"{label.capitalize()} #{sub_id}" + (f"\n{html.escape(caption)}" if caption else "")
    try:
        await _send_media_by_type(
            bot=bot,
            chat_id=chat_id,
            media_type=media_type,
            file_id=file_id,
            caption=cap_html[:1024],
            reply_markup=build_won_media_keyboard(sub_id),
            protect_content=True,
            track_submission_id=sub_id,
        )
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
        f"Ekleyen: {owner_html}",
        f"Eklenme: {html.escape(eklenme_saati)}",
        f"Not: {html.escape(caption or '-')}",
        f"Atildigi Kisi Sayisi: {len(deliveries)}",
    ]
    for r_uid, r_uname, r_fname, sent_at in deliveries:
        ts = sent_at.strftime("%d.%m.%Y %H:%M:%S") if hasattr(sent_at, "strftime") else str(sent_at)
        lines.append(f"• {fmt_copyable_user(int(r_uid), r_uname, r_fname)} | Saat: {html.escape(ts)}")

    delete_all_kb = with_back(
        [[InlineKeyboardButton(text="Fotoyu Herkesten Sil", callback_data=f"del_photo_all:{sub_id}")]],
        "menu:admin",
    )

    full_html = "\n".join(lines)
    if len(full_html) <= 1024:
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=full_html, parse_mode="HTML", reply_markup=delete_all_kb)
    else:
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=f"Fotograf No: #{sub_id}", parse_mode="HTML")
        await bot.send_message(chat_id=chat_id, text=full_html[:4000], parse_mode="HTML", reply_markup=delete_all_kb)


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
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="Onceki", callback_data=f"ban_page:{page - 1}"))
        if (page + 1) * 8 < total_cnt:
            nav.append(InlineKeyboardButton(text="Sonraki", callback_data=f"ban_page:{page + 1}"))
        if nav:
            btns.append(nav)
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
        await bot.send_message(
            chat_id=chat_id,
            text=f"{pool_title} ({role_title}) icin gosterilecek kayit bulunamadi.",
            reply_markup=with_back([], "apanel:gallery_hist"),
        )
        return

    await bot.send_message(
        chat_id=chat_id,
        text=f"<b>{pool_title} — {role_title} Gecmisi</b> ({len(logs)} kayit):",
        parse_mode="HTML",
    )
    for item in logs:
        (
            log_id,
            src_sub_id,
            req_uid,
            req_uname,
            req_fname,
            exec_uid,
            exec_uname,
            exec_fname,
            deliv_type,
            deliv_file_id,
            deliv_cap,
            created_at,
        ) = item
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        yaptiran_html = fmt_copyable_user(int(req_uid), req_uname, req_fname)
        yapan_html = fmt_copyable_user(int(exec_uid), exec_uname, exec_fname)
        if role_mode == "yapan":
            primary_line = f"Yapan: {yapan_html}"
            secondary_line = f"Yaptiran: {yaptiran_html}"
        else:
            primary_line = f"Yaptiran: {yaptiran_html}"
            secondary_line = f"Yapan: {yapan_html}"

        if deliv_type == "comment_text" or not deliv_file_id:
            body_html = (
                f"<b>[{pool_title} / {role_title}] Kayit #{log_id}</b> (Kaynak #{src_sub_id or '-'})\n"
                f"{primary_line}\n"
                f"{secondary_line}\n"
                f"Tarih: {html.escape(ts)}\n"
                f"Yorum: {html.escape(deliv_cap or '-')}"
            )
            await bot.send_message(chat_id=chat_id, text=body_html[:4000], parse_mode="HTML")
        else:
            cap_html = (
                f"<b>[{pool_title} / {role_title}] Kayit #{log_id}</b> (Kaynak #{src_sub_id or '-'})\n"
                f"{primary_line}\n"
                f"{secondary_line}\n"
                f"Tarih: {html.escape(ts)}"
                + (f"\nNot: {html.escape(deliv_cap)}" if deliv_cap else "")
            )
            await _send_media_by_type(
                bot=bot,
                chat_id=chat_id,
                media_type=deliv_type,
                file_id=deliv_file_id,
                caption=cap_html[:1024],
            )
        await asyncio.sleep(0.25)


async def _send_pool_history_items(bot: Bot, chat_id: int, hist_type: str, count: int) -> None:
    rows = await run_db(get_pool_photos, hist_type, count)
    if not rows:
        label_map = {
            "vip": "VIP havuzunda",
            "tribute": "Tribute medya havuzunda",
            "commentator": "Yorumcu havuzunda",
        }
        label = label_map.get(hist_type, "Havuzda")
        await bot.send_message(
            chat_id=chat_id,
            text=f"{label} gosterilecek kayit bulunamadi.",
            reply_markup=with_back([], "apanel:gallery_hist"),
        )
        return

    if hist_type == "vip":
        await bot.send_message(chat_id=chat_id, text=f"VIP Havuzu Gecmisi ({len(rows)} foto):")
        for sub_id, file_id, caption, status, o_uid, o_user, o_name, created_at in rows:
            ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            owner_html = fmt_copyable_user(int(o_uid), o_user, o_name) if o_uid else "-"
            cap_html = (
                f"<b>[VIP Havuzu] #{sub_id}</b> ({html.escape(str(status))})\n"
                f"Ekleyen: {owner_html}\n"
                f"Tarih: {html.escape(ts)}"
                + (f"\nNot: {html.escape(caption)}" if caption else "")
            )
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML")
            await asyncio.sleep(0.25)
    elif hist_type == "tribute":
        await bot.send_message(chat_id=chat_id, text=f"Tribute Medya Havuzu ({len(rows)} foto):")
        for sub_id, file_id, caption, status, o_uid, o_user, o_name, created_at in rows:
            ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            yaptiran_html = fmt_copyable_user(int(o_uid), o_user, o_name) if o_uid else "-"
            cap_html = (
                f"<b>[Tribute Havuzu] #{sub_id}</b> ({html.escape(str(status))})\n"
                f"Yaptiran: {yaptiran_html}\n"
                f"Tarih: {html.escape(ts)}"
                + (f"\nNot: {html.escape(caption)}" if caption else "")
            )
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML")
            await asyncio.sleep(0.25)
    else:
        await bot.send_message(chat_id=chat_id, text=f"Yorumcu Havuzu ({len(rows)} foto):")
        for sub_id, file_id, caption, status, o_uid, o_user, o_name, comments_summary in rows:
            yaptiran_html = fmt_copyable_user(int(o_uid), o_user, o_name) if o_uid else "-"
            cap_html = (
                f"<b>[Yorumcu] #{sub_id}</b> ({html.escape(str(status))})\n"
                f"Yaptiran: {yaptiran_html}\n"
                f"Yorumlar: {html.escape(str(comments_summary))}"
                + (f"\nNot: {html.escape(caption)}" if caption else "")
            )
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
        await bot.send_message(chat_id=chat_id, text=f"Havuza Eklenenler ({len(rows)} resim):")
        for sub_id, file_id, caption, status, is_vip, o_uid, o_user, o_name, created_at in rows:
            ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            owner_html = fmt_copyable_user(int(o_uid), o_user, o_name) if o_uid else "-"
            cap_html = (
                f"<b>[Havuza Eklenen] #{sub_id}</b> ({html.escape(str(status))}" + (" / VIP" if is_vip else "") + ")\n"
                f"Ekleyen: {owner_html}\n"
                f"Tarih: {html.escape(ts)}"
                + (f"\nNot: {html.escape(caption)}" if caption else "")
            )
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML")
            await asyncio.sleep(0.25)
    else:
        rows = await run_db(get_removed_pool_photos, count)
        if not rows:
            await bot.send_message(
                chat_id=chat_id,
                text="Havuzdan cikip kullaniciya giden onayli medya bulunamadi.",
                reply_markup=with_back([], "apanel:gallery_hist"),
            )
            return
        await bot.send_message(chat_id=chat_id, text=f"Havuzdan Cikanlar ({len(rows)} gonderim):")
        for sub_id, m_type, file_id, caption, _, is_vip, rec_uid, rec_user, rec_name, sent_time, log_id in rows:
            ts = sent_time.strftime("%d.%m.%Y %H:%M") if hasattr(sent_time, "strftime") else str(sent_time)
            user_html = fmt_copyable_user(int(rec_uid), rec_user, rec_name) if rec_uid else "-"
            cap_html = (
                f"<b>[Havuzdan Cikan] Medya #{sub_id}</b> (Kayit #{log_id} / {html.escape(str(m_type))}"
                + (" / VIP" if is_vip else "")
                + f")\nAlan Kullanici: {user_html}\nTarih: {html.escape(ts)}"
                + (f"\nNot: {html.escape(caption)}" if caption else "")
            )
            await _send_media_by_type(
                bot=bot,
                chat_id=chat_id,
                media_type=m_type,
                file_id=file_id,
                caption=cap_html[:1024],
            )
            await asyncio.sleep(0.25)


async def _send_gift_batch_6(bot: Bot, chat_id: int) -> None:
    photos = await run_db(get_gift_batch_head_and_tail, 3)
    if not photos:
        await bot.send_message(chat_id=chat_id, text="Hediye edilecek onayli foto kalmadi.", reply_markup=with_back([], "menu:admin"))
        return
    last_id: int | None = None
    for sub_id, file_id, caption, taraf in photos:
        last_id = sub_id
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"#{sub_id} Tum Uyeleri Hediye Et", callback_data=f"giftnow:{sub_id}")]])
        cap_html = f"<b>Hediye Adayi #{sub_id}</b> ({html.escape(taraf)})\nNot: {html.escape(caption or '-')}"
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap_html[:1024], parse_mode="HTML", reply_markup=kb)
        await run_db(record_gifted_submission, sub_id)
        await asyncio.sleep(0.25)
    if last_id is not None:
        await bot.send_message(
            chat_id=chat_id,
            text=f"#{last_id} icin mesaj yazmak ister misin?",
            reply_markup=with_back(
                [[
                    InlineKeyboardButton(text="Mesaj Yaz", callback_data=f"giftask:write:{last_id}"),
                    InlineKeyboardButton(text="Hemen Gonder", callback_data=f"giftask:skip:{last_id}"),
                ]],
                "menu:admin",
            ),
        )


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
            sent_msg = await bot.send_photo(
                chat_id=uid,
                photo=file_id,
                caption=cap_html,
                parse_mode="HTML",
                protect_content=True,
            )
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
    await bot.send_message(
        chat_id=chat_id,
        text=f"{lbl} icin tek mesajlik sohbet ekranini actim. Yazdigin mesaj gidince ekran kapanir.",
        parse_mode="HTML",
        reply_markup=with_back([], "menu:admin"),
    )


async def _send_random_dist_menu(bot: Bot, chat_id: int, edit_msg: Message | None = None) -> None:
    is_running, interval_min, target_cnt = await run_db(get_random_dist_state)
    durum = "CALISIYOR" if is_running else "DURDURULDU"
    txt = (
        "<b>Random Dagitim Paneli</b>\n"
        f"• Durum: <b>{durum}</b>\n"
        f"• Aralik: Her <b>{interval_min}</b> dakikada bir\n"
        f"• Kisi Sayisi: <b>{target_cnt}</b> kisi"
    )
    kb = build_random_dist_keyboard(is_running)
    if edit_msg:
        await edit_msg.edit_text(txt, parse_mode="HTML", reply_markup=kb)
    else:
        await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)


async def _build_stats_html() -> str:
    s = await run_db(get_bot_stats)
    goal = await run_db(get_gallery_goal)
    return (
        "<b>Bot Istatistikleri</b>\n"
        f"• Kullanici: {s['total_users']} (Yasakli: {s['banned_users']}, VIP: {s['vip_users']})\n"
        f"• Toplam puan: {fmt_pts(s['total_points'])} | Toplam bakiye: {s['total_cash_try']:.2f} TL\n"
        f"• Standart onayli: {s['approved_photos']} foto, {s['approved_videos']} video | VIP foto: {s['vip_photos']} | Tribute: {s['tribute_photos']} | Yorumcu: {s['commentator_photos']}\n"
        f"• Bekleyen: {s['pending_subs']} | Bekleyen VIP: {s['pending_vip_subs']} | Bekleyen Basvuru: {s['pending_applications']} | Cekim: {s['pending_withdrawals']} | Azdirici: {s['pending_arouse']} | Acik Gorev: {s['open_quests']}\n"
        f"• Bekleyen silme: {s['pending_deletes']} | Acik destek: {s['open_tickets']}\n"
        f"• Anketler: Açık {s['open_polls']} | Onay Bekleyen Foto {s['poll_pending_review']} | Kota {s['poll_photos_waiting']}/{POLL_PHOTO_BATCH_SIZE}\n"
        f"• Galeri hedefi: {s['approved_photos'] + s['vip_photos']}/{goal}"
    )


async def _send_pending_vip_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_vip_submissions, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Onay bekleyen VIP medya bulunmuyor.", reply_markup=with_back([], "menu:admin"))
        return
    for sub_id, uid, uname, fname, m_type, file_id, caption, f_unique_id in rows:
        dup = await run_db(find_existing_media_duplicate, file_id, f_unique_id)
        dup_warn = _format_duplicate_warning_html(dup)
        info = (
            f"<b>Bekleyen VIP Medya #{sub_id}</b> [{m_type}]\n"
            f"Gonderen: {fmt_copyable_user(int(uid), uname, fname)}\n"
            f"Not: {html.escape(caption or '-')}\n"
            f"1-5 arasi puan vererek VIP havuza al veya Reddet ile normal onaya aktar."
            f"{dup_warn}"
        )
        kb = build_vip_moderation_keyboard(int(sub_id), int(uid))
        await _send_media_by_type(bot, chat_id, m_type, file_id, info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_pending_arouse_to_admin(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_arouse_submissions, 20)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen azdirici oyun medyasi yok.", reply_markup=with_back([], "menu:admin"))
        return
    for game_sub_id, uid, uname, fname, m_type, file_id, caption, created_at in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        info = f"<b>Azdirici #{game_sub_id}</b> ({m_type})\nGonderen: {fmt_copyable_user(int(uid), uname, fname)}\nTarih: {html.escape(ts)}\nNot: {html.escape(caption or '-')}"
        kb = build_arouse_verdict_keyboard(int(game_sub_id))
        await _send_media_by_type(bot, chat_id, m_type, file_id, info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_pending_media_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_media_for_admin, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Onay bekleyen icerik yok.", reply_markup=with_back([], "menu:admin"))
        return
    for sub_id, uid, username, full_name, media_type, file_id, caption, is_trib, is_comm, f_unique_id in rows:
        tags = (" [TRIBUTE]" if is_trib else "") + (" [YORUMCU]" if is_comm else "")
        dup = await run_db(find_existing_media_duplicate, file_id, f_unique_id)
        dup_warn = _format_duplicate_warning_html(dup)
        info = (
            f"<b>Bekleyen #{sub_id}</b> [{media_type}]{tags}\n"
            f"Gonderen: {fmt_copyable_user(int(uid), username, full_name)}\n"
            f"Not: {html.escape(caption or '-')}"
            f"{dup_warn}"
        )
        kb = build_moderation_keyboard(int(sub_id), media_type, owner_user_id=int(uid))
        await _send_media_by_type(bot, chat_id, media_type, file_id, info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_pending_delete_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_delete_photos, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen silme talebi yok.", reply_markup=with_back([], "menu:admin"))
        return
    for req_id, sub_id, req_uid, req_user, req_name, reason, file_id, caption, sub_status in rows:
        info = (
            f"<b>Silme Talebi #{req_id}</b> | Gonderi #{sub_id} ({html.escape(str(sub_status))})\n"
            f"Talep Eden: {fmt_copyable_user(int(req_uid), req_user, req_name)}\n"
            f"Sebep: {html.escape(reason)}\nNot: {html.escape(caption or '-')}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(text="Silmeyi Onayla", callback_data=f"delapprove:{req_id}"),
                InlineKeyboardButton(text="Reddet", callback_data=f"delreject:{req_id}"),
            ]]
        )
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=info[:1024], parse_mode="HTML", reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_user_submissions_visual(bot: Bot, chat_id: int, user_id: int) -> None:
    rows = await run_db(get_user_submissions_detailed, user_id, 10)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Henuz gonderin yok.", reply_markup=with_back([], "menu:gallery"))
        return
    for sub_id, media_type, file_id, caption, status, is_vip, is_trib, is_comm in rows:
        pool_tag = (" [VIP]" if is_vip else "") + (" [TRIBUTE]" if is_trib else "") + (" [YORUMCU]" if is_comm else "")
        cap_html = f"<b>{media_type.upper()} #{sub_id}</b> | {html.escape(status)}{pool_tag}" + (f"\n{html.escape(caption)}" if caption else "")
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Silme Talebi", callback_data=f"delpick:{sub_id}")]])
        await _send_media_by_type(bot, chat_id, media_type, file_id, cap_html[:1024], reply_markup=kb)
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
        up_mode = draft["mode"]
        m_type = draft["media_type"]
        f_id = draft["file_id"]
        f_uid = draft.get("file_unique_id")
        cap = draft["caption"]
        dup = await run_db(find_existing_media_duplicate, f_id, f_uid)
        dup_warn = _format_duplicate_warning_html(dup)

        if up_mode == "vip":
            sub_id = await run_db(create_vip_pending_submission, uid, m_type, f_id, cap, f_uid)
            try:
                admin_cap = (
                    f"<b>Yeni VIP Medya #{sub_id}</b> [{m_type}]\n"
                    f"Gonderen: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                    f"Not: {html.escape(cap or '-')}"
                    f"{dup_warn}"
                )
                await _send_media_by_type(bot, ADMIN_ID, m_type, f_id, admin_cap[:1024], reply_markup=build_vip_moderation_keyboard(sub_id, uid))
            except Exception:
                pass
            await callback.answer("VIP onay sirasina alindi.", show_alert=True)
            await bot.send_message(chat_id=chat_id, text=f"VIP medyan #{sub_id} alindi ve VIP onay sirasina eklendi.", reply_markup=with_back([], "menu:send_media"))
            return
        is_trib_req = up_mode == "tribute"
        is_comm_req = up_mode == "commentator"
        sub_id = await run_db(
            create_submission,
            uid,
            m_type,
            f_id,
            cap,
            is_vip_pool=False,
            is_tribute_pool=is_trib_req,
            is_commentator_pool=is_comm_req,
            file_unique_id=f_uid,
        )
        try:
            pool_lbl = " [TRIBUTE HAVUZU]" if is_trib_req else (" [YORUMCU HAVUZU]" if is_comm_req else "")
            admin_cap = (
                f"<b>Yeni Gonderi #{sub_id}</b> [{m_type}]{pool_lbl}\n"
                f"Gonderen: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                f"Not: {html.escape(cap or '-')}"
                f"{dup_warn}"
            )
            await _send_media_by_type(bot, ADMIN_ID, m_type, f_id, admin_cap[:1024], reply_markup=build_moderation_keyboard(sub_id, m_type, owner_user_id=uid))
        except Exception:
            pass
        await callback.answer("Gonderildi.", show_alert=True)
        await bot.send_message(chat_id=chat_id, text=f"Gonderin #{sub_id} alindi ve onay sirasina eklendi.", reply_markup=with_back([], "menu:send_media"))
        return

    if data == "menu:polls":
        clear_pending_for_user(uid)
        stats = await run_db(get_bot_stats)
        quota_cnt = int(stats.get("poll_photos_waiting", 0))
        open_cnt = int(stats.get("open_polls", 0))
        await callback.answer()
        txt = (
            "<b>Anketler</b>\n"
            f"• Hazır / Açık Anket Sayısı: <b>{open_cnt}</b> (Her anket <b>{POLL_DURATION_HOURS} saat</b> sürer)\n"
            f"• Onaylı Anket Kotası: <b>{quota_cnt}/{POLL_PHOTO_BATCH_SIZE}</b> (Her <b>{POLL_PHOTO_BATCH_SIZE}</b> onaylı fotoğrafta 1 anket açılır)\n\n"
            "• <b>Ankete Katıl</b>: Hazır anketlere girip 2 resim arasından seçim yap.\n"
            "• <b>Fotoğraf Ekle</b>: Admin onayına gönderilmek üzere fotoğraf yükle."
        )
        rows = [
            [InlineKeyboardButton(text="Ankete Katıl", callback_data="poll:join_list")],
            [InlineKeyboardButton(text="Fotoğraf Ekle", callback_data="poll:add_photo")],
        ]
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back(rows, "menu:main"))
        return

    if data == "poll:join_list":
        clear_pending_for_user(uid)
        open_polls = await run_db(get_recent_polls_db, 12, True)
        await callback.answer()
        if not open_polls:
            txt = (
                "<b>Hazır Anketler</b>\n"
                "Şu an aktif/açık anket bulunmuyor. Yeni anket açıldığında buradan katılabilirsin."
            )
            rows = [[InlineKeyboardButton(text="Fotoğraf Ekle", callback_data="poll:add_photo")]]
        else:
            txt = "<b>Hazır Anketler</b>\nKatılmak istediğin anketi seç:"
            rows = [
                [InlineKeyboardButton(text=f"#{pid} {q_txt[:38]}", callback_data=f"poll_view:{pid}:join")]
                for pid, q_txt, _, _ in open_polls
            ]
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back(rows, "menu:polls"))
        return

    if data == "poll:add_photo":
        clear_pending_for_user(uid)
        pending_poll_photo_user.add(uid)
        stats = await run_db(get_bot_stats)
        quota_cnt = int(stats.get("poll_photos_waiting", 0))
        await callback.answer()
        txt = (
            "<b>Anket İçin Fotoğraf Ekle</b>\n"
            "Gönderdiğin fotoğraf önce admin onayına düşer.\n"
            "Adminin <b>Ankete Ekle</b> dedikleri kotayı doldurur; iptal edilenler kotaya girmez.\n"
            f"Her <b>{POLL_PHOTO_BATCH_SIZE}</b> onaylı fotoğrafta 1 anket açılır (Mevcut kota: <b>{quota_cnt}/{POLL_PHOTO_BATCH_SIZE}</b>)."
        )
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back([], "menu:polls"))
        return

    if data.startswith("poll_view:"):
        parts = data.split(":")
        raw_pid = parts[1] if len(parts) > 1 else ""
        src_mode = parts[2] if len(parts) > 2 else "join"
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        poll_id = int(raw_pid)
        summary = await run_db(get_poll_summary_db, poll_id)
        await callback.answer()
        if not summary:
            if msg:
                await msg.edit_text("Anket bulunamadi.", reply_markup=with_back([], "poll:join_list"))
            return
        q_txt, opts, counts, is_open, expires_at = summary
        txt = _format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at)
        back_target = "pmng:history" if src_mode == "hist" else "poll:join_list"
        kb = build_poll_keyboard(poll_id, opts, is_open, is_admin=is_admin_user(uid), back_cb=back_target)
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=kb)
        return

    if data.startswith("poll_open_pair:"):
        raw_pid = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        poll_id = int(raw_pid)
        summary = await run_db(get_poll_summary_db, poll_id)
        if not summary:
            await callback.answer("Anket bulunamadi.", show_alert=True)
            return
        _, _, _, is_open, _ = summary
        if not is_open:
            await callback.answer("Bu anket sona ermis.", show_alert=True)
            return

        await callback.answer()
        sent_ok = await _send_two_poll_photos_for_voting(bot, chat_id, poll_id)
        if not sent_ok:
            await bot.send_message(
                chat_id=chat_id,
                text="Bu ankette seçim için yeterli fotoğraf bulunmuyor.",
                reply_markup=with_back([], "poll:join_list"),
            )
        return

    if data.startswith("poll_cancel_view:"):
        parts = data.split(":")
        raw_pid = parts[1] if len(parts) > 1 else ""
        raw_ids = parts[2] if len(parts) > 2 else ""
        for part_id in raw_ids.split("_"):
            if part_id.isdigit():
                await safe_delete_by_id(bot, chat_id, int(part_id))
        await safe_delete_message(msg)
        await callback.answer("Geri donuldu.")
        back_cb = f"poll_view:{raw_pid}:join" if raw_pid.isdigit() else "poll:join_list"
        await bot.send_message(chat_id=chat_id, text="Anket menüsü:", reply_markup=with_back([], back_cb))
        return

    if data.startswith("poll_pick:"):
        parts = data.split(":")
        if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
            await callback.answer("Gecersiz oy.", show_alert=True)
            return
        poll_id = int(parts[1])
        opt_idx = int(parts[2])

        # Sohbetteki ilgili 2 resmi ve bilgi mesajını seçimin ardından sil
        if msg:
            current_mid = int(msg.message_id)
            for offset in range(-8, 9):
                await safe_delete_by_id(bot, chat_id, current_mid + offset)

        ok, status_msg = await run_db(cast_poll_vote_db, poll_id, uid, opt_idx)
        if not ok:
            await callback.answer(status_msg, show_alert=True)
            await bot.send_message(
                chat_id=chat_id,
                text=status_msg,
                reply_markup=with_back([], "poll:join_list"),
            )
            return

        await callback.answer("Seçimin kaydedildi ve resimler temizlendi!")
        await bot.send_message(
            chat_id=chat_id,
            text=f"Seçimin kaydedildi! Anket bittiğinde puanın ve sonuçların bildirilecek.",
            reply_markup=with_back([], "poll:join_list"),
        )
        return

    if data.startswith("poll_vote:"):
        parts = data.split(":")
        if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
            await callback.answer("Gecersiz oy.", show_alert=True)
            return
        poll_id = int(parts[1])
        opt_idx = int(parts[2])
        ok, status_msg = await run_db(cast_poll_vote_db, poll_id, uid, opt_idx)
        if not ok:
            await callback.answer(status_msg, show_alert=True)
            return
        summary = await run_db(get_poll_summary_db, poll_id)
        await callback.answer("Oyun kaydedildi!")
        if summary and msg:
            q_txt, opts, counts, is_open, expires_at = summary
            txt = _format_poll_text(poll_id, q_txt, opts, counts, is_open, expires_at)
            try:
                await msg.edit_text(
                    txt,
                    parse_mode="HTML",
                    reply_markup=build_poll_keyboard(poll_id, opts, is_open, is_admin=is_admin_user(uid), back_cb="poll:join_list"),
                )
            except Exception:
                pass
        return

    if data.startswith("poll_close:"):
        if not is_admin_user(uid):
            await callback.answer("Sadece admin anket kapatabilir.", show_alert=True)
            return
        raw_pid = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        poll_id = int(raw_pid)
        closed = await run_db(close_poll_db, poll_id)
        if not closed:
            await callback.answer("Anket bulunamadi.", show_alert=True)
            return
        await callback.answer("Anket kapatildi, 1. resim puanlama ekranina geciliyor.")
        await _send_winner_to_admin_for_scoring(bot, chat_id, poll_id)
        return

    if data.startswith("poll_del:"):
        if not is_admin_user(uid):
            await callback.answer("Sadece admin anket silebilir.", show_alert=True)
            return
        raw_pid = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket.", show_alert=True)
            return
        poll_id = int(raw_pid)
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM polls WHERE id = %s;", (poll_id,))
        await callback.answer("Anket silindi.", show_alert=True)
        if msg:
            await msg.edit_text(f"Anket #{poll_id} silindi.", reply_markup=with_back([], "apanel:poll_manage"))
        return

    if data == "apanel:poll_manage":
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        clear_pending_for_user(uid)
        stats = await run_db(get_bot_stats)
        await callback.answer()
        txt = (
            "<b>Anket Yönetim Paneli</b>\n"
            f"• Açık Anket: <b>{stats['open_polls']}</b>\n"
            f"• Onay Bekleyen Anket Fotoğrafı: <b>{stats['poll_pending_review']}</b>\n"
            f"• Mevcut Onaylı Kota: <b>{stats['poll_photos_waiting']}/{POLL_PHOTO_BATCH_SIZE}</b>"
        )
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=build_poll_manage_keyboard())
        return

    if data == "pmng:pending_photos":
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        await callback.answer()
        await _send_pending_poll_photos_batch(bot, chat_id)
        return

    if data.startswith("pphoto:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        raw_id = parts[2] if len(parts) > 2 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz kayit.", show_alert=True)
            return
        pending_id = int(raw_id)
        if action == "add":
            ok, status_msg, sub_uid, rem_quota, new_poll_id = await run_db(approve_poll_photo_and_maybe_open_poll, pending_id)
            if not ok:
                await callback.answer(status_msg, show_alert=True)
                return
            await callback.answer("Ankete eklendi.", show_alert=True)
            if msg:
                await msg.edit_caption(caption=f"✅ {html.escape(status_msg)}", parse_mode="HTML")
            if sub_uid:
                try:
                    await bot.send_message(chat_id=sub_uid, text=f"Anket için gönderdiğin fotoğraf onaylandı! ({status_msg})")
                except Exception:
                    pass
            if new_poll_id is not None:
                try:
                    await broadcast_text_to_all(
                        bot,
                        chat_id,
                        f"Yeni Anket #{new_poll_id} başladı! 'Anketler' -> 'Ankete Katıl' menüsünden 2 resim arasından seçim yapabilirsin.",
                    )
                except Exception:
                    pass
            return

        if action == "cancel":
            ok, sub_uid = await run_db(reject_poll_pending_photo, pending_id)
            if not ok:
                await callback.answer("Kayit bulunamadi veya zaten islenmis.", show_alert=True)
                return
            await callback.answer("İptal edildi.", show_alert=True)
            if msg:
                await msg.edit_caption(caption="❌ Anket fotoğrafı iptal edildi (kotaya eklenmedi).")
            if sub_uid:
                try:
                    await bot.send_message(chat_id=sub_uid, text="Anket için gönderdiğin fotoğraf admin tarafından iptal edildi.")
                except Exception:
                    pass
            return

    if data == "pmng:start_early":
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        ok, status_msg, new_poll_id = await run_db(start_poll_early_db, uid)
        if not ok:
            await callback.answer(status_msg, show_alert=True)
            return
        await callback.answer("Anket erken başlatıldı!", show_alert=True)
        if msg:
            await msg.edit_text(f"✅ {html.escape(status_msg)}", parse_mode="HTML", reply_markup=with_back([], "apanel:poll_manage"))
        if new_poll_id is not None:
            try:
                await broadcast_text_to_all(
                    bot,
                    chat_id,
                    f"Yeni Anket #{new_poll_id} başladı! 'Anketler' -> 'Ankete Katıl' menüsünden 2 resim arasından seçim yapabilirsin.",
                )
            except Exception:
                pass
        return

    if data == "pmng:history":
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_poll_history_lookup.add(uid)
        polls = await run_db(get_recent_polls_db, 12, False)
        await callback.answer()
        rows: list[list[InlineKeyboardButton]] = []
        for pid, q_txt, is_open, _ in polls:
            st = "AÇIK" if is_open else "BİTTİ"
            rows.append([InlineKeyboardButton(text=f"#{pid} [{st}] {q_txt[:34]}", callback_data=f"phist_show:{pid}")])
        rows.append([InlineKeyboardButton(text="Anket No Yaz", callback_data="phist_by_num")])
        txt = "<b>Anket Geçmişi</b>\nDetayını görmek için anket seç veya anket numarası yaz:"
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back(rows, "apanel:poll_manage"))
        return

    if data == "phist_by_num":
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_poll_history_lookup.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Geçmişini görmek istediğin <b>Anket Numarasını</b> yaz (örnek: <code>1</code>):",
            parse_mode="HTML",
            reply_markup=with_back([], "pmng:history"),
        )
        return

    if data.startswith("phist_show:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        raw_pid = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket no.", show_alert=True)
            return
        await callback.answer()
        await _send_poll_history_detail(bot, chat_id, int(raw_pid))
        return

    if data == "pmng:finish_menu":
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_poll_finish_lookup.add(uid)
        polls = await run_db(get_recent_polls_db, 12, False)
        await callback.answer()
        rows: list[list[InlineKeyboardButton]] = []
        for pid, q_txt, is_open, _ in polls:
            st = "AÇIK" if is_open else "BİTTİ"
            rows.append([InlineKeyboardButton(text=f"Bitir #{pid} [{st}] {q_txt[:30]}", callback_data=f"pfinish_pick:{pid}")])
        rows.append([InlineKeyboardButton(text="Anket No Yaz", callback_data="pfinish_by_num")])
        txt = "<b>Anket Bitir ve Puan Dağıt</b>\nBitirmek istediğin anketi seç veya numarasını yaz:"
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=with_back(rows, "apanel:poll_manage"))
        return

    if data == "pfinish_by_num":
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_poll_finish_lookup.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Bitirmek istediğin <b>Anket Numarasını</b> yaz (örnek: <code>1</code>):",
            parse_mode="HTML",
            reply_markup=with_back([], "pmng:finish_menu"),
        )
        return

    if data.startswith("pfinish_pick:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        raw_pid = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_pid.isdigit():
            await callback.answer("Gecersiz anket no.", show_alert=True)
            return
        await callback.answer()
        await _send_winner_to_admin_for_scoring(bot, chat_id, int(raw_pid))
        return

    if data == "menu:apply":
        clear_pending_for_user(uid)
        await callback.answer()
        txt = (
            "<b>Basvuru Menusu</b>\n"
            "• <b>Tribute Basvurusu:</b> Foto veya video gonderip basvurabilirsin.\n"
            "• <b>Yorumcu Basvurusu:</b> Fotograf ve yorum gonderip basvurabilirsin.\n"
            "• <b>VIP Basvurusu:</b> VIP uyelik basvurusu yapabilirsin.\n"
            "• <b>Moderatör Başvurusu:</b> Moderatör yetkisi icin basvurabilirsin."
        )
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=build_application_type_keyboard())
        return

    if data.startswith("apply_role:"):
        role_type = data.split(":", 1)[1]
        if role_type not in ROLE_CONFIG:
            await callback.answer("Gecersiz basvuru turu.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_role_application_mode[uid] = role_type
        role_lbl = _role_meta(role_type)["apply_label"]
        if role_type == "tribute":
            guide = "<b>Tribute Basvurusu</b>\nBasvuru icin bir <b>fotograf</b> veya <b>video</b> gonder (istege bagli aciklama ekleyebilirsin)."
        elif role_type == "commentator":
            guide = "<b>Yorumcu Basvurusu</b>\nBasvuru icin bir <b>fotograf</b> ve icinde yorumunu yazan bir <b>aciklama</b> gonder."
        else:
            guide = f"<b>{html.escape(role_lbl)}</b>\nBasvuru icin bir <b>fotograf</b> veya <b>video</b> ve basvuru notunu gonder."
        await callback.answer()
        if msg:
            await msg.edit_text(guide, parse_mode="HTML", reply_markup=with_back([], "menu:apply"))
        return

    if data.startswith("app_rev:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        raw_id = parts[2] if len(parts) > 2 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz basvuru.", show_alert=True)
            return
        app_id = int(raw_id)
        approve = action == "app"
        ok, target_uid, role_type = await run_db(resolve_role_application, app_id, approve)
        if not ok or target_uid is None:
            await callback.answer("Basvuru bulunamadi veya zaten islenmis.", show_alert=True)
            return
        role_lbl = _role_meta(role_type or "commentator")["label"]
        if approve:
            await callback.answer("Basvuru onaylandi ve yetki verildi.", show_alert=True)
            if msg:
                try:
                    await msg.edit_caption(caption=f"✅ Basvuru #{app_id} onaylandi ({role_lbl} yetkisi verildi).")
                except Exception:
                    pass
            try:
                await bot.send_message(
                    chat_id=target_uid,
                    text=f"Basvurun (#{app_id}) onaylandi! Sana <b>{html.escape(role_lbl)}</b> yetkisi tanimlandi.",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        else:
            await callback.answer("Basvuru reddedildi.", show_alert=True)
            if msg:
                try:
                    await msg.edit_caption(caption=f"❌ Basvuru #{app_id} reddedildi.")
                except Exception:
                    pass
            try:
                await bot.send_message(chat_id=target_uid, text=f"Basvurun (#{app_id}) reddedildi.")
            except Exception:
                pass
        return

    if data.startswith("app_dm:"):
        if not is_admin_user(uid):
            await callback.answer("Yetkin yok.", show_alert=True)
            return
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz basvuru.", show_alert=True)
            return
        app_row = await run_db(get_role_application_by_id, int(raw_id))
        if not app_row:
            await callback.answer("Basvuru bulunamadi.", show_alert=True)
            return
        await callback.answer()
        await _start_admin_dm_session(bot, chat_id, int(app_row[1]))
        return

    if data == "tribute:start":
        if not await run_db(has_role_access, uid, "tribute"):
            await callback.answer("Tribute Yap yetkin bulunmuyor.", show_alert=True)
            return
        clear_pending_for_user(uid)
        rerolls_left = await run_db(get_or_init_role_rerolls, uid, "tribute")
        await callback.answer()
        await _send_random_role_candidate(bot, chat_id, "tribute", rerolls_left=rerolls_left)
        return

    if data == "commentator:start":
        if not await run_db(has_role_access, uid, "commentator"):
            await callback.answer("Yorumcu Yap yetkin bulunmuyor.", show_alert=True)
            return
        clear_pending_for_user(uid)
        rerolls_left = await run_db(get_or_init_role_rerolls, uid, "commentator")
        await callback.answer()
        await _send_random_role_candidate(bot, chat_id, "commentator", rerolls_left=rerolls_left)
        return

    if data.startswith(("tribute:", "commentator:")):
        parts = data.split(":")
        role = parts[0]
        action = parts[1] if len(parts) > 1 else ""
        if not await run_db(has_role_access, uid, role):
            await callback.answer("Bu islem icin yetkin bulunmuyor.", show_alert=True)
            return
        meta = _role_meta(role)
        pool_label = meta["pool_label"]

        if action == "reroll":
            curr_sub_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
            ok, rem_rerolls = await run_db(consume_role_reroll, uid, role)
            if not ok:
                await callback.answer("Baska Sec hakkin bitti! Kabul Et ile devam et.", show_alert=True)
                return
            await callback.answer(f"Yeni {pool_label} adayi getiriliyor (Kalan hak: {rem_rerolls})")
            await safe_delete_message(msg)
            await _send_random_role_candidate(bot, chat_id, role, rerolls_left=rem_rerolls, exclude_sub_id=curr_sub_id)
            return

        if action == "accept":
            sub_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            src_item = await run_db(get_role_pool_source_by_id, role, sub_id) if sub_id > 0 else None
            if not src_item:
                src_item = await run_db(get_random_role_pool_media, role)
            if not src_item:
                await callback.answer(f"{pool_label} havuzunda aday bulunamadi.", show_alert=True)
                return
            actual_sub_id, req_uid, m_type, f_id, cap = src_item
            source_msg_id = int(msg.message_id) if msg else 0

            if role == "tribute":
                pending_tribute_delivery[uid] = (actual_sub_id, req_uid, source_msg_id)
                prompt_txt = (
                    f"<b>Tribute #{actual_sub_id} Kabul Edildi!</b>\n"
                    "Simdi hazirladigin <b>fotograf</b> veya <b>videoyu</b> bu sohbete gonder.\n"
                    "Gonderdikten sonra <b>Tributeyi Gonder</b> butonuna bas."
                )
            else:
                pending_commentator_delivery[uid] = (actual_sub_id, req_uid, source_msg_id)
                prompt_txt = (
                    f"<b>Yorumcu #{actual_sub_id} Kabul Edildi!</b>\n"
                    "Simdi bu aday icin <b>yorumunu</b> yazip gonder (istege bagli fotograf da ekleyebilirsin).\n"
                    "Gonderdikten sonra <b>Yorumu Gonder</b> butonuna bas."
                )

            await callback.answer("Aday kabul edildi.")
            try:
                if msg:
                    await msg.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            await bot.send_message(
                chat_id=chat_id,
                text=prompt_txt,
                parse_mode="HTML",
                reply_markup=build_role_choice_keyboard(
                    role=role,
                    sub_id=actual_sub_id,
                    rerolls_left=0,
                    accepted=True,
                    source_msg_id=source_msg_id,
                ),
            )
            return

        if action == "send_done":
            sub_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            source_msg_id = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            src_item = await run_db(get_role_pool_source_by_id, role, sub_id) if sub_id > 0 else None
            if not src_item:
                await callback.answer("Kaynak kayit bulunamadi.", show_alert=True)
                return
            _, req_uid, _, _, _ = src_item

            if role == "tribute":
                st = pending_tribute_delivery.get(uid)
                if not st or not isinstance(st, tuple) or len(st) < 4:
                    await callback.answer("Once tribute foto/videosunu gonder!", show_alert=True)
                    return
                _, _, _, payload = st
                deliv_type, deliv_file_id, deliv_cap = payload
                pending_tribute_delivery.pop(uid, None)
                log_id = await run_db(
                    record_role_delivery_log,
                    "tribute",
                    sub_id,
                    req_uid,
                    uid,
                    callback.from_user.username,
                    callback.from_user.full_name,
                    deliv_type,
                    deliv_file_id,
                    deliv_cap,
                )
                try:
                    req_cap = (
                        f"<b>Tribute Tamamlandi!</b> (Kayit #{log_id} / Kaynak #{sub_id})\n"
                        f"Yapan: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}"
                        + (f"\nNot: {html.escape(deliv_cap)}" if deliv_cap else "")
                    )
                    await _send_media_by_type(
                        bot=bot,
                        chat_id=req_uid,
                        media_type=deliv_type,
                        file_id=deliv_file_id,
                        caption=req_cap[:1024],
                        protect_content=True,
                    )
                except Exception:
                    pass
                try:
                    adm_cap = (
                        f"<b>[Tribute Log #{log_id}]</b> Kaynak #{sub_id}\n"
                        f"Yapan: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                        f"Yaptiran ID: {fmt_copyable_id(req_uid)}"
                        + (f"\nNot: {html.escape(deliv_cap)}" if deliv_cap else "")
                    )
                    await _send_media_by_type(bot=bot, chat_id=ADMIN_ID, media_type=deliv_type, file_id=deliv_file_id, caption=adm_cap[:1024])
                except Exception:
                    pass
            else:
                st = pending_commentator_delivery.get(uid)
                if not st or not isinstance(st, tuple) or len(st) < 4:
                    await callback.answer("Once yorumunu gonder!", show_alert=True)
                    return
                _, _, _, payload = st
                deliv_type, deliv_file_id, comment_txt = payload
                pending_commentator_delivery.pop(uid, None)
                await run_db(create_media_comment, sub_id, uid, comment_txt)
                log_id = await run_db(
                    record_role_delivery_log,
                    "commentator",
                    sub_id,
                    req_uid,
                    uid,
                    callback.from_user.username,
                    callback.from_user.full_name,
                    deliv_type,
                    deliv_file_id,
                    comment_txt,
                )
                try:
                    if deliv_file_id and deliv_type in ("photo", "video"):
                        req_cap = (
                            f"<b>Yorum Tamamlandi!</b> (Kayit #{log_id} / Kaynak #{sub_id})\n"
                            f"Yorumcu: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                            f"Yorum: {html.escape(comment_txt)}"
                        )
                        await _send_media_by_type(
                            bot=bot,
                            chat_id=req_uid,
                            media_type=deliv_type,
                            file_id=deliv_file_id,
                            caption=req_cap[:1024],
                            protect_content=True,
                        )
                    else:
                        await bot.send_message(
                            chat_id=req_uid,
                            text=(
                                f"<b>Yorum Tamamlandi!</b> (Kayit #{log_id} / Kaynak #{sub_id})\n"
                                f"Yorumcu: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                                f"Yorum: {html.escape(comment_txt)}"
                            ),
                            parse_mode="HTML",
                        )
                except Exception:
                    pass
                try:
                    adm_txt = (
                        f"<b>[Yorumcu Log #{log_id}]</b> Kaynak #{sub_id}\n"
                        f"Yorumcu: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                        f"Yaptiran ID: {fmt_copyable_id(req_uid)}\n"
                        f"Yorum: {html.escape(comment_txt)}"
                    )
                    if deliv_file_id and deliv_type in ("photo", "video"):
                        await _send_media_by_type(bot=bot, chat_id=ADMIN_ID, media_type=deliv_type, file_id=deliv_file_id, caption=adm_txt[:1024])
                    else:
                        await bot.send_message(chat_id=ADMIN_ID, text=adm_txt[:4000], parse_mode="HTML")
                except Exception:
                    pass

            new_rerolls = await run_db(grant_role_rerolls_after_completion, uid, role)
            await safe_delete_by_id(bot, chat_id, source_msg_id)
            await safe_delete_message(msg)
            await callback.answer("Gonderildi! Yeni 3 Baska Sec hakkin tanimlandi.", show_alert=True)
            await bot.send_message(
                chat_id=chat_id,
                text=f"Islemin tamamlandi ve ilgili kisiye iletildi. Yeni <b>{new_rerolls}</b> Baska Sec hakkin yenilendi.",
                parse_mode="HTML",
                reply_markup=with_back([], "menu:main"),
            )
            return

    if data == "menu:games":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Oyunlar Menusu\nBir oyun sec:", reply_markup=build_games_menu_keyboard())
        return

    if data == "menu:gallery":
        clear_pending_for_user(uid)
        pts = await run_db(get_user_points, uid)
        is_vip = await run_db(is_user_vip, uid)
        await callback.answer()
        if msg:
            await msg.edit_text(
                f"Galeri ve Nadir Menusu\nPuan: {fmt_pts(pts)} | VIP: {'Evet' if is_vip else 'Hayir'}\nBir secenek sec:",
                reply_markup=build_gallery_menu_keyboard(),
            )
        return

    if data == "menu:send_media":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text(
                "<b>Medya Gonder Menusu</b>\nNasil bir gonderim yapmak istiyorsun?",
                parse_mode="HTML",
                reply_markup=build_send_media_menu_keyboard(),
            )
        return

    if data.startswith("upload_mode:"):
        mode_key = data.split(":", 1)[1]
        if mode_key not in ("standard", "vip", "tribute", "commentator"):
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_user_upload_mode[uid] = mode_key
        await callback.answer()
        mode_texts = {
            "standard": (
                f"<b>Medya Gonder Puan Kazan</b>\n"
                f"Onaylanan fotograf: +{fmt_pts(PHOTO_REWARD_POINTS)} puan | video: +{fmt_pts(VIDEO_REWARD_POINTS)} puan.\n"
                "Fotograf veya videonu (istege bagli aciklama ile) gonder:"
            ),
            "vip": (
                "<b>VIP Medya Gonder</b>\n"
                "Gonderdigin icerik VIP onay sirasina alinir; admin 1-5 arasi puan vererek VIP havuzuna ekler.\n"
                "VIP fotograf veya videonu gonder:"
            ),
            "tribute": (
                "<b>Tribute Yaptir</b>\n"
                "Tribute yapilmasini istedigin fotografi veya videoyu gonder (istege bagli not ekleyebilirsin)."
            ),
            "commentator": (
                "<b>Yorumcu Yaptir</b>\n"
                "Yorum yapilmasini istedigin fotografi veya videoyu gonder (istege bagli not ekleyebilirsin)."
            ),
        }
        if msg:
            await msg.edit_text(mode_texts[mode_key], parse_mode="HTML", reply_markup=with_back([], "menu:send_media"))
        return

    if data == "menu:rewards":
        clear_pending_for_user(uid)
        pts = await run_db(get_user_points, uid)
        await callback.answer()
        if msg:
            await msg.edit_text(f"Gorevler ve Puan Menusu\nMevcut puan: {fmt_pts(pts)}", reply_markup=build_rewards_menu_keyboard())
        return

    if data == "menu:profile_sup":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Profil ve Destek Menusu\nBir secenek sec:", reply_markup=build_profile_support_keyboard())
        return

    if data == "menu:admin":
        if not is_admin_user(uid):
            await callback.answer("Bu panel sadece admin icindir.", show_alert=True)
            return
        clear_pending_for_user(uid)
        await callback.answer()
        stats_html = await _build_stats_html()
        if msg:
            await msg.edit_text(stats_html, parse_mode="HTML", reply_markup=build_admin_panel_keyboard())
        return

    if data == "gal:goal":
        s = await run_db(get_bot_stats)
        goal = await run_db(get_gallery_goal)
        current_total = s["approved_photos"] + s["vip_photos"]
        pct = min(100.0, round((current_total / goal) * 100, 1)) if goal > 0 else 0.0
        await callback.answer()
        if msg:
            await msg.edit_text(
                f"Galeri Hedefi: {current_total}/{goal} (%{pct})\nStandart Foto: {s['approved_photos']} | VIP Foto: {s['vip_photos']} | Video: {s['approved_videos']}",
                reply_markup=with_back([], "menu:gallery"),
            )
        return

    if data == "gal:mysubs":
        await callback.answer()
        await _send_user_submissions_visual(bot, chat_id, uid)
        return

    if data == "gal:myhist":
        await callback.answer()
        await _send_user_gallery_history(bot, chat_id, uid)
        return

    if data == "vip:rare_open":
        await callback.answer()
        await _deliver_rare_vip_photo(bot, chat_id, uid)
        return

    if data.startswith("pick_media:"):
        m_type = data.split(":", 1)[1]
        if m_type not in ("photo", "video"):
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        await callback.answer()
        ok, err_msg = await _deliver_standard_media(bot, uid, chat_id, m_type)
        if not ok:
            await bot.send_message(chat_id=chat_id, text=err_msg, reply_markup=with_back([], "menu:gallery"))
        return

    if data.startswith("mcomment:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz medya.", show_alert=True)
            return
        sub_id = int(raw_id)
        clear_pending_for_user(uid)
        pending_user_media_comment_sub[uid] = sub_id
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Medya #{sub_id} icin yorumunu yazip gonder:",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    if data.startswith("delpick:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz gonderi.", show_alert=True)
            return
        sub_id = int(raw_id)
        sub_row = await run_db(get_submission_for_user, sub_id, uid)
        if not sub_row:
            await callback.answer("Bu gonderi sana ait degil veya bulunamadi.", show_alert=True)
            return
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text=f"Gonderi #{sub_id} icin silme sebebi sec:", reply_markup=build_delete_reason_keyboard(sub_id))
        return

    if data.startswith("delreason:"):
        parts = data.split(":")
        if len(parts) < 3 or not parts[1].isdigit():
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        sub_id = int(parts[1])
        r_key = parts[2]
        sub_row = await run_db(get_submission_for_user, sub_id, uid)
        if not sub_row:
            await callback.answer("Gonderi bulunamadi.", show_alert=True)
            return
        if r_key == "custom":
            clear_pending_for_user(uid)
            pending_custom_delete_sub[uid] = sub_id
            await callback.answer()
            await bot.send_message(chat_id=chat_id, text=f"Gonderi #{sub_id} icin ozel silme sebebini yaz:", reply_markup=with_back([], "gal:mysubs"))
            return
        reason_text = DELETE_REASONS.get(r_key, "Kullanici talebi")
        req_id = await run_db(create_delete_request, sub_id, uid, reason_text)
        try:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"<b>Yeni Silme Talebi #{req_id}</b>\n"
                    f"Gonderi: #{sub_id}\n"
                    f"Talep Eden: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                    f"Sebep: {html.escape(reason_text)}"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
        await callback.answer("Silme talebi gonderildi.", show_alert=True)
        await bot.send_message(chat_id=chat_id, text=f"Silme talebin #{req_id} admin onayina gonderildi.", reply_markup=with_back([], "menu:gallery"))
        return

    if data.startswith("game:"):
        g_key = data.split(":", 1)[1]
        await callback.answer()
        if g_key == "box":
            await _run_mystery_box(bot, chat_id, uid, prev_msg=msg)
        elif g_key == "wheel":
            await _run_wheel_game(bot, chat_id, uid, prev_msg=msg)
        elif g_key == "highlow":
            await _start_highlow_game(bot, chat_id, uid, prev_msg=msg)
        elif g_key == "dice":
            await _run_dice_game(bot, chat_id, uid, prev_msg=msg)
        elif g_key == "reflex":
            await _start_reflex_game(bot, chat_id, uid, prev_msg=msg)
        elif g_key == "numpick":
            await _start_number_pick_flow(bot, chat_id, uid)
        elif g_key == "arouse":
            await _start_arouse_game_flow(bot, chat_id, uid)
        return

    if data.startswith("hl:"):
        choice = data.split(":", 1)[1]
        if choice in ("high", "low"):
            await _resolve_highlow_choice(callback, bot, choice)
        return

    if data == "reflex:hit":
        await _resolve_reflex_hit(callback, bot)
        return

    if data == "rew:quests":
        d_plays, w_plays, w_subs = await run_db(get_quest_stats, uid)
        custom_quests = await run_db(get_active_quests_for_user, uid)
        await callback.answer()
        lines = [
            "<b>Gorevler</b>",
            f"• Gunluk oyun: {d_plays}/3",
            f"• Haftalik oyun: {w_plays}/15",
            f"• Haftalik onayli gonderi: {w_subs}/5",
        ]
        q_rows: list[list[InlineKeyboardButton]] = []
        if custom_quests:
            lines.append("\n<b>Sana Atanan Ozel Gorevler:</b>")
            for q_id, q_title, q_pts in custom_quests:
                lines.append(f"• Gorev #{q_id}: {html.escape(q_title)} (+{fmt_pts(q_pts)} puan)")
                q_rows.append([InlineKeyboardButton(text=f"Gorev #{q_id} Tamamladim", callback_data=f"qdone:{q_id}")])
        if msg:
            await msg.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=with_back(q_rows, "menu:rewards"))
        return

    if data.startswith("qdone:"):
        raw_qid = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_qid.isdigit():
            await callback.answer("Gecersiz gorev.", show_alert=True)
            return
        qid = int(raw_qid)
        ok, q_title, q_pts = await run_db(mark_quest_pending_review, qid, uid)
        if not ok:
            await callback.answer("Gorev bulunamadi veya zaten gonderildi.", show_alert=True)
            return
        try:
            adm_kb = InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text=f"Onayla (+{fmt_pts(q_pts)}p)", callback_data=f"qrev:app:{qid}"),
                    InlineKeyboardButton(text="Reddet", callback_data=f"qrev:rej:{qid}"),
                ]]
            )
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"<b>Gorev Tamamlama Bildirimi #{qid}</b>\n"
                    f"Kullanici: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                    f"Gorev: {html.escape(q_title or '')} (+{fmt_pts(q_pts)} puan)"
                ),
                parse_mode="HTML",
                reply_markup=adm_kb,
            )
        except Exception:
            pass
        await callback.answer("Gorev tamamlama bildirimin admine gonderildi!", show_alert=True)
        if msg:
            await msg.edit_text(f"Gorev #{qid} tamamlama bildirimin admine iletildi.", reply_markup=with_back([], "rew:quests"))
        return

    if data == "rew:daily":
        _, _, status_text = await run_db(claim_daily_reward, uid)
        await callback.answer(status_text, show_alert=True)
        return

    if data == "rew:share":
        await callback.answer()
        if msg:
            await msg.edit_text(
                f"Grubu paylas ve {fmt_pts(SHARE_REWARD_POINTS)} puan kazan (24 saatte 1 kez):",
                reply_markup=build_share_keyboard(),
            )
        return

    if data == "claim_share":
        _, _, status_text = await run_db(claim_share_reward, uid)
        await callback.answer(status_text, show_alert=True)
        return

    if data == "rew:my_points":
        pts = await run_db(get_user_points, uid)
        summary = await run_db(get_user_summary, uid)
        cash_try = float(summary[11]) if summary else 0.0
        rnk, total_u = await run_db(get_user_rank, uid)
        rnk_str = f"#{rnk}/{total_u}" if rnk else "-"
        await callback.answer()
        if msg:
            await msg.edit_text(
                f"Puanin: {fmt_pts(pts)} | Bakiye: {cash_try:.2f} TL | Siralama: {rnk_str}\n"
                f"Kur: {fmt_pts(POINTS_PER_TRY)} puan = 1.00 TL (Min cekim: {MIN_WITHDRAW_TRY:.2f} TL)",
                reply_markup=with_back([], "menu:rewards"),
            )
        return

    if data == "rew:convert_cash":
        pts = await run_db(get_user_points, uid)
        if pts < POINTS_PER_TRY:
            await callback.answer(f"En az {fmt_pts(POINTS_PER_TRY)} puan gerekli. Mevcut: {fmt_pts(pts)}", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_points_convert.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Kac puan paraya cevirilsin? (Mevcut: {fmt_pts(pts)} puan | {fmt_pts(POINTS_PER_TRY)} puan = 1.00 TL)\nOrnek: <code>100</code>",
            parse_mode="HTML",
            reply_markup=with_back([], "menu:rewards"),
        )
        return

    if data == "rew:withdraw_cash":
        ok, status_msg, req_id = await run_db(create_withdrawal_request_from_balance, uid)
        if not ok:
            await callback.answer(status_msg, show_alert=True)
            return
        try:
            adm_kb = InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="Onayla", callback_data=f"wdraw:app:{req_id}"),
                    InlineKeyboardButton(text="Reddet", callback_data=f"wdraw:rej:{req_id}"),
                ]]
            )
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"<b>Yeni Bakiye Cekim Talebi #{req_id}</b>\n"
                    f"Kullanici: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                    f"Detay: {html.escape(status_msg)}"
                ),
                parse_mode="HTML",
                reply_markup=adm_kb,
            )
        except Exception:
            pass
        await callback.answer(status_msg, show_alert=True)
        if msg:
            await msg.edit_text(status_msg, reply_markup=with_back([], "menu:rewards"))
        return

    if data == "psup:profile":
        pts = await run_db(get_user_points, uid)
        summary = await run_db(get_user_summary, uid)
        cash_try = float(summary[11]) if summary else 0.0
        rnk, total_u = await run_db(get_user_rank, uid)
        pend, app_c, rej_c = await run_db(get_user_submission_counts, uid)
        is_vip = await run_db(is_user_vip, uid)
        streak = summary[5] if summary else 0
        can_trib = bool(summary[7]) if summary else False
        can_comm = bool(summary[8]) if summary else False
        await callback.answer()
        if msg:
            await msg.edit_text(
                f"<b>Profilim</b>\n"
                f"• Kullanici: {fmt_copyable_user(uid, callback.from_user.username, callback.from_user.full_name)}\n"
                f"• Puan: {fmt_pts(pts)} | Bakiye: {cash_try:.2f} TL | Siralama: #{rnk or '-'}/{total_u}\n"
                f"• VIP: {'Evet' if is_vip else 'Hayir'} | Seri: {streak} gun\n"
                f"• Yetkiler: Tribute={'Var' if can_trib else 'Yok'}, Yorumcu={'Var' if can_comm else 'Yok'}\n"
                f"• Gonderiler: {app_c} onayli, {pend} bekleyen, {rej_c} reddedilen",
                parse_mode="HTML",
                reply_markup=with_back([], "menu:profile_sup"),
            )
        return

    if data == "psup:rules":
        await callback.answer()
        if msg:
            await msg.edit_text(
                f"<b>Kurallar ve Puanlar</b>\n"
                f"• Onayli foto: +{fmt_pts(PHOTO_REWARD_POINTS)}p | Onayli video: +{fmt_pts(VIDEO_REWARD_POINTS)}p\n"
                f"• Foto alma: {fmt_pts(PHOTO_COST_POINTS)}p | Video alma: {fmt_pts(VIDEO_COST_POINTS)}p | Nadir foto alma: {fmt_pts(VIP_COST_POINTS)}p\n"
                f"• Gunluk odul: +{fmt_pts(DAILY_REWARD_POINTS)}p | Paylasim: +{fmt_pts(SHARE_REWARD_POINTS)}p\n"
                f"• Anketler: Her {POLL_PHOTO_BATCH_SIZE} onayli fotoda 1 anket acilir ({POLL_DURATION_HOURS} saat surer); katilima +{fmt_pts(POLL_PARTICIPATION_POINTS)}p + sevilme orani puan + 1. resme ekstra puan verilir.\n"
                f"• Bakiye donusumu: {fmt_pts(POINTS_PER_TRY)} puan = 1.00 TL (Min cekim: {MIN_WITHDRAW_TRY:.2f} TL)\n"
                f"• Kurallara aykiri icerik yasaktir.",
                parse_mode="HTML",
                reply_markup=with_back([], "menu:profile_sup"),
            )
        return

    if data == "psup:support":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Destek / Yorum\nBir kategori sec:", reply_markup=build_support_category_keyboard())
        return

    if data.startswith("supcat:"):
        cat_key = data.split(":", 1)[1]
        if cat_key not in SUPPORT_CATEGORIES:
            await callback.answer("Gecersiz kategori.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_support_category[uid] = cat_key
        await callback.answer()
        if msg:
            await msg.edit_text(f"{SUPPORT_CATEGORIES[cat_key]} icin mesajini yaz:", reply_markup=with_back([], "psup:support"))
        return

    if not is_admin_user(uid):
        await callback.answer("Bu islem yetki gerektirir.", show_alert=True)
        return

    if data in ("apanel:stats", "apanel:refresh"):
        await callback.answer("Guncellendi.")
        stats_html = await _build_stats_html()
        if msg:
            try:
                await msg.edit_text(stats_html, parse_mode="HTML", reply_markup=build_admin_panel_keyboard())
            except Exception:
                pass
        return

    if data == "apanel:pending_media":
        await callback.answer()
        await _send_pending_media_batch(bot, chat_id)
        return

    if data == "apanel:pending_vip":
        await callback.answer()
        await _send_pending_vip_batch(bot, chat_id)
        return

    if data == "apanel:pending_apps":
        await callback.answer()
        await _send_pending_applications_batch(bot, chat_id)
        return

    if data == "apanel:pending_del":
        await callback.answer()
        await _send_pending_delete_batch(bot, chat_id)
        return

    if data == "apanel:tickets":
        await callback.answer()
        await _send_open_support_tickets(bot, chat_id)
        return

    if data.startswith("tclose:"):
        raw_tid = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_tid.isdigit():
            await callback.answer("Gecersiz talep.", show_alert=True)
            return
        tid = int(raw_tid)
        ok, t_uid = await run_db(close_support_ticket, tid)
        if not ok:
            await callback.answer("Talep bulunamadi veya zaten kapali.", show_alert=True)
            return
        await callback.answer("Destek talebi kapatildi.", show_alert=True)
        if msg:
            try:
                await msg.edit_text(f"{msg.text}\n\n[KAPATILDI]", reply_markup=None)
            except Exception:
                pass
        if t_uid:
            try:
                await bot.send_message(chat_id=t_uid, text=f"Destek talebin #{tid} admin tarafindan kapatildi.")
            except Exception:
                pass
        return

    if data == "apanel:withdrawals":
        rows = await run_db(get_pending_withdrawals, 20)
        await callback.answer()
        if not rows:
            await bot.send_message(chat_id=chat_id, text="Bekleyen cekim talebi yok.", reply_markup=with_back([], "menu:admin"))
            return
        for req_id, w_uid, w_uname, w_fname, pts_spent, amt_try, created_at in rows:
            ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            txt = (
                f"<b>Cekim Talebi #{req_id}</b>\n"
                f"Kullanici: {fmt_copyable_user(int(w_uid), w_uname, w_fname)}\n"
                f"Tutar: <b>{float(amt_try):.2f} TL</b> ({fmt_pts(float(pts_spent))} puan)\n"
                f"Tarih: {html.escape(ts)}"
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="Onayla", callback_data=f"wdraw:app:{req_id}"),
                    InlineKeyboardButton(text="Reddet", callback_data=f"wdraw:rej:{req_id}"),
                ]]
            )
            await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)
            await asyncio.sleep(0.15)
        return

    if data.startswith("wdraw:"):
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        raw_id = parts[2] if len(parts) > 2 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz talep.", show_alert=True)
            return
        req_id = int(raw_id)
        approve = action == "app"
        ok, t_uid, amt = await run_db(resolve_withdrawal_request, req_id, approve)
        if not ok or t_uid is None:
            await callback.answer("Talep bulunamadi veya zaten islenmis.", show_alert=True)
            return
        if approve:
            await callback.answer("Cekim talebi onaylandi.", show_alert=True)
            if msg:
                try:
                    await msg.edit_text(f"✅ Cekim talebi #{req_id} ({amt:.2f} TL) onaylandi.")
                except Exception:
                    pass
            try:
                await bot.send_message(chat_id=t_uid, text=f"Cekim talebin #{req_id} ({amt:.2f} TL) onaylandi!")
            except Exception:
                pass
        else:
            await callback.answer("Cekim talebi reddedildi, bakiye iade edildi.", show_alert=True)
            if msg:
                try:
                    await msg.edit_text(f"❌ Cekim talebi #{req_id} reddedildi ({amt:.2f} TL iade edildi).")
                except Exception:
                    pass
            try:
                await bot.send_message(chat_id=t_uid, text=f"Cekim talebin #{req_id} reddedildi ve {amt:.2f} TL bakiyene iade edildi.")
            except Exception:
                pass
        return

    if data == "apanel:arouse_list":
        await callback.answer()
        await _send_pending_arouse_to_admin(bot, chat_id)
        return

    if data == "apanel:users":
        recent = await run_db(get_recent_users, 8)
        await callback.answer()
        if msg:
            await msg.edit_text("Kullanici ve VIP Yonetimi\nBir kullanici sec veya ara:", reply_markup=build_recent_users_keyboard(recent))
        return

    if data == "apanel:user_info":
        clear_pending_for_user(uid)
        pending_admin_user_info_lookup.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Bilgisini sorgulamak istedigin kisinin <b>Kullanici ID</b>'sini veya <b>@kullaniciadi</b>'ni yaz:",
            parse_mode="HTML",
            reply_markup=with_back([], "menu:admin"),
        )
        return

    if data == "uact_lookup":
        clear_pending_for_user(uid)
        pending_admin_dm_lookup.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Islem yapmak istedigin kullanicinin <b>ID</b>'sini veya <b>@kullaniciadi</b>'ni yaz:",
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:users"),
        )
        return

    if data.startswith("uact:"):
        raw_t = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_t.lstrip("-").isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        t_uid = int(raw_t)
        summary = await run_db(get_user_summary, t_uid)
        if not summary:
            await callback.answer("Kullanici kaydi bulunamadi.", show_alert=True)
            return
        await callback.answer()
        txt = _format_user_manage_text(summary)
        kb = build_user_manage_keyboard(t_uid, summary[4], summary[6], summary[7], summary[8])
        if msg:
            await msg.edit_text(txt, parse_mode="HTML", reply_markup=kb)
        return

    if data.startswith("umg:"):
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        raw_t = parts[2] if len(parts) > 2 else ""
        if not raw_t.lstrip("-").isdigit():
            await callback.answer("Gecersiz kullanici.", show_alert=True)
            return
        t_uid = int(raw_t)
        if act == "dm":
            await callback.answer()
            await _start_admin_dm_session(bot, chat_id, t_uid)
            return
        if act in ("ban", "unban"):
            do_ban = act == "ban"
            await run_db(set_user_ban, t_uid, do_ban)
            await callback.answer("Yasaklandi." if do_ban else "Yasak kaldirildi.", show_alert=True)
        elif act in ("vip", "unvip"):
            make_vip = act == "vip"
            await run_db(set_user_vip, t_uid, make_vip)
            await callback.answer("VIP yapildi." if make_vip else "VIP cikarildi.", show_alert=True)
            try:
                await bot.send_message(
                    chat_id=t_uid,
                    text="Tebrikler! Admin tarafindan VIP uye yapildin. Nadir butonunu kullanabilirsin." if make_vip else "VIP uyeligin sonlandirildi.",
                )
            except Exception:
                pass
        elif act in ("trib_on", "trib_off"):
            en = act == "trib_on"
            await run_db(set_user_role_flag, t_uid, "tribute", en)
            await callback.answer("Tribute yetkisi verildi." if en else "Tribute yetkisi alindi.", show_alert=True)
            try:
                await bot.send_message(chat_id=t_uid, text="Sana Tribute Yap yetkisi verildi!" if en else "Tribute Yap yetkin kaldirildi.")
            except Exception:
                pass
        elif act in ("comm_on", "comm_off"):
            en = act == "comm_on"
            await run_db(set_user_role_flag, t_uid, "commentator", en)
            await callback.answer("Yorumcu yetkisi verildi." if en else "Yorumcu yetkisi alindi.", show_alert=True)
            try:
                await bot.send_message(chat_id=t_uid, text="Sana Yorumcu Yap yetkisi verildi!" if en else "Yorumcu Yap yetkin kaldirildi.")
            except Exception:
                pass
        elif act in ("padd", "psub") and len(parts) > 3:
            amt = _parse_float(parts[3]) or 1.0
            delta = amt if act == "padd" else -amt
            await run_db(adjust_user_points, t_uid, delta)
            await callback.answer("Puan guncellendi.", show_alert=True)

        summary = await run_db(get_user_summary, t_uid)
        if summary and msg:
            try:
                await msg.edit_text(
                    _format_user_manage_text(summary),
                    parse_mode="HTML",
                    reply_markup=build_user_manage_keyboard(t_uid, summary[4], summary[6], summary[7], summary[8]),
                )
            except Exception:
                pass
        return

    if data == "apanel:quest_menu":
        recent = await run_db(get_recent_users, 8)
        await callback.answer()
        if msg:
            await msg.edit_text("Gorev Ver\nGorev atamak istedigin kullaniciyi sec veya ara:", reply_markup=build_quest_target_keyboard(recent))
        return

    if data == "qpick_lookup":
        clear_pending_for_user(uid)
        pending_quest_target_lookup.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Gorev verilecek kullanicinin <b>ID</b>'sini veya <b>@kullaniciadi</b>'ni yaz:",
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:quest_menu"),
        )
        return

    if data.startswith("qpick_uid:"):
        raw_t = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_t.lstrip("-").isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        t_uid = int(raw_t)
        await callback.answer()
        if msg:
            await msg.edit_text(f"Kullanici <code>{t_uid}</code> icin gorev odul puanini sec:", parse_mode="HTML", reply_markup=build_quest_points_keyboard(t_uid))
        return

    if data.startswith("qpts:"):
        parts = data.split(":")
        if len(parts) < 3 or not parts[1].lstrip("-").isdigit():
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        t_uid = int(parts[1])
        pts_val = _parse_float(parts[2])
        if pts_val is None or pts_val <= 0:
            await callback.answer("Gecersiz puan.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_quest_draft[uid] = {"target_uid": t_uid, "points": pts_val}
        pending_quest_title.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Kullanici <code>{t_uid}</code> icin <b>+{fmt_pts(pts_val)} puan</b> odullu gorev metnini yaz:",
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:quest_menu"),
        )
        return

    if data.startswith("qpts_custom:"):
        raw_t = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_t.lstrip("-").isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        t_uid = int(raw_t)
        clear_pending_for_user(uid)
        pending_quest_draft[uid] = {"target_uid": t_uid}
        pending_quest_custom_pts.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Kullanici <code>{t_uid}</code> icin verilecek gorev puanini yaz (ornek: <code>3</code> veya <code>1.5</code>):",
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:quest_menu"),
        )
        return

    if data.startswith("qrev:"):
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        raw_q = parts[2] if len(parts) > 2 else ""
        if not raw_q.isdigit():
            await callback.answer("Gecersiz gorev.", show_alert=True)
            return
        qid = int(raw_q)
        approved = act == "app"
        ok, q_uid, q_title, q_pts = await run_db(resolve_user_quest, qid, approved)
        if not ok or q_uid is None:
            await callback.answer("Gorev bulunamadi veya zaten sonuclanmis.", show_alert=True)
            return
        if approved:
            await callback.answer("Gorev onaylandi ve puan eklendi.", show_alert=True)
            if msg:
                try:
                    await msg.edit_text(f"{msg.text}\n\n[ONAYLANDI: +{fmt_pts(q_pts)}p]")
                except Exception:
                    pass
            try:
                await bot.send_message(chat_id=q_uid, text=f"Gorevin #{qid} ({q_title}) onaylandi! +{fmt_pts(q_pts)} puan kazandin.")
            except Exception:
                pass
        else:
            await callback.answer("Gorev reddedildi ve aktif birakildi.", show_alert=True)
            if msg:
                try:
                    await msg.edit_text(f"{msg.text}\n\n[REDDEDILDI - AKTIF]")
                except Exception:
                    pass
            try:
                await bot.send_message(chat_id=q_uid, text=f"Gorevin #{qid} ({q_title}) henuz tamamlanmamis sayildi, tekrar deneyebilirsin.")
            except Exception:
                pass
        return

    if data == "apanel:banned_list":
        await callback.answer()
        await _send_banned_users_screen(bot, chat_id, page=0, edit_msg=msg)
        return

    if data.startswith("ban_page:"):
        raw_p = data.split(":")[1] if len(data.split(":")) > 1 else "0"
        pg = int(raw_p) if raw_p.isdigit() else 0
        await callback.answer()
        await _send_banned_users_screen(bot, chat_id, page=pg, edit_msg=msg)
        return

    if data.startswith("unban_user:"):
        parts = data.split(":")
        if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        t_uid = int(parts[1])
        pg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        await run_db(set_user_ban, t_uid, False)
        await callback.answer("Yasak kaldirildi.")
        await _send_banned_users_screen(bot, chat_id, page=pg, edit_msg=msg)
        return

    if data == "apanel:gallery_hist":
        await callback.answer()
        if msg:
            await msg.edit_text("Galeri Gecmisi\nHangi kayitlari gormek istersin?", reply_markup=build_gallery_history_menu_keyboard())
        return

    if data.startswith("gal_hist:"):
        h_type = data.split(":", 1)[1]
        if h_type not in ("added", "removed", "vip", "tribute", "commentator"):
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_gallery_hist_type[uid] = h_type
        await callback.answer()
        if h_type in ("tribute", "commentator"):
            pool_lbl = "Tribute Havuzu" if h_type == "tribute" else "Yorumcu Havuzu"
            if msg:
                await msg.edit_text(
                    f"<b>{pool_lbl} Gecmisi</b>\n<b>Yapan</b> icin mi yoksa <b>Yaptiran</b> icin mi bakmak istersin?",
                    parse_mode="HTML",
                    reply_markup=build_pool_history_role_keyboard(h_type),
                )
            return
        pending_gallery_hist_count_admin.add(uid)
        label_map = {
            "added": "Havuza Eklenenler",
            "removed": "Havuzdan Cikanlar",
            "vip": "VIP Havuzu",
            "tribute": "Tribute Havuzu",
            "commentator": "Yorumcu Havuzu",
        }
        await bot.send_message(
            chat_id=chat_id,
            text=f"{label_map[h_type]} icin kac adet kayit gosterilsin? (1-50 arasi sayi yaz, ornek: <code>10</code>)",
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:gallery_hist"),
        )
        return

    if data.startswith("pool_hist_role:"):
        parts = data.split(":")
        pool_type = parts[1] if len(parts) > 1 else ""
        role_mode = parts[2] if len(parts) > 2 else ""
        if pool_type not in ("tribute", "commentator") or role_mode not in ("yapan", "yaptiran"):
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        clear_pending_for_user(uid)
        pending_gallery_hist_type[uid] = pool_type
        pending_gallery_hist_sub_mode[uid] = role_mode
        pending_gallery_hist_count_admin.add(uid)
        pool_lbl = "Tribute Havuzu" if pool_type == "tribute" else "Yorumcu Havuzu"
        role_lbl = "Yapan" if role_mode == "yapan" else "Yaptiran"
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"<b>{pool_lbl} — {role_lbl}</b> icin kac adet kayit gosterilsin? (1-50 arasi sayi yaz, ornek: <code>10</code>)",
            parse_mode="HTML",
            reply_markup=with_back([], "apanel:gallery_hist"),
        )
        return

    if data == "apanel:photo_lookup":
        clear_pending_for_user(uid)
        pending_photo_lookup_admin.add(uid)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Gecmisini gormek istedigin <b>Fotograf Numarasini</b> yaz (ornek: <code>12</code>):",
            parse_mode="HTML",
            reply_markup=with_back([], "menu:admin"),
        )
        return

    if data.startswith("del_photo_all:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz foto no.", show_alert=True)
            return
        sub_id = int(raw_id)
        deleted_msgs = await run_db(purge_submission_everywhere, bot, sub_id)
        await callback.answer(f"Foto #{sub_id} tum havuz ve sohbetlerden silindi ({deleted_msgs} mesaj).", show_alert=True)
        if msg:
            try:
                await msg.edit_text(f"Foto #{sub_id} kalici olarak silindi ve sohbetlerden kaldirildi ({deleted_msgs} mesaj silindi).")
            except Exception:
                pass
        return

    if data == "apanel:random_dist":
        clear_pending_for_user(uid)
        await callback.answer()
        await _send_random_dist_menu(bot, chat_id, edit_msg=msg)
        return

    if data.startswith("rand_dist:"):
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
            await bot.send_message(chat_id=chat_id, text="Kac dakikada bir dagitim yapilsin? (1-1440 arasi sayi yaz, ornek: <code>15</code>)", parse_mode="HTML", reply_markup=with_back([], "apanel:random_dist"))
        elif act == "set_count":
            clear_pending_for_user(uid)
            pending_rand_count_admin.add(uid)
            await callback.answer()
            await bot.send_message(chat_id=chat_id, text="Her turda kac kisiye gonderilsin? (1-50 arasi sayi yaz, ornek: <code>5</code>)", parse_mode="HTML", reply_markup=with_back([], "apanel:random_dist"))
        return

    if data == "apanel:gift_menu":
        await callback.answer()
        await _send_gift_batch_6(bot, chat_id)
        return

    if data.startswith("giftnow:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz foto.", show_alert=True)
            return
        await callback.answer("Hediye gonderiliyor...")
        await gift_photo_to_all_users(bot, chat_id, int(raw_id))
        return

    if data.startswith("giftask:"):
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        raw_id = parts[2] if len(parts) > 2 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz foto.", show_alert=True)
            return
        sub_id = int(raw_id)
        if act == "skip":
            await callback.answer("Hediye gonderiliyor...")
            await gift_photo_to_all_users(bot, chat_id, sub_id)
        elif act == "write":
            clear_pending_for_user(uid)
            pending_admin_gift_note_sub[uid] = sub_id
            await callback.answer()
            await bot.send_message(chat_id=chat_id, text=f"Hediye #{sub_id} icin mesajini yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:goal_menu":
        clear_pending_for_user(uid)
        pending_admin_goal_set.add(uid)
        cur_goal = await run_db(get_gallery_goal)
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text=f"Mevcut hedef: {cur_goal}\nYeni hedef sayisini yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:sys_menu":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Duyuru Menusu\nBir secenek sec:", reply_markup=build_broadcast_menu_keyboard())
        return

    if data.startswith("bcast:"):
        b_key = data.split(":", 1)[1]
        if b_key in QUICK_ANNOUNCEMENTS:
            await callback.answer("Duyuru gonderiliyor...")
            await broadcast_text_to_all(bot, chat_id, QUICK_ANNOUNCEMENTS[b_key])
        elif b_key == "custom":
            clear_pending_for_user(uid)
            pending_admin_broadcast.add(uid)
            await callback.answer()
            await bot.send_message(chat_id=chat_id, text="Tum kullanicilara gonderilecek duyuru metnini yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:reset_ask":
        await callback.answer()
        if msg:
            await msg.edit_text("DIKKAT: Tum kullanicilarin puanlari ve serileri sifirlansin mi?", reply_markup=build_reset_confirm_keyboard())
        return

    if data == "apanel:reset_yes":
        cnt = await run_db(reset_all_points)
        await callback.answer("Puanlar sifirlandi.", show_alert=True)
        if msg:
            await msg.edit_text(f"{cnt} kullanicinin puani sifirlandi.", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:reset_no":
        await callback.answer("Iptal edildi.")
        if msg:
            await msg.edit_text("Sifirlama iptal edildi.", reply_markup=with_back([], "menu:admin"))
        return

    if data.startswith("who:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        info = await run_db(get_submission_owner_info, int(raw_id))
        if not info:
            await callback.answer("Gonderi bulunamadi.", show_alert=True)
            return
        s_id, o_uid, o_user, o_name, m_type, status, cap, _, created_at, is_vip = info
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=(
                f"<b>Gonderi #{s_id} Sahibi</b>\n"
                f"Kisi: {fmt_copyable_user(int(o_uid), o_user, o_name)}\n"
                f"Tur: {html.escape(str(m_type))} | Durum: {html.escape(str(status))} | VIP: {'Evet' if is_vip else 'Hayir'}\n"
                f"Tarih: {html.escape(ts)}\nNot: {html.escape(cap or '-')}"
            ),
            parse_mode="HTML",
        )
        return

    if data.startswith("banu:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.lstrip("-").isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        t_uid = int(raw_id)
        if is_admin_user(t_uid):
            await callback.answer("Admin yasaklanamaz.", show_alert=True)
            return
        await run_db(set_user_ban, t_uid, True)
        await callback.answer("Kullanici yasaklandi.", show_alert=True)
        return

    if data.startswith("vip_app:"):
        parts = data.split(":")
        if len(parts) < 3 or not parts[1].isdigit():
            await callback.answer("Gecersiz VIP islem.", show_alert=True)
            return
        sub_id = int(parts[1])
        pts_val = int(parts[2]) if parts[2].isdigit() else 1
        ok, target_uid, m_type, f_id, cap = await run_db(approve_vip_submission_with_score, sub_id, pts_val)
        if not ok or target_uid is None:
            await callback.answer("VIP gonderi bulunamadi veya zaten islenmis.", show_alert=True)
            return
        await publish_to_channel(bot, sub_id, m_type, f_id, cap)
        try:
            await bot.send_message(chat_id=target_uid, text=f"VIP medyan #{sub_id} onaylandi ve VIP havuzuna eklendi! +{pts_val} puan kazandin.")
        except Exception:
            pass
        await callback.answer(f"VIP onaylandi (+{pts_val}p).")
        if msg:
            try:
                await msg.edit_caption(caption=f"✅ VIP #{sub_id} onaylandi (+{pts_val}p, VIP havuzda).")
            except Exception:
                pass
        return

    if data.startswith("vip_rej:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz VIP islem.", show_alert=True)
            return
        sub_id = int(raw_id)
        ok, target_uid, m_type, f_id, cap = await run_db(reject_vip_to_normal_pending, sub_id)
        if not ok:
            await callback.answer("VIP gonderi bulunamadi veya zaten islenmis.", show_alert=True)
            return
        await callback.answer("VIP reddedildi, normal onay sirasina alindi.", show_alert=True)
        if msg:
            try:
                await msg.edit_caption(caption=f"↩️ VIP #{sub_id} VIP havuzundan reddedildi, normal onay sirasina alindi.")
            except Exception:
                pass
        if target_uid and m_type and f_id:
            try:
                await _send_media_by_type(
                    bot=bot,
                    chat_id=ADMIN_ID,
                    media_type=m_type,
                    file_id=f_id,
                    caption=f"<b>Normal Onay Sirasi #{sub_id}</b> (VIP'ten aktarildi)\nGonderen ID: {fmt_copyable_id(target_uid)}\nNot: {html.escape(cap or '-')}"[:1024],
                    reply_markup=build_moderation_keyboard(sub_id, m_type, owner_user_id=target_uid),
                )
            except Exception:
                pass
        return

    if data.startswith(("approve:", "approve_vip:", "approve_tribute:", "approve_commentator:")):
        parts = data.split(":")
        mode_tag = parts[0]
        if len(parts) < 2 or not parts[1].isdigit():
            await callback.answer("Gecersiz onay.", show_alert=True)
            return
        sub_id = int(parts[1])
        custom_pts = _parse_float(parts[2]) if len(parts) > 2 else None

        if mode_tag == "approve_tribute":
            rew = custom_pts if custom_pts is not None else TRIBUTE_REWARD_POINTS
            ok, target_uid = await run_db(approve_to_tribute_pool, sub_id, rew)
            if not ok or target_uid is None:
                await callback.answer("Gonderi bulunamadi veya zaten islenmis.", show_alert=True)
                return
            try:
                await bot.send_message(chat_id=target_uid, text=f"Tribute gonderin #{sub_id} onaylandi ve Tribute havuzuna alindi! +{fmt_pts(rew)} puan kazandin.")
            except Exception:
                pass
            await callback.answer("Tribute havuzuna alindi.")
            if msg:
                try:
                    await msg.edit_caption(caption=f"✅ #{sub_id} Tribute havuzuna alindi (+{fmt_pts(rew)}p).")
                except Exception:
                    pass
            return

        if mode_tag == "approve_commentator":
            rew = custom_pts if custom_pts is not None else COMMENTATOR_REWARD_POINTS
            ok, target_uid = await run_db(approve_to_commentator_pool, sub_id, rew)
            if not ok or target_uid is None:
                await callback.answer("Gonderi bulunamadi veya zaten islenmis.", show_alert=True)
                return
            try:
                await bot.send_message(chat_id=target_uid, text=f"Yorumcu gonderin #{sub_id} onaylandi ve Yorumcu havuzuna alindi! +{fmt_pts(rew)} puan kazandin.")
            except Exception:
                pass
            await callback.answer("Yorumcu havuzuna alindi.")
            if msg:
                try:
                    await msg.edit_caption(caption=f"✅ #{sub_id} Yorumcu havuzuna alindi (+{fmt_pts(rew)}p).")
                except Exception:
                    pass
            return

        is_vip_pool = mode_tag == "approve_vip"
        ok, target_uid, m_type, f_id, cap, reward = await run_db(
            approve_submission_and_get_media,
            sub_id,
            custom_pts,
            is_vip_pool,
        )
        if not ok or target_uid is None:
            await callback.answer("Gonderi bulunamadi veya zaten islenmis.", show_alert=True)
            return
        await publish_to_channel(bot, sub_id, m_type, f_id, cap)
        try:
            pool_txt = "VIP havuzuna" if is_vip_pool else "galeriye"
            await bot.send_message(chat_id=target_uid, text=f"Gonderin #{sub_id} onaylandi ve {pool_txt} eklendi! +{fmt_pts(reward)} puan kazandin.")
        except Exception:
            pass
        await callback.answer("Onaylandi.")
        if msg:
            try:
                await msg.edit_caption(caption=f"✅ #{sub_id} onaylandi (+{fmt_pts(reward)}p{' / VIP' if is_vip_pool else ''}).")
            except Exception:
                pass
        return

    if data.startswith("reject:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz red.", show_alert=True)
            return
        sub_id = int(raw_id)
        ok, target_uid = await run_db(reject_submission, sub_id)
        if not ok:
            await callback.answer("Gonderi bulunamadi veya zaten islenmis.", show_alert=True)
            return
        if target_uid:
            try:
                await bot.send_message(chat_id=target_uid, text=f"Gonderin #{sub_id} onaylanmadi.")
            except Exception:
                pass
        await callback.answer("Reddedildi.")
        if msg:
            try:
                await msg.edit_caption(caption=f"❌ #{sub_id} reddedildi.")
            except Exception:
                pass
        return

    if data.startswith("purge_sub:"):
        raw_id = data.split(":")[1] if len(data.split(":")) > 1 else ""
        if not raw_id.isdigit():
            await callback.answer("Gecersiz ID.", show_alert=True)
            return
        sub_id = int(raw_id)
        deleted_msgs = await run_db(purge_submission_everywhere, bot, sub_id)
        await callback.answer(f"Silindi ({deleted_msgs} mesaj).", show_alert=True)
        if msg:
            try:
                await msg.edit_caption(caption=f"🗑️ #{sub_id} havuzlardan ve sohbetlerden silindi ({deleted_msgs} mesaj).")
            except Exception:
                pass
        return

    if data.startswith(("delapprove:", "delreject:")):
        parts = data.split(":")
        act = parts[0]
        if len(parts) < 2 or not parts[1].isdigit():
            await callback.answer("Gecersiz talep.", show_alert=True)
            return
        req_id = int(parts[1])
        approve_del = act == "delapprove"
        ok, status_text, sub_id, requester_id = await run_db(resolve_delete_request, req_id, approve_del)
        if not ok:
            await callback.answer(status_text, show_alert=True)
            return
        if approve_del and sub_id is not None:
            deleted_msgs = await run_db(purge_submission_everywhere, bot, sub_id)
            status_text = f"{status_text} ({deleted_msgs} mesaj silindi)."
        if requester_id:
            try:
                await bot.send_message(chat_id=requester_id, text=status_text)
            except Exception:
                pass
        await callback.answer("Islem tamamlandi.")
        if msg:
            try:
                await msg.edit_caption(caption=f"{msg.caption or ''}\n\n[{status_text}]"[:1024])
            except Exception:
                pass
        return

    if data.startswith("averdict:"):
        parts = data.split(":")
        if len(parts) < 3 or not parts[1].isdigit():
            await callback.answer("Gecersiz secim.", show_alert=True)
            return
        game_sub_id = int(parts[1])
        verdict = parts[2]
        ok, target_uid, m_type, f_id = await run_db(claim_game_submission_verdict, game_sub_id, verdict)
        if not ok or target_uid is None:
            await callback.answer("Bu kayit zaten degerlendirilmis.", show_alert=True)
            return
        if verdict == "azdirici":
            await run_db(adjust_user_points, target_uid, 4.0)
            try:
                if f_id:
                    await _send_media_by_type(bot, target_uid, m_type, f_id, "Botu azdirdin! +1 medya ve +4 puan kazandin.", protect_content=True)
                else:
                    await bot.send_message(chat_id=target_uid, text="Botu azdirdin! +4 puan kazandin.")
            except Exception:
                pass
            await callback.answer("Azdirici secildi (+4p + 1 medya).")
        elif verdict == "memnun":
            await run_db(adjust_user_points, target_uid, 2.0)
            try:
                await bot.send_message(chat_id=target_uid, text="Botu memnun ettin! +2 puan kazandin.")
            except Exception:
                pass
            await callback.answer("Memnun edici secildi (+2p).")
        else:
            try:
                await bot.send_message(chat_id=target_uid, text="Bot memnun olmadi, puan gelmedi.")
            except Exception:
                pass
            await callback.answer("Cok kotu secildi (0p).")
        if msg:
            try:
                await msg.edit_caption(caption=f"{msg.caption or ''}\n\n[Karar: {verdict}]"[:1024])
            except Exception:
                pass
        return


@router.message(F.photo | F.video)
async def handle_media_message(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    if await run_db(is_user_banned, uid):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, uid, message.from_user.username, message.from_user.full_name)

    if message.photo:
        media_type = "photo"
        file_id = message.photo[-1].file_id
        file_unique_id = message.photo[-1].file_unique_id
    elif message.video:
        media_type = "video"
        file_id = message.video.file_id
        file_unique_id = message.video.file_unique_id
    else:
        return

    caption = (message.caption or "").strip() or None

    if uid in pending_poll_photo_user:
        if media_type != "photo":
            await message.answer("Anket için yalnızca <b>fotoğraf</b> gönderebilirsin.", parse_mode="HTML")
            return
        pending_poll_photo_user.discard(uid)
        p_id = await run_db(create_poll_pending_photo, uid, file_id, caption, file_unique_id)
        dup = await run_db(find_existing_media_duplicate, file_id, file_unique_id)
        dup_warn = _format_duplicate_warning_html(dup)
        stats = await run_db(get_bot_stats)
        quota_cnt = int(stats.get("poll_photos_waiting", 0))
        try:
            adm_cap = (
                f"<b>Yeni Anket Fotoğraf Adayı #{p_id}</b>\n"
                f"Gönderen: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
                f"Not: {html.escape(caption or '-')}\n"
                f"Mevcut Kota: <b>{quota_cnt}/{POLL_PHOTO_BATCH_SIZE}</b>"
                f"{dup_warn}"
            )
            adm_kb = InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="Ankete Ekle", callback_data=f"pphoto:add:{p_id}"),
                    InlineKeyboardButton(text="İptal Et", callback_data=f"pphoto:cancel:{p_id}"),
                ]]
            )
            await bot.send_photo(chat_id=ADMIN_ID, photo=file_id, caption=adm_cap[:1024], parse_mode="HTML", reply_markup=adm_kb)
        except Exception:
            pass
        await message.answer(
            f"Anket fotoğrafın #{p_id} admin onayına gönderildi! Onaylanınca anket kotasına eklenecek.",
            reply_markup=with_back([], "menu:polls"),
        )
        return

    app_role = pending_role_application_mode.get(uid)
    if app_role:
        pending_role_application_mode.pop(uid, None)
        if app_role == "commentator" and media_type != "photo":
            await message.answer("Yorumcu basvurusu icin lutfen bir fotograf gonder.", reply_markup=with_back([], "menu:apply"))
            return
        app_id = await run_db(create_role_application, uid, app_role, media_type, file_id, caption)
        role_title = _role_meta(app_role)["apply_label"]
        try:
            adm_cap = (
                f"<b>Yeni Basvuru #{app_id}</b> [{html.escape(role_title)}]\n"
                f"Basvuran: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
                f"Medya: {media_type}\n"
                f"Yorum / Not: {html.escape(caption or '-')}"
            )
            await _send_media_by_type(
                bot=bot,
                chat_id=ADMIN_ID,
                media_type=media_type,
                file_id=file_id,
                caption=adm_cap[:1024],
                reply_markup=build_application_review_keyboard(app_id),
            )
        except Exception:
            pass
        await message.answer(f"{role_title} #{app_id} alindi ve admin onayina gonderildi.", reply_markup=with_back([], "menu:main"))
        return

    if uid in pending_tribute_delivery:
        sub_id, req_uid, src_mid = pending_tribute_delivery[uid]
        pending_tribute_delivery[uid] = (sub_id, req_uid, src_mid, (media_type, file_id, caption))
        await message.answer(
            "Tribute icerigin alindi! Gonderimi tamamlamak icin <b>Tributeyi Gonder</b> butonuna bas.",
            parse_mode="HTML",
            reply_markup=build_role_choice_keyboard("tribute", sub_id, 0, accepted=True, source_msg_id=src_mid),
        )
        return

    if uid in pending_commentator_delivery:
        sub_id, req_uid, src_mid = pending_commentator_delivery[uid]
        comment_txt = caption or "Yorum eklendi."
        pending_commentator_delivery[uid] = (sub_id, req_uid, src_mid, (media_type, file_id, comment_txt))
        await message.answer(
            "Yorum icerigin alindi! Gonderimi tamamlamak icin <b>Yorumu Gonder</b> butonuna bas.",
            parse_mode="HTML",
            reply_markup=build_role_choice_keyboard("commentator", sub_id, 0, accepted=True, source_msg_id=src_mid),
        )
        return

    if uid in pending_arouse_media_user:
        pending_arouse_media_user.discard(uid)
        game_sub_id = await run_db(create_game_submission, uid, media_type, file_id, caption)
        try:
            adm_cap = (
                f"<b>Azdirici Oyun Gonderisi #{game_sub_id}</b> [{media_type}]\n"
                f"Gonderen: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
                f"Not: {html.escape(caption or '-')}"
            )
            await _send_media_by_type(bot, ADMIN_ID, media_type, file_id, adm_cap[:1024], reply_markup=build_arouse_verdict_keyboard(game_sub_id))
        except Exception:
            pass
        await message.answer("Gonderin alindi, bot degerlendirmesi icin admine iletildi.", reply_markup=with_back([], "menu:games"))
        return

    up_mode = pending_user_upload_mode.pop(uid, "standard")
    dup = await run_db(find_existing_media_duplicate, file_id, file_unique_id)
    dup_warn = _format_duplicate_warning_html(dup)

    similar = await run_db(find_similar_captions, caption)
    if similar:
        pending_similar_upload[uid] = {
            "mode": up_mode,
            "media_type": media_type,
            "file_id": file_id,
            "file_unique_id": file_unique_id,
            "caption": caption,
        }
        sim_lines = [f"• #{sid} (%{pct} benzerlik): {html.escape(cap[:60])}" for sid, cap, pct in similar]
        await message.answer(
            "<b>Benzer Aciklama Tespit Edildi!</b>\n"
            + "\n".join(sim_lines)
            + "\n\nYine de yuklemek istiyor musun?",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="Evet, Yukle", callback_data="simup:confirm"),
                    InlineKeyboardButton(text="Iptal Et", callback_data="simup:cancel"),
                ]]
            ),
        )
        return

    if up_mode == "vip":
        sub_id = await run_db(create_vip_pending_submission, uid, media_type, file_id, caption, file_unique_id)
        try:
            admin_cap = (
                f"<b>Yeni VIP Medya #{sub_id}</b> [{media_type}]\n"
                f"Gonderen: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
                f"Not: {html.escape(caption or '-')}"
                f"{dup_warn}"
            )
            await _send_media_by_type(bot, ADMIN_ID, media_type, file_id, admin_cap[:1024], reply_markup=build_vip_moderation_keyboard(sub_id, uid))
        except Exception:
            pass
        await message.answer(f"VIP medyan #{sub_id} alindi ve VIP onay sirasina eklendi.", reply_markup=with_back([], "menu:send_media"))
        return

    is_trib_req = up_mode == "tribute"
    is_comm_req = up_mode == "commentator"
    sub_id = await run_db(
        create_submission,
        uid,
        media_type,
        file_id,
        caption,
        is_vip_pool=False,
        is_tribute_pool=is_trib_req,
        is_commentator_pool=is_comm_req,
        file_unique_id=file_unique_id,
    )
    try:
        pool_lbl = " [TRIBUTE HAVUZU]" if is_trib_req else (" [YORUMCU HAVUZU]" if is_comm_req else "")
        admin_cap = (
            f"<b>Yeni Gonderi #{sub_id}</b> [{media_type}]{pool_lbl}\n"
            f"Gonderen: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
            f"Not: {html.escape(caption or '-')}"
            f"{dup_warn}"
        )
        await _send_media_by_type(bot, ADMIN_ID, media_type, file_id, admin_cap[:1024], reply_markup=build_moderation_keyboard(sub_id, media_type, owner_user_id=uid))
    except Exception:
        pass
    await message.answer(f"Gonderin #{sub_id} alindi ve onay sirasina eklendi.", reply_markup=with_back([], "menu:send_media"))


@router.message(F.text)
async def handle_text_message(message: Message, bot: Bot) -> None:
    if not message.from_user or not message.text:
        return
    uid = message.from_user.id
    text = message.text.strip()
    if text.startswith("/"):
        return

    if await run_db(is_user_banned, uid):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, uid, message.from_user.username, message.from_user.full_name)

    if uid in pending_commentator_delivery:
        sub_id, req_uid, src_mid = pending_commentator_delivery[uid][:3]
        pending_commentator_delivery[uid] = (sub_id, req_uid, src_mid, ("comment_text", "", text))
        await message.answer(
            "Yorumun alindi! Gonderimi tamamlamak icin <b>Yorumu Gonder</b> butonuna bas.",
            parse_mode="HTML",
            reply_markup=build_role_choice_keyboard("commentator", sub_id, 0, accepted=True, source_msg_id=src_mid),
        )
        return

    if uid in pending_points_convert:
        pending_points_convert.discard(uid)
        amt = _parse_float(text)
        if amt is None or amt < POINTS_PER_TRY:
            await message.answer(f"Gecerli bir tutar yaz (en az {fmt_pts(POINTS_PER_TRY)} puan).", reply_markup=with_back([], "menu:rewards"))
            return
        ok, status_msg, rem_pts, cash_bal = await run_db(convert_points_to_cash_try, uid, amt)
        await message.answer(
            f"{status_msg}\nKalan puan: {fmt_pts(rem_pts)} | Bakiye: {cash_bal:.2f} TL",
            reply_markup=with_back([], "menu:rewards"),
        )
        return

    if uid in pending_user_media_comment_sub:
        sub_id = pending_user_media_comment_sub.pop(uid)
        await run_db(create_media_comment, sub_id, uid, text)
        await run_db(mark_submission_commentator_pool, sub_id)
        try:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"<b>Yeni Medya Yorumu</b> (Medya #{sub_id} -> Yorumcu Havuzuna Alindi)\n"
                    f"Yorumcu: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
                    f"Yorum: {html.escape(text)}"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
        await message.answer(f"Medya #{sub_id} icin yorumun kaydedildi ve yorumcu havuzuna aktarildi.", reply_markup=with_back([], "menu:gallery"))
        return

    if uid in pending_number_pick_user:
        pending_number_pick_user.discard(uid)
        if not text.isdigit() or int(text) < 1:
            await run_db(adjust_user_points, uid, NUMBER_PICK_COST_POINTS)
            await message.answer("Gecersiz sayi. Puanin iade edildi.", reply_markup=with_back([], "menu:games"))
            return
        chosen_num = int(text)
        media_item = await run_db(get_approved_media_by_number, chosen_num)
        if not media_item:
            await run_db(adjust_user_points, uid, NUMBER_PICK_COST_POINTS)
            await message.answer("Galeride medya bulunamadi. Puanin iade edildi.", reply_markup=with_back([], "menu:games"))
            return
        sub_id, m_type, f_id, cap = media_item
        cap_html = f"Sayi #{chosen_num} (Medya #{sub_id})" + (f"\n{html.escape(cap)}" if cap else "")
        await _send_media_by_type(
            bot=bot,
            chat_id=uid,
            media_type=m_type,
            file_id=f_id,
            caption=cap_html[:1024],
            reply_markup=build_won_media_keyboard(sub_id),
            protect_content=True,
            track_submission_id=sub_id,
        )
        await run_db(record_gallery_sent, uid, sub_id)
        return

    if uid in pending_custom_delete_sub:
        sub_id = pending_custom_delete_sub.pop(uid)
        req_id = await run_db(create_delete_request, sub_id, uid, text)
        try:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"<b>Yeni Silme Talebi #{req_id}</b>\n"
                    f"Gonderi: #{sub_id}\n"
                    f"Talep Eden: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
                    f"Sebep: {html.escape(text)}"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
        await message.answer(f"Silme talebin #{req_id} admin onayina gonderildi.", reply_markup=with_back([], "menu:gallery"))
        return

    if uid in pending_support_category:
        cat_key = pending_support_category.pop(uid)
        cat_label = SUPPORT_CATEGORIES.get(cat_key, "Destek")
        ticket_id = await run_db(create_support_ticket, uid, f"[{cat_label}] {text}")
        try:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{uid}"),
                    InlineKeyboardButton(text="Kapat", callback_data=f"tclose:{ticket_id}"),
                ]]
            )
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"<b>Yeni Destek Talebi #{ticket_id}</b> [{html.escape(cat_label)}]\n"
                    f"Kullanici: {fmt_copyable_user(uid, message.from_user.username, message.from_user.full_name)}\n"
                    f"Mesaj: {html.escape(text)}"
                ),
                parse_mode="HTML",
                reply_markup=kb,
            )
        except Exception:
            pass
        await message.answer(f"Destek talebin #{ticket_id} alindi.", reply_markup=with_back([], "menu:profile_sup"))
        return

    if is_admin_user(uid):
        if uid in pending_poll_winner_bonus:
            draft = pending_poll_winner_bonus.pop(uid)
            poll_id = int(draft["poll_id"])
            bonus_val = _parse_float(text)
            if bonus_val is None or bonus_val < 0:
                pending_poll_winner_bonus[uid] = draft
                await message.answer("Lütfen 0 veya pozitif bir puan sayısı yaz (örnek: <code>10</code>).", parse_mode="HTML")
                return
            ok, status_msg, res_data = await run_db(finalize_poll_and_distribute_rewards, poll_id, bonus_val)
            if not ok:
                await message.answer(status_msg, reply_markup=with_back([], "apanel:poll_manage"))
                return
            await message.answer(f"✅ {status_msg}", reply_markup=with_back([], "apanel:poll_manage"))
            await _notify_users_after_poll_finalized(bot, res_data)
            return

        if uid in pending_poll_history_lookup:
            pending_poll_history_lookup.discard(uid)
            if not text.isdigit():
                await message.answer("Geçerli bir anket numarası yaz.", reply_markup=with_back([], "pmng:history"))
                return
            await _send_poll_history_detail(bot, message.chat.id, int(text))
            return

        if uid in pending_poll_finish_lookup:
            pending_poll_finish_lookup.discard(uid)
            if not text.isdigit():
                await message.answer("Geçerli bir anket numarası yaz.", reply_markup=with_back([], "pmng:finish_menu"))
                return
            await _send_winner_to_admin_for_scoring(bot, message.chat.id, int(text))
            return

        if uid in pending_admin_user_info_lookup:
            pending_admin_user_info_lookup.discard(uid)
            await _collect_and_report_user_info(bot, message.chat.id, text)
            return

        if uid in pending_admin_dm_user:
            target_uid = pending_admin_dm_user.pop(uid)
            try:
                await bot.send_message(chat_id=target_uid, text=f"Admindan mesaj:\n{text}")
                await message.answer("Tek seferlik mesaj gonderildi, mesaj kutusu kapatildi.", reply_markup=with_back([], "menu:admin"))
            except Exception as exc:
                await message.answer(f"Mesaj gonderilemedi: {exc}", reply_markup=with_back([], "menu:admin"))
            return

        if uid in pending_admin_dm_lookup:
            pending_admin_dm_lookup.discard(uid)
            resolved = await run_db(resolve_user_by_query, text)
            if not resolved:
                await message.answer("Kullanici bulunamadi.", reply_markup=with_back([], "apanel:users"))
                return
            t_uid, _, _ = resolved
            await run_db(upsert_user, t_uid, resolved[1], resolved[2])
            summary = await run_db(get_user_summary, t_uid)
            if summary:
                await message.answer(
                    _format_user_manage_text(summary),
                    parse_mode="HTML",
                    reply_markup=build_user_manage_keyboard(t_uid, summary[4], summary[6], summary[7], summary[8]),
                )
            return

        if uid in pending_quest_target_lookup:
            pending_quest_target_lookup.discard(uid)
            resolved = await run_db(resolve_user_by_query, text)
            if not resolved:
                await message.answer("Kullanici bulunamadi.", reply_markup=with_back([], "apanel:quest_menu"))
                return
            t_uid = resolved[0]
            await message.answer(f"Kullanici <code>{t_uid}</code> icin gorev odul puanini sec:", parse_mode="HTML", reply_markup=build_quest_points_keyboard(t_uid))
            return

        if uid in pending_quest_custom_pts:
            pending_quest_custom_pts.discard(uid)
            pts_val = _parse_float(text)
            draft = pending_quest_draft.get(uid)
            if not draft or pts_val is None or pts_val <= 0:
                pending_quest_draft.pop(uid, None)
                await message.answer("Gecersiz puan.", reply_markup=with_back([], "apanel:quest_menu"))
                return
            draft["points"] = pts_val
            pending_quest_title.add(uid)
            await message.answer(f"Kullanici <code>{draft['target_uid']}</code> icin <b>+{fmt_pts(pts_val)} puan</b> odullu gorev metnini yaz:", parse_mode="HTML", reply_markup=with_back([], "apanel:quest_menu"))
            return

        if uid in pending_quest_title:
            pending_quest_title.discard(uid)
            draft = pending_quest_draft.pop(uid, None)
            if not draft:
                await message.answer("Gorev taslagi bulunamadi.", reply_markup=with_back([], "apanel:quest_menu"))
                return
            t_uid = int(draft["target_uid"])
            pts_val = float(draft["points"])
            qid = await run_db(assign_user_quest, t_uid, text, pts_val)
            try:
                await bot.send_message(chat_id=t_uid, text=f"Sana yeni bir gorev atandi (#{qid}):\n<b>{html.escape(text)}</b>\nOdul: <b>+{fmt_pts(pts_val)} puan</b>", parse_mode="HTML")
            except Exception:
                pass
            await message.answer(f"Gorev #{qid} kullanici <code>{t_uid}</code> icin olusturuldu (+{fmt_pts(pts_val)}p).", parse_mode="HTML", reply_markup=with_back([], "menu:admin"))
            return

        if uid in pending_photo_lookup_admin:
            pending_photo_lookup_admin.discard(uid)
            if not text.isdigit():
                await message.answer("Gecerli bir fotograf numarasi yaz.", reply_markup=with_back([], "menu:admin"))
                return
            await _show_photo_history_by_number(bot, message.chat.id, int(text))
            return

        if uid in pending_gallery_hist_count_admin:
            pending_gallery_hist_count_admin.discard(uid)
            hist_type = pending_gallery_hist_type.pop(uid, "added")
            role_mode = pending_gallery_hist_sub_mode.pop(uid, None)
            if not text.isdigit():
                await message.answer("1-50 arasi gecerli bir sayi yaz.", reply_markup=with_back([], "apanel:gallery_hist"))
                return
            cnt = max(1, min(50, int(text)))
            await _send_gallery_hist_by_count(bot, message.chat.id, hist_type, cnt, role_mode=role_mode)
            return

        if uid in pending_rand_interval_admin:
            pending_rand_interval_admin.discard(uid)
            if not text.isdigit() or int(text) < 1:
                await message.answer("Gecerli bir dakika sayisi yaz (1-1440).", reply_markup=with_back([], "apanel:random_dist"))
                return
            mins = max(1, min(1440, int(text)))
            await run_db(set_random_dist_interval, mins)
            await _send_random_dist_menu(bot, message.chat.id)
            return

        if uid in pending_rand_count_admin:
            pending_rand_count_admin.discard(uid)
            if not text.isdigit() or int(text) < 1:
                await message.answer("Gecerli bir kisi sayisi yaz (1-50).", reply_markup=with_back([], "apanel:random_dist"))
                return
            cnt = max(1, min(50, int(text)))
            await run_db(set_random_dist_count, cnt)
            await _send_random_dist_menu(bot, message.chat.id)
            return

        if uid in pending_admin_gift_note_sub:
            sub_id = pending_admin_gift_note_sub.pop(uid)
            await gift_photo_to_all_users(bot, message.chat.id, sub_id, custom_note=text)
            return

        if uid in pending_admin_goal_set:
            pending_admin_goal_set.discard(uid)
            if not text.isdigit() or int(text) <= 0:
                await message.answer("Pozitif bir sayi yaz.", reply_markup=with_back([], "menu:admin"))
                return
            goal_val = int(text)
            await run_db(set_gallery_goal, goal_val)
            await message.answer(f"Yeni galeri hedefi: {goal_val}", reply_markup=with_back([], "menu:admin"))
            return

        if uid in pending_admin_broadcast:
            pending_admin_broadcast.discard(uid)
            await broadcast_text_to_all(bot, message.chat.id, text)
            return

    await _render_main_menu(bot, message.chat.id, uid, message.from_user.full_name)


async def _run_bot() -> None:
    await run_db(init_db)
    session = AiohttpSession(timeout=240)
    bot = Bot(token=BOT_TOKEN, session=session)
    dp = Dispatcher()
    dp.include_router(router)
    bg_task = asyncio.create_task(random_broadcast_worker(bot))
    ka_task = asyncio.create_task(keep_alive_loop())
    try:
        logger.info("Bot polling baslatildi.")
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        for t in (bg_task, ka_task):
            t.cancel()
        await asyncio.gather(bg_task, ka_task, return_exceptions=True)
        await bot.session.close()


def main() -> None:
    threading.Thread(target=_start_health_server, daemon=True).start()
    asyncio.run(_run_bot())


if __name__ == "__main__":
    main()
