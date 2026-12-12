import asyncio
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import os
import random
import re
import threading

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
import aiohttp
import psycopg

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
SHARE_REWARD_POINTS = 2.0
DAILY_REWARD_POINTS = 1.0
PHOTO_COST_POINTS = 1.0
VIDEO_COST_POINTS = 2.0
VIP_COST_POINTS = 2.0
WHEEL_COST_POINTS = 2.0
BOX_COST_POINTS = 1.5
NUMBER_PICK_COST_POINTS = 2.0
AROUSE_GAME_COST_POINTS = 2.0
GIFT_BATCH_SIZE = 5
TRANSFER_FEE_POINTS = 0.5
SHARE_COOLDOWN_HOURS = 24
DAILY_COOLDOWN_HOURS = 24
DEFAULT_GALLERY_GOAL = 500
KEEP_ALIVE_INTERVAL_SECONDS = 600
SUPPORT_DIGEST_INTERVAL_SECONDS = 7200
DEFAULT_HISTORY_LIMIT = 100
MAX_HISTORY_LIMIT = 200
MAX_RANDOM_PHOTOS = 30

RARE_BUTTON_DESCRIPTION = (
    "bu butonu kullanmak için yüksek puana sahip olup admin tarafından "
    "ücretsiz olarak vip üye olarak terfi edilmeniz gerekmektedir."
)

AROUSE_GAME_DESCRIPTION = (
    "Botu azdirirsan 1 resim ve 4 puan kazanirsin, botu memnun edersen 2 puan, "
    "ama bot memnun olmazsa elin bos donersin!"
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
    "havuz": "Galeri havuzuna yeni onayli icerikler eklendi! Butonlardan hemen inceleyebilirsin.",
    "odul": "Gunluk odul, seri bonusu, gorevler ve paylasim puanlarini kontrol etmeyi unutma!",
    "bakim": "Bot kisa sureli bakim/guncelleme islemlerinden gecmektedir. Anlayisin icin tesekkurler.",
}

HISTORY_PERIODS: dict[str, tuple[str, timedelta]] = {
    "10m": ("Son 10 Dakika", timedelta(minutes=10)),
    "1h": ("Son 1 Saat", timedelta(hours=1)),
    "2h": ("Son 2 Saat", timedelta(hours=2)),
    "1d": ("Son 1 Gun", timedelta(days=1)),
    "7d": ("Son 7 Gun", timedelta(days=7)),
    "all": ("Tum Zamanlar", timedelta(days=36500)),
}

# Kullanici ve admin beklenti durumlari
pending_support_category: dict[int, str] = {}
pending_custom_delete_sub: dict[int, int] = {}
pending_admin_reply_ticket: dict[int, int] = {}
pending_admin_dm_user: dict[int, int] = {}
pending_admin_dm_lookup: set[int] = set()
pending_admin_gift_note_sub: dict[int, int] = {}
pending_admin_goal_set: set[int] = set()
pending_admin_broadcast: set[int] = set()
pending_user_transfer_target: dict[int, int] = {}
pending_user_media_comment_sub: dict[int, int] = {}
pending_number_pick_user: set[int] = set()
pending_arouse_media_user: set[int] = set()
pending_photo_lookup_admin: set[int] = set()
pending_gallery_hist_type: dict[int, str] = {}
pending_gallery_hist_count_admin: set[int] = set()
pending_rand_interval_admin: set[int] = set()
pending_rand_count_admin: set[int] = set()

router = Router()


def clear_pending_for_user(uid: int) -> None:
    pending_support_category.pop(uid, None)
    pending_custom_delete_sub.pop(uid, None)
    pending_user_transfer_target.pop(uid, None)
    pending_user_media_comment_sub.pop(uid, None)
    pending_number_pick_user.discard(uid)
    pending_arouse_media_user.discard(uid)
    if uid == ADMIN_ID:
        pending_admin_reply_ticket.pop(ADMIN_ID, None)
        pending_admin_dm_user.pop(ADMIN_ID, None)
        pending_admin_dm_lookup.discard(ADMIN_ID)
        pending_admin_gift_note_sub.pop(ADMIN_ID, None)
        pending_admin_broadcast.discard(ADMIN_ID)
        pending_admin_goal_set.discard(ADMIN_ID)
        pending_photo_lookup_admin.discard(ADMIN_ID)
        pending_gallery_hist_type.pop(ADMIN_ID, None)
        pending_gallery_hist_count_admin.discard(ADMIN_ID)
        pending_rand_interval_admin.discard(ADMIN_ID)
        pending_rand_count_admin.discard(ADMIN_ID)


def with_back(rows: list[list[InlineKeyboardButton]], back_cb: str) -> InlineKeyboardMarkup:
    copied = [list(r) for r in rows]
    copied.append([InlineKeyboardButton(text="Geri", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=copied)


async def run_db(func, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)


def fmt_pts(value: float) -> str:
    val = round(float(value), 2)
    if val.is_integer():
        return str(int(val))
    return f"{val:g}"


def fmt_telegram_name(user_id: int, username: str | None, full_name: str | None) -> str:
    if username:
        return f"@{username}"
    if full_name:
        return full_name
    return f"ID:{user_id}"


def fmt_user_with_username(user_id: int, username: str | None, full_name: str | None) -> str:
    uname = f"@{username.lstrip('@')}" if username else "kullanici adi yok"
    base_name = full_name or f"ID:{user_id}"
    return f"{base_name} ({uname}, ID:{user_id})"


def get_reward_for_media(media_type: str | None) -> float:
    return VIDEO_REWARD_POINTS if media_type == "video" else PHOTO_REWARD_POINTS


def get_cost_for_media(media_type: str) -> float:
    return VIDEO_COST_POINTS if media_type == "video" else PHOTO_COST_POINTS


def clamp_history_limit(raw_limit: int) -> int:
    return max(1, min(MAX_HISTORY_LIMIT, raw_limit))


def clamp_random_count(raw_count: int) -> int:
    return max(1, min(MAX_RANDOM_PHOTOS, raw_count))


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


def get_db_connection():
    return psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=10)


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
                    is_banned BOOLEAN NOT NULL DEFAULT FALSE,
                    is_vip BOOLEAN NOT NULL DEFAULT FALSE,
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
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_vip BOOLEAN NOT NULL DEFAULT FALSE;")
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
                    caption TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    is_vip_pool BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("ALTER TABLE submissions ADD COLUMN IF NOT EXISTS is_vip_pool BOOLEAN NOT NULL DEFAULT FALSE;")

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


def is_user_vip(user_id: int) -> bool:
    if user_id == ADMIN_ID:
        return True
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_vip FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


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
            cur.execute(
                "SELECT is_running, interval_minutes, target_count FROM random_broadcast_state WHERE id = 1;"
            )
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
            cur.execute(
                """
                UPDATE random_broadcast_state
                SET interval_minutes = %s, updated_at = NOW()
                WHERE id = 1;
                """,
                (safe_min,),
            )


def set_random_dist_count(count: int) -> None:
    safe_cnt = max(1, min(50, count))
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE random_broadcast_state
                SET target_count = %s, updated_at = NOW()
                WHERE id = 1;
                """,
                (safe_cnt,),
            )


def get_photo_history_by_number(submission_id: int) -> tuple | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.id,
                    s.file_id,
                    s.caption,
                    s.status,
                    s.is_vip_pool,
                    s.user_id,
                    ou.username,
                    ou.full_name,
                    s.created_at
                FROM submissions s
                LEFT JOIN users ou ON ou.user_id = s.user_id
                WHERE s.id = %s
                  AND s.media_type = 'photo';
                """,
                (submission_id,),
            )
            sub_row = cur.fetchone()
            if not sub_row:
                return None

            cur.execute(
                """
                SELECT
                    g.recipient_user_id,
                    ru.username,
                    ru.full_name,
                    g.sent_at
                FROM gallery_logs g
                LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                WHERE g.submission_id = %s
                ORDER BY g.sent_at DESC, g.id DESC;
                """,
                (submission_id,),
            )
            deliveries = cur.fetchall()
            return sub_row, deliveries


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
                    SELECT s.id, s.file_id, s.caption
                    FROM submissions s
                    WHERE s.media_type = 'photo'
                      AND s.status = 'approved'
                      AND s.is_vip_pool = TRUE
                    ORDER BY RANDOM()
                    LIMIT 1;
                    """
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
                      AND s.is_vip_pool = FALSE;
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
                WHERE media_type = %s AND status = 'approved' AND is_vip_pool = FALSE;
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
                WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = TRUE;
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
            cur.execute(
                "SELECT daily_plays, weekly_plays FROM users WHERE user_id = %s;",
                (user_id,),
            )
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
                WHERE status = 'approved' AND is_vip_pool = FALSE AND media_type IN ('photo', 'video')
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


def get_unliked_media_comments(limit: int = 20) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT mc.id, mc.submission_id, mc.user_id, u.username, u.full_name,
                       mc.comment_text, mc.created_at, s.media_type, s.file_id
                FROM media_comments mc
                LEFT JOIN users u ON u.user_id = mc.user_id
                LEFT JOIN submissions s ON s.id = mc.submission_id
                WHERE mc.is_liked = FALSE
                ORDER BY mc.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def like_media_comment_and_reward(comment_id: int) -> tuple[bool, str, int | None, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT submission_id, user_id, is_liked FROM media_comments WHERE id = %s;", (comment_id,))
            row = cur.fetchone()
            if not row:
                return False, "Yorum kaydi bulunamadi.", None, None
            sub_id, comment_uid, already_liked = int(row[0]), int(row[1]), bool(row[2])
            if already_liked:
                return False, "Bu yorum zaten begenilmis.", sub_id, comment_uid
            cur.execute("UPDATE media_comments SET is_liked = TRUE WHERE id = %s;", (comment_id,))
            cur.execute("UPDATE users SET points = points + 1.0, updated_at = NOW() WHERE user_id = %s;", (comment_uid,))
            return True, f"Yorum #{comment_id} begenildi, +1 puan eklendi.", sub_id, comment_uid


def get_next_ungifted_random_photos(limit: int = GIFT_BATCH_SIZE) -> list[tuple[int, str, str | None]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption
                FROM submissions s
                WHERE s.media_type = 'photo'
                  AND s.status = 'approved'
                  AND s.is_vip_pool = FALSE
                  AND NOT EXISTS (SELECT 1 FROM gift_logs g WHERE g.submission_id = s.id)
                ORDER BY RANDOM() LIMIT %s;
                """,
                (limit,),
            )
            return [(int(r[0]), str(r[1]), r[2]) for r in cur.fetchall()]


def record_gifted_submission(submission_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO gift_logs (submission_id) VALUES (%s);", (submission_id,))


def create_support_ticket(user_id: int, message_text: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO support_tickets (user_id, message_text, status) VALUES (%s, %s, 'open') RETURNING id;",
                (user_id, message_text),
            )
            return int(cur.fetchone()[0])


def get_support_ticket_user_id(ticket_id: int) -> int | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM support_tickets WHERE id = %s;", (ticket_id,))
            row = cur.fetchone()
            return int(row[0]) if row else None


def get_open_support_tickets(limit: int = 50) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id, t.user_id, u.username, u.full_name, t.message_text, t.created_at
                FROM support_tickets t
                LEFT JOIN users u ON u.user_id = t.user_id
                WHERE t.status = 'open'
                ORDER BY t.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def close_support_ticket(ticket_id: int) -> tuple[bool, str]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM support_tickets WHERE id = %s;", (ticket_id,))
            row = cur.fetchone()
            if not row:
                return False, "Destek kaydi bulunamadi."
            if str(row[0]) != "open":
                return False, "Bu destek kaydi zaten kapatilmis."
            cur.execute(
                "UPDATE support_tickets SET status = 'closed', closed_at = NOW() WHERE id = %s;",
                (ticket_id,),
            )
            return True, f"Destek #{ticket_id} kapatildi."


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


def set_target_channel_id(channel_id: int | None) -> None:
    set_setting("channel_id", str(channel_id) if channel_id is not None else None)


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


def search_users_by_query(query: str, limit: int = 8) -> list[tuple[int, str | None, str | None, float, bool, bool]]:
    cleaned = query.strip()
    if not cleaned:
        return []
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if cleaned.isdigit():
                cur.execute(
                    "SELECT user_id, username, full_name, points, is_banned, is_vip FROM users WHERE user_id = %s LIMIT %s;",
                    (int(cleaned), limit),
                )
                rows = cur.fetchall()
                if rows:
                    return [(int(r[0]), r[1], r[2], float(r[3]), bool(r[4]), bool(r[5])) for r in rows]
                return [(int(cleaned), None, f"ID:{cleaned}", 0.0, False, False)]
            pattern = f"%{cleaned.lstrip('@').lower()}%"
            cur.execute(
                """
                SELECT user_id, username, full_name, points, is_banned, is_vip
                FROM users
                WHERE LOWER(COALESCE(username, '')) LIKE %s OR LOWER(COALESCE(full_name, '')) LIKE %s
                ORDER BY updated_at DESC LIMIT %s;
                """,
                (pattern, pattern, limit),
            )
            return [(int(r[0]), r[1], r[2], float(r[3]), bool(r[4]), bool(r[5])) for r in cur.fetchall()]


def get_suspicious_users(limit: int = 10) -> list[tuple[int, str | None, str | None, int, int, int]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.user_id, u.username, u.full_name,
                       COUNT(*) FILTER (WHERE s.status = 'rejected') AS rej_cnt,
                       (SELECT COUNT(*) FROM delete_requests dr WHERE dr.requester_user_id = u.user_id) AS del_cnt,
                       (SELECT COUNT(*) FROM support_tickets st WHERE st.user_id = u.user_id) AS sup_cnt
                FROM users u
                LEFT JOIN submissions s ON s.user_id = u.user_id
                GROUP BY u.user_id, u.username, u.full_name
                HAVING COUNT(*) FILTER (WHERE s.status = 'rejected') >= 2
                    OR (SELECT COUNT(*) FROM delete_requests dr WHERE dr.requester_user_id = u.user_id) >= 2
                    OR (SELECT COUNT(*) FROM support_tickets st WHERE st.user_id = u.user_id) >= 3
                ORDER BY rej_cnt DESC, del_cnt DESC, sup_cnt DESC LIMIT %s;
                """,
                (limit,),
            )
            return [(int(r[0]), r[1], r[2], int(r[3]), int(r[4]), int(r[5])) for r in cur.fetchall()]


def get_user_summary(user_id: int) -> tuple[int, str | None, str | None, float, bool, int, bool] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, username, full_name, points, is_banned, streak_count, is_vip FROM users WHERE user_id = %s;",
                (user_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), row[1], row[2], float(row[3]), bool(row[4]), int(row[5] or 0), bool(row[6])


def resolve_user_by_query(query: str) -> tuple[int, str | None, str | None] | None:
    cleaned = query.strip()
    if not cleaned:
        return None
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if cleaned.isdigit():
                cur.execute("SELECT user_id, username, full_name FROM users WHERE user_id = %s;", (int(cleaned),))
                row = cur.fetchone()
                if row:
                    return int(row[0]), row[1], row[2]
                return int(cleaned), None, None
            uname = cleaned.lstrip("@").lower()
            cur.execute("SELECT user_id, username, full_name FROM users WHERE LOWER(username) = %s LIMIT 1;", (uname,))
            row = cur.fetchone()
            if row:
                return int(row[0]), row[1], row[2]
            return None


def is_user_banned(user_id: int) -> bool:
    if user_id == ADMIN_ID:
        return False
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_banned FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return bool(row[0]) if row else False


def set_user_ban(user_id: int, banned: bool) -> None:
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


def transfer_user_points(sender_id: int, receiver_id: int, amount: float) -> tuple[bool, str]:
    if sender_id == receiver_id:
        return False, "Kendine puan gonderemezsin."
    if amount <= 0:
        return False, "Puan miktari 0'dan buyuk olmali."
    total_needed = round(amount + TRANSFER_FEE_POINTS, 4)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE users SET points = points - %s, updated_at = NOW()
                WHERE user_id = %s AND points >= %s RETURNING points;
                """,
                (total_needed, sender_id, total_needed),
            )
            sender_row = cur.fetchone()
            if not sender_row:
                return False, f"Yetersiz puan. Toplam {fmt_pts(total_needed)} puan gerekli."
            cur.execute(
                """
                INSERT INTO users (user_id, points) VALUES (%s, %s)
                ON CONFLICT (user_id) DO UPDATE SET points = users.points + %s, updated_at = NOW()
                RETURNING points;
                """,
                (receiver_id, amount, amount),
            )
            recv_row = cur.fetchone()
            return (
                True,
                f"Transfer tamamlandi! {fmt_pts(amount)} puan gonderildi ({fmt_pts(TRANSFER_FEE_POINTS)} komisyon).\n"
                f"Kalan puanin: {fmt_pts(float(sender_row[0]))} | Alici yeni puani: {fmt_pts(float(recv_row[0]) if recv_row else amount)}",
            )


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
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE is_banned = TRUE),
                       COUNT(*) FILTER (WHERE is_vip = TRUE),
                       COALESCE(SUM(points), 0)
                FROM users;
                """
            )
            u_row = cur.fetchone() or (0, 0, 0, 0.0)
            cur.execute(
                """
                SELECT COUNT(*),
                       COUNT(*) FILTER (WHERE status = 'pending'),
                       COUNT(*) FILTER (WHERE status = 'approved'),
                       COUNT(*) FILTER (WHERE status = 'rejected'),
                       COUNT(*) FILTER (WHERE status = 'deleted'),
                       COUNT(*) FILTER (WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = FALSE),
                       COUNT(*) FILTER (WHERE media_type = 'video' AND status = 'approved' AND is_vip_pool = FALSE),
                       COUNT(*) FILTER (WHERE media_type = 'photo' AND status = 'approved' AND is_vip_pool = TRUE)
                FROM submissions;
                """
            )
            s_row = cur.fetchone() or (0, 0, 0, 0, 0, 0, 0, 0)
            cur.execute("SELECT COUNT(*) FROM gallery_logs;")
            g_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM delete_requests WHERE status = 'pending';")
            d_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM support_tickets WHERE status = 'open';")
            t_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM media_comments WHERE is_liked = FALSE;")
            c_row = cur.fetchone() or (0,)
            cur.execute("SELECT COUNT(*) FROM game_submissions WHERE game_type = 'arouse' AND verdict IS NULL;")
            a_row = cur.fetchone() or (0,)

    return {
        "total_users": int(u_row[0]),
        "banned_users": int(u_row[1]),
        "vip_users": int(u_row[2]),
        "total_points": float(u_row[3]),
        "total_subs": int(s_row[0]),
        "pending_subs": int(s_row[1]),
        "approved_subs": int(s_row[2]),
        "rejected_subs": int(s_row[3]),
        "deleted_subs": int(s_row[4]),
        "approved_photos": int(s_row[5]),
        "approved_videos": int(s_row[6]),
        "vip_photos": int(s_row[7]),
        "gallery_sent_count": int(g_row[0]),
        "pending_deletes": int(d_row[0]),
        "open_tickets": int(t_row[0]),
        "unliked_comments": int(c_row[0]),
        "pending_arouse": int(a_row[0]),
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
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT points, {col_name} FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            if not row:
                return False, 0.0, "Kullanici kaydi bulunamadi. Once /start yaz."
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
                f"UPDATE users SET points = points + %s, {col_name} = %s, updated_at = NOW() WHERE user_id = %s RETURNING points;",
                (reward_points, now, user_id),
            )
            upd = cur.fetchone()
            new_pts = float(upd[0]) if upd else current_points + reward_points
            return True, new_pts, f"{success_msg_prefix} +{fmt_pts(reward_points)} puan kazandin! Yeni puanin: {fmt_pts(new_pts)}"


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
                return False, 0.0, "Kullanici kaydi bulunamadi. Once /start yaz."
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
            return True, new_pts, f"Gunluk odul +{fmt_pts(total_gain)} puan{note}! Yeni puanin: {fmt_pts(new_pts)}"


def get_top_users(limit: int = 10) -> list[tuple[int, str | None, str | None, float, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, username, full_name, points, is_vip FROM users ORDER BY points DESC, user_id ASC LIMIT %s;",
                (limit,),
            )
            return [(int(r[0]), r[1], r[2], float(r[3]), bool(r[4])) for r in cur.fetchall()]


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


def delete_photo_submissions_by_ids(submission_ids: list[int]) -> dict[str, list[int]]:
    deleted, already_deleted, not_found = [], [], []
    if not submission_ids:
        return {"deleted": deleted, "already_deleted": already_deleted, "not_found": not_found}
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            for sub_id in submission_ids:
                cur.execute("SELECT status FROM submissions WHERE id = %s AND media_type = 'photo';", (sub_id,))
                row = cur.fetchone()
                if not row:
                    not_found.append(sub_id)
                    continue
                if str(row[0]) == "deleted":
                    already_deleted.append(sub_id)
                    continue
                cur.execute("UPDATE submissions SET status = 'deleted' WHERE id = %s;", (sub_id,))
                cur.execute("UPDATE delete_requests SET status = 'approved' WHERE submission_id = %s AND status = 'pending';", (sub_id,))
                deleted.append(sub_id)
    return {"deleted": deleted, "already_deleted": already_deleted, "not_found": not_found}


def get_random_approved_photos_batch(count: int) -> list[tuple[int, str, str | None, int | None, str | None, str | None]]:
    safe_count = clamp_random_count(count)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption, s.user_id, u.username, u.full_name
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.media_type = 'photo' AND s.status = 'approved' AND s.is_vip_pool = FALSE
                ORDER BY RANDOM() LIMIT %s;
                """,
                (safe_count,),
            )
            return [
                (int(r[0]), str(r[1]), r[2], int(r[3]) if r[3] is not None else None, r[4], r[5])
                for r in cur.fetchall()
            ]


def get_user_submission_counts(user_id: int) -> tuple[int, int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) FILTER (WHERE status = 'pending'),
                       COUNT(*) FILTER (WHERE status = 'approved'),
                       COUNT(*) FILTER (WHERE status = 'rejected')
                FROM submissions WHERE user_id = %s;
                """,
                (user_id,),
            )
            row = cur.fetchone() or (0, 0, 0)
            return int(row[0]), int(row[1]), int(row[2])


def get_user_submissions_detailed(user_id: int, limit: int = 10) -> list[tuple[int, str, str, str | None, str, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, media_type, file_id, caption, status, is_vip_pool
                FROM submissions WHERE user_id = %s ORDER BY id DESC LIMIT %s;
                """,
                (user_id, limit),
            )
            return [(int(r[0]), str(r[1]), str(r[2]), r[3], str(r[4]), bool(r[5])) for r in cur.fetchall()]


def get_submission_for_user(submission_id: int, user_id: int) -> tuple[int, str, str | None, str] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, media_type, file_id, status FROM submissions WHERE id = %s AND user_id = %s;", (submission_id, user_id))
            row = cur.fetchone()
            return (int(row[0]), row[1], row[2], row[3]) if row else None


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
                cur.execute("UPDATE submissions SET status = 'deleted' WHERE id = %s;", (sub_id,))
                return True, f"Silme talebi #{request_id} onaylandi, gonderi #{sub_id} silindi.", sub_id, requester_id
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


def get_gallery_history_logs(limit: int = DEFAULT_HISTORY_LIMIT, recipient_user_id: int | None = None) -> list[tuple]:
    safe_limit = clamp_history_limit(limit)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if recipient_user_id is not None:
                cur.execute(
                    """
                    SELECT g.id, g.recipient_user_id, ru.username, ru.full_name, g.submission_id,
                           s.file_id, s.caption, s.user_id, ou.username, ou.full_name, g.sent_at
                    FROM gallery_logs g
                    LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                    LEFT JOIN submissions s ON s.id = g.submission_id
                    LEFT JOIN users ou ON ou.user_id = s.user_id
                    WHERE g.recipient_user_id = %s ORDER BY g.id DESC LIMIT %s;
                    """,
                    (recipient_user_id, safe_limit),
                )
            else:
                cur.execute(
                    """
                    SELECT g.id, g.recipient_user_id, ru.username, ru.full_name, g.submission_id,
                           s.file_id, s.caption, s.user_id, ou.username, ou.full_name, g.sent_at
                    FROM gallery_logs g
                    LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                    LEFT JOIN submissions s ON s.id = g.submission_id
                    LEFT JOIN users ou ON ou.user_id = s.user_id
                    ORDER BY g.id DESC LIMIT %s;
                    """,
                    (safe_limit,),
                )
            return cur.fetchall()


def get_photos_sent_to_user(recipient_user_id: int, limit: int = DEFAULT_HISTORY_LIMIT) -> list[tuple]:
    safe_limit = clamp_history_limit(limit)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT g.id, g.submission_id, s.file_id, s.caption, s.user_id, ou.username, ou.full_name, g.sent_at
                FROM gallery_logs g
                JOIN submissions s ON s.id = g.submission_id
                LEFT JOIN users ou ON ou.user_id = s.user_id
                WHERE g.recipient_user_id = %s AND s.media_type = 'photo'
                ORDER BY g.id DESC LIMIT %s;
                """,
                (recipient_user_id, safe_limit),
            )
            return cur.fetchall()


def get_photos_uploaded_by_user(owner_user_id: int, limit: int = DEFAULT_HISTORY_LIMIT) -> list[tuple]:
    safe_limit = clamp_history_limit(limit)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, file_id, caption, status, created_at
                FROM submissions WHERE user_id = %s AND media_type = 'photo'
                ORDER BY id DESC LIMIT %s;
                """,
                (owner_user_id, safe_limit),
            )
            return cur.fetchall()


def get_all_uploaded_photos_since(since_dt: datetime, limit: int = DEFAULT_HISTORY_LIMIT) -> list[tuple]:
    safe_limit = clamp_history_limit(limit)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption, s.status, s.user_id, u.username, u.full_name, s.created_at
                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.media_type = 'photo' AND s.created_at >= %s
                ORDER BY s.id DESC LIMIT %s;
                """,
                (since_dt, safe_limit),
            )
            return cur.fetchall()


def get_all_sent_photos_since(since_dt: datetime, limit: int = DEFAULT_HISTORY_LIMIT) -> list[tuple]:
    safe_limit = clamp_history_limit(limit)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT g.id, g.submission_id, s.file_id, s.caption, g.recipient_user_id,
                       ru.username, ru.full_name, s.user_id, ou.username, ou.full_name, g.sent_at
                FROM gallery_logs g
                JOIN submissions s ON s.id = g.submission_id
                LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                LEFT JOIN users ou ON ou.user_id = s.user_id
                WHERE s.media_type = 'photo' AND g.sent_at >= %s
                ORDER BY g.id DESC LIMIT %s;
                """,
                (since_dt, safe_limit),
            )
            return cur.fetchall()


def record_gallery_sent(recipient_user_id: int, submission_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO gallery_logs (recipient_user_id, submission_id) VALUES (%s, %s);", (recipient_user_id, submission_id))


def get_pending_submissions(limit: int = 20) -> list[tuple[int, int, str | None, str | None, str, str | None]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.caption
                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.status = 'pending' ORDER BY s.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return [(int(r[0]), int(r[1]), r[2], r[3], r[4], r[5]) for r in cur.fetchall()]


def get_pending_submission_ids(limit: int = 10) -> list[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM submissions WHERE status = 'pending' ORDER BY id ASC LIMIT %s;", (limit,))
            return [int(r[0]) for r in cur.fetchall()]


def create_submission(user_id: int, media_type: str, file_id: str, caption: str | None) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (user_id, media_type, file_id, caption, status, is_vip_pool)
                VALUES (%s, %s, %s, %s, 'pending', FALSE) RETURNING id;
                """,
                (user_id, media_type, file_id, caption),
            )
            return int(cur.fetchone()[0])


def get_photos_for_admin(limit: int = 10, only_pending: bool = False) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if only_pending:
                cur.execute(
                    """
                    SELECT s.id, s.user_id, u.username, u.full_name, s.file_id, s.caption, s.status, s.is_vip_pool
                    FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo' AND s.status = 'pending' ORDER BY s.id ASC LIMIT %s;
                    """,
                    (limit,),
                )
            else:
                cur.execute(
                    """
                    SELECT s.id, s.user_id, u.username, u.full_name, s.file_id, s.caption, s.status, s.is_vip_pool
                    FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo' ORDER BY s.id DESC LIMIT %s;
                    """,
                    (limit,),
                )
            rows = cur.fetchall()
            if not only_pending:
                rows.reverse()
            return rows


def get_pending_media_for_admin(limit: int = 25) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.file_id, s.caption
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
                "UPDATE submissions SET status = 'approved', is_vip_pool = %s WHERE id = %s;",
                (vip_pool, submission_id),
            )
            if reward > 0:
                cur.execute(
                    "UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;",
                    (reward, target_user_id),
                )
            return True, target_user_id, media_type, file_id, caption, reward


async def approve_single_submission(
    bot: Bot,
    submission_id: int,
    notify_user: bool = True,
    vip_pool: bool = False,
) -> tuple[bool, float, bool]:
    ok, target_user_id, media_type, file_id, caption, reward = await run_db(
        approve_submission_and_get_media,
        submission_id,
        None,
        vip_pool,
    )
    if not ok:
        return False, 0.0, False
    shared = await publish_to_channel(bot, submission_id, media_type, file_id, caption)
    if notify_user and target_user_id:
        try:
            pool_txt = " (VIP Havuza Eklendi)" if vip_pool else ""
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} onaylandi{pool_txt} ve +{fmt_pts(reward)} puan eklendi.",
            )
        except Exception as exc:
            logger.warning("Onay bildirimi gonderilemedi: %s", exc)
    return True, reward, shared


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
    channel_caption = caption or f"Gonderi #{submission_id}"
    try:
        if media_type == "video":
            await bot.send_video(chat_id=channel_id, video=file_id, caption=channel_caption, protect_content=True, request_timeout=180)
        else:
            await bot.send_photo(chat_id=channel_id, photo=file_id, caption=channel_caption, protect_content=True)
        return True
    except Exception as exc:
        logger.warning("Kanala paylasim hatasi (#%s): %s", submission_id, exc)
        return False


def build_moderation_keyboard(
    submission_id: int,
    media_type: str = "photo",
    owner_user_id: int | None = None,
) -> InlineKeyboardMarkup:
    pts_str = fmt_pts(get_reward_for_media(media_type))
    rows = [
        [
            InlineKeyboardButton(text=f"Onayla (+{pts_str})", callback_data=f"approve:{submission_id}:{pts_str}"),
            InlineKeyboardButton(text="VIP", callback_data=f"approve_vip:{submission_id}:{pts_str}"),
            InlineKeyboardButton(text="Reddet", callback_data=f"reject:{submission_id}"),
        ]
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


# --- GRUPLU MENULER & ACIKLAMALAR ---
def build_user_main_menu_keyboard(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Oyunlar", callback_data="menu:games"),
            InlineKeyboardButton(text="Galeri ve Nadir", callback_data="menu:gallery"),
        ],
        [
            InlineKeyboardButton(text="Gorevler ve Puan", callback_data="menu:rewards"),
            InlineKeyboardButton(text="Profil ve Destek", callback_data="menu:profile_sup"),
        ],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton(text="Admin Paneli", callback_data="menu:admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_games_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=f"Sans Kutusu ({fmt_pts(BOX_COST_POINTS)}p)", callback_data="game:box"),
            InlineKeyboardButton(text=f"Cark / Carpan ({fmt_pts(WHEEL_COST_POINTS)}p)", callback_data="game:wheel"),
        ],
        [
            InlineKeyboardButton(text=f"Sayi Sec ({fmt_pts(NUMBER_PICK_COST_POINTS)}p)", callback_data="game:numpick"),
            InlineKeyboardButton(text=f"Botu Azdir ({fmt_pts(AROUSE_GAME_COST_POINTS)}p)", callback_data="game:arouse"),
        ],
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
        [InlineKeyboardButton(text="Gonderilerim", callback_data="gal:mysubs")],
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
            InlineKeyboardButton(text="Puan Transfer", callback_data="rew:transfer_info"),
        ],
    ]
    return with_back(rows, "menu:main")


def build_profile_support_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="Profilim", callback_data="psup:profile"),
            InlineKeyboardButton(text="Kurallar", callback_data="psup:rules"),
        ],
        [InlineKeyboardButton(text="Destek / Yorum", callback_data="psup:support")],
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
            InlineKeyboardButton(text="Azdirici", callback_data="apanel:arouse_list"),
        ],
        [
            InlineKeyboardButton(text="Bekleyen Silmeler", callback_data="apanel:pending_del"),
            InlineKeyboardButton(text="Acik Destekler", callback_data="apanel:open_tickets"),
        ],
        [
            InlineKeyboardButton(text="Kullanici ve VIP", callback_data="apanel:users"),
            InlineKeyboardButton(text="Banlilar", callback_data="apanel:banned_list"),
        ],
        [
            InlineKeyboardButton(text="Galeri Gecmisi", callback_data="apanel:gallery_hist"),
            InlineKeyboardButton(text="Foto No Gecmisi", callback_data="apanel:photo_lookup"),
        ],
        [
            InlineKeyboardButton(text="Random Dagitim", callback_data="apanel:random_dist"),
            InlineKeyboardButton(text="Hediye Gonder (5 Yeni)", callback_data="apanel:gift_menu"),
        ],
        [
            InlineKeyboardButton(text="Hedef Ayarla", callback_data="apanel:goal_menu"),
            InlineKeyboardButton(text="Duyuru / Kanal", callback_data="apanel:sys_menu"),
        ],
        [InlineKeyboardButton(text="Puanlari Sifirla?", callback_data="apanel:reset_ask")],
    ]
    return with_back(rows, "menu:main")


def build_user_manage_keyboard(target_uid: int, is_banned: bool, is_vip: bool) -> InlineKeyboardMarkup:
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
    rows = [
        [
            InlineKeyboardButton(text="Mesaj At", callback_data=f"umg:dm:{target_uid}"),
            ban_btn,
        ],
        [
            vip_btn,
            InlineKeyboardButton(text="Gecmisini Gor", callback_data=f"kh_pick:{target_uid}:{DEFAULT_HISTORY_LIMIT}"),
        ],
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
        [
            [
                InlineKeyboardButton(text="Sikayet", callback_data="supcat:sikayet"),
                InlineKeyboardButton(text="Destek", callback_data="supcat:destek"),
                InlineKeyboardButton(text="Yorum / Oneri", callback_data="supcat:yorum"),
            ]
        ],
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
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Azdirici", callback_data=f"averdict:{game_sub_id}:azdirici"),
                InlineKeyboardButton(text="Memnun Edici", callback_data=f"averdict:{game_sub_id}:memnun"),
                InlineKeyboardButton(text="Cok Kotu", callback_data=f"averdict:{game_sub_id}:kotu"),
            ]
        ]
    )


def build_reset_confirm_keyboard() -> InlineKeyboardMarkup:
    return with_back(
        [
            [
                InlineKeyboardButton(text="Evet, Sifirla", callback_data="apanel:reset_yes"),
                InlineKeyboardButton(text="Vazgec", callback_data="apanel:reset_no"),
            ]
        ],
        "menu:admin",
    )


def build_channel_menu_keyboard(current_channel_id: int | None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="Durumu Yenile", callback_data="chm:status"),
            InlineKeyboardButton(text="Kanali Kapat", callback_data="chm:off"),
        ]
    ]
    if current_channel_id is not None:
        rows.append([InlineKeyboardButton(text=f"Kanal ({current_channel_id}) Aktif", callback_data=f"chm:set:{current_channel_id}")])
    return with_back(rows, "menu:admin")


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


def build_recent_users_keyboard(
    users: list[tuple[int, str | None, str | None, float, bool, bool]],
    next_prefix: str = "uact",
    limit: int = DEFAULT_HISTORY_LIMIT,
) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    rows: list[list[InlineKeyboardButton]] = []
    for uid, uname, fname, pts, banned, is_vip in users:
        tags = (" [VIP]" if is_vip else "") + (" [YASAKLI]" if banned else "")
        label = f"{fmt_telegram_name(uid, uname, fname)} ({fmt_pts(pts)}p){tags}"[:48]
        cb = f"{next_prefix}:{uid}:{safe_limit}" if next_prefix == "kh_pick" else f"{next_prefix}:{uid}"
        rows.append([InlineKeyboardButton(text=label, callback_data=cb)])
    if next_prefix == "uact":
        rows.append([InlineKeyboardButton(text="ID / @Kullanici Adi ile Ara", callback_data="uact_lookup")])
    return with_back(rows, "menu:admin")


def build_kisi_gecmis_keyboard(target_user_id: int, limit: int) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    return with_back(
        [
            [
                InlineKeyboardButton(text="Havuza Eklenen (Foto)", callback_data=f"kh:up:{target_user_id}:{safe_limit}"),
                InlineKeyboardButton(text="Havuzdan Alinan (Foto)", callback_data=f"kh:rec:{target_user_id}:{safe_limit}"),
            ],
            [
                InlineKeyboardButton(text="Havuza Eklenen (Liste)", callback_data=f"kh:up_txt:{target_user_id}:{safe_limit}"),
                InlineKeyboardButton(text="Havuzdan Alinan (Liste)", callback_data=f"kh:rec_txt:{target_user_id}:{safe_limit}"),
            ],
        ],
        "apanel:users",
    )


def build_gecmis_period_keyboard(limit: int) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    return with_back(
        [
            [
                InlineKeyboardButton(text="Son 10 Dk", callback_data=f"gh_p:10m:{safe_limit}"),
                InlineKeyboardButton(text="Son 1 Saat", callback_data=f"gh_p:1h:{safe_limit}"),
                InlineKeyboardButton(text="Son 2 Saat", callback_data=f"gh_p:2h:{safe_limit}"),
            ],
            [
                InlineKeyboardButton(text="Son 1 Gun", callback_data=f"gh_p:1d:{safe_limit}"),
                InlineKeyboardButton(text="Son 7 Gun", callback_data=f"gh_p:7d:{safe_limit}"),
                InlineKeyboardButton(text="Tum Zamanlar", callback_data=f"gh_p:all:{safe_limit}"),
            ],
        ],
        "menu:admin",
    )


def build_gecmis_direction_keyboard(period_key: str, limit: int) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    return with_back(
        [
            [
                InlineKeyboardButton(text="Havuza Eklenen (Foto)", callback_data=f"gh_d:{period_key}:up:{safe_limit}"),
                InlineKeyboardButton(text="Havuzdan Cikan (Foto)", callback_data=f"gh_d:{period_key}:out:{safe_limit}"),
            ],
            [
                InlineKeyboardButton(text="Havuza Eklenen (Liste)", callback_data=f"gh_d:{period_key}:up_txt:{safe_limit}"),
                InlineKeyboardButton(text="Havuzdan Cikan (Liste)", callback_data=f"gh_d:{period_key}:out_txt:{safe_limit}"),
            ],
        ],
        "apanel:gallery_hist",
    )


def build_share_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if GROUP_INVITE_LINK.startswith(("http://", "https://", "tg://")):
        rows.append([InlineKeyboardButton(text="Gruba Git / Davet Linki", url=GROUP_INVITE_LINK)])
    rows.append([InlineKeyboardButton(text=f"Grubu Paylastim (+{fmt_pts(SHARE_REWARD_POINTS)} Puan)", callback_data="claim_share")])
    return with_back(rows, "menu:rewards")


# --- ARKA PLAN RANDOM DAGITIM WORKER ---
async def random_broadcast_worker(bot: Bot) -> None:
    while True:
        is_running, interval_minutes, target_count = await run_db(get_random_dist_state)
        if is_running:
            try:
                recipients = await run_db(get_active_recipient_user_ids)
                photos = await run_db(get_random_approved_photos_batch, max(1, target_count))
                if recipients and photos:
                    chosen_users = random.sample(recipients, k=min(target_count, len(recipients)))
                    for idx, uid in enumerate(chosen_users):
                        sub_id, file_id, caption, _, _, _ = photos[idx % len(photos)]
                        try:
                            await bot.send_photo(
                                chat_id=uid,
                                photo=file_id,
                                caption=(f"Grup Canliligi - Galeri #{sub_id}" + (f"\n{caption}" if caption else ""))[:1024],
                                protect_content=True,
                            )
                            await run_db(record_gallery_sent, recipient_user_id=uid, submission_id=sub_id)
                            await asyncio.sleep(0.25)
                        except Exception as exc:
                            logger.warning("Random dagitim gonderilemedi (%s): %s", uid, exc)
            except Exception as exc:
                logger.warning("Random dagitim dongusu hatasi: %s", exc)

        await asyncio.sleep(max(10, interval_minutes * 60))


# --- YARDIMCI AKISLAR ---
async def _deliver_rare_vip_photo(bot: Bot, chat_id: int, user_id: int) -> None:
    if not await run_db(is_user_vip, user_id):
        await bot.send_message(
            chat_id=chat_id,
            text=f"Nadir Butonu:\n{RARE_BUTTON_DESCRIPTION}",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    vip_cnt = await run_db(get_approved_vip_photo_count)
    if vip_cnt == 0:
        await bot.send_message(
            chat_id=chat_id,
            text="Nadir (VIP) havuzda henuz onaylanmis ozel fotograf bulunmuyor.",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    paid, rem_pts = await run_db(spend_points_atomic, user_id, VIP_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Nadir foto almak icin {fmt_pts(VIP_COST_POINTS)} puan gerekli. Mevcut puanin: {fmt_pts(rem_pts)}",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    item = await run_db(get_random_vip_photo, user_id)
    if not item:
        await run_db(adjust_user_points, user_id, VIP_COST_POINTS)
        await bot.send_message(chat_id=chat_id, text="Nadir havuzda foto bulunamadi, puanin iade edildi.")
        return

    sub_id, file_id, caption = item
    cap_txt = f"Nadir / VIP Foto #{sub_id} (-{fmt_pts(VIP_COST_POINTS)}p | Kalan: {fmt_pts(rem_pts)})" + (f"\n{caption}" if caption else "")
    try:
        await bot.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=cap_txt[:1024],
            protect_content=True,
            reply_markup=build_won_media_keyboard(sub_id),
        )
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
        return False, f"Standart havuzda henuz onaylanmis {label} bulunmuyor."
    paid, rem_pts = await run_db(spend_points_atomic, user_id, cost)
    if not paid:
        return False, f"{label.capitalize()} almak icin {fmt_pts(cost)} puan gerekli. Mevcut puanin: {fmt_pts(rem_pts)}"
    item = await run_db(get_random_standard_media, user_id, media_type)
    if not item:
        await run_db(adjust_user_points, user_id, cost)
        return False, f"Standart havuzda henuz onaylanmis {label} bulunmuyor."
    sub_id, file_id, caption = item
    txt = f"{label.capitalize()} #{sub_id} (-{fmt_pts(cost)}p | Kalan: {fmt_pts(rem_pts)})" + (f"\n{caption}" if caption else "")
    try:
        if media_type == "video":
            await bot.send_video(chat_id=chat_id, video=file_id, caption=txt[:1024], protect_content=True, reply_markup=build_won_media_keyboard(sub_id), request_timeout=180)
        else:
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=txt[:1024], protect_content=True, reply_markup=build_won_media_keyboard(sub_id))
        await run_db(record_gallery_sent, recipient_user_id=user_id, submission_id=sub_id)
        return True, ""
    except Exception:
        await run_db(adjust_user_points, user_id, cost)
        raise


async def _run_mystery_box(bot: Bot, chat_id: int, user_id: int) -> None:
    paid, rem_pts = await run_db(spend_points_atomic, user_id, BOX_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Sans Kutusu aciklamasi: {fmt_pts(BOX_COST_POINTS)} puan ile %20 kazanma sansi (Mega +6p, Buyuk +4p, Ucretsiz Foto) veya -0.5/-1/-2p ceza.\nMevcut puanin: {fmt_pts(rem_pts)}",
            reply_markup=with_back([[InlineKeyboardButton(text=f"Tekrar Dene ({fmt_pts(BOX_COST_POINTS)}p)", callback_data="game:box")]], "menu:games"),
        )
        return

    await run_db(increment_game_plays, user_id)
    roll = random.random()
    if roll < 0.05:
        pts = await run_db(adjust_user_points, user_id, 6.0)
        msg = f"Sans Kutusu! MEGA IKRAMIYE (+6 puan). Yeni puanin: {fmt_pts(pts)}"
    elif roll < 0.12:
        pts = await run_db(adjust_user_points, user_id, 4.0)
        msg = f"Sans Kutusu! BUYUK ODUL (+4 puan). Yeni puanin: {fmt_pts(pts)}"
    elif roll < 0.20:
        item = await run_db(get_random_standard_media, user_id, "photo")
        if item:
            sub_id, file_id, caption = item
            await bot.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=(f"Sans Kutusu! Ucretsiz Foto #{sub_id}" + (f"\n{caption}" if caption else ""))[:1024],
                protect_content=True,
                reply_markup=with_back([[InlineKeyboardButton(text=f"Tekrar Dene ({fmt_pts(BOX_COST_POINTS)}p)", callback_data="game:box")]], "menu:games"),
            )
            await run_db(record_gallery_sent, recipient_user_id=user_id, submission_id=sub_id)
            return
        pts = await run_db(adjust_user_points, user_id, 2.5)
        msg = f"Sans Kutusu! Bonus +2.5 puan. Yeni puanin: {fmt_pts(pts)}"
    elif roll < 0.45:
        pts = await run_db(adjust_user_points, user_id, -0.5)
        msg = f"Sans Kutusu! Hafif ceza (-0.5p, giris -{fmt_pts(BOX_COST_POINTS)}p). Puanin: {fmt_pts(pts)}"
    elif roll < 0.75:
        pts = await run_db(adjust_user_points, user_id, -1.0)
        msg = f"Sans Kutusu! Standart ceza (-1p, giris -{fmt_pts(BOX_COST_POINTS)}p). Puanin: {fmt_pts(pts)}"
    else:
        pts = await run_db(adjust_user_points, user_id, -2.0)
        msg = f"Sans Kutusu! Agir ceza (-2p, giris -{fmt_pts(BOX_COST_POINTS)}p). Puanin: {fmt_pts(pts)}"

    await bot.send_message(
        chat_id=chat_id,
        text=msg,
        reply_markup=with_back([[InlineKeyboardButton(text=f"Tekrar Dene ({fmt_pts(BOX_COST_POINTS)}p)", callback_data="game:box")]], "menu:games"),
    )


async def _run_wheel_game(bot: Bot, chat_id: int, user_id: int) -> None:
    paid, rem_pts = await run_db(spend_points_atomic, user_id, WHEEL_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Cark / Carpan aciklamasi: {fmt_pts(WHEEL_COST_POINTS)} puan yatirip 0x, 0.5x, 1.5x, 2x veya 3x carpan kazanirsin.\nMevcut puanin: {fmt_pts(rem_pts)}",
            reply_markup=with_back([[InlineKeyboardButton(text=f"Tekrar Cevir ({fmt_pts(WHEEL_COST_POINTS)}p)", callback_data="game:wheel")]], "menu:games"),
        )
        return

    await run_db(increment_game_plays, user_id)
    mult = random.choices([0.0, 0.5, 1.5, 2.0, 3.0], weights=[30, 25, 22, 15, 8], k=1)[0]
    won = round(WHEEL_COST_POINTS * mult, 2)
    pts = await run_db(adjust_user_points, user_id, won)
    await bot.send_message(
        chat_id=chat_id,
        text=f"Cark sonucu: {mult:g}x -> +{fmt_pts(won)} puan (giris -{fmt_pts(WHEEL_COST_POINTS)}p). Guncel puanin: {fmt_pts(pts)}",
        reply_markup=with_back([[InlineKeyboardButton(text=f"Tekrar Cevir ({fmt_pts(WHEEL_COST_POINTS)}p)", callback_data="game:wheel")]], "menu:games"),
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
            text=f"Sayi Sec aciklamasi: {fmt_pts(NUMBER_PICK_COST_POINTS)} puan verip bir sayi yazarsin, o sayidaki medyayi kazanirsin.\nMevcut puanin: {fmt_pts(rem_pts)}",
            reply_markup=with_back([], "menu:games"),
        )
        return
    clear_pending_for_user(user_id)
    pending_number_pick_user.add(user_id)
    await run_db(increment_game_plays, user_id)
    await bot.send_message(
        chat_id=chat_id,
        text=f"{fmt_pts(NUMBER_PICK_COST_POINTS)} puan alindi! Galeriden 1 ile {total} arasinda bir sayi yaz:",
        reply_markup=with_back([], "menu:games"),
    )


async def _start_arouse_game_flow(bot: Bot, chat_id: int, user_id: int) -> None:
    paid, rem_pts = await run_db(spend_points_atomic, user_id, AROUSE_GAME_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"{AROUSE_GAME_DESCRIPTION}\nGiris ucreti: {fmt_pts(AROUSE_GAME_COST_POINTS)} puan. Mevcut puanin: {fmt_pts(rem_pts)}",
            reply_markup=with_back([], "menu:games"),
        )
        return
    clear_pending_for_user(user_id)
    pending_arouse_media_user.add(user_id)
    await run_db(increment_game_plays, user_id)
    await bot.send_message(
        chat_id=chat_id,
        text=f"{AROUSE_GAME_DESCRIPTION}\n\n{fmt_pts(AROUSE_GAME_COST_POINTS)} puan alindi. Simdi fotograf veya video gonder:",
        reply_markup=with_back([], "menu:games"),
    )


async def _show_photo_history_by_number(bot: Bot, chat_id: int, sub_id: int) -> None:
    res = await run_db(get_photo_history_by_number, sub_id)
    if not res:
        await bot.send_message(
            chat_id=chat_id,
            text=f"#{sub_id} numarali fotograf bulunamadi.",
            reply_markup=with_back([], "menu:admin"),
        )
        return

    sub_row, deliveries = res
    _, file_id, caption, status, is_vip_pool, o_uid, o_uname, o_fname, created_at = sub_row
    owner_str = fmt_user_with_username(int(o_uid), o_uname, o_fname) if o_uid else "-"
    eklenme_saati = created_at.strftime("%d.%m.%Y %H:%M:%S") if hasattr(created_at, "strftime") else str(created_at)

    lines = [
        f"Fotograf Gecmisi - No: #{sub_id}",
        f"Durum: {status} | Havuz: {'VIP' if is_vip_pool else 'Standart'}",
        f"Ekleyen: {owner_str}",
        f"Eklenme: {eklenme_saati}",
        f"Not: {caption or '-'}",
        f"Atildigi Kisi Sayisi: {len(deliveries)}",
    ]
    for r_uid, r_uname, r_fname, sent_at in deliveries:
        ts = sent_at.strftime("%d.%m.%Y %H:%M:%S") if hasattr(sent_at, "strftime") else str(sent_at)
        lines.append(f"- {fmt_user_with_username(int(r_uid), r_uname, r_fname)} | Saat: {ts}")

    full_text = "\n".join(lines)
    if len(full_text) <= 1024:
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=full_text, reply_markup=with_back([], "menu:admin"))
    else:
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=f"Fotograf No: #{sub_id}")
        for idx in range(0, len(full_text), 3800):
            await bot.send_message(
                chat_id=chat_id,
                text=full_text[idx : idx + 3800],
                reply_markup=with_back([], "menu:admin") if idx + 3800 >= len(full_text) else None,
            )


async def _send_banned_users_screen(bot: Bot, chat_id: int, page: int = 0, edit_msg: Message | None = None) -> None:
    rows, total_cnt = await run_db(get_banned_users_page, page=page, page_size=8)
    btns: list[list[InlineKeyboardButton]] = []
    if not rows:
        txt = "Toplu Banli Listesi: Su anda yasakli kullanici yok."
    else:
        lines = [f"Toplu Banli Kullanicilar (Toplam: {total_cnt}):"]
        for uid, uname, fname, pts in rows:
            lines.append(f"- {fmt_user_with_username(uid, uname, fname)} ({fmt_pts(pts)}p)")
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
        await edit_msg.edit_text(txt, reply_markup=kb)
    else:
        await bot.send_message(chat_id=chat_id, text=txt, reply_markup=kb)


async def _send_gallery_hist_by_count(bot: Bot, chat_id: int, hist_type: str, count: int) -> None:
    now = datetime.now(timezone.utc)
    if hist_type == "added":
        rows = await run_db(get_all_uploaded_photos_since, now - timedelta(days=36500), count)
        if not rows:
            await bot.send_message(chat_id=chat_id, text="Havuza eklenen resim bulunamadi.", reply_markup=with_back([], "apanel:gallery_hist"))
            return
        await bot.send_message(chat_id=chat_id, text=f"Havuza Eklenenler ({len(rows)} adet gonderiliyor):")
        for sub_id, file_id, caption, status, o_uid, o_user, o_name, created_at in rows:
            ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            cap = f"[Eklenen] #{sub_id} ({status})\nEkleyen: {fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid else '-'}\nTarih: {ts}" + (f"\nNot: {caption}" if caption else "")
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap[:1024])
            await asyncio.sleep(0.25)
    else:
        rows = await run_db(get_all_sent_photos_since, now - timedelta(days=36500), count)
        if not rows:
            await bot.send_message(chat_id=chat_id, text="Havuzdan cikan resim bulunamadi.", reply_markup=with_back([], "apanel:gallery_hist"))
            return
        await bot.send_message(chat_id=chat_id, text=f"Havuzdan Cikanlar ({len(rows)} adet gonderiliyor):")
        for _, sub_id, file_id, caption, r_uid, r_user, r_name, o_uid, o_user, o_name, sent_at in rows:
            ts = sent_at.strftime("%d.%m.%Y %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
            cap = f"[Cikan] Galeri #{sub_id}\nAlan: {fmt_user_with_username(int(r_uid), r_user, r_name) if r_uid else '-'}\nEkleyen: {fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid else '-'}\nTarih: {ts}" + (f"\nNot: {caption}" if caption else "")
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap[:1024])
            await asyncio.sleep(0.25)


async def _send_random_dist_menu(bot: Bot, chat_id: int, edit_msg: Message | None = None) -> None:
    is_running, interval_min, target_cnt = await run_db(get_random_dist_state)
    durum = "CALISIYOR" if is_running else "DURDURULDU"
    txt = (
        "Random Dagitim Paneli:\n"
        f"- Durum: {durum}\n"
        f"- Aralık: Her {interval_min} dakikada bir\n"
        f"- Kisi Sayisi: {target_cnt} kisi\n\n"
        "Aciklama: Durdur diyene kadar belirlenen dakika araliginda secilen kisi sayisina rastgele resim gonderir."
    )
    kb = build_random_dist_keyboard(is_running)
    if edit_msg:
        await edit_msg.edit_text(txt, reply_markup=kb)
    else:
        await bot.send_message(chat_id=chat_id, text=txt, reply_markup=kb)


async def _build_stats_text() -> str:
    s = await run_db(get_bot_stats)
    ch = await run_db(get_target_channel_id)
    goal = await run_db(get_gallery_goal)
    return (
        "Bot Istatistikleri:\n"
        f"- Kullanici: {s['total_users']} (Yasakli: {s['banned_users']}, VIP: {s['vip_users']})\n"
        f"- Toplam puan: {fmt_pts(s['total_points'])}\n"
        f"- Standart onayli: {s['approved_photos']} foto, {s['approved_videos']} video | VIP foto: {s['vip_photos']}\n"
        f"- Bekleyen: {s['pending_subs']} | Azdirici bekleyen: {s['pending_arouse']}\n"
        f"- Bekleyen silme: {s['pending_deletes']} | Acik destek: {s['open_tickets']}\n"
        f"- Galeri hedefi: {s['approved_photos'] + s['vip_photos']}/{goal} | Kanal: {ch or 'Yok'}"
    )


async def _send_pending_arouse_to_admin(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_arouse_submissions, 20)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen azdirici oyun medyasi yok.", reply_markup=with_back([], "menu:admin"))
        return
    for game_sub_id, uid, uname, fname, m_type, file_id, caption, created_at in rows:
        ts = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        info = f"Azdirici #{game_sub_id} ({m_type})\nGonderen: {fmt_user_with_username(int(uid), uname, fname)}\nTarih: {ts}\nNot: {caption or '-'}"
        kb = build_arouse_verdict_keyboard(int(game_sub_id))
        if m_type == "video":
            await bot.send_video(chat_id=chat_id, video=file_id, caption=info[:1024], reply_markup=kb, request_timeout=180)
        else:
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_pending_media_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_media_for_admin, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Onay bekleyen icerik yok.", reply_markup=with_back([], "menu:admin"))
        return
    for sub_id, uid, username, full_name, media_type, file_id, caption in rows:
        info = f"Bekleyen #{sub_id} [{media_type}]\nGonderen: {fmt_telegram_name(int(uid), username, full_name)} (ID:{uid})\nNot: {caption or '-'}"
        kb = build_moderation_keyboard(int(sub_id), media_type, owner_user_id=int(uid))
        if media_type == "video":
            await bot.send_video(chat_id=chat_id, video=file_id, caption=info[:1024], reply_markup=kb, request_timeout=180)
        else:
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_pending_delete_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_delete_photos, 25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen silme talebi yok.", reply_markup=with_back([], "menu:admin"))
        return
    for req_id, sub_id, req_uid, req_user, req_name, reason, file_id, caption, sub_status in rows:
        info = f"Silme Talebi #{req_id} | Gonderi #{sub_id} ({sub_status})\nTalep Eden: {fmt_telegram_name(int(req_uid), req_user, req_name)}\nSebep: {reason}\nNot: {caption or '-'}"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(text="Silmeyi Onayla", callback_data=f"delapprove:{req_id}"),
                InlineKeyboardButton(text="Reddet", callback_data=f"delreject:{req_id}"),
            ]]
        )
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=info[:1024], reply_markup=kb)
        await asyncio.sleep(0.25)


async def _send_gift_batch_5(bot: Bot, chat_id: int) -> None:
    photos = await run_db(get_next_ungifted_random_photos, GIFT_BATCH_SIZE)
    if not photos:
        await bot.send_message(chat_id=chat_id, text="Hediye edilecek yeni onayli foto kalmadi.", reply_markup=with_back([], "menu:admin"))
        return
    last_id: int | None = None
    for sub_id, file_id, caption in photos:
        last_id = sub_id
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"#{sub_id} Tum Uyeleri Hediye Et", callback_data=f"giftnow:{sub_id}")]])
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=(f"Hediye Adayi #{sub_id}\nNot: {caption or '-'}")[:1024], reply_markup=kb)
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
    cap = "\n".join([x for x in [f"Hediye #{sub_id}", custom_note or orig_cap] if x])[:1024]
    sent = 0
    for uid in user_ids:
        try:
            await bot.send_photo(chat_id=uid, photo=file_id, caption=cap, protect_content=True)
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
    lbl = fmt_user_with_username(summary[0], summary[1], summary[2]) if summary else f"ID:{target_uid}"
    await bot.send_message(
        chat_id=chat_id,
        text=f"{lbl} icin tek mesajlik sohbet ekranini actim. Yazdigin mesaj gidince ekran kapanir; kullanici yazinca geri gelir.",
        reply_markup=with_back([], "menu:admin"),
    )


async def _send_user_submissions_visual(bot: Bot, chat_id: int, user_id: int) -> None:
    rows = await run_db(get_user_submissions_detailed, user_id, 10)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Henuz gonderin yok.", reply_markup=with_back([], "menu:gallery"))
        return
    for sub_id, media_type, file_id, caption, status, is_vip in rows:
        cap = f"{media_type.upper()} #{sub_id} | {status}" + (" [VIP]" if is_vip else "") + (f"\n{caption}" if caption else "")
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Silme Talebi", callback_data=f"delpick:{sub_id}")]])
        if media_type == "video":
            await bot.send_video(chat_id=chat_id, video=file_id, caption=cap[:1024], reply_markup=kb, request_timeout=180)
        else:
            await bot.send_photo(chat_id=chat_id, photo=file_id, caption=cap[:1024], reply_markup=kb)
        await asyncio.sleep(0.2)


# --- KOMUTLAR ---
@router.message(Command("start", "yardim"))
async def cmd_start(message: Message) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    if await run_db(is_user_banned, uid):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, uid, message.from_user.username, message.from_user.full_name)
    is_adm = uid == ADMIN_ID
    txt = (
        f"Selam {message.from_user.full_name}!\n"
        "Asagidaki gruplu menulerden oyun, galeri/nadir, gorev/puan ve profil islemlerine ulasabilirsin."
    )
    if is_adm:
        txt += (
            "\n\nAdmin Komutlari:\n"
            "/panel - Admin paneli\n"
            "/banliste - Toplu banli listesi\n"
            "/yasakkaldir <id> - Yasak kaldir\n"
            "/vip <yap|cikar> <id|@user> - VIP yetki\n"
            "/galerigecmis - Eklenen/Cikan gecmisi\n"
            "/foton <no> - Foto numarasi ile gecmis\n"
            "/randomdagitim - Random dagitim paneli\n"
            "/azdirici - Azdirici oyun listesi"
        )
    await message.answer(txt, reply_markup=build_user_main_menu_keyboard(is_admin=is_adm))


@router.message(Command("panel", "admin"))
async def cmd_admin_panel(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await message.answer("Admin Paneli:", reply_markup=build_admin_panel_keyboard())


@router.message(Command("banliste"))
async def cmd_ban_list(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await _send_banned_users_screen(bot, message.chat.id, page=0)


@router.message(Command("yasakkaldir"))
async def cmd_unban(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /yasakkaldir <kullanici_id>")
        return
    uid = int(parts[1])
    await run_db(set_user_ban, uid, False)
    await message.answer(f"{uid} ID'li kullanicinin yasagi kaldirildi.")


@router.message(Command("yasakla"))
async def cmd_ban(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /yasakla <kullanici_id>")
        return
    uid = int(parts[1])
    if uid == ADMIN_ID:
        await message.answer("Admin yasaklanamaz.")
        return
    await run_db(set_user_ban, uid, True)
    await message.answer(f"{uid} ID'li kullanici yasaklandi.")


@router.message(Command("vip"))
async def cmd_vip(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) < 3 or parts[1].lower() not in ("yap", "cikar"):
        await message.answer("Kullanim: /vip yap <id|@kullaniciadi> veya /vip cikar <id|@kullaniciadi>")
        return
    target = await run_db(resolve_user_by_query, parts[2])
    if not target:
        await message.answer("Kullanici bulunamadi.")
        return
    make_vip = parts[1].lower() == "yap"
    await run_db(set_user_vip, target[0], make_vip)
    durum = "VIP yapildi" if make_vip else "VIP uyelikten cikarildi"
    await message.answer(f"{fmt_user_with_username(target[0], target[1], target[2])} -> {durum}.")


@router.message(Command("galerigecmis"))
async def cmd_gal_hist(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "Galeri Gecmisi: Havuza eklenen veya havuzdan cikan resimleri sec, ardindan kac adet gonderilecegini yaz.",
        reply_markup=with_back(
            [
                [InlineKeyboardButton(text="Havuza Eklenenler", callback_data="gal_hist:added")],
                [InlineKeyboardButton(text="Havuzdan Cikanlar", callback_data="gal_hist:removed")],
            ],
            "menu:admin",
        ),
    )


@router.message(Command("foton"))
async def cmd_foton(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) == 2 and parts[1].isdigit():
        await _show_photo_history_by_number(bot, message.chat.id, int(parts[1]))
        return
    clear_pending_for_user(ADMIN_ID)
    pending_photo_lookup_admin.add(ADMIN_ID)
    await message.answer("Sorgulamak istedigin fotograf numarasini yaz:", reply_markup=with_back([], "menu:admin"))


@router.message(Command("randomdagitim"))
async def cmd_random_dist(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await _send_random_dist_menu(bot, message.chat.id)


@router.message(Command("azdirici"))
async def cmd_azdirici(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await _send_pending_arouse_to_admin(bot, message.chat.id)


@router.message(Command("puan"))
async def cmd_puan(message: Message) -> None:
    if not message.from_user:
        return
    pts = await run_db(get_user_points, message.from_user.id)
    await message.answer(f"Guncel puanin: {fmt_pts(pts)}", reply_markup=with_back([], "menu:main"))


@router.message(Command("kutu"))
async def cmd_kutu(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    await _run_mystery_box(bot, message.chat.id, message.from_user.id)


@router.message(Command("sayisec"))
async def cmd_sayisec(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    await _start_number_pick_flow(bot, message.chat.id, message.from_user.id)


@router.message(Command("botuazdir"))
async def cmd_botuazdir(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    await _start_arouse_game_flow(bot, message.chat.id, message.from_user.id)


@router.message(Command("gunluk"))
async def cmd_gunluk(message: Message) -> None:
    if not message.from_user:
        return
    _, _, msg = await run_db(claim_daily_reward, message.from_user.id)
    await message.answer(msg, reply_markup=with_back([], "menu:rewards"))


@router.message(Command("paylas"))
async def cmd_paylas(message: Message) -> None:
    if not message.from_user:
        return
    await message.answer(
        f"Grubu paylas ve +{fmt_pts(SHARE_REWARD_POINTS)} puan kazan!\nDavet linki: {GROUP_INVITE_LINK}",
        reply_markup=build_share_keyboard(),
    )


# --- CALLBACK ROUTER ---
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

    # Kullanici / Genel Menuler
    if data == "menu:main":
        clear_pending_for_user(uid)
        await callback.answer()
        if msg:
            await msg.edit_text("Ana Menu:", reply_markup=build_user_main_menu_keyboard(is_admin=(uid == ADMIN_ID)))
        return

    if data == "menu:games":
        clear_pending_for_user(uid)
        await callback.answer()
        txt = (
            "Oyunlar Menusu (Her butonda ucret ve kural aciklamasi yer alir):\n"
            f"- Sans Kutusu ({fmt_pts(BOX_COST_POINTS)}p): %20 kazanma sansi (Mega +6p, Buyuk +4p, Ucretsiz Foto) / ceza riski\n"
            f"- Cark / Carpan ({fmt_pts(WHEEL_COST_POINTS)}p): 0x, 0.5x, 1.5x, 2x veya 3x carpan\n"
            f"- Sayi Sec ({fmt_pts(NUMBER_PICK_COST_POINTS)}p): Sectigin sayidaki medyayi kazan\n"
            f"- Botu Azdir ({fmt_pts(AROUSE_GAME_COST_POINTS)}p): {AROUSE_GAME_DESCRIPTION}"
        )
        if msg:
            await msg.edit_text(txt, reply_markup=build_games_menu_keyboard())
        return

    if data == "menu:gallery":
        clear_pending_for_user(uid)
        await callback.answer()
        txt = (
            "Galeri ve Nadir Menusu:\n"
            f"- Fotograf ({fmt_pts(PHOTO_COST_POINTS)}p) / Video ({fmt_pts(VIDEO_COST_POINTS)}p): Standart onayli havuzdan ceker\n"
            f"- Nadir ({fmt_pts(VIP_COST_POINTS)}p): {RARE_BUTTON_DESCRIPTION}\n"
            "- Hedef / Gonderilerim: Galeri hedefini ve kendi gonderilerini gosterir"
        )
        if msg:
            await msg.edit_text(txt, reply_markup=build_gallery_menu_keyboard())
        return

    if data == "menu:rewards":
        clear_pending_for_user(uid)
        await callback.answer()
        txt = (
            "Gorevler ve Puan Menusu:\n"
            "- Gorevler: Gunluk/haftalik oyun ve onayli icerik gorevleri\n"
            f"- Gunluk (+{fmt_pts(DAILY_REWARD_POINTS)}p): 24 saatte bir gunluk odul ve seri bonusu\n"
            f"- Paylas (+{fmt_pts(SHARE_REWARD_POINTS)}p): 24 saatte bir grup paylasim odulu"
        )
        if msg:
            await msg.edit_text(txt, reply_markup=build_rewards_menu_keyboard())
        return

    if data == "menu:profile_sup":
        clear_pending_for_user(uid)
        await callback.answer()
        txt = "Profil ve Destek Menusu: Profil bilgilerini, kurallari gorebilir veya destek/yorum iletebilirsin."
        if msg:
            await msg.edit_text(txt, reply_markup=build_profile_support_keyboard())
        return

    # Oyunlar
    if data == "game:box":
        await callback.answer()
        await _run_mystery_box(bot, chat_id, uid)
        return

    if data == "game:wheel":
        await callback.answer()
        await _run_wheel_game(bot, chat_id, uid)
        return

    if data == "game:numpick":
        await callback.answer()
        await _start_number_pick_flow(bot, chat_id, uid)
        return

    if data == "game:arouse":
        await callback.answer()
        await _start_arouse_game_flow(bot, chat_id, uid)
        return

    # Galeri & Nadir
    if data.startswith("pick_media:"):
        m_type = data.split(":")[1]
        ok, err = await _deliver_standard_media(bot, uid, chat_id, m_type)
        if not ok:
            await callback.answer(err or "Islem basarisiz.", show_alert=True)
            return
        await callback.answer("Gonderildi.")
        return

    if data == "vip:rare_open":
        await callback.answer()
        await _deliver_rare_vip_photo(bot, chat_id, uid)
        return

    if data == "gal:goal":
        await callback.answer()
        std_cnt = await run_db(get_approved_standard_media_count, "photo")
        vip_cnt = await run_db(get_approved_vip_photo_count)
        goal = await run_db(get_gallery_goal)
        tot = std_cnt + vip_cnt
        await bot.send_message(
            chat_id=chat_id,
            text=f"Galeri Hedefi: {tot}/{goal} foto (Standart: {std_cnt}, VIP: {vip_cnt})",
            reply_markup=with_back([], "menu:gallery"),
        )
        return

    if data == "gal:mysubs":
        await callback.answer()
        await _send_user_submissions_visual(bot, chat_id, uid)
        return

    # Gorevler & Oduller
    if data == "rew:quests":
        await callback.answer()
        d_plays, w_plays, w_app = await run_db(get_quest_stats, uid)
        txt = (
            "Gunluk ve Haftalik Gorevler:\n"
            f"- Gunluk Oyun Gorevi (3 oyun): {min(d_plays, 3)}/3" + (" [Tamamlandi!]" if d_plays >= 3 else "") + "\n"
            f"- Haftalik Oyun Gorevi (10 oyun): {min(w_plays, 10)}/10" + (" [Tamamlandi!]" if w_plays >= 10 else "") + "\n"
            f"- Haftalik Onayli Icerik (3 onay): {min(w_app, 3)}/3" + (" [Tamamlandi!]" if w_app >= 3 else "")
        )
        await bot.send_message(chat_id=chat_id, text=txt, reply_markup=with_back([], "menu:rewards"))
        return

    if data == "rew:daily":
        _, _, status_msg = await run_db(claim_daily_reward, uid)
        await callback.answer(status_msg, show_alert=True)
        return

    if data == "rew:share":
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Grubu paylas ve +{fmt_pts(SHARE_REWARD_POINTS)} puan kazan!\nLink: {GROUP_INVITE_LINK}",
            reply_markup=build_share_keyboard(),
        )
        return

    if data == "claim_share":
        _, _, status_msg = await run_db(claim_share_reward, uid)
        await callback.answer(status_msg, show_alert=True)
        return

    if data == "rew:transfer_info":
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Puan Transferi: /puanver <id|@kullaniciadi> <puan> komutunu kullanabilirsin (Komisyon: {fmt_pts(TRANSFER_FEE_POINTS)}p).",
            reply_markup=with_back([], "menu:rewards"),
        )
        return

    # Profil & Destek
    if data == "psup:profile":
        await callback.answer()
        pts = await run_db(get_user_points, uid)
        vip_status = "VIP Uye" if await run_db(is_user_vip, uid) else "Standart Uye"
        rank, tot_u = await run_db(get_user_rank, uid)
        p_c, a_c, r_c = await run_db(get_user_submission_counts, uid)
        await bot.send_message(
            chat_id=chat_id,
            text=(
                f"Profil ({callback.from_user.full_name}):\n"
                f"- Puan: {fmt_pts(pts)} | Statu: {vip_status}\n"
                f"- Siralama: #{rank}/{tot_u}\n"
                f"- Gonderiler: Onayli {a_c} / Bekleyen {p_c} / Red {r_c}"
            ),
            reply_markup=with_back([], "menu:profile_sup"),
        )
        return

    if data == "psup:rules":
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Kurallar:\n- Standart foto/video cekim ucreti {fmt_pts(PHOTO_COST_POINTS)}p / {fmt_pts(VIDEO_COST_POINTS)}p.\n- Nadir Butonu: {RARE_BUTTON_DESCRIPTION}",
            reply_markup=with_back([], "menu:profile_sup"),
        )
        return

    if data == "psup:support":
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text="Destek / Sikayet / Yorum kategorisi sec:", reply_markup=build_support_category_keyboard())
        return

    if data.startswith("supcat:"):
        cat_key = data.split(":", 1)[1]
        cat_lbl = SUPPORT_CATEGORIES.get(cat_key, "Destek")
        clear_pending_for_user(uid)
        pending_support_category[uid] = cat_lbl
        await callback.answer()
        if msg:
            await msg.edit_text(f"[{cat_lbl}] secildi. Mesajini yaz:", reply_markup=with_back([], "menu:profile_sup"))
        return

    # Yorum & Silme Talebi
    if data.startswith("mcomment:"):
        sub_id = int(data.split(":")[1])
        clear_pending_for_user(uid)
        pending_user_media_comment_sub[uid] = sub_id
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text=f"Gonderi #{sub_id} icin yorumunu yaz:", reply_markup=with_back([], "menu:main"))
        return

    if data.startswith("delpick:"):
        sub_id = int(data.split(":")[1])
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text=f"Gonderi #{sub_id} silme sebebini sec:", reply_markup=build_delete_reason_keyboard(sub_id))
        return

    if data.startswith("delreason:"):
        _, sub_id_s, r_key = data.split(":")
        sub_id = int(sub_id_s)
        if r_key == "custom":
            clear_pending_for_user(uid)
            pending_custom_delete_sub[uid] = sub_id
            await callback.answer()
            await bot.send_message(chat_id=chat_id, text=f"Gonderi #{sub_id} silme sebebini yaz:", reply_markup=with_back([], "gal:mysubs"))
            return
        reason_txt = DELETE_REASONS.get(r_key, "Kaldirilmasini istiyorum")
        sub = await run_db(get_submission_for_user, sub_id, uid)
        if sub:
            req_id = await run_db(create_delete_request, sub_id, uid, reason_txt)
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=f"Silme Talebi #{req_id} | Gonderi #{sub_id}\nKullanici: {fmt_telegram_name(uid, callback.from_user.username, callback.from_user.full_name)}\nSebep: {reason_txt}",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[
                        InlineKeyboardButton(text="Silmeyi Onayla", callback_data=f"delapprove:{req_id}"),
                        InlineKeyboardButton(text="Reddet", callback_data=f"delreject:{req_id}"),
                    ]]
                ),
            )
        await callback.answer("Silme talebi admine iletildi.", show_alert=True)
        return

    # --- ADMIN ISLEMLERI ---
    if uid != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    if data == "menu:admin":
        clear_pending_for_user(ADMIN_ID)
        await callback.answer()
        if msg:
            await msg.edit_text("Admin Paneli:", reply_markup=build_admin_panel_keyboard())
        return

    if data in ("apanel:stats", "apanel:refresh"):
        await callback.answer("Tazelendi.")
        await bot.send_message(chat_id=chat_id, text=await _build_stats_text(), reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:pending_media":
        await callback.answer("Yukleniyor...")
        await _send_pending_media_batch(bot, chat_id)
        return

    if data == "apanel:arouse_list":
        await callback.answer("Yukleniyor...")
        await _send_pending_arouse_to_admin(bot, chat_id)
        return

    if data == "apanel:pending_del":
        await callback.answer("Yukleniyor...")
        await _send_pending_delete_batch(bot, chat_id)
        return

    if data == "apanel:open_tickets":
        tickets = await run_db(get_open_support_tickets, 20)
        await callback.answer()
        if not tickets:
            await bot.send_message(chat_id=chat_id, text="Acik destek kaydi yok.", reply_markup=with_back([], "menu:admin"))
            return
        for t_id, t_uid, t_un, t_fn, t_txt, t_dt in tickets:
            ts = t_dt.strftime("%d.%m.%Y %H:%M") if hasattr(t_dt, "strftime") else str(t_dt)
            await bot.send_message(
                chat_id=chat_id,
                text=f"Destek #{t_id} | {fmt_user_with_username(int(t_uid), t_un, t_fn)} | {ts}\n{t_txt}",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[
                        InlineKeyboardButton(text="Cevap Yaz", callback_data=f"supreply:{t_id}"),
                        InlineKeyboardButton(text="Bitir", callback_data=f"supclose:{t_id}"),
                    ]]
                ),
            )
        return

    if data == "apanel:users":
        recent = await run_db(get_recent_users, 8)
        await callback.answer()
        if msg:
            await msg.edit_text(
                "Kullanici ve VIP Yonetimi (Sec veya Ara):",
                reply_markup=build_recent_users_keyboard(recent, next_prefix="uact"),
            )
        return

    if data == "uact_lookup":
        clear_pending_for_user(ADMIN_ID)
        pending_admin_dm_lookup.add(ADMIN_ID)
        await callback.answer()
        if msg:
            await msg.edit_text("Aramak istedigin kullanicinin ID veya @kullaniciadi bilgisini yaz:", reply_markup=with_back([], "apanel:users"))
        return

    if data.startswith("uact:"):
        target_uid = int(data.split(":")[1])
        summary = await run_db(get_user_summary, target_uid)
        await callback.answer()
        if summary and msg:
            u_id, u_un, u_fn, pts, banned, streak, is_vip = summary
            txt = (
                f"Kullanici: {fmt_user_with_username(u_id, u_un, u_fn)}\n"
                f"Puan: {fmt_pts(pts)} | Seri: {streak}g | VIP: {'Evet' if is_vip else 'Hayir'} | Ban: {'Evet' if banned else 'Hayir'}"
            )
            await msg.edit_text(txt, reply_markup=build_user_manage_keyboard(u_id, banned, is_vip))
        return

    if data.startswith("umg:"):
        parts = data.split(":")
        act = parts[1]
        target_uid = int(parts[2])
        if act == "dm":
            await callback.answer()
            await _start_admin_dm_session(bot, chat_id, target_uid)
            return
        if act == "ban" and target_uid != ADMIN_ID:
            await run_db(set_user_ban, target_uid, True)
            await callback.answer("Yasaklandi.")
        elif act == "unban":
            await run_db(set_user_ban, target_uid, False)
            await callback.answer("Yasak kaldirildi.")
        elif act == "vip":
            await run_db(set_user_vip, target_uid, True)
            await callback.answer("VIP yapildi.")
        elif act == "unvip":
            await run_db(set_user_vip, target_uid, False)
            await callback.answer("VIP uyelikten cikarildi.")
        elif act in ("padd", "psub") and len(parts) == 4:
            amt = float(parts[3])
            await run_db(adjust_user_points, target_uid, amt if act == "padd" else -amt)
            await callback.answer("Puan guncellendi.")

        summary = await run_db(get_user_summary, target_uid)
        if summary and msg:
            u_id, u_un, u_fn, pts, banned, streak, is_vip = summary
            txt = (
                f"Kullanici: {fmt_user_with_username(u_id, u_un, u_fn)}\n"
                f"Puan: {fmt_pts(pts)} | Seri: {streak}g | VIP: {'Evet' if is_vip else 'Hayir'} | Ban: {'Evet' if banned else 'Hayir'}"
            )
            await msg.edit_text(txt, reply_markup=build_user_manage_keyboard(u_id, banned, is_vip))
        return

    if data.startswith("dmopen:"):
        target_uid = int(data.split(":")[1])
        await callback.answer()
        await _start_admin_dm_session(bot, chat_id, target_uid)
        return

    if data == "apanel:banned_list":
        await callback.answer()
        await _send_banned_users_screen(bot, chat_id, page=0, edit_msg=msg)
        return

    if data.startswith("ban_page:"):
        page = int(data.split(":")[1])
        await callback.answer()
        await _send_banned_users_screen(bot, chat_id, page=page, edit_msg=msg)
        return

    if data.startswith("unban_user:"):
        _, uid_s, page_s = data.split(":")
        await run_db(set_user_ban, int(uid_s), False)
        await callback.answer(f"{uid_s} yasagi kaldirildi.")
        await _send_banned_users_screen(bot, chat_id, page=int(page_s), edit_msg=msg)
        return

    if data == "apanel:gallery_hist":
        await callback.answer()
        if msg:
            await msg.edit_text(
                "Galeri Gecmisi: Havuza eklenen veya havuzdan cikan sec, sonra kac adet olsun yaz.",
                reply_markup=with_back(
                    [
                        [InlineKeyboardButton(text="Havuza Eklenenler", callback_data="gal_hist:added")],
                        [InlineKeyboardButton(text="Havuzdan Cikanlar", callback_data="gal_hist:removed")],
                    ],
                    "menu:admin",
                ),
            )
        return

    if data.startswith("gal_hist:"):
        h_type = data.split(":")[1]
        clear_pending_for_user(ADMIN_ID)
        pending_gallery_hist_type[ADMIN_ID] = h_type
        pending_gallery_hist_count_admin.add(ADMIN_ID)
        lbl = "Havuza Eklenenler" if h_type == "added" else "Havuzdan Cikanlar"
        await callback.answer()
        if msg:
            await msg.edit_text(f"{lbl} secildi. Kac resim gondermemi istersin?", reply_markup=with_back([], "apanel:gallery_hist"))
        return

    if data == "apanel:photo_lookup":
        clear_pending_for_user(ADMIN_ID)
        pending_photo_lookup_admin.add(ADMIN_ID)
        await callback.answer()
        if msg:
            await msg.edit_text("Fotograf numarasini yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:random_dist":
        await callback.answer()
        await _send_random_dist_menu(bot, chat_id, edit_msg=msg)
        return

    if data == "rand_dist:start":
        await run_db(set_random_dist_running, True)
        await callback.answer("Random dagitim baslatildi.")
        await _send_random_dist_menu(bot, chat_id, edit_msg=msg)
        return

    if data == "rand_dist:stop":
        await run_db(set_random_dist_running, False)
        await callback.answer("Random dagitim durduruldu.")
        await _send_random_dist_menu(bot, chat_id, edit_msg=msg)
        return

    if data == "rand_dist:set_min":
        clear_pending_for_user(ADMIN_ID)
        pending_rand_interval_admin.add(ADMIN_ID)
        await callback.answer()
        if msg:
            await msg.edit_text("Kac dakikada bir resim gonderilsin? (Sayi yaz)", reply_markup=with_back([], "apanel:random_dist"))
        return

    if data == "rand_dist:set_count":
        clear_pending_for_user(ADMIN_ID)
        pending_rand_count_admin.add(ADMIN_ID)
        await callback.answer()
        if msg:
            await msg.edit_text("Her turda kac kisiye resim gonderilsin? (Sayi yaz)", reply_markup=with_back([], "apanel:random_dist"))
        return

    if data == "apanel:gift_menu":
        await callback.answer("5 yeni foto yukleniyor...")
        await _send_gift_batch_5(bot, chat_id)
        return

    if data.startswith("giftnow:"):
        sub_id = int(data.split(":")[1])
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"#{sub_id} icin mesaj yazmak ister misin?",
            reply_markup=with_back(
                [[
                    InlineKeyboardButton(text="Mesaj Yaz", callback_data=f"giftask:write:{sub_id}"),
                    InlineKeyboardButton(text="Hemen Gonder", callback_data=f"giftask:skip:{sub_id}"),
                ]],
                "menu:admin",
            ),
        )
        return

    if data.startswith("giftask:"):
        _, mode, sub_s = data.split(":")
        sub_id = int(sub_s)
        if mode == "write":
            clear_pending_for_user(ADMIN_ID)
            pending_admin_gift_note_sub[ADMIN_ID] = sub_id
            await callback.answer()
            await bot.send_message(chat_id=chat_id, text=f"#{sub_id} hediyesi icin not yaz:", reply_markup=with_back([], "menu:admin"))
            return
        await callback.answer("Hediye gonderiliyor...")
        await gift_photo_to_all_users(bot, chat_id, sub_id, None)
        return

    if data == "apanel:goal_menu":
        clear_pending_for_user(ADMIN_ID)
        pending_admin_goal_set.add(ADMIN_ID)
        cur_g = await run_db(get_gallery_goal)
        await callback.answer()
        if msg:
            await msg.edit_text(f"Mevcut hedef: {cur_g}. Yeni hedef sayisini yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:sys_menu":
        await callback.answer()
        if msg:
            await msg.edit_text("Duyuru ve Kanal Ayarlari:", reply_markup=build_broadcast_menu_keyboard())
        return

    if data.startswith("bcast:"):
        ch = data.split(":", 1)[1]
        if ch == "custom":
            clear_pending_for_user(ADMIN_ID)
            pending_admin_broadcast.add(ADMIN_ID)
            await callback.answer()
            await bot.send_message(chat_id=chat_id, text="Duyuru metnini yaz:", reply_markup=with_back([], "menu:admin"))
            return
        txt = QUICK_ANNOUNCEMENTS.get(ch)
        if txt:
            await callback.answer("Gonderiliyor...")
            await broadcast_text_to_all(bot, chat_id, txt)
        return

    if data == "apanel:reset_ask":
        await callback.answer()
        if msg:
            await msg.edit_text("Tum puanlar 0 yapilsin mi?", reply_markup=build_reset_confirm_keyboard())
        return

    if data == "apanel:reset_yes":
        cnt = await run_db(reset_all_points)
        await callback.answer("Sifirlandi.")
        if msg:
            await msg.edit_text(f"{cnt} kullanicinin puani sifirlandi.", reply_markup=build_admin_panel_keyboard())
        return

    if data == "apanel:reset_no":
        await callback.answer("Iptal.")
        if msg:
            await msg.edit_text("Iptal edildi.", reply_markup=build_admin_panel_keyboard())
        return

    # Onay / Red / VIP Onay
    if data.startswith(("approve:", "approve_vip:")):
        parts = data.split(":")
        is_vip_pool = parts[0] == "approve_vip"
        sub_id = int(parts[1])
        c_rew = _parse_float(parts[2]) if len(parts) >= 3 else None
        ok, t_uid, m_type, f_id, cap, rew = await run_db(approve_submission_and_get_media, sub_id, c_rew, is_vip_pool)
        if not ok:
            await callback.answer("Zaten islenmis veya bulunamadi.", show_alert=True)
            return
        shared = await publish_to_channel(bot, sub_id, m_type, f_id, cap)
        tag = "VIP HAVUZ" if is_vip_pool else "STANDART"
        if msg:
            try:
                await msg.edit_caption(caption=((msg.caption or "") + f"\n\nDurum: ONAYLANDI [{tag}] (+{fmt_pts(rew)}p)")[:1024], reply_markup=None)
            except Exception:
                pass
        if t_uid:
            try:
                await bot.send_message(chat_id=t_uid, text=f"Gonderin #{sub_id} onaylandi [{tag}] ve +{fmt_pts(rew)} puan eklendi.")
            except Exception:
                pass
        await callback.answer(f"Onaylandi [{tag}]" + (" + Kanal" if shared else ""), show_alert=True)
        return

    if data.startswith("reject:"):
        sub_id = int(data.split(":")[1])
        ok, t_uid = await run_db(reject_submission, sub_id)
        if not ok:
            await callback.answer("Zaten islenmis.", show_alert=True)
            return
        if msg:
            try:
                await msg.edit_caption(caption=((msg.caption or "") + "\n\nDurum: REDDEDILDI")[:1024], reply_markup=None)
            except Exception:
                pass
        if t_uid:
            try:
                await bot.send_message(chat_id=t_uid, text=f"Gonderin #{sub_id} reddedildi.")
            except Exception:
                pass
        await callback.answer("Reddedildi.", show_alert=True)
        return

    if data.startswith(("delapprove:", "delreject:")):
        act, req_s = data.split(":")
        ok, info_msg, sub_id, req_uid = await run_db(resolve_delete_request, int(req_s), act == "delapprove")
        if msg:
            try:
                await msg.edit_caption(caption=((msg.caption or "") + f"\n\n{info_msg}")[:1024], reply_markup=None)
            except Exception:
                pass
        if req_uid and sub_id:
            try:
                await bot.send_message(chat_id=req_uid, text=info_msg)
            except Exception:
                pass
        await callback.answer("Islendi.", show_alert=True)
        return

    if data.startswith("averdict:"):
        _, g_id_s, verdict = data.split(":")
        g_id = int(g_id_s)
        claimed, t_uid, m_type, f_id = await run_db(claim_game_submission_verdict, g_id, verdict)
        if not claimed or not t_uid or not f_id:
            await callback.answer("Zaten islenmis.", show_alert=True)
            return
        if msg:
            try:
                await msg.edit_caption(caption=((msg.caption or "") + f"\n\nSecim: {verdict.upper()}")[:1024], reply_markup=None)
            except Exception:
                pass
        if verdict == "azdirici":
            pts = await run_db(adjust_user_points, t_uid, 2.0)
            r_photo = await run_db(get_random_standard_media, t_uid, "photo")
            u_txt = f"Admin secimi: AZDIRICI! +2 puan (Guncel: {fmt_pts(pts)}) ve 1 random medya gonderildi."
            if m_type == "video":
                await bot.send_video(chat_id=t_uid, video=f_id, caption=u_txt[:1024], protect_content=True, request_timeout=180)
            else:
                await bot.send_photo(chat_id=t_uid, photo=f_id, caption=u_txt[:1024], protect_content=True)
            if r_photo:
                await bot.send_photo(chat_id=t_uid, photo=r_photo[1], caption=f"Bonus Medya #{r_photo[0]}", protect_content=True)
                await run_db(record_gallery_sent, t_uid, r_photo[0])
        elif verdict == "memnun":
            pts = await run_db(adjust_user_points, t_uid, 2.0)
            u_txt = f"Admin secimi: MEMNUN EDICI! +2 puan! Guncel puanin: {fmt_pts(pts)}"
            if m_type == "video":
                await bot.send_video(chat_id=t_uid, video=f_id, caption=u_txt[:1024], protect_content=True, request_timeout=180)
            else:
                await bot.send_photo(chat_id=t_uid, photo=f_id, caption=u_txt[:1024], protect_content=True)
        else:
            u_txt = "Admin secimi: COK KOTU! Bot memnun kalmadi, odul verilmedi."
            if m_type == "video":
                await bot.send_video(chat_id=t_uid, video=f_id, caption=u_txt[:1024], protect_content=True, request_timeout=180)
            else:
                await bot.send_photo(chat_id=t_uid, photo=f_id, caption=u_txt[:1024], protect_content=True)
        await callback.answer("Gonderildi.")
        return

    if data.startswith("who:"):
        sub_id = int(data.split(":")[1])
        row = await run_db(get_submission_owner_info, sub_id)
        await callback.answer()
        if row:
            await bot.send_message(chat_id=chat_id, text=f"Gonderi #{sub_id} Sahibi: {fmt_user_with_username(int(row[1]), row[2], row[3])}")
        return

    if data.startswith("banu:"):
        t_uid = int(data.split(":")[1])
        if t_uid != ADMIN_ID:
            await run_db(set_user_ban, t_uid, True)
            await callback.answer(f"{t_uid} yasaklandi.")
        return


# --- MEDYA HANDLER ---
@router.message(F.photo | F.video)
async def handle_media(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    if await run_db(is_user_banned, uid):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, uid, message.from_user.username, message.from_user.full_name)

    media_type = "photo" if message.photo else "video"
    file_id = message.photo[-1].file_id if message.photo else message.video.file_id

    if uid in pending_arouse_media_user:
        pending_arouse_media_user.discard(uid)
        g_id = await run_db(create_game_submission, uid, media_type, file_id, message.caption)
        kb = build_arouse_verdict_keyboard(g_id)
        cap = f"Azdirici #{g_id} ({media_type})\nGonderen: {fmt_user_with_username(uid, message.from_user.username, message.from_user.full_name)}\nNot: {message.caption or '-'}"
        if media_type == "video":
            await bot.send_video(chat_id=ADMIN_ID, video=file_id, caption=cap[:1024], reply_markup=kb, request_timeout=180)
        else:
            await bot.send_photo(chat_id=ADMIN_ID, photo=file_id, caption=cap[:1024], reply_markup=kb)
        await message.answer("Azdirici oyun medyan admine gonderildi.")
        return

    sub_id = await run_db(create_submission, uid, media_type, file_id, message.caption)
    await message.answer(f"Gonderin #{sub_id} alindi ve admin onayina gonderildi.")
    cap = f"Yeni Gonderi #{sub_id} [{media_type}]\nKullanici: {fmt_telegram_name(uid, message.from_user.username, message.from_user.full_name)} (ID:{uid})\nNot: {message.caption or '-'}"
    kb = build_moderation_keyboard(sub_id, media_type, owner_user_id=uid)
    if media_type == "video":
        await bot.send_video(chat_id=ADMIN_ID, video=file_id, caption=cap[:1024], reply_markup=kb, request_timeout=180)
    else:
        await bot.send_photo(chat_id=ADMIN_ID, photo=file_id, caption=cap[:1024], reply_markup=kb)


# --- METIN AKISLARI ---
@router.message(F.text & ~F.text.startswith("/"))
async def handle_text_flows(message: Message, bot: Bot) -> None:
    if not message.from_user or not message.text:
        return
    uid = message.from_user.id
    txt = message.text.strip()
    if not txt:
        return

    if uid == ADMIN_ID:
        if ADMIN_ID in pending_photo_lookup_admin:
            pending_photo_lookup_admin.discard(ADMIN_ID)
            if not txt.isdigit():
                await message.answer("Gecerli bir fotograf numarasi yaz.")
                return
            await _show_photo_history_by_number(bot, message.chat.id, int(txt))
            return

        if ADMIN_ID in pending_gallery_hist_count_admin:
            pending_gallery_hist_count_admin.discard(ADMIN_ID)
            h_type = pending_gallery_hist_type.pop(ADMIN_ID, "added")
            if not txt.isdigit() or int(txt) < 1:
                await message.answer("1 veya daha buyuk bir adet yaz.")
                return
            await _send_gallery_hist_by_count(bot, message.chat.id, h_type, int(txt))
            return

        if ADMIN_ID in pending_rand_interval_admin:
            pending_rand_interval_admin.discard(ADMIN_ID)
            if not txt.isdigit() or int(txt) < 1:
                await message.answer("Gecerli bir dakika sayisi yaz.")
                return
            await run_db(set_random_dist_interval, int(txt))
            await _send_random_dist_menu(bot, message.chat.id)
            return

        if ADMIN_ID in pending_rand_count_admin:
            pending_rand_count_admin.discard(ADMIN_ID)
            if not txt.isdigit() or int(txt) < 1:
                await message.answer("Gecerli bir kisi sayisi yaz.")
                return
            await run_db(set_random_dist_count, int(txt))
            await _send_random_dist_menu(bot, message.chat.id)
            return

        if ADMIN_ID in pending_admin_dm_lookup:
            pending_admin_dm_lookup.discard(ADMIN_ID)
            res = await run_db(resolve_user_by_query, txt)
            if not res:
                await message.answer("Kullanici bulunamadi.")
                return
            await _start_admin_dm_session(bot, message.chat.id, res[0])
            return

        if ADMIN_ID in pending_admin_gift_note_sub:
            sub_id = pending_admin_gift_note_sub.pop(ADMIN_ID)
            await gift_photo_to_all_users(bot, message.chat.id, sub_id, txt)
            return

        if ADMIN_ID in pending_admin_goal_set:
            pending_admin_goal_set.discard(ADMIN_ID)
            if txt.isdigit() and int(txt) > 0:
                await run_db(set_gallery_goal, int(txt))
                await message.answer(f"Hedef {int(txt)} olarak guncellendi.")
            return

        if ADMIN_ID in pending_admin_broadcast:
            pending_admin_broadcast.discard(ADMIN_ID)
            await broadcast_text_to_all(bot, message.chat.id, txt)
            return

        if ADMIN_ID in pending_admin_dm_user:
            target_uid = pending_admin_dm_user.pop(ADMIN_ID)
            await bot.send_message(chat_id=target_uid, text=f"Yoneticiden Mesaj:\n{txt}")
            await message.answer(f"Mesaj ID:{target_uid} kullanicisina iletildi. Sohbet ekranin kapatildi.")
            return

    if await run_db(is_user_banned, uid):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return

    if uid in pending_number_pick_user:
        if not txt.isdigit() or int(txt) < 1:
            await message.answer("Lutfen 1 veya daha buyuk bir sayi yaz:")
            return
        picked = int(txt)
        pending_number_pick_user.discard(uid)
        item = await run_db(get_approved_media_by_number, picked)
        if not item:
            await run_db(adjust_user_points, uid, NUMBER_PICK_COST_POINTS)
            await message.answer("Medya bulunamadi, puanin iade edildi.")
            return
        sub_id, m_type, f_id, cap = item
        out_cap = f"Sayi #{picked} -> Galeri #{sub_id}" + (f"\n{cap}" if cap else "")
        if m_type == "video":
            await bot.send_video(chat_id=message.chat.id, video=f_id, caption=out_cap[:1024], protect_content=True, reply_markup=build_won_media_keyboard(sub_id), request_timeout=180)
        else:
            await bot.send_photo(chat_id=message.chat.id, photo=f_id, caption=out_cap[:1024], protect_content=True, reply_markup=build_won_media_keyboard(sub_id))
        await run_db(record_gallery_sent, uid, sub_id)
        return

    if uid in pending_user_media_comment_sub:
        sub_id = pending_user_media_comment_sub.pop(uid)
        c_id = await run_db(create_media_comment, sub_id, uid, txt)
        await bot.send_message(
            chat_id=ADMIN_ID,
            text=f"Yorum #{c_id} | Gonderi #{sub_id} | {fmt_user_with_username(uid, message.from_user.username, message.from_user.full_name)}\n{txt}",
        )
        await message.answer("Yorumun kaydedildi.")
        return

    if uid in pending_custom_delete_sub:
        sub_id = pending_custom_delete_sub.pop(uid)
        req_id = await run_db(create_delete_request, sub_id, uid, txt)
        await bot.send_message(
            chat_id=ADMIN_ID,
            text=f"Silme Talebi #{req_id} | Gonderi #{sub_id} | {fmt_user_with_username(uid, message.from_user.username, message.from_user.full_name)}\nSebep: {txt}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(text="Silmeyi Onayla", callback_data=f"delapprove:{req_id}"),
                    InlineKeyboardButton(text="Reddet", callback_data=f"delreject:{req_id}"),
                ]]
            ),
        )
        await message.answer("Silme talebin admine iletildi.")
        return

    if uid in pending_support_category:
        cat = pending_support_category.pop(uid)
        t_id = await run_db(create_support_ticket, uid, f"[{cat}] {txt}")
        await message.answer(f"Talebin #{t_id} kaydedildi.")
        return

    if uid != ADMIN_ID:
        await bot.send_message(
            chat_id=ADMIN_ID,
            text=f"Kullanicidan Mesaj:\nKimden: {fmt_user_with_username(uid, message.from_user.username, message.from_user.full_name)}\nMesaj: {txt}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Sohbeti Ac", callback_data=f"dmopen:{uid}")]]),
        )
        await message.answer("Mesajin yoneticisine iletildi.")


async def main() -> None:
    threading.Thread(target=_start_health_server, daemon=True).start()
    await run_db(init_db)

    session = AiohttpSession(timeout=180)
    bot = Bot(token=BOT_TOKEN, session=session)
    dp = Dispatcher()
    dp.include_router(router)

    keep_alive_task = asyncio.create_task(keep_alive_loop())
    rand_dist_task = asyncio.create_task(random_broadcast_worker(bot))
    try:
        await dp.start_polling(bot)
    finally:
        keep_alive_task.cancel()
        rand_dist_task.cancel()
        await asyncio.gather(keep_alive_task, rand_dist_task, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
