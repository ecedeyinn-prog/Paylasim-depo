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
BOX_COST_POINTS = 1.5
NUMBER_PICK_COST_POINTS = 2.0
AROUSE_GAME_COST_POINTS = 2.0
GIFT_BATCH_SIZE = 5
TRANSFER_FEE_POINTS = 0.5
SHARE_COOLDOWN_HOURS = 24
DAILY_COOLDOWN_HOURS = 24
DEFAULT_GALLERY_GOAL = 500
KEEP_ALIVE_INTERVAL_SECONDS = 600  # 10 dakika
SUPPORT_DIGEST_INTERVAL_SECONDS = 7200  # 2 saat
DEFAULT_HISTORY_LIMIT = 100
MAX_HISTORY_LIMIT = 200
MAX_RANDOM_PHOTOS = 30

AROUSE_GAME_DESCRIPTION = (
    "Botu azdirirsan 1 resim ve 4 puan kazanirsin, botu memnun edersen 2 puan, "
    "ama bot memnun olmazsa elin bos donersin!\n\n"
    f"Giris ucreti: {fmt_pts(AROUSE_GAME_COST_POINTS) if False else '2'} puan. "
    "Simdi botu azdiracak bir fotograf veya video gonder:"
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
    "havuz": "Galeri havuzuna yeni onayli icerikler eklendi! /fotograf veya /video butonlariyla hemen inceleyebilirsin.",
    "odul": "Gunluk odul, seri bonusu ve paylasim puanlarini kontrol etmeyi unutma!",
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

router = Router()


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
    if media_type == "video":
        return VIDEO_REWARD_POINTS
    return PHOTO_REWARD_POINTS


def get_cost_for_media(media_type: str) -> float:
    if media_type == "video":
        return VIDEO_COST_POINTS
    return PHOTO_COST_POINTS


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
        logger.info("RENDER_EXTERNAL_URL tanimli degil, keep-alive dongusu pasif.")
        return

    ping_url = f"{RENDER_EXTERNAL_URL}/"
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as http_session:
        while True:
            await asyncio.sleep(KEEP_ALIVE_INTERVAL_SECONDS)
            try:
                async with http_session.get(ping_url) as resp:
                    logger.info("Keep-alive istegi gonderildi (%s) -> HTTP %s", ping_url, resp.status)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Keep-alive istegi basarisiz (%s): %s", ping_url, exc)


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
                    streak_count INTEGER NOT NULL DEFAULT 0,
                    last_share_at TIMESTAMPTZ,
                    last_daily_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("ALTER TABLE users ALTER COLUMN points TYPE DOUBLE PRECISION;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned BOOLEAN NOT NULL DEFAULT FALSE;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS streak_count INTEGER NOT NULL DEFAULT 0;")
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
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
            row = cur.fetchone()
            return int(row[0])


def get_pending_arouse_submissions(limit: int = 20) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    gs.id,
                    gs.user_id,
                    u.username,
                    u.full_name,
                    gs.media_type,
                    gs.file_id,
                    gs.caption,
                    gs.created_at
                FROM game_submissions gs
                LEFT JOIN users u ON u.user_id = gs.user_id
                WHERE gs.game_type = 'arouse'
                  AND gs.verdict IS NULL
                ORDER BY gs.id ASC
                LIMIT %s;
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
                WHERE id = %s
                  AND verdict IS NULL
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
                  AND media_type IN ('photo', 'video')
                ORDER BY id ASC;
                """
            )
            rows = cur.fetchall()
            if not rows:
                return None
            idx = (number - 1) % len(rows)
            r = rows[idx]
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
            row = cur.fetchone()
            return int(row[0])


def get_unliked_media_comments(limit: int = 20) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    mc.id,
                    mc.submission_id,
                    mc.user_id,
                    u.username,
                    u.full_name,
                    mc.comment_text,
                    mc.created_at,
                    s.media_type,
                    s.file_id
                FROM media_comments mc
                LEFT JOIN users u ON u.user_id = mc.user_id
                LEFT JOIN submissions s ON s.id = mc.submission_id
                WHERE mc.is_liked = FALSE
                ORDER BY mc.id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def like_media_comment_and_reward(comment_id: int) -> tuple[bool, str, int | None, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT submission_id, user_id, is_liked
                FROM media_comments
                WHERE id = %s;
                """,
                (comment_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, "Yorum kaydi bulunamadi.", None, None

            sub_id, comment_uid, already_liked = int(row[0]), int(row[1]), bool(row[2])
            if already_liked:
                return False, "Bu yorum zaten begenilmis.", sub_id, comment_uid

            cur.execute(
                "UPDATE media_comments SET is_liked = TRUE WHERE id = %s;",
                (comment_id,),
            )
            cur.execute(
                """
                UPDATE users
                SET points = points + 1.0,
                    updated_at = NOW()
                WHERE user_id = %s;
                """,
                (comment_uid,),
            )
            return True, f"Yorum #{comment_id} begenildi, kullaniciya +1 puan eklendi.", sub_id, comment_uid


def get_next_ungifted_random_photos(limit: int = GIFT_BATCH_SIZE) -> list[tuple[int, str, str | None]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.file_id, s.caption
                FROM submissions s
                WHERE s.media_type = 'photo'
                  AND s.status = 'approved'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM gift_logs g
                      WHERE g.submission_id = s.id
                  )
                ORDER BY RANDOM()
                LIMIT %s;
                """,
                (limit,),
            )
            return [(int(r[0]), str(r[1]), r[2]) for r in cur.fetchall()]


def record_gifted_submission(submission_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO gift_logs (submission_id) VALUES (%s);",
                (submission_id,),
            )


def create_support_ticket(user_id: int, message_text: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO support_tickets (user_id, message_text, status)
                VALUES (%s, %s, 'open')
                RETURNING id;
                """,
                (user_id, message_text),
            )
            row = cur.fetchone()
            return int(row[0])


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
                SELECT
                    t.id,
                    t.user_id,
                    u.username,
                    u.full_name,
                    t.message_text,
                    t.created_at
                FROM support_tickets t
                LEFT JOIN users u ON u.user_id = t.user_id
                WHERE t.status = 'open'
                ORDER BY t.id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def close_support_ticket(ticket_id: int) -> tuple[bool, str]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM support_tickets WHERE id = %s;",
                (ticket_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, "Destek kaydi bulunamadi."
            if str(row[0]) != "open":
                return False, "Bu destek kaydi zaten kapatilmis."

            cur.execute(
                """
                UPDATE support_tickets
                SET status = 'closed',
                    closed_at = NOW()
                WHERE id = %s;
                """,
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
                    INSERT INTO bot_settings (key, value)
                    VALUES (%s, %s)
                    ON CONFLICT (key) DO UPDATE
                    SET value = EXCLUDED.value;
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
                SET username = EXCLUDED.username,
                    full_name = EXCLUDED.full_name,
                    updated_at = NOW();
                """,
                (user_id, username, full_name),
            )


def get_recent_users(limit: int = 8) -> list[tuple[int, str | None, str | None, float, bool]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, full_name, points, is_banned
                FROM users
                ORDER BY updated_at DESC, user_id DESC
                LIMIT %s;
                """,
                (limit,),
            )
            return [(int(r[0]), r[1], r[2], float(r[3]), bool(r[4])) for r in cur.fetchall()]


def search_users_by_query(query: str, limit: int = 8) -> list[tuple[int, str | None, str | None, float, bool]]:
    cleaned = query.strip()
    if not cleaned:
        return []
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if cleaned.isdigit():
                cur.execute(
                    """
                    SELECT user_id, username, full_name, points, is_banned
                    FROM users
                    WHERE user_id = %s
                    LIMIT %s;
                    """,
                    (int(cleaned), limit),
                )
                rows = cur.fetchall()
                if rows:
                    return [(int(r[0]), r[1], r[2], float(r[3]), bool(r[4])) for r in rows]
                return [(int(cleaned), None, f"ID:{cleaned}", 0.0, False)]

            pattern = f"%{cleaned.lstrip('@').lower()}%"
            cur.execute(
                """
                SELECT user_id, username, full_name, points, is_banned
                FROM users
                WHERE LOWER(COALESCE(username, '')) LIKE %s
                   OR LOWER(COALESCE(full_name, '')) LIKE %s
                ORDER BY updated_at DESC
                LIMIT %s;
                """,
                (pattern, pattern, limit),
            )
            return [(int(r[0]), r[1], r[2], float(r[3]), bool(r[4])) for r in cur.fetchall()]


def get_suspicious_users(limit: int = 10) -> list[tuple[int, str | None, str | None, int, int, int]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    u.user_id,
                    u.username,
                    u.full_name,
                    COUNT(*) FILTER (WHERE s.status = 'rejected') AS rej_cnt,
                    (SELECT COUNT(*) FROM delete_requests dr WHERE dr.requester_user_id = u.user_id) AS del_cnt,
                    (SELECT COUNT(*) FROM support_tickets st WHERE st.user_id = u.user_id) AS sup_cnt
                FROM users u
                LEFT JOIN submissions s ON s.user_id = u.user_id
                GROUP BY u.user_id, u.username, u.full_name
                HAVING COUNT(*) FILTER (WHERE s.status = 'rejected') >= 2
                    OR (SELECT COUNT(*) FROM delete_requests dr WHERE dr.requester_user_id = u.user_id) >= 2
                    OR (SELECT COUNT(*) FROM support_tickets st WHERE st.user_id = u.user_id) >= 3
                ORDER BY rej_cnt DESC, del_cnt DESC, sup_cnt DESC
                LIMIT %s;
                """,
                (limit,),
            )
            return [
                (int(r[0]), r[1], r[2], int(r[3]), int(r[4]), int(r[5]))
                for r in cur.fetchall()
            ]


def get_user_summary(user_id: int) -> tuple[int, str | None, str | None, float, bool, int] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, username, full_name, points, is_banned, streak_count FROM users WHERE user_id = %s;",
                (user_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), row[1], row[2], float(row[3]), bool(row[4]), int(row[5] or 0)


def resolve_user_by_query(query: str) -> tuple[int, str | None, str | None] | None:
    cleaned = query.strip()
    if not cleaned:
        return None
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if cleaned.isdigit():
                cur.execute(
                    "SELECT user_id, username, full_name FROM users WHERE user_id = %s;",
                    (int(cleaned),),
                )
                row = cur.fetchone()
                if row:
                    return int(row[0]), row[1], row[2]
                return int(cleaned), None, None

            uname = cleaned.lstrip("@").lower()
            cur.execute(
                """
                SELECT user_id, username, full_name
                FROM users
                WHERE LOWER(username) = %s
                LIMIT 1;
                """,
                (uname,),
            )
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
                INSERT INTO users (user_id, points, is_banned)
                VALUES (%s, 0, %s)
                ON CONFLICT (user_id) DO UPDATE
                SET is_banned = EXCLUDED.is_banned,
                    updated_at = NOW();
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
                UPDATE users
                SET points = points - %s,
                    updated_at = NOW()
                WHERE user_id = %s
                  AND points >= %s
                RETURNING points;
                """,
                (cost, user_id, cost),
            )
            updated = cur.fetchone()
            if updated:
                return True, float(updated[0])

            cur.execute("SELECT points FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            current = float(row[0]) if row else 0.0
            return False, current


def spend_gallery_points(user_id: int, cost: float) -> tuple[bool, float]:
    return spend_points_atomic(user_id, cost)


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
                UPDATE users
                SET points = points - %s,
                    updated_at = NOW()
                WHERE user_id = %s
                  AND points >= %s
                RETURNING points;
                """,
                (total_needed, sender_id, total_needed),
            )
            sender_row = cur.fetchone()
            if not sender_row:
                return (
                    False,
                    f"Yetersiz puan. Transfer + {fmt_pts(TRANSFER_FEE_POINTS)} komisyon icin toplam {fmt_pts(total_needed)} puan gerekli.",
                )

            cur.execute(
                """
                INSERT INTO users (user_id, points)
                VALUES (%s, %s)
                ON CONFLICT (user_id) DO UPDATE
                SET points = users.points + %s,
                    updated_at = NOW()
                RETURNING points;
                """,
                (receiver_id, amount, amount),
            )
            recv_row = cur.fetchone()
            recv_pts = float(recv_row[0]) if recv_row else amount
            sender_pts = float(sender_row[0])
            return (
                True,
                f"Transfer tamamlandi! {fmt_pts(amount)} puan gonderildi ({fmt_pts(TRANSFER_FEE_POINTS)} komisyon).\n"
                f"Kalan puanin: {fmt_pts(sender_pts)} | Alici yeni puani: {fmt_pts(recv_pts)}",
            )


def adjust_user_points(user_id: int, delta: float) -> float:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (user_id, points)
                VALUES (%s, %s)
                ON CONFLICT (user_id) DO UPDATE
                SET points = GREATEST(0.0, users.points + %s),
                    updated_at = NOW()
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
                SELECT
                    COUNT(*),
                    COUNT(*) FILTER (WHERE is_banned = TRUE),
                    COALESCE(SUM(points), 0)
                FROM users;
                """
            )
            u_row = cur.fetchone() or (0, 0, 0.0)

            cur.execute(
                """
                SELECT
                    COUNT(*),
                    COUNT(*) FILTER (WHERE status = 'pending'),
                    COUNT(*) FILTER (WHERE status = 'approved'),
                    COUNT(*) FILTER (WHERE status = 'rejected'),
                    COUNT(*) FILTER (WHERE status = 'deleted'),
                    COUNT(*) FILTER (WHERE media_type = 'photo' AND status = 'approved'),
                    COUNT(*) FILTER (WHERE media_type = 'video' AND status = 'approved')
                FROM submissions;
                """
            )
            s_row = cur.fetchone() or (0, 0, 0, 0, 0, 0, 0)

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
        "total_points": float(u_row[2]),
        "total_subs": int(s_row[0]),
        "pending_subs": int(s_row[1]),
        "approved_subs": int(s_row[2]),
        "rejected_subs": int(s_row[3]),
        "deleted_subs": int(s_row[4]),
        "approved_photos": int(s_row[5]),
        "approved_videos": int(s_row[6]),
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
            cur.execute(
                f"SELECT points, {col_name} FROM users WHERE user_id = %s;",
                (user_id,),
            )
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
                    remaining = cooldown - elapsed
                    hours = int(remaining.total_seconds() // 3600)
                    minutes = int((remaining.total_seconds() % 3600) // 60)
                    return (
                        False,
                        current_points,
                        f"{already_msg_prefix} Tekrar almak icin {hours} sa {minutes} dk beklemelisin.",
                    )

            cur.execute(
                f"""
                UPDATE users
                SET points = points + %s,
                    {col_name} = %s,
                    updated_at = NOW()
                WHERE user_id = %s
                RETURNING points;
                """,
                (reward_points, now, user_id),
            )
            updated = cur.fetchone()
            new_points = float(updated[0]) if updated else current_points + reward_points
            return (
                True,
                new_points,
                f"{success_msg_prefix} +{fmt_pts(reward_points)} puan kazandin! Yeni puanin: {fmt_pts(new_points)}",
            )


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
            cur.execute(
                "SELECT points, last_daily_at, streak_count FROM users WHERE user_id = %s;",
                (user_id,),
            )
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
                    remaining = cooldown - elapsed
                    hours = int(remaining.total_seconds() // 3600)
                    minutes = int((remaining.total_seconds() % 3600) // 60)
                    return (
                        False,
                        current_points,
                        f"Gunluk odulunu zaten aldin. Tekrar almak icin {hours} sa {minutes} dk beklemelisin.",
                    )
                new_streak = (prev_streak + 1) if elapsed <= streak_window else 1
            else:
                new_streak = 1

            bonus = 0.0
            if new_streak >= 7:
                bonus = 2.0
            elif new_streak >= 3:
                bonus = 0.5

            total_gain = round(DAILY_REWARD_POINTS + bonus, 4)
            cur.execute(
                """
                UPDATE users
                SET points = points + %s,
                    last_daily_at = %s,
                    streak_count = %s,
                    updated_at = NOW()
                WHERE user_id = %s
                RETURNING points;
                """,
                (total_gain, now, new_streak, user_id),
            )
            updated = cur.fetchone()
            new_points = float(updated[0]) if updated else current_points + total_gain
            bonus_note = f" (Seri #{new_streak} bonusu +{fmt_pts(bonus)})" if bonus > 0 else f" (Seri #{new_streak})"
            return (
                True,
                new_points,
                f"Gunluk odul olarak +{fmt_pts(total_gain)} puan kazandin{bonus_note}! Yeni puanin: {fmt_pts(new_points)}",
            )


def get_top_users(limit: int = 10) -> list[tuple[int, str | None, str | None, float]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, full_name, points
                FROM users
                ORDER BY points DESC, user_id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return [(int(r[0]), r[1], r[2], float(r[3])) for r in cur.fetchall()]


def get_user_rank(user_id: int) -> tuple[int | None, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM users;")
            total_row = cur.fetchone()
            total_users = int(total_row[0]) if total_row else 0

            cur.execute(
                """
                WITH ranked AS (
                    SELECT user_id, RANK() OVER (ORDER BY points DESC, user_id ASC) AS rnk
                    FROM users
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
            cur.execute(
                """
                SELECT user_id
                FROM users
                WHERE is_banned = FALSE
                ORDER BY user_id ASC;
                """
            )
            return [int(r[0]) for r in cur.fetchall()]


def get_photo_submission_by_id(submission_id: int) -> tuple[int, str, str | None, str] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, file_id, caption, status
                FROM submissions
                WHERE id = %s
                  AND media_type = 'photo';
                """,
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), str(row[1]), row[2], str(row[3])


def delete_photo_submissions_by_ids(submission_ids: list[int]) -> dict[str, list[int]]:
    deleted: list[int] = []
    already_deleted: list[int] = []
    not_found: list[int] = []

    if not submission_ids:
        return {"deleted": deleted, "already_deleted": already_deleted, "not_found": not_found}

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            for sub_id in submission_ids:
                cur.execute(
                    """
                    SELECT status
                    FROM submissions
                    WHERE id = %s
                      AND media_type = 'photo';
                    """,
                    (sub_id,),
                )
                row = cur.fetchone()
                if not row:
                    not_found.append(sub_id)
                    continue

                current_status = str(row[0])
                if current_status == "deleted":
                    already_deleted.append(sub_id)
                    continue

                cur.execute(
                    "UPDATE submissions SET status = 'deleted' WHERE id = %s;",
                    (sub_id,),
                )
                cur.execute(
                    """
                    UPDATE delete_requests
                    SET status = 'approved'
                    WHERE submission_id = %s
                      AND status = 'pending';
                    """,
                    (sub_id,),
                )
                deleted.append(sub_id)

    return {
        "deleted": deleted,
        "already_deleted": already_deleted,
        "not_found": not_found,
    }


def get_random_approved_photos_batch(count: int) -> list[tuple[int, str, str | None, int | None, str | None, str | None]]:
    safe_count = clamp_random_count(count)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.id,
                    s.file_id,
                    s.caption,
                    s.user_id,
                    u.username,
                    u.full_name
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.media_type = 'photo'
                  AND s.status = 'approved'
                ORDER BY RANDOM()
                LIMIT %s;
                """,
                (safe_count,),
            )
            return [
                (
                    int(r[0]),
                    str(r[1]),
                    r[2],
                    int(r[3]) if r[3] is not None else None,
                    r[4],
                    r[5],
                )
                for r in cur.fetchall()
            ]


def get_user_submission_counts(user_id: int) -> tuple[int, int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE status = 'pending') AS pending_cnt,
                    COUNT(*) FILTER (WHERE status = 'approved') AS approved_cnt,
                    COUNT(*) FILTER (WHERE status = 'rejected') AS rejected_cnt
                FROM submissions
                WHERE user_id = %s;
                """,
                (user_id,),
            )
            row = cur.fetchone()
            if not row:
                return 0, 0, 0
            return int(row[0]), int(row[1]), int(row[2])


def get_user_submissions_detailed(user_id: int, limit: int = 10) -> list[tuple[int, str, str, str | None, str]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, media_type, file_id, caption, status
                FROM submissions
                WHERE user_id = %s
                ORDER BY id DESC
                LIMIT %s;
                """,
                (user_id, limit),
            )
            return [(int(r[0]), str(r[1]), str(r[2]), r[3], str(r[4])) for r in cur.fetchall()]


def get_submission_for_user(submission_id: int, user_id: int) -> tuple[int, str, str | None, str] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, media_type, file_id, status
                FROM submissions
                WHERE id = %s AND user_id = %s;
                """,
                (submission_id, user_id),
            )
            row = cur.fetchone()
            if not row:
                return None
            return int(row[0]), row[1], row[2], row[3]


def create_delete_request(submission_id: int, requester_user_id: int, reason: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO delete_requests (submission_id, requester_user_id, reason, status)
                VALUES (%s, %s, %s, 'pending')
                RETURNING id;
                """,
                (submission_id, requester_user_id, reason),
            )
            row = cur.fetchone()
            return int(row[0])


def get_pending_delete_photos(limit: int = 25) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    dr.id,
                    dr.submission_id,
                    dr.requester_user_id,
                    ru.username,
                    ru.full_name,
                    dr.reason,
                    s.file_id,
                    s.caption,
                    s.status
                FROM delete_requests dr
                JOIN submissions s ON s.id = dr.submission_id
                LEFT JOIN users ru ON ru.user_id = dr.requester_user_id
                WHERE dr.status = 'pending'
                  AND s.media_type = 'photo'
                ORDER BY dr.id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def resolve_delete_request(request_id: int, approve_delete: bool) -> tuple[bool, str, int | None, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT submission_id, requester_user_id, status
                FROM delete_requests
                WHERE id = %s;
                """,
                (request_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, "Talep bulunamadi.", None, None

            sub_id, requester_id, status = int(row[0]), int(row[1]), row[2]
            if status != "pending":
                return False, "Bu silme talebi zaten islenmis.", sub_id, requester_id

            if approve_delete:
                cur.execute(
                    "UPDATE delete_requests SET status = 'approved' WHERE id = %s;",
                    (request_id,),
                )
                cur.execute(
                    "UPDATE submissions SET status = 'deleted' WHERE id = %s;",
                    (sub_id,),
                )
                return True, f"Silme talebi #{request_id} onaylandi, gonderi #{sub_id} silinmis olarak isaretlendi.", sub_id, requester_id

            cur.execute(
                "UPDATE delete_requests SET status = 'rejected' WHERE id = %s;",
                (request_id,),
            )
            return True, f"Silme talebi #{request_id} reddedildi.", sub_id, requester_id


def get_submission_owner_info(submission_id: int) -> tuple | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.id,
                    s.user_id,
                    u.username,
                    u.full_name,
                    s.media_type,
                    s.status,
                    s.caption,
                    s.file_id,
                    s.created_at
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.id = %s;
                """,
                (submission_id,),
            )
            return cur.fetchone()


def get_gallery_history_logs(
    limit: int = DEFAULT_HISTORY_LIMIT,
    recipient_user_id: int | None = None,
) -> list[tuple]:
    safe_limit = clamp_history_limit(limit)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if recipient_user_id is not None:
                cur.execute(
                    """
                    SELECT
                        g.id,
                        g.recipient_user_id,
                        ru.username,
                        ru.full_name,
                        g.submission_id,
                        s.file_id,
                        s.caption,
                        s.user_id,
                        ou.username,
                        ou.full_name,
                        g.sent_at
                    FROM gallery_logs g
                    LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                    LEFT JOIN submissions s ON s.id = g.submission_id
                    LEFT JOIN users ou ON ou.user_id = s.user_id
                    WHERE g.recipient_user_id = %s
                    ORDER BY g.id DESC
                    LIMIT %s;
                    """,
                    (recipient_user_id, safe_limit),
                )
            else:
                cur.execute(
                    """
                    SELECT
                        g.id,
                        g.recipient_user_id,
                        ru.username,
                        ru.full_name,
                        g.submission_id,
                        s.file_id,
                        s.caption,
                        s.user_id,
                        ou.username,
                        ou.full_name,
                        g.sent_at
                    FROM gallery_logs g
                    LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                    LEFT JOIN submissions s ON s.id = g.submission_id
                    LEFT JOIN users ou ON ou.user_id = s.user_id
                    ORDER BY g.id DESC
                    LIMIT %s;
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
                SELECT
                    g.id,
                    g.submission_id,
                    s.file_id,
                    s.caption,
                    s.user_id,
                    ou.username,
                    ou.full_name,
                    g.sent_at
                FROM gallery_logs g
                JOIN submissions s ON s.id = g.submission_id
                LEFT JOIN users ou ON ou.user_id = s.user_id
                WHERE g.recipient_user_id = %s
                  AND s.media_type = 'photo'
                ORDER BY g.id DESC
                LIMIT %s;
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
                SELECT
                    s.id,
                    s.file_id,
                    s.caption,
                    s.status,
                    s.created_at
                FROM submissions s
                WHERE s.user_id = %s
                  AND s.media_type = 'photo'
                ORDER BY s.id DESC
                LIMIT %s;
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
                SELECT
                    s.id,
                    s.file_id,
                    s.caption,
                    s.status,
                    s.user_id,
                    u.username,
                    u.full_name,
                    s.created_at
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.media_type = 'photo'
                  AND s.created_at >= %s
                ORDER BY s.id DESC
                LIMIT %s;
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
                SELECT
                    g.id,
                    g.submission_id,
                    s.file_id,
                    s.caption,
                    g.recipient_user_id,
                    ru.username,
                    ru.full_name,
                    s.user_id,
                    ou.username,
                    ou.full_name,
                    g.sent_at
                FROM gallery_logs g
                JOIN submissions s ON s.id = g.submission_id
                LEFT JOIN users ru ON ru.user_id = g.recipient_user_id
                LEFT JOIN users ou ON ou.user_id = s.user_id
                WHERE s.media_type = 'photo'
                  AND g.sent_at >= %s
                ORDER BY g.id DESC
                LIMIT %s;
                """,
                (since_dt, safe_limit),
            )
            return cur.fetchall()


def record_gallery_sent(recipient_user_id: int, submission_id: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO gallery_logs (recipient_user_id, submission_id)
                VALUES (%s, %s);
                """,
                (recipient_user_id, submission_id),
            )


def get_pending_submissions(limit: int = 20) -> list[tuple[int, int, str | None, str | None, str, str | None]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.caption
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.status = 'pending'
                ORDER BY s.id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return [
                (int(r[0]), int(r[1]), r[2], r[3], r[4], r[5])
                for r in cur.fetchall()
            ]


def get_pending_submission_ids(limit: int = 10) -> list[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM submissions
                WHERE status = 'pending'
                ORDER BY id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return [int(r[0]) for r in cur.fetchall()]


def get_approved_media_count(media_type: str) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM submissions
                WHERE media_type = %s AND status = 'approved';
                """,
                (media_type,),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def get_approved_photo_count() -> int:
    return get_approved_media_count("photo")


def get_random_approved_media(recipient_user_id: int, media_type: str) -> tuple[int, str, str | None] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.id,
                    s.file_id,
                    s.caption
                FROM submissions s
                WHERE s.media_type = %s
                  AND s.status = 'approved'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM gallery_logs g
                      WHERE g.recipient_user_id = %s
                        AND g.submission_id = s.id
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
                      AND s.media_type = %s;
                    """,
                    (recipient_user_id, media_type),
                )
                cur.execute(
                    """
                    SELECT
                        s.id,
                        s.file_id,
                        s.caption
                    FROM submissions s
                    WHERE s.media_type = %s
                      AND s.status = 'approved'
                    ORDER BY RANDOM()
                    LIMIT 1;
                    """,
                    (media_type,),
                )
                row = cur.fetchone()

            if not row:
                return None

            return int(row[0]), row[1], row[2]


def create_submission(user_id: int, media_type: str, file_id: str, caption: str | None) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (user_id, media_type, file_id, caption, status)
                VALUES (%s, %s, %s, %s, 'pending')
                RETURNING id;
                """,
                (user_id, media_type, file_id, caption),
            )
            row = cur.fetchone()
            return int(row[0])


def get_photos_for_admin(limit: int = 10, only_pending: bool = False) -> list[tuple]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if only_pending:
                cur.execute(
                    """
                    SELECT s.id, s.user_id, u.username, u.full_name, s.file_id, s.caption, s.status
                    FROM submissions s
                    LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo' AND s.status = 'pending'
                    ORDER BY s.id ASC
                    LIMIT %s;
                    """,
                    (limit,),
                )
            else:
                cur.execute(
                    """
                    SELECT s.id, s.user_id, u.username, u.full_name, s.file_id, s.caption, s.status
                    FROM submissions s
                    LEFT JOIN users u ON u.user_id = s.user_id
                    WHERE s.media_type = 'photo'
                    ORDER BY s.id DESC
                    LIMIT %s;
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
                FROM submissions s
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.status = 'pending'
                  AND s.media_type IN ('photo', 'video')
                ORDER BY s.id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def approve_submission_and_get_media(
    submission_id: int,
    custom_reward: float | None = None,
) -> tuple[bool, int | None, str | None, str | None, str | None, float]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, media_type, file_id, caption, status
                FROM submissions
                WHERE id = %s;
                """,
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None, None, None, None, 0.0

            target_user_id, media_type, file_id, caption, current_status = (
                int(row[0]),
                row[1],
                row[2],
                row[3],
                row[4],
            )
            reward = get_reward_for_media(media_type) if custom_reward is None else custom_reward
            if current_status != "pending":
                return False, target_user_id, media_type, file_id, caption, reward

            cur.execute(
                "UPDATE submissions SET status = 'approved' WHERE id = %s;",
                (submission_id,),
            )
            if reward > 0:
                cur.execute(
                    """
                    UPDATE users
                    SET points = points + %s,
                        updated_at = NOW()
                    WHERE user_id = %s;
                    """,
                    (reward, target_user_id),
                )
            return True, target_user_id, media_type, file_id, caption, reward


async def approve_single_submission(
    bot: Bot,
    submission_id: int,
    notify_user: bool = True,
) -> tuple[bool, float, bool]:
    ok, target_user_id, media_type, file_id, caption, reward = await run_db(
        approve_submission_and_get_media,
        submission_id,
    )
    if not ok:
        return False, 0.0, False

    shared = await publish_to_channel(bot, submission_id, media_type, file_id, caption)
    reward_str = fmt_pts(reward)
    if notify_user and target_user_id:
        try:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} onaylandi ve +{reward_str} puan eklendi.",
            )
        except Exception as exc:
            logger.warning("Kullaniciya onay bildirimi gonderilemedi: %s", exc)
    return True, reward, shared


def reject_submission(submission_id: int) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, status FROM submissions WHERE id = %s;",
                (submission_id,),
            )
            row = cur.fetchone()
            if not row:
                return False, None
            target_user_id, current_status = int(row[0]), row[1]
            if current_status != "pending":
                return False, target_user_id

            cur.execute(
                "UPDATE submissions SET status = 'rejected' WHERE id = %s;",
                (submission_id,),
            )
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
            await bot.send_video(
                chat_id=channel_id,
                video=file_id,
                caption=channel_caption,
                protect_content=True,
                request_timeout=180,
            )
        else:
            await bot.send_photo(
                chat_id=channel_id,
                photo=file_id,
                caption=channel_caption,
                protect_content=True,
            )
        return True
    except Exception as exc:
        logger.warning("Onaylanan gonderi #%s kanala (%s) atilamadi: %s", submission_id, channel_id, exc)
        return False


def build_won_media_keyboard(submission_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)} puan)",
                    callback_data="pick_media:photo",
                ),
                InlineKeyboardButton(
                    text=f"Video ({fmt_pts(VIDEO_COST_POINTS)} puan)",
                    callback_data="pick_media:video",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Medyayi Yorumla",
                    callback_data=f"mcomment:{submission_id}",
                )
            ],
        ]
    )


async def _start_admin_dm_session(bot: Bot, chat_id: int, target_uid: int) -> None:
    pending_admin_dm_user[ADMIN_ID] = target_uid
    pending_admin_dm_lookup.discard(ADMIN_ID)
    pending_admin_reply_ticket.pop(ADMIN_ID, None)
    pending_admin_gift_note_sub.pop(ADMIN_ID, None)
    pending_admin_broadcast.discard(ADMIN_ID)
    pending_admin_goal_set.discard(ADMIN_ID)

    summary = await run_db(get_user_summary, target_uid)
    target_label = (
        fmt_user_with_username(summary[0], summary[1], summary[2])
        if summary
        else f"ID:{target_uid}"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Iptal", callback_data="cancel_pending"),
            ]
        ]
    )
    await bot.send_message(
        chat_id=chat_id,
        text=f"{target_label} icin tek seferlik mesaj ekranini actim.\n"
        "Yazdigin mesaj kullaniciya gider ve mesaj ekranin kapanir; kullanici cevap verince sana bildirim gelir.",
        reply_markup=kb,
    )


async def gift_photo_to_all_users(bot: Bot, chat_id: int, sub_id: int, custom_note: str | None = None) -> None:
    photo_row = await run_db(get_photo_submission_by_id, sub_id)
    if not photo_row:
        await bot.send_message(chat_id=chat_id, text=f"#{sub_id} numarali bir fotograf kaydi bulunamadi.")
        return

    _, file_id, original_caption, status = photo_row
    if status != "approved":
        await bot.send_message(
            chat_id=chat_id,
            text=f"Gonderi #{sub_id} onayli degil (mevcut durum: {status}). Once onaylaman gerekir.",
        )
        return

    user_ids = await run_db(get_active_recipient_user_ids)
    if not user_ids:
        await bot.send_message(chat_id=chat_id, text="Hediye gonderilecek aktif kullanici bulunamadi.")
        return

    caption_lines = [f"Hediye Galeri #{sub_id}"]
    if custom_note:
        caption_lines.append(custom_note)
    elif original_caption:
        caption_lines.append(original_caption)
    gift_caption = "\n".join(caption_lines)[:1024]

    await bot.send_message(chat_id=chat_id, text=f"Galeri #{sub_id} {len(user_ids)} uyeye hediye olarak gonderiliyor...")

    sent_count = 0
    failed_count = 0
    for uid in user_ids:
        try:
            await bot.send_photo(
                chat_id=uid,
                photo=file_id,
                caption=gift_caption,
                protect_content=True,
            )
            await run_db(record_gallery_sent, recipient_user_id=uid, submission_id=sub_id)
            sent_count += 1
            await asyncio.sleep(0.08)
        except Exception as exc:
            failed_count += 1
            logger.warning("Hediye #%s kullaniciya (%s) gonderilemedi: %s", sub_id, uid, exc)

    await run_db(record_gifted_submission, sub_id)
    await bot.send_message(
        chat_id=chat_id,
        text=f"Hediye dagitimi tamamlandi (#{sub_id}).\n- Gonderilen: {sent_count}\n- Ulasamayan/Hata: {failed_count}",
    )


async def _prompt_gift_message_step(bot: Bot, chat_id: int, sub_id: int) -> None:
    photo_row = await run_db(get_photo_submission_by_id, sub_id)
    if not photo_row:
        await bot.send_message(chat_id=chat_id, text=f"#{sub_id} numarali bir fotograf kaydi bulunamadi.")
        return

    _, _, original_caption, status = photo_row
    if status != "approved":
        await bot.send_message(
            chat_id=chat_id,
            text=f"Gonderi #{sub_id} onayli degil (mevcut durum: {status}).",
        )
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Uyeler Icin Mesaj Yaz", callback_data=f"giftask:write:{sub_id}"),
                InlineKeyboardButton(text="Mevcut Notla Hemen Gonder", callback_data=f"giftask:skip:{sub_id}"),
            ],
            [
                InlineKeyboardButton(text="Vazgec / Iptal", callback_data="cancel_pending"),
            ],
        ]
    )
    await bot.send_message(
        chat_id=chat_id,
        text=f"Hediye Galeri #{sub_id} dagitimi oncesi son adim:\n"
        f"Mevcut not: {original_caption or '-'}\n"
        "Uyelere ozel bir hediye mesaji yazmak ister misin?",
        reply_markup=kb,
    )


async def _send_gift_batch_5(bot: Bot, chat_id: int) -> None:
    photos = await run_db(get_next_ungifted_random_photos, GIFT_BATCH_SIZE)
    if not photos:
        await bot.send_message(
            chat_id=chat_id,
            text="Daha once hediye turunda gonderilmemis yeni onayli fotograf kalmadi.",
        )
        return

    await bot.send_message(
        chat_id=chat_id,
        text=f"Havuzdan rastgele {len(photos)} yeni hediye fotograf secildi (onceki turlardakiler tekrarlanmaz):",
    )

    last_sub_id: int | None = None
    for sub_id, file_id, caption in photos:
        last_sub_id = sub_id
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"#{sub_id} Fotoyu Tum Uyeleri Gonder",
                        callback_data=f"giftnow:{sub_id}",
                    )
                ]
            ]
        )
        try:
            await bot.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=f"Yeni Hediye Adayi #{sub_id}\nNot: {caption or '-'}"[:1024],
                reply_markup=kb,
            )
            await run_db(record_gifted_submission, sub_id)
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Hediye adayi #%s gonderilemedi: %s", sub_id, exc)

    if last_sub_id is not None:
        await _prompt_gift_message_step(bot, chat_id, last_sub_id)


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
    await bot.send_message(chat_id=chat_id, text=f"Duyuru {sent}/{len(user_ids)} kullaniciya gonderildi.")


async def _send_chunked_messages(bot: Bot, chat_id: int, lines: list[str], max_len: int = 3800) -> None:
    if not lines:
        return
    chunk: list[str] = []
    current_len = 0
    for line in lines:
        add_len = len(line) + (1 if chunk else 0)
        if chunk and current_len + add_len > max_len:
            await bot.send_message(chat_id=chat_id, text="\n".join(chunk))
            chunk = [line]
            current_len = len(line)
        else:
            chunk.append(line)
            current_len += add_len
    if chunk:
        await bot.send_message(chat_id=chat_id, text="\n".join(chunk))


async def _send_gallery_logs_visual(bot: Bot, chat_id: int, rows: list[tuple], header: str) -> None:
    await bot.send_message(chat_id=chat_id, text=header)
    for _, r_uid, r_user, r_name, sub_id, file_id, caption, o_uid, o_user, o_name, sent_at in rows:
        alici = fmt_user_with_username(int(r_uid), r_user, r_name) if r_uid is not None else "-"
        gonderen = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
        tarih = sent_at.strftime("%d.%m.%Y %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
        info_text = (
            f"Galeri #{sub_id}\n"
            f"Alan Kisi: {alici}\n"
            f"Ekleyen: {gonderen}\n"
            f"Tarih: {tarih}"
            + (f"\nNot: {caption}" if caption else "")
        )
        try:
            if file_id:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=info_text[:1024],
                )
            else:
                await bot.send_message(chat_id=chat_id, text=info_text)
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Galeri gecmisi (#%s) gonderilemedi: %s", sub_id, exc)


async def _build_stats_text() -> str:
    stats = await run_db(get_bot_stats)
    channel_id = await run_db(get_target_channel_id)
    goal = await run_db(get_gallery_goal)
    return (
        "Bot Istatistikleri:\n"
        f"- Toplam kullanici: {stats['total_users']} (Yasakli: {stats['banned_users']})\n"
        f"- Toplam puan: {fmt_pts(stats['total_points'])}\n"
        f"- Toplam gonderi: {stats['total_subs']}\n"
        f"- Onaylanan: {stats['approved_subs']} (Foto: {stats['approved_photos']}, Video: {stats['approved_videos']})\n"
        f"- Bekleyen: {stats['pending_subs']} | Reddedilen: {stats['rejected_subs']} | Silinen: {stats['deleted_subs']}\n"
        f"- Bekleyen azdirici oyun icerigi: {stats['pending_arouse']}\n"
        f"- Acik destek/yorum talebi: {stats['open_tickets']}\n"
        f"- Begenilmeyen medya yorumu: {stats['unliked_comments']}\n"
        f"- Bekleyen silme talebi: {stats['pending_deletes']}\n"
        f"- Galeri gonderim kaydi: {stats['gallery_sent_count']}\n"
        f"- Galeri hedefi: {stats['approved_photos']}/{goal}\n"
        f"- Hedef kanal: {channel_id or 'Ayarlanmamis'}"
    )


def build_media_picker_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)} puan)",
                    callback_data="pick_media:photo",
                ),
                InlineKeyboardButton(
                    text=f"Video ({fmt_pts(VIDEO_COST_POINTS)} puan)",
                    callback_data="pick_media:video",
                ),
            ]
        ]
    )


def build_user_main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)}p)",
                    callback_data="pick_media:photo",
                ),
                InlineKeyboardButton(
                    text=f"Video ({fmt_pts(VIDEO_COST_POINTS)}p)",
                    callback_data="pick_media:video",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Sayi Sec ({fmt_pts(NUMBER_PICK_COST_POINTS)}p)",
                    callback_data="umenu:numpick",
                ),
                InlineKeyboardButton(
                    text=f"Botu Azdir ({fmt_pts(AROUSE_GAME_COST_POINTS)}p)",
                    callback_data="umenu:arouse",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Gunluk / Seri (+{fmt_pts(DAILY_REWARD_POINTS)}p)",
                    callback_data="umenu:daily",
                ),
                InlineKeyboardButton(
                    text=f"Sans Kutusu ({fmt_pts(BOX_COST_POINTS)}p)",
                    callback_data="umenu:box",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Paylas (+{fmt_pts(SHARE_REWARD_POINTS)}p)",
                    callback_data="umenu:share",
                ),
                InlineKeyboardButton(text="Profilim", callback_data="umenu:profile"),
            ],
            [
                InlineKeyboardButton(text="Gonderilerim", callback_data="umenu:subs"),
                InlineKeyboardButton(text="Hedef", callback_data="umenu:goal"),
            ],
            [
                InlineKeyboardButton(text="Kurallar", callback_data="umenu:rules"),
                InlineKeyboardButton(text="Destek / Yorum", callback_data="umenu:support"),
            ],
        ]
    )


def build_mystery_box_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Devam ({fmt_pts(BOX_COST_POINTS)}p)",
                    callback_data="umenu:box",
                ),
                InlineKeyboardButton(
                    text=f"Fotograf ({fmt_pts(PHOTO_COST_POINTS)}p)",
                    callback_data="pick_media:photo",
                ),
            ]
        ]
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


def build_support_category_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Sikayet", callback_data="supcat:sikayet"),
                InlineKeyboardButton(text="Destek", callback_data="supcat:destek"),
                InlineKeyboardButton(text="Yorum / Oneri", callback_data="supcat:yorum"),
            ]
        ]
    )


def build_delete_reason_keyboard(submission_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Hatali yukledim",
                    callback_data=f"delreason:{submission_id}:hatali",
                ),
                InlineKeyboardButton(
                    text="Kaldirilmasini istiyorum",
                    callback_data=f"delreason:{submission_id}:kaldir",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Ozel sebep yaz",
                    callback_data=f"delreason:{submission_id}:custom",
                ),
            ],
        ]
    )


def build_admin_panel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Istatistikler", callback_data="apanel:stats"),
                InlineKeyboardButton(text="Bekleyen Icerikler", callback_data="apanel:pending_media"),
            ],
            [
                InlineKeyboardButton(text="Azdirici", callback_data="apanel:arouse_list"),
                InlineKeyboardButton(text="Medya Yorumlari", callback_data="apanel:media_comments"),
            ],
            [
                InlineKeyboardButton(text="Bekleyen Silmeler", callback_data="apanel:pending_del"),
                InlineKeyboardButton(text="Acik Destekler", callback_data="apanel:open_tickets"),
            ],
            [
                InlineKeyboardButton(text="Kullanici Islemleri", callback_data="apanel:users"),
                InlineKeyboardButton(text="Supheli Kullanicilar", callback_data="apanel:suspicious"),
            ],
            [
                InlineKeyboardButton(text="Hediye Gonder (5 Yeni)", callback_data="apanel:gift_menu"),
                InlineKeyboardButton(text="Hedef Ayarla", callback_data="apanel:goal_menu"),
            ],
            [
                InlineKeyboardButton(text="Gecmis Menusu", callback_data="apanel:history"),
                InlineKeyboardButton(text="Galeri Gecmisi", callback_data="apanel:gallery_log"),
            ],
            [
                InlineKeyboardButton(text="Rastgele 1 Foto", callback_data="apanel:rand:1"),
                InlineKeyboardButton(text="Rastgele 3 Foto", callback_data="apanel:rand:3"),
                InlineKeyboardButton(text="Rastgele 5 Foto", callback_data="apanel:rand:5"),
            ],
            [
                InlineKeyboardButton(text="Duyuru Paneli", callback_data="apanel:broadcast_menu"),
                InlineKeyboardButton(text="Kanal Ayari", callback_data="apanel:channel_menu"),
            ],
            [
                InlineKeyboardButton(text="Puanlari Sifirla?", callback_data="apanel:reset_ask"),
            ],
        ]
    )


def build_reset_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Evet, Sifirla", callback_data="apanel:reset_yes"),
                InlineKeyboardButton(text="Vazgec", callback_data="apanel:reset_no"),
            ]
        ]
    )


def build_channel_menu_keyboard(current_channel_id: int | None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="Durumu Yenile", callback_data="chm:status"),
            InlineKeyboardButton(text="Kanali Kapat", callback_data="chm:off"),
        ]
    ]
    if current_channel_id is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"Mevcut Kanal ({current_channel_id}) Aktif Tut",
                    callback_data=f"chm:set:{current_channel_id}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_broadcast_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Yeni Icerikler Havuzda!", callback_data="bcast:havuz")],
            [InlineKeyboardButton(text="Odul Hatirlatmasi", callback_data="bcast:odul")],
            [InlineKeyboardButton(text="Bakim / Guncelleme", callback_data="bcast:bakim")],
            [InlineKeyboardButton(text="Ozel Duyuru Yaz", callback_data="bcast:custom")],
        ]
    )


def build_recent_users_keyboard(
    users: list[tuple[int, str | None, str | None, float, bool]],
    next_prefix: str = "uact",
    limit: int = DEFAULT_HISTORY_LIMIT,
) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    rows: list[list[InlineKeyboardButton]] = []
    for uid, uname, fname, pts, banned in users:
        ban_tag = " [YASAKLI]" if banned else ""
        label = f"{fmt_telegram_name(uid, uname, fname)} ({fmt_pts(pts)}p){ban_tag}"[:48]
        cb = f"{next_prefix}:{uid}:{safe_limit}" if next_prefix == "kh_pick" else f"{next_prefix}:{uid}"
        rows.append([InlineKeyboardButton(text=label, callback_data=cb)])
    if next_prefix == "uact":
        rows.append(
            [InlineKeyboardButton(text="ID veya @Kullanici Adi ile Sohbet Ac", callback_data="uact_lookup")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_user_manage_keyboard(target_uid: int, is_banned: bool) -> InlineKeyboardMarkup:
    ban_btn = (
        InlineKeyboardButton(text="Yasagi Kaldir", callback_data=f"umg:unban:{target_uid}")
        if is_banned
        else InlineKeyboardButton(text="Yasakla", callback_data=f"umg:ban:{target_uid}")
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Mesaj At / Sohbet Ac", callback_data=f"umg:dm:{target_uid}"),
                ban_btn,
            ],
            [
                InlineKeyboardButton(text="+1 Puan", callback_data=f"umg:padd:{target_uid}:1"),
                InlineKeyboardButton(text="+5 Puan", callback_data=f"umg:padd:{target_uid}:5"),
                InlineKeyboardButton(text="-1 Puan", callback_data=f"umg:psub:{target_uid}:1"),
            ],
            [
                InlineKeyboardButton(
                    text="Gecmisini Gor",
                    callback_data=f"kh_pick:{target_uid}:{DEFAULT_HISTORY_LIMIT}",
                )
            ],
        ]
    )


async def _start_number_pick_flow(bot: Bot, chat_id: int, user_id: int, username: str | None, full_name: str | None) -> None:
    if await run_db(is_user_banned, user_id):
        await bot.send_message(chat_id=chat_id, text="Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, user_id, username, full_name)
    total_approved = await run_db(get_approved_photo_count) + await run_db(get_approved_media_count, "video")
    if total_approved == 0:
        await bot.send_message(chat_id=chat_id, text="Galeride henuz onaylanmis medya bulunmuyor.")
        return

    paid, rem_pts = await run_db(spend_points_atomic, user_id, NUMBER_PICK_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Galeriden Sayi Sec oyunu icin {fmt_pts(NUMBER_PICK_COST_POINTS)} puan gerekli. Mevcut puanin: {fmt_pts(rem_pts)}",
        )
        return

    pending_number_pick_user.add(user_id)
    pending_arouse_media_user.discard(user_id)
    pending_support_category.pop(user_id, None)
    pending_custom_delete_sub.pop(user_id, None)
    pending_user_transfer_target.pop(user_id, None)
    pending_user_media_comment_sub.pop(user_id, None)

    await bot.send_message(
        chat_id=chat_id,
        text=f"{fmt_pts(NUMBER_PICK_COST_POINTS)} puan alindi! Galeriden 1 ile {total_approved} arasinda bir sayi yaz, o sayidaki medyayi kazan:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
        ),
    )


async def _start_arouse_game_flow(bot: Bot, chat_id: int, user_id: int, username: str | None, full_name: str | None) -> None:
    if await run_db(is_user_banned, user_id):
        await bot.send_message(chat_id=chat_id, text="Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, user_id, username, full_name)

    paid, rem_pts = await run_db(spend_points_atomic, user_id, AROUSE_GAME_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Botu Azdir oyunu icin {fmt_pts(AROUSE_GAME_COST_POINTS)} puan gerekli. Mevcut puanin: {fmt_pts(rem_pts)}",
        )
        return

    pending_arouse_media_user.add(user_id)
    pending_number_pick_user.discard(user_id)
    pending_support_category.pop(user_id, None)
    pending_custom_delete_sub.pop(user_id, None)
    pending_user_transfer_target.pop(user_id, None)
    pending_user_media_comment_sub.pop(user_id, None)

    await bot.send_message(
        chat_id=chat_id,
        text=(
            "Botu azdirirsan 1 resim ve 4 puan kazanirsin, botu memnun edersen 2 puan, "
            "ama bot memnun olmazsa elin bos donersin!\n\n"
            f"Giris ucreti ({fmt_pts(AROUSE_GAME_COST_POINTS)} puan) alindi. "
            "Simdi botu azdiracak bir fotograf veya video gonder:"
        ),
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
        ),
    )


async def _send_pending_arouse_to_admin(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_arouse_submissions, limit=20)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Degerlendirilecek yeni Azdirici oyun medyasi bulunmuyor.")
        return

    await bot.send_message(chat_id=chat_id, text=f"Azdirici Oyun Medyalari ({len(rows)} adet):")
    for game_sub_id, uid, uname, fname, m_type, file_id, caption, created_at in rows:
        sender = fmt_user_with_username(int(uid), uname, fname)
        tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        info = (
            f"Azdirici Oyun #{game_sub_id} ({m_type})\n"
            f"Gonderen: {sender}\n"
            f"Tarih: {tarih}\n"
            f"Not: {caption or '-'}"
        )
        kb = build_arouse_verdict_keyboard(int(game_sub_id))
        try:
            if m_type == "video" and file_id:
                await bot.send_video(
                    chat_id=chat_id,
                    video=file_id,
                    caption=info[:1024],
                    reply_markup=kb,
                    request_timeout=180,
                )
            elif file_id:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=info[:1024],
                    reply_markup=kb,
                )
            else:
                await bot.send_message(chat_id=chat_id, text=info, reply_markup=kb)
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Azdirici oyun medyasi #%s gonderilemedi: %s", game_sub_id, exc)


async def _send_user_submissions_visual(bot: Bot, chat_id: int, user_id: int) -> None:
    rows = await run_db(get_user_submissions_detailed, user_id, limit=10)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Henuz gonderin bulunmuyor.")
        return

    await bot.send_message(chat_id=chat_id, text=f"Gonderilerin ({len(rows)} adet):")
    for sub_id, media_type, file_id, caption, status in rows:
        tur_label = "Video" if media_type == "video" else "Fotograf"
        info_caption = (
            f"{tur_label} #{sub_id} | Durum: {status}"
            + (f"\nNot: {caption}" if caption else "")
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Silme Talebi Olustur",
                        callback_data=f"delpick:{sub_id}",
                    )
                ]
            ]
        )
        try:
            if media_type == "video" and file_id:
                await bot.send_video(
                    chat_id=chat_id,
                    video=file_id,
                    caption=info_caption[:1024],
                    reply_markup=kb,
                    request_timeout=180,
                )
            elif file_id:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=info_caption[:1024],
                    reply_markup=kb,
                )
            else:
                await bot.send_message(chat_id=chat_id, text=info_caption, reply_markup=kb)
            await asyncio.sleep(0.2)
        except Exception as exc:
            logger.warning("Kullanici gonderisi #%s gonderilemedi: %s", sub_id, exc)


async def _send_media_comments_to_admin(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_unliked_media_comments, limit=20)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Incelenecek yeni medya yorumu bulunmuyor.")
        return

    await bot.send_message(chat_id=chat_id, text=f"{len(rows)} adet medya yorumu:")
    for comment_id, sub_id, c_uid, c_uname, c_fname, c_text, created_at, m_type, f_id in rows:
        writer_label = fmt_user_with_username(int(c_uid), c_uname, c_fname)
        tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        text = (
            f"Medya Yorumu #{comment_id} | Gonderi #{sub_id}\n"
            f"Yorum Yazan: {writer_label}\n"
            f"Tarih: {tarih}\n"
            f"Yorum: {c_text}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Begen (+1 Puan)",
                        callback_data=f"mclike:{comment_id}",
                    )
                ]
            ]
        )
        try:
            if m_type == "video" and f_id:
                await bot.send_video(
                    chat_id=chat_id,
                    video=f_id,
                    caption=text[:1024],
                    reply_markup=kb,
                    request_timeout=180,
                )
            elif f_id:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=f_id,
                    caption=text[:1024],
                    reply_markup=kb,
                )
            else:
                await bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)
            await asyncio.sleep(0.2)
        except Exception as exc:
            logger.warning("Medya yorumu #%s gonderilemedi: %s", comment_id, exc)


async def _send_pending_media_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_media_for_admin, limit=25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Onay bekleyen fotograf veya video bulunmuyor.")
        return

    await bot.send_message(chat_id=chat_id, text=f"{len(rows)} adet onay bekleyen icerik gonderiliyor...")
    for sub_id, uid, username, full_name, media_type, file_id, caption in rows:
        sender = fmt_telegram_name(int(uid), username, full_name)
        tur_etiket = "Video" if media_type == "video" else "Fotograf"
        info_caption = (
            f"Bekleyen {tur_etiket} #{sub_id}\n"
            f"Gonderen: {sender} (ID:{uid})\n"
            f"Aciklama: {caption or '-'}"
        )
        try:
            if media_type == "video":
                await bot.send_video(
                    chat_id=chat_id,
                    video=file_id,
                    caption=info_caption[:1024],
                    reply_markup=build_moderation_keyboard(int(sub_id), "video", owner_user_id=int(uid)),
                    request_timeout=180,
                )
            else:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=info_caption[:1024],
                    reply_markup=build_moderation_keyboard(int(sub_id), "photo", owner_user_id=int(uid)),
                )
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Bekleyen icerik #%s gonderilemedi: %s", sub_id, exc)


async def _send_pending_delete_batch(bot: Bot, chat_id: int) -> None:
    rows = await run_db(get_pending_delete_photos, limit=25)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Silinmek istenen bekleyen fotograf bulunmuyor.")
        return

    await bot.send_message(chat_id=chat_id, text=f"{len(rows)} adet silinmek istenen fotograf gonderiliyor...")
    for req_id, sub_id, req_uid, req_user, req_name, reason, file_id, caption, sub_status in rows:
        requester_label = fmt_telegram_name(int(req_uid), req_user, req_name)
        info_caption = (
            f"Silme Talebi #{req_id} | Gonderi #{sub_id} ({sub_status})\n"
            f"Talep Eden: {requester_label}\n"
            f"Aciklama: {reason}\n"
            f"Gonderi Notu: {caption or '-'}"
        )
        try:
            await bot.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=info_caption[:1024],
                reply_markup=build_delete_request_keyboard(int(req_id)),
            )
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Silme talebi #%s fotografi gonderilemedi: %s", req_id, exc)


async def _send_random_photos_batch(bot: Bot, chat_id: int, requested_count: int) -> None:
    count = clamp_random_count(requested_count)
    rows = await run_db(get_random_approved_photos_batch, count)
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Galeride onaylanmis fotograf bulunmuyor.")
        return

    note = f" (en fazla {MAX_RANDOM_PHOTOS} adet gonderilir)" if requested_count > MAX_RANDOM_PHOTOS else ""
    await bot.send_message(chat_id=chat_id, text=f"Galeriden {len(rows)} adet rastgele fotograf gonderiliyor{note}...")

    sent_count = 0
    failed_count = 0
    for idx, (sub_id, file_id, caption, o_uid, o_user, o_name) in enumerate(rows, start=1):
        owner_label = fmt_user_with_username(o_uid, o_user, o_name) if o_uid is not None else "-"
        photo_caption = (
            f"Rastgele Foto ({idx}/{len(rows)}) - Gonderi #{sub_id}\n"
            f"Ekleyen: {owner_label}"
            + (f"\nNot: {caption}" if caption else "")
        )
        try:
            await bot.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=photo_caption[:1024],
            )
            sent_count += 1
            await asyncio.sleep(0.25)
        except Exception as exc:
            failed_count += 1
            logger.warning("Rastgele fotograf #%s gonderilemedi: %s", sub_id, exc)

    await bot.send_message(
        chat_id=chat_id,
        text=f"Rastgele foto islemi tamamlandi: {sent_count}/{len(rows)} gonderildi"
        + (f" (Hata: {failed_count})" if failed_count else "."),
    )


async def _create_and_forward_delete_request(
    bot: Bot,
    user_id: int,
    username: str | None,
    full_name: str | None,
    submission_id: int,
    reason: str,
) -> tuple[bool, str]:
    sub = await run_db(get_submission_for_user, submission_id, user_id)
    if not sub:
        return False, "Bu ID ile sana ait bir gonderi bulunamadi."

    _, media_type, file_id, status = sub
    req_id = await run_db(
        create_delete_request,
        submission_id=submission_id,
        requester_user_id=user_id,
        reason=reason,
    )
    sender = fmt_telegram_name(user_id, username, full_name)
    admin_msg = (
        f"Silme Istegi #{req_id} - Gonderi #{submission_id}\n"
        f"Kullanici: {sender}\n"
        f"Tur: {media_type} | Durum: {status}\n"
        f"Aciklama: {reason}"
    )

    try:
        if media_type == "photo" and file_id:
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=file_id,
                caption=admin_msg[:1024],
                reply_markup=build_delete_request_keyboard(req_id),
            )
        elif media_type == "video" and file_id:
            await bot.send_video(
                chat_id=ADMIN_ID,
                video=file_id,
                caption=admin_msg[:1024],
                request_timeout=180,
            )
        else:
            await bot.send_message(chat_id=ADMIN_ID, text=admin_msg)
        return True, f"Gonderi #{submission_id} icin silme istegin (Talep #{req_id}) admine iletildi."
    except Exception as exc:
        logger.warning("Silme istegi admine iletilemedi (#%s): %s", submission_id, exc)
        return False, "Silme istegi gonderilirken bir sorun olustu."


async def _deliver_media_to_user(
    bot: Bot,
    user_id: int,
    chat_id: int,
    media_type: str,
    full_name: str | None,
    username: str | None,
) -> tuple[bool, str]:
    if await run_db(is_user_banned, user_id):
        return False, "Hesabin bot kullanimina kapatilmistir."

    await run_db(upsert_user, user_id, username, full_name)

    media_label = "fotograf" if media_type == "photo" else "video"
    cost = get_cost_for_media(media_type)

    if await run_db(get_approved_media_count, media_type) == 0:
        return False, f"Havuzda henuz onaylanmis {media_label} bulunmuyor."

    paid, remaining_pts = await run_db(spend_gallery_points, user_id, cost)
    if not paid:
        return (
            False,
            f"{media_label.capitalize()} almak icin en az {fmt_pts(cost)} puan gerekli.\n"
            f"Mevcut puanin: {fmt_pts(remaining_pts)}",
        )

    item = await run_db(get_random_approved_media, recipient_user_id=user_id, media_type=media_type)
    if not item:
        await run_db(adjust_user_points, user_id, cost)
        return False, f"Havuzda henuz onaylanmis {media_label} bulunmuyor."

    sub_id, file_id, caption = item
    text = (
        f"{media_label.capitalize()} #{sub_id} (-{fmt_pts(cost)} puan | Kalan: {fmt_pts(remaining_pts)})"
        + (f"\n{caption}" if caption else "")
    )
    kb = build_won_media_keyboard(sub_id)

    try:
        if media_type == "video":
            await bot.send_video(
                chat_id=chat_id,
                video=file_id,
                caption=text[:1024],
                protect_content=True,
                reply_markup=kb,
                request_timeout=180,
            )
        else:
            await bot.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=text[:1024],
                protect_content=True,
                reply_markup=kb,
            )
        await run_db(record_gallery_sent, recipient_user_id=user_id, submission_id=sub_id)
        return True, ""
    except Exception:
        await run_db(adjust_user_points, user_id, cost)
        raise


async def _run_mystery_box(bot: Bot, chat_id: int, user_id: int, username: str | None, full_name: str | None) -> None:
    if await run_db(is_user_banned, user_id):
        await bot.send_message(chat_id=chat_id, text="Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, user_id, username, full_name)

    paid, rem_pts = await run_db(spend_points_atomic, user_id, BOX_COST_POINTS)
    if not paid:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Sans Kutusu icin {fmt_pts(BOX_COST_POINTS)} puan gerekli. Mevcut puanin: {fmt_pts(rem_pts)}",
            reply_markup=build_mystery_box_keyboard(),
        )
        return

    # Toplam %20 kazanma sansi:
    # %0 - %5: Mega Ikramiye (+6 puan)
    # %5 - %12: Buyuk Odul (+4 puan)
    # %12 - %20: Ucretsiz Galeri Fotografi (yoksa +2.5 puan)
    # %20 - %45: Hafif Ceza (-0.5 puan)
    # %45 - %75: Standart Ceza (-1 puan)
    # %75 - %100: Agir Ceza (-2 puan)
    roll = random.random()
    if roll < 0.05:
        bonus = 6.0
        new_pts = await run_db(adjust_user_points, user_id, bonus)
        msg = (
            f"Sans Kutusu! MEGA IKRAMIYE (%5): +{fmt_pts(bonus)} puan kazandin! "
            f"Yeni puanin: {fmt_pts(new_pts)}"
        )
    elif roll < 0.12:
        bonus = 4.0
        new_pts = await run_db(adjust_user_points, user_id, bonus)
        msg = (
            f"Sans Kutusu! BUYUK ODUL (%7): +{fmt_pts(bonus)} puan kazandin! "
            f"Yeni puanin: {fmt_pts(new_pts)}"
        )
    elif roll < 0.20:
        item = await run_db(get_random_approved_media, recipient_user_id=user_id, media_type="photo")
        if item:
            sub_id, file_id, caption = item
            await bot.send_photo(
                chat_id=chat_id,
                photo=file_id,
                caption=(
                    f"Sans Kutusu! Ucretsiz Galeri Fotografi #{sub_id} kazandin!"
                    + (f"\n{caption}" if caption else "")
                )[:1024],
                protect_content=True,
                reply_markup=build_mystery_box_keyboard(),
            )
            await run_db(record_gallery_sent, recipient_user_id=user_id, submission_id=sub_id)
            return
        bonus = 2.5
        new_pts = await run_db(adjust_user_points, user_id, bonus)
        msg = f"Sans Kutusu! Bonus odul: +{fmt_pts(bonus)} puan kazandin! Yeni puanin: {fmt_pts(new_pts)}"
    elif roll < 0.45:
        penalty = 0.5
        new_pts = await run_db(adjust_user_points, user_id, -penalty)
        msg = (
            f"Sans Kutusu! Hafif ceza cikti (-{fmt_pts(penalty)} puan, giris -{fmt_pts(BOX_COST_POINTS)}). "
            f"Guncel puanin: {fmt_pts(new_pts)}"
        )
    elif roll < 0.75:
        penalty = 1.0
        new_pts = await run_db(adjust_user_points, user_id, -penalty)
        msg = (
            f"Sans Kutusu! Standart ceza cikti (-{fmt_pts(penalty)} puan, giris -{fmt_pts(BOX_COST_POINTS)}). "
            f"Guncel puanin: {fmt_pts(new_pts)}"
        )
    else:
        penalty = 2.0
        new_pts = await run_db(adjust_user_points, user_id, -penalty)
        msg = (
            f"Sans Kutusu! Agir ceza cikti (-{fmt_pts(penalty)} puan, giris -{fmt_pts(BOX_COST_POINTS)}). "
            f"Guncel puanin: {fmt_pts(new_pts)}"
        )

    await bot.send_message(chat_id=chat_id, text=msg, reply_markup=build_mystery_box_keyboard())


def build_support_ticket_keyboard(ticket_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Kullaniciya Cevap Yaz", callback_data=f"supreply:{ticket_id}"),
                InlineKeyboardButton(text="Destek Bitir", callback_data=f"supclose:{ticket_id}"),
            ]
        ]
    )


async def send_open_support_tickets_to_admin(bot: Bot) -> int:
    tickets = await run_db(get_open_support_tickets, limit=50)
    if not tickets:
        return 0

    sent = 0
    for ticket_id, uid, uname, fname, msg_text, created_at in tickets:
        sender_label = fmt_user_with_username(int(uid), uname, fname)
        tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
        text = (
            f"Destek / Yorum Kaydi #{ticket_id}\n"
            f"Gonderen: {sender_label}\n"
            f"Tarih: {tarih}\n"
            f"Mesaj: {msg_text}"
        )
        try:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=text[:4096],
                reply_markup=build_support_ticket_keyboard(int(ticket_id)),
            )
            sent += 1
            await asyncio.sleep(0.2)
        except Exception as exc:
            logger.warning("Destek kaydi #%s admine gonderilemedi: %s", ticket_id, exc)
    return sent


async def support_digest_loop(bot: Bot) -> None:
    while True:
        await asyncio.sleep(SUPPORT_DIGEST_INTERVAL_SECONDS)
        try:
            sent = await send_open_support_tickets_to_admin(bot)
            if sent > 0:
                logger.info("2 saatlik destek ozeti gonderildi: %s kayit", sent)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Destek ozeti dongusu hatasi: %s", exc)


def build_moderation_keyboard(
    submission_id: int,
    media_type: str = "photo",
    owner_user_id: int | None = None,
) -> InlineKeyboardMarkup:
    pts = get_reward_for_media(media_type)
    pts_str = fmt_pts(pts)
    rows = [
        [
            InlineKeyboardButton(
                text=f"Onayla (+{pts_str})",
                callback_data=f"approve:{submission_id}:{pts_str}",
            ),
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


def build_delete_request_keyboard(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Silmeyi Onayla", callback_data=f"delapprove:{request_id}"),
                InlineKeyboardButton(text="Reddet", callback_data=f"delreject:{request_id}"),
            ]
        ]
    )


def build_kisi_gecmis_keyboard(target_user_id: int, limit: int) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Havuza Eklenen (Foto)",
                    callback_data=f"kh:up:{target_user_id}:{safe_limit}",
                ),
                InlineKeyboardButton(
                    text="Havuzdan Alinan (Foto)",
                    callback_data=f"kh:rec:{target_user_id}:{safe_limit}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Havuza Eklenen (Liste)",
                    callback_data=f"kh:up_txt:{target_user_id}:{safe_limit}",
                ),
                InlineKeyboardButton(
                    text="Havuzdan Alinan (Liste)",
                    callback_data=f"kh:rec_txt:{target_user_id}:{safe_limit}",
                ),
            ],
        ]
    )


def build_gecmis_period_keyboard(limit: int) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    return InlineKeyboardMarkup(
        inline_keyboard=[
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
        ]
    )


def build_gecmis_direction_keyboard(period_key: str, limit: int) -> InlineKeyboardMarkup:
    safe_limit = clamp_history_limit(limit)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Havuza Eklenen (Foto)",
                    callback_data=f"gh_d:{period_key}:up:{safe_limit}",
                ),
                InlineKeyboardButton(
                    text="Havuzdan Cikan (Foto)",
                    callback_data=f"gh_d:{period_key}:out:{safe_limit}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Havuza Eklenen (Liste)",
                    callback_data=f"gh_d:{period_key}:up_txt:{safe_limit}",
                ),
                InlineKeyboardButton(
                    text="Havuzdan Cikan (Liste)",
                    callback_data=f"gh_d:{period_key}:out_txt:{safe_limit}",
                ),
            ],
        ]
    )


def build_share_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if GROUP_INVITE_LINK.startswith(("http://", "https://", "tg://")):
        rows.append([InlineKeyboardButton(text="Gruba Git / Davet Linki", url=GROUP_INVITE_LINK)])
    rows.append(
        [
            InlineKeyboardButton(
                text=f"Grubu Paylastim (+{fmt_pts(SHARE_REWARD_POINTS)} Puan)",
                callback_data="claim_share",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "cancel_pending")
async def cb_cancel_pending(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    uid = callback.from_user.id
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
    await callback.answer("Islem iptal edildi.", show_alert=True)
    if callback.message:
        await callback.message.edit_text("Bekleyen islem iptal edildi.", reply_markup=None)


@router.callback_query(F.data.startswith("averdict:"))
async def cb_arouse_verdict(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in ("azdirici", "memnun", "kotu"):
        await callback.answer("Gecersiz secim.", show_alert=True)
        return

    game_sub_id = int(parts[1])
    verdict = parts[2]

    claimed, target_uid, m_type, file_id = await run_db(claim_game_submission_verdict, game_sub_id, verdict)
    if not claimed or not target_uid or not file_id:
        await callback.answer("Bu kayit zaten degerlendirilmis veya bulunamadi.", show_alert=True)
        return

    verdict_label = {
        "azdirici": "AZDIRICI",
        "memnun": "MEMNUN EDICI",
        "kotu": "COK KOTU",
    }[verdict]

    if callback.message:
        try:
            await callback.message.edit_caption(
                caption=((callback.message.caption or "") + f"\n\nSecim: {verdict_label}")[:1024],
                reply_markup=None,
            )
        except Exception:
            try:
                await callback.message.edit_text(
                    ((callback.message.text or "") + f"\n\nSecim: {verdict_label}")[:4096],
                    reply_markup=None,
                )
            except Exception:
                pass

    if verdict == "azdirici":
        new_pts = await run_db(adjust_user_points, target_uid, 2.0)
        rand_photo = await run_db(get_random_approved_media, recipient_user_id=target_uid, media_type="photo")
        user_msg = f"Admin secimi: AZDIRICI! +2 puan kazandin (Guncel: {fmt_pts(new_pts)}) ve 1 random medya gonderildi."
        try:
            if m_type == "video":
                await bot.send_video(
                    chat_id=target_uid,
                    video=file_id,
                    caption=user_msg[:1024],
                    protect_content=True,
                    request_timeout=180,
                )
            else:
                await bot.send_photo(
                    chat_id=target_uid,
                    photo=file_id,
                    caption=user_msg[:1024],
                    protect_content=True,
                )
            if rand_photo:
                r_id, r_file, r_cap = rand_photo
                await bot.send_photo(
                    chat_id=target_uid,
                    photo=r_file,
                    caption=(f"Azdirici Bonus Medya #{r_id}" + (f"\n{r_cap}" if r_cap else ""))[:1024],
                    protect_content=True,
                )
                await run_db(record_gallery_sent, recipient_user_id=target_uid, submission_id=r_id)
        except Exception as exc:
            logger.warning("Azdirici sonucu kullaniciya gonderilemedi (%s): %s", target_uid, exc)
    elif verdict == "memnun":
        new_pts = await run_db(adjust_user_points, target_uid, 2.0)
        user_msg = f"Admin secimi: MEMNUN EDICI! +2 puan kazandin! Guncel puanin: {fmt_pts(new_pts)}"
        try:
            if m_type == "video":
                await bot.send_video(
                    chat_id=target_uid,
                    video=file_id,
                    caption=user_msg[:1024],
                    protect_content=True,
                    request_timeout=180,
                )
            else:
                await bot.send_photo(
                    chat_id=target_uid,
                    photo=file_id,
                    caption=user_msg[:1024],
                    protect_content=True,
                )
        except Exception as exc:
            logger.warning("Memnun edici sonucu kullaniciya gonderilemedi (%s): %s", target_uid, exc)
    else:
        user_msg = "Admin secimi: COK KOTU! Bot memnun kalmadi, hicbir odul verilmedi."
        try:
            if m_type == "video":
                await bot.send_video(
                    chat_id=target_uid,
                    video=file_id,
                    caption=user_msg[:1024],
                    protect_content=True,
                    request_timeout=180,
                )
            else:
                await bot.send_photo(
                    chat_id=target_uid,
                    photo=file_id,
                    caption=user_msg[:1024],
                    protect_content=True,
                )
        except Exception as exc:
            logger.warning("Cok kotu sonucu kullaniciya gonderilemedi (%s): %s", target_uid, exc)

    await callback.answer(f"Secim iletildi: {verdict_label}", show_alert=True)


@router.callback_query(F.data.startswith("dmopen:"))
async def cb_open_dm_chat(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz ID.", show_alert=True)
        return
    target_uid = int(parts[1])
    chat_id = callback.message.chat.id if callback.message else ADMIN_ID
    await callback.answer()
    await _start_admin_dm_session(bot, chat_id, target_uid)


@router.callback_query(F.data == "uact_lookup")
async def cb_admin_dm_lookup_prompt(callback: CallbackQuery) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    pending_admin_dm_lookup.add(ADMIN_ID)
    pending_admin_dm_user.pop(ADMIN_ID, None)
    pending_admin_reply_ticket.pop(ADMIN_ID, None)
    pending_admin_gift_note_sub.pop(ADMIN_ID, None)
    pending_admin_broadcast.discard(ADMIN_ID)
    pending_admin_goal_set.discard(ADMIN_ID)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "Mesaj atmak istedigin kullanicinin ID'sini veya @kullaniciadi bilgisini yaz:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )


@router.message(Command("sohbet"))
async def cmd_admin_chat_user(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        pending_admin_dm_lookup.add(ADMIN_ID)
        await message.answer(
            "Mesaj atmak istedigin kullanicinin ID'sini veya @kullaniciadi bilgisini yaz (veya /sohbet <id|@kullaniciadi>):",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )
        return

    resolved = await run_db(resolve_user_by_query, parts[1].strip())
    if not resolved:
        await message.answer("Bu ID veya kullanici adi ile kullanici bulunamadi.")
        return
    await _start_admin_dm_session(bot, message.chat.id, resolved[0])


@router.message(Command("sayisec"))
async def cmd_number_pick(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    await _start_number_pick_flow(
        bot=bot,
        chat_id=message.chat.id,
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )


@router.message(Command("botuazdir"))
async def cmd_arouse_game(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    await _start_arouse_game_flow(
        bot=bot,
        chat_id=message.chat.id,
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )


@router.message(Command("azdirici"))
async def cmd_admin_arouse_list(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await _send_pending_arouse_to_admin(bot, message.chat.id)


@router.callback_query(F.data.startswith("mcomment:"))
async def cb_start_media_comment(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    uid = callback.from_user.id
    if await run_db(is_user_banned, uid):
        await callback.answer("Hesabin bot kullanimina kapatilmistir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz medya ID.", show_alert=True)
        return
    sub_id = int(parts[1])
    pending_user_media_comment_sub[uid] = sub_id
    pending_support_category.pop(uid, None)
    pending_custom_delete_sub.pop(uid, None)
    pending_user_transfer_target.pop(uid, None)
    pending_number_pick_user.discard(uid)
    pending_arouse_media_user.discard(uid)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"Gonderi #{sub_id} icin yorumunu yaz:\n"
            "Yorumunuz begenilirse ekstra puan kazanabilirsin, sertce yorumla!",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )


@router.callback_query(F.data.startswith("mclike:"))
async def cb_like_media_comment(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz yorum ID.", show_alert=True)
        return
    comment_id = int(parts[1])
    ok, msg, sub_id, comment_uid = await run_db(like_media_comment_and_reward, comment_id)
    if not ok:
        await callback.answer(msg, show_alert=True)
        return

    if comment_uid:
        try:
            await bot.send_message(
                chat_id=comment_uid,
                text=f"Gonderi #{sub_id} icin yaptigin yorum admin tarafindan begenildi ve +1 puan kazandin!",
            )
        except Exception as exc:
            logger.warning("Yorum begeni bildirimi gonderilemedi: %s", exc)

    if callback.message:
        try:
            await callback.message.edit_caption(
                caption=((callback.message.caption or "") + "\n\nDurum: BEGENILDI (+1 Puan)")[:1024],
                reply_markup=None,
            )
        except Exception:
            try:
                await callback.message.edit_text(
                    ((callback.message.text or "") + "\n\nDurum: BEGENILDI (+1 Puan)")[:4096],
                    reply_markup=None,
                )
            except Exception:
                pass
    await callback.answer("+1 puan eklendi.", show_alert=True)


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    if not message.from_user:
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    if await run_db(is_user_banned, message.from_user.id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await message.answer(
        "Bot aktif.\n"
        f"Onaylanan fotograf: +{fmt_pts(PHOTO_REWARD_POINTS)} puan | Onaylanan video: +{fmt_pts(VIDEO_REWARD_POINTS)} puan.\n"
        f"/fotograf cekim ucreti: -{fmt_pts(PHOTO_COST_POINTS)} puan | /video cekim ucreti: -{fmt_pts(VIDEO_COST_POINTS)} puan.\n"
        "Asagidaki butonlardan hizli islem yapabilir veya /yardim yazabilirsin.",
        reply_markup=build_user_main_menu_keyboard(),
    )


@router.message(Command("yardim"))
async def cmd_help(message: Message) -> None:
    is_admin = bool(message.from_user and message.from_user.id == ADMIN_ID)
    text = (
        "Kullanici Komutlari:\n"
        "/start - Botu baslatir ve hizli buton menusunu acar\n"
        "/yardim - Komut listesini ve buton menusunu gosterir\n"
        "/puan - Guncel puanini gosterir\n"
        "/durum - Bekleyen, onaylanan ve reddedilen gonderi sayilarini gosterir\n"
        "/top - En yuksek puanli kullanicilari sirali listeler\n"
        f"/fotograf - {fmt_pts(PHOTO_COST_POINTS)} puan karsiligi rastgele onayli fotograf gosterir\n"
        f"/video - {fmt_pts(VIDEO_COST_POINTS)} puan karsiligi rastgele onayli video gosterir\n"
        f"/sayisec - {fmt_pts(NUMBER_PICK_COST_POINTS)} puan karsiligi galeriden sectigin sayidaki medyayi kazandirir\n"
        f"/botuazdir - {fmt_pts(AROUSE_GAME_COST_POINTS)} puan karsiligi botu azdir oyununu baslatir\n"
        "/hedef - Galerideki mevcut onayli gorsel sayisini ve hedefi gosterir\n"
        "/profil - Puan, siralama ve gonderi istatistiklerini ozetler\n"
        "/gonderilerim - Gonderilerini resim olarak listeler ve silme talebi butonu sunar\n"
        "/gunluk - Gunluk odul ve seri bonusunu kazandirir\n"
        "/seri - Gunluk seri durumunu ve seri bonus kurallarini gosterir\n"
        f"/kutu - {fmt_pts(BOX_COST_POINTS)} puan ile coklu ihtimalli sans kutusu acar (%20 kazanma sansi)\n"
        "/puanver <id|@kullaniciadi> <puan> - Baska kullaniciya puan gonderir\n"
        "/kurallar - Galeri ve puan sistemi kurallarini gosterir\n"
        "/paylas - Grup davet baglantisini sunar ve paylasim puani kazandirir\n"
        "/resimsil [gonderi_id] [aciklama] - Butonla veya dogrudan silme talebi gonderir\n"
        "/admindestek [mesaj] - Destek, sikayet veya yorum talebini admine iletir"
    )
    if is_admin:
        text += (
            "\n\nAdmin Komutlari:\n"
            "/admin - Tek merkezli admin buton panelini acar\n"
            "/azdirici - Botu Azdir oyununa gelen medyalari degerlendirme butonlariyla acar\n"
            "/sohbet <id|@kullaniciadi> - Kullaniciya mesaj ekranini acar (tek mesajlik)\n"
            "/bul <id|@kullaniciadi|ad> - Kullaniciyi arar ve mesaj/puan/yasak/gecmis butonlarini acar\n"
            "/gonderi <id> - Belirli bir gonderiyi detayli acar ve butonlu islem sunar\n"
            "/hedefayarla <sayi> - Galeri hedefini gunceller\n"
            "/supheli - Cok reddedilen veya cok talep acan kullanicilari listeler\n"
            "/kullanicilar - Son kullanicilari butonla listeler ve puan/mesaj/yasak islemleri acar\n"
            "/hediyepanel - Havuzdan rastgele 5 yeni onayli fotografi gonderir\n"
            "/duyurupanel - Hazir veya ozel duyuru buton menusunu acar\n"
            "/istatistik - Bot, kullanici ve gonderi istatistiklerini gosterir\n"
            f"/gecmis [adet] - Zaman dilimi ve foto/liste secenegiyle gecmis resimleri gosterir (varsayilan {DEFAULT_HISTORY_LIMIT}, maks {MAX_HISTORY_LIMIT})\n"
            f"/rastgelefoto [adet] - Galeriden onayli fotograflardan istenen adet kadar rastgele atar (1-{MAX_RANDOM_PHOTOS})\n"
            "/fotosil <id1> [id2 ...] - ID'si verilen fotograflari havuzdan silinmis olarak isaretler\n"
            "/galerigecmis [adet|kullanici_id] - Resimlerle birlikte kime hangi resmin gittigini gosterir\n"
            "/kisigecmis [kullanici_adi|id] [adet] - Butonla veya dogrudan kisi gecmisini acar\n"
            "/kimatti <gonderi_id> - Gonderiyi ekleyen kisinin telegram adini ve kullanici adini gosterir\n"
            "/silincekresimler - Silinmek istenen fotograflari onay/red butonlariyla listeler\n"
            "/hediye <gonderi_id> [hediye_notu] - Havuzdaki onayli fotoyu tum uyelere hediye eder\n"
            "/onayla <gonderi_id> - Gonderiyi onaylar, kullaniciya puan ekler ve varsa hedef kanala paylasir\n"
            "/topluonayla [adet|id1 id2 ...] - Birden fazla gonderiyi tek seferde onaylar (varsayilan 10)\n"
            "/reddet <gonderi_id> - Gonderiyi reddeder ve kullaniciya bildirim gonderir\n"
            "/puanekle <kullanici_id> <puan> - Secilen kullaniciya manuel puan ekler\n"
            "/puansil <kullanici_id> <puan> - Secilen kullanicidan manuel puan duser\n"
            "/bekleyenler - Onay bekleyen gonderileri listeler\n"
            "/fotolar [adet] - Kayitli fotograflari admine dogrudan resim olarak gonderir\n"
            "/bekleyenfotolar - Onay bekleyen fotograf ve videolari admine onay/red butonlariyla gonderir\n"
            "/kanalayar [kanal_id|kapat] - Butonla veya komutla hedef kanali ayarlar veya kapatir\n"
            "/sifirla - Puanlari sifirlamak icin onay butonlari acar\n"
            "/duyuru <metin> - Bot kullanicilarina toplu duyuru gonderir\n"
            "/yasakla <kullanici_id> - Kullanicinin botu veya gonderi sistemini kullanmasini engeller\n"
            "/yasakkaldir <kullanici_id> - Kullanicinin engelini kaldirir"
        )
    await message.answer(text, reply_markup=build_user_main_menu_keyboard())


@router.message(Command("admin"))
async def cmd_admin_panel(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    stats = await run_db(get_bot_stats)
    await message.answer(
        "Admin Kontrol Paneli:\n"
        f"- Bekleyen icerik: {stats['pending_subs']}\n"
        f"- Bekleyen azdirici oyun icerigi: {stats['pending_arouse']}\n"
        f"- Bekleyen silme talebi: {stats['pending_deletes']}\n"
        f"- Acik destek/yorum talebi: {stats['open_tickets']}\n"
        f"- Begenilmeyen medya yorumu: {stats['unliked_comments']}\n"
        "Asagidaki butonlarla tum islemleri hizli baslatabilirsin:",
        reply_markup=build_admin_panel_keyboard(),
    )


@router.message(Command("bul"))
async def cmd_find_user(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Kullanim: /bul <id|@kullaniciadi|ad>")
        return
    matches = await run_db(search_users_by_query, parts[1].strip(), 8)
    if not matches:
        await message.answer("Eslesen kullanici bulunamadi.")
        return
    await message.answer(
        "Arama Sonuclari (Yonetmek icin kullanici sec):",
        reply_markup=build_recent_users_keyboard(matches, next_prefix="uact"),
    )


@router.message(Command("gonderi"))
async def cmd_inspect_submission(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /gonderi <gonderi_id>")
        return
    sub_id = int(parts[1])
    row = await run_db(get_submission_owner_info, sub_id)
    if not row:
        await message.answer(f"#{sub_id} numarali gonderi bulunamadi.")
        return

    _, owner_id, owner_user, owner_name, media_type, status, caption, file_id, created_at = row
    owner_label = fmt_user_with_username(int(owner_id), owner_user, owner_name)
    tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
    info = (
        f"Gonderi #{sub_id}\n"
        f"Ekleyen: {owner_label}\n"
        f"Tur: {media_type} | Durum: {status}\n"
        f"Tarih: {tarih}\n"
        f"Aciklama: {caption or '-'}"
    )
    kb_rows: list[list[InlineKeyboardButton]] = []
    if status == "pending":
        pts_str = fmt_pts(get_reward_for_media(media_type))
        kb_rows.append(
            [
                InlineKeyboardButton(text=f"Onayla (+{pts_str})", callback_data=f"approve:{sub_id}:{pts_str}"),
                InlineKeyboardButton(text="Reddet", callback_data=f"reject:{sub_id}"),
            ]
        )
    if media_type == "photo" and status == "approved":
        kb_rows.append(
            [InlineKeyboardButton(text="Tum Uyeleri Hediye Et (Mesaj Sor)", callback_data=f"giftnow:{sub_id}")]
        )
    kb_rows.append(
        [
            InlineKeyboardButton(text="Mesaj At / Sohbet Ac", callback_data=f"umg:dm:{int(owner_id)}"),
            InlineKeyboardButton(text="Yasakla", callback_data=f"banu:{int(owner_id)}"),
        ]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    if media_type == "photo" and file_id:
        await bot.send_photo(chat_id=message.chat.id, photo=file_id, caption=info[:1024], reply_markup=kb)
    elif media_type == "video" and file_id:
        await bot.send_video(chat_id=message.chat.id, video=file_id, caption=info[:1024], reply_markup=kb, request_timeout=180)
    else:
        await bot.send_message(chat_id=message.chat.id, text=info, reply_markup=kb)


@router.message(Command("hedefayarla"))
async def cmd_set_goal(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) < 1:
        pending_admin_goal_set.add(ADMIN_ID)
        await message.answer(
            f"Mevcut hedef: {await run_db(get_gallery_goal)}\n"
            "Yeni hedef sayisini yaz veya /hedefayarla <sayi> kullan:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )
        return
    new_goal = int(parts[1])
    await run_db(set_gallery_goal, new_goal)
    await message.answer(f"Galeri hedefi {new_goal} olarak guncellendi.")


@router.message(Command("supheli"))
async def cmd_suspicious_users(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    rows = await run_db(get_suspicious_users, 8)
    if not rows:
        await message.answer("Supheli aktivite gosteren kullanici bulunmuyor.")
        return
    lines = ["Supheli / Yuksek Talep Kullanicilari:"]
    btns: list[list[InlineKeyboardButton]] = []
    for uid, uname, fname, rej_c, del_c, sup_c in rows:
        label = fmt_user_with_username(uid, uname, fname)
        lines.append(f"- {label}: Red={rej_c}, Silme={del_c}, Destek={sup_c}")
        btns.append([InlineKeyboardButton(text=f"Yonet: {fmt_telegram_name(uid, uname, fname)}"[:48], callback_data=f"uact:{uid}")])
    await message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=btns))


@router.message(Command("kullanicilar"))
async def cmd_users_panel(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    recent = await run_db(get_recent_users, 8)
    if not recent:
        await message.answer("Henuz kayitli kullanici bulunmuyor.")
        return
    await message.answer(
        "Son Kullanicilar (Islem yapmak icin birini sec veya ID/@kullaniciadi ile sohbet ac):",
        reply_markup=build_recent_users_keyboard(recent, next_prefix="uact"),
    )


@router.message(Command("hediyepanel"))
async def cmd_gift_panel(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await _send_gift_batch_5(bot, message.chat.id)


@router.message(Command("duyurupanel"))
async def cmd_broadcast_panel(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await message.answer(
        "Duyuru Paneli:\nHazir metinlerden birini sec veya ozel duyuru yaz:",
        reply_markup=build_broadcast_menu_keyboard(),
    )


@router.callback_query(F.data.startswith("apanel:"))
async def cb_admin_panel(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) >= 2 else ""
    chat_id = callback.message.chat.id if callback.message else ADMIN_ID

    if action == "stats":
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text=await _build_stats_text())
    elif action == "pending_media":
        await callback.answer("Yukleniyor...")
        await _send_pending_media_batch(bot, chat_id)
    elif action == "arouse_list":
        await callback.answer("Azdirici medyalari yukleniyor...")
        await _send_pending_arouse_to_admin(bot, chat_id)
    elif action == "pending_del":
        await callback.answer("Yukleniyor...")
        await _send_pending_delete_batch(bot, chat_id)
    elif action == "open_tickets":
        await callback.answer("Kontrol ediliyor...")
        sent = await send_open_support_tickets_to_admin(bot)
        if sent == 0:
            await bot.send_message(chat_id=chat_id, text="Acik destek/yorum talebi bulunmuyor.")
    elif action == "media_comments":
        await callback.answer("Yorumlar yukleniyor...")
        await _send_media_comments_to_admin(bot, chat_id)
    elif action == "users":
        await callback.answer()
        recent = await run_db(get_recent_users, 8)
        if not recent:
            await bot.send_message(chat_id=chat_id, text="Henuz kayitli kullanici bulunmuyor.")
            return
        await bot.send_message(
            chat_id=chat_id,
            text="Son Kullanicilar (Islem yapmak icin birini sec veya ID/@kullaniciadi ile sohbet ac):",
            reply_markup=build_recent_users_keyboard(recent, next_prefix="uact"),
        )
    elif action == "suspicious":
        await callback.answer()
        rows = await run_db(get_suspicious_users, 8)
        if not rows:
            await bot.send_message(chat_id=chat_id, text="Supheli kullanici bulunmuyor.")
            return
        lines = ["Supheli / Yuksek Talep Kullanicilari:"]
        btns: list[list[InlineKeyboardButton]] = []
        for uid, uname, fname, rej_c, del_c, sup_c in rows:
            lines.append(f"- {fmt_user_with_username(uid, uname, fname)}: Red={rej_c}, Silme={del_c}, Destek={sup_c}")
            btns.append([InlineKeyboardButton(text=f"Yonet: {fmt_telegram_name(uid, uname, fname)}"[:48], callback_data=f"uact:{uid}")])
        await bot.send_message(chat_id=chat_id, text="\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=btns))
    elif action == "gift_menu":
        await callback.answer("5 rastgele yeni hediye foto yukleniyor...")
        await _send_gift_batch_5(bot, chat_id)
    elif action == "goal_menu":
        pending_admin_goal_set.add(ADMIN_ID)
        await callback.answer()
        cur_goal = await run_db(get_gallery_goal)
        await bot.send_message(
            chat_id=chat_id,
            text=f"Mevcut galeri hedefi: {cur_goal}\nYeni hedef sayisini yaz:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )
    elif action == "rand" and len(parts) == 3 and parts[2].isdigit():
        cnt = int(parts[2])
        await callback.answer(f"{cnt} foto gonderiliyor...")
        await _send_random_photos_batch(bot, chat_id, cnt)
    elif action == "history":
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Gecmis Limiti: {DEFAULT_HISTORY_LIMIT} kayit (maks {MAX_HISTORY_LIMIT})\n"
            "Hangi zaman araligindaki gecmisi gormek istiyorsun?",
            reply_markup=build_gecmis_period_keyboard(DEFAULT_HISTORY_LIMIT),
        )
    elif action == "gallery_log":
        await callback.answer("Resimler yukleniyor...")
        rows = await run_db(get_gallery_history_logs, limit=15, recipient_user_id=None)
        if not rows:
            await bot.send_message(chat_id=chat_id, text="Kayitli galeri gonderim gecmisi bulunamadi.")
            return
        await _send_gallery_logs_visual(
            bot=bot,
            chat_id=chat_id,
            rows=rows,
            header=f"Galeri Gonderim Gecmisi (Son {len(rows)} gonderim):",
        )
    elif action == "broadcast_menu":
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Duyuru Paneli:\nHazir metinlerden birini sec veya ozel duyuru yaz:",
            reply_markup=build_broadcast_menu_keyboard(),
        )
    elif action == "channel_menu":
        await callback.answer()
        current_ch = await run_db(get_target_channel_id)
        await bot.send_message(
            chat_id=chat_id,
            text=f"Mevcut Hedef Kanal: {current_ch or 'Ayarlanmamis'}\n"
            "Yeni kanal ayarlamak icin /kanalayar <kanal_id> yazabilir veya asagidaki butonlari kullanabilirsin:",
            reply_markup=build_channel_menu_keyboard(current_ch),
        )
    elif action == "reset_ask":
        await callback.answer()
        if callback.message:
            await callback.message.edit_text(
                "DIKKAT: Tum kullanicilarin puanlari 0 olarak sifirlanacak. Emin misin?",
                reply_markup=build_reset_confirm_keyboard(),
            )
    elif action == "reset_yes":
        count = await run_db(reset_all_points)
        if callback.message:
            await callback.message.edit_text(
                f"{count} kullanicinin puani 0 olarak sifirlandi.",
                reply_markup=build_admin_panel_keyboard(),
            )
        await callback.answer("Puanlar sifirlandi.")
    elif action == "reset_no":
        if callback.message:
            await callback.message.edit_text(
                "Sifirlama islemi iptal edildi.",
                reply_markup=build_admin_panel_keyboard(),
            )
        await callback.answer("Iptal edildi.")
    else:
        await callback.answer("Gecersiz panel secimi.", show_alert=True)


@router.callback_query(F.data.startswith("chm:"))
async def cb_channel_menu(callback: CallbackQuery) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) >= 2 else ""
    if action == "status":
        current = await run_db(get_target_channel_id)
        await callback.answer(f"Kanal: {current or 'Ayarlanmamis'}", show_alert=True)
    elif action == "off":
        await run_db(set_target_channel_id, None)
        if callback.message:
            await callback.message.edit_text(
                "Kanala otomatik paylasim kapatildi.",
                reply_markup=build_channel_menu_keyboard(None),
            )
        await callback.answer("Kanal kapatildi.")
    elif action == "set" and len(parts) == 3:
        parsed = _parse_channel_id(parts[2])
        if parsed is not None:
            await run_db(set_target_channel_id, parsed)
            await callback.answer(f"Kanal aktif: {parsed}", show_alert=True)


@router.callback_query(F.data.startswith("bcast:"))
async def cb_broadcast_menu(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    choice = (callback.data or "").split(":", 1)[1] if ":" in (callback.data or "") else ""
    chat_id = callback.message.chat.id if callback.message else ADMIN_ID
    if choice == "custom":
        pending_admin_broadcast.add(ADMIN_ID)
        pending_admin_reply_ticket.pop(ADMIN_ID, None)
        pending_admin_dm_user.pop(ADMIN_ID, None)
        pending_admin_dm_lookup.discard(ADMIN_ID)
        pending_admin_gift_note_sub.pop(ADMIN_ID, None)
        pending_admin_goal_set.discard(ADMIN_ID)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Tum kullanicilara gonderilecek ozel duyuru metnini yaz:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )
        return

    msg = QUICK_ANNOUNCEMENTS.get(choice)
    if not msg:
        await callback.answer("Gecersiz duyuru secimi.", show_alert=True)
        return
    await callback.answer("Duyuru gonderiliyor...")
    await broadcast_text_to_all(bot, chat_id, msg)


@router.callback_query(F.data.startswith("giftnow:"))
async def cb_gift_now(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz foto ID.", show_alert=True)
        return
    sub_id = int(parts[1])
    chat_id = callback.message.chat.id if callback.message else ADMIN_ID
    await callback.answer()
    await _prompt_gift_message_step(bot, chat_id, sub_id)


@router.callback_query(F.data.startswith("giftask:"))
async def cb_gift_ask_mode(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 3 or parts[1] not in ("write", "skip") or not parts[2].isdigit():
        await callback.answer("Gecersiz secim.", show_alert=True)
        return
    mode = parts[1]
    sub_id = int(parts[2])
    chat_id = callback.message.chat.id if callback.message else ADMIN_ID

    if mode == "write":
        pending_admin_gift_note_sub[ADMIN_ID] = sub_id
        pending_admin_reply_ticket.pop(ADMIN_ID, None)
        pending_admin_dm_user.pop(ADMIN_ID, None)
        pending_admin_dm_lookup.discard(ADMIN_ID)
        pending_admin_broadcast.discard(ADMIN_ID)
        pending_admin_goal_set.discard(ADMIN_ID)
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=f"Galeri #{sub_id} hediyesi icin uyelere gidecek mesaji yaz:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )
        return

    await callback.answer("Hediye gonderiliyor...")
    await gift_photo_to_all_users(bot, chat_id, sub_id, custom_note=None)


@router.callback_query(F.data.startswith("uact:"))
async def cb_user_select_action(callback: CallbackQuery) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz kullanici.", show_alert=True)
        return
    target_uid = int(parts[1])
    summary = await run_db(get_user_summary, target_uid)
    if not summary:
        await callback.answer("Kullanici bulunamadi.", show_alert=True)
        return
    uid, uname, fname, pts, banned, streak = summary
    label = fmt_user_with_username(uid, uname, fname)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"Kullanici: {label}\n"
            f"Puan: {fmt_pts(pts)} | Seri: {streak} gun | Durum: {'Yasakli' if banned else 'Aktif'}\n"
            "Yapmak istedigin islemi sec:",
            reply_markup=build_user_manage_keyboard(uid, banned),
        )


@router.callback_query(F.data.startswith("umg:"))
async def cb_user_manage(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) < 3 or not parts[2].isdigit():
        await callback.answer("Gecersiz islem.", show_alert=True)
        return

    action = parts[1]
    target_uid = int(parts[2])
    chat_id = callback.message.chat.id if callback.message else ADMIN_ID

    if action == "dm":
        await callback.answer()
        await _start_admin_dm_session(bot, chat_id, target_uid)
        return

    if action == "ban":
        if target_uid == ADMIN_ID:
            await callback.answer("Admin yasaklanamaz.", show_alert=True)
            return
        await run_db(set_user_ban, target_uid, True)
        await callback.answer("Kullanici yasaklandi.", show_alert=True)
    elif action == "unban":
        await run_db(set_user_ban, target_uid, False)
        await callback.answer("Kullanicinin yasagi kaldirildi.", show_alert=True)
    elif action in ("padd", "psub") and len(parts) == 4:
        amt = _parse_float(parts[3])
        if amt is None or amt <= 0:
            await callback.answer("Gecersiz puan.", show_alert=True)
            return
        delta = amt if action == "padd" else -amt
        new_pts = await run_db(adjust_user_points, target_uid, delta)
        sign_str = f"+{fmt_pts(amt)}" if delta > 0 else f"-{fmt_pts(amt)}"
        try:
            await bot.send_message(
                chat_id=target_uid,
                text=f"Hesabinda {sign_str} puan degisikligi yapildi. Yeni puanin: {fmt_pts(new_pts)}",
            )
        except Exception as exc:
            logger.warning("Kullaniciya puan bildirimi gonderilemedi: %s", exc)
        await callback.answer(f"Yeni puan: {fmt_pts(new_pts)}", show_alert=True)

    summary = await run_db(get_user_summary, target_uid)
    if summary and callback.message:
        uid, uname, fname, pts, banned, streak = summary
        await callback.message.edit_text(
            f"Kullanici: {fmt_user_with_username(uid, uname, fname)}\n"
            f"Puan: {fmt_pts(pts)} | Seri: {streak} gun | Durum: {'Yasakli' if banned else 'Aktif'}\n"
            "Yapmak istedigin islemi sec:",
            reply_markup=build_user_manage_keyboard(uid, banned),
        )


@router.callback_query(F.data.startswith("umenu:"))
async def cb_user_menu(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user:
        return
    user_id = callback.from_user.id
    if await run_db(is_user_banned, user_id):
        await callback.answer("Hesabin bot kullanimina kapatilmistir.", show_alert=True)
        return

    await run_db(
        upsert_user,
        user_id,
        callback.from_user.username,
        callback.from_user.full_name,
    )

    choice = (callback.data or "").split(":", 1)[1] if ":" in (callback.data or "") else ""
    chat_id = callback.message.chat.id if callback.message else user_id

    if choice == "numpick":
        await callback.answer()
        await _start_number_pick_flow(
            bot=bot,
            chat_id=chat_id,
            user_id=user_id,
            username=callback.from_user.username,
            full_name=callback.from_user.full_name,
        )
    elif choice == "arouse":
        await callback.answer()
        await _start_arouse_game_flow(
            bot=bot,
            chat_id=chat_id,
            user_id=user_id,
            username=callback.from_user.username,
            full_name=callback.from_user.full_name,
        )
    elif choice == "daily":
        _, _, status_msg = await run_db(claim_daily_reward, user_id)
        await callback.answer(status_msg, show_alert=True)
    elif choice == "box":
        await callback.answer("Kutu aciliyor...")
        await _run_mystery_box(
            bot=bot,
            chat_id=chat_id,
            user_id=user_id,
            username=callback.from_user.username,
            full_name=callback.from_user.full_name,
        )
    elif choice == "share":
        await callback.answer()
        share_text = (
            f"Grubu paylas ve +{fmt_pts(SHARE_REWARD_POINTS)} puan kazan!\n\n"
            f"Davet baglantisi: {GROUP_INVITE_LINK}\n"
            "Baglantiyi paylastiktan sonra asagidaki butona basarak puanini alabilirsin."
        )
        await bot.send_message(chat_id=chat_id, text=share_text, reply_markup=build_share_keyboard())
    elif choice == "profile":
        await callback.answer()
        summary = await run_db(get_user_summary, user_id)
        pts = summary[3] if summary else 0.0
        streak = summary[5] if summary else 0
        rank, total_users = await run_db(get_user_rank, user_id)
        pending_cnt, approved_cnt, rejected_cnt = await run_db(get_user_submission_counts, user_id)
        rank_str = f"#{rank}/{total_users}" if rank else "-"
        await bot.send_message(
            chat_id=chat_id,
            text=(
                f"Profil Ozeti ({callback.from_user.full_name}):\n"
                f"- Puan: {fmt_pts(pts)}\n"
                f"- Gunluk Seri: {streak} gun\n"
                f"- Siralama: {rank_str}\n"
                f"- Onaylanan: {approved_cnt} | Bekleyen: {pending_cnt} | Reddedilen: {rejected_cnt}"
            ),
            reply_markup=build_media_picker_keyboard(),
        )
    elif choice == "subs":
        await callback.answer("Gonderiler yukleniyor...")
        await _send_user_submissions_visual(bot, chat_id, user_id)
    elif choice == "goal":
        await callback.answer()
        current = await run_db(get_approved_photo_count)
        goal = await run_db(get_gallery_goal)
        remaining = max(0, goal - current)
        pct = min(100.0, (current / goal) * 100.0) if goal > 0 else 0.0
        await bot.send_message(
            chat_id=chat_id,
            text=(
                f"Galeri Hedefi: {goal} onayli fotograf\n"
                f"Mevcut onayli fotograf: {current}\n"
                f"Hedefe kalan: {remaining} (%{pct:.1f})"
            ),
        )
    elif choice == "rules":
        await callback.answer()
        goal = await run_db(get_gallery_goal)
        await bot.send_message(
            chat_id=chat_id,
            text=(
                "Galeri ve Puan Kurallari:\n"
                f"- Onaylanan fotograf: +{fmt_pts(PHOTO_REWARD_POINTS)} puan\n"
                f"- Onaylanan video: +{fmt_pts(VIDEO_REWARD_POINTS)} puan\n"
                f"- /fotograf cekim ucreti: -{fmt_pts(PHOTO_COST_POINTS)} puan\n"
                f"- /video cekim ucreti: -{fmt_pts(VIDEO_COST_POINTS)} puan\n"
                f"- Sayi sec (/sayisec): -{fmt_pts(NUMBER_PICK_COST_POINTS)} puan\n"
                f"- Botu azdir (/botuazdir): -{fmt_pts(AROUSE_GAME_COST_POINTS)} puan\n"
                f"- Sans kutusu (/kutu): -{fmt_pts(BOX_COST_POINTS)} puan (%20 kazanma sansi, coklu ihtimal)\n"
                f"- Gunluk odul (/gunluk): +{fmt_pts(DAILY_REWARD_POINTS)} puan + seri bonusu (24 saatte 1)\n"
                f"- Grup paylasimi (/paylas): +{fmt_pts(SHARE_REWARD_POINTS)} puan (24 saatte 1)\n"
                f"- Galeri hedefi: {goal} onayli fotograf\n"
                "- Kuralsiz/spam icerik reddedilir ve kullanici engellenebilir."
            ),
        )
    elif choice == "support":
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text="Bir kategori sec, ardindan mesajini yaz:",
            reply_markup=build_support_category_keyboard(),
        )
    else:
        await callback.answer("Gecersiz secim.", show_alert=True)


@router.message(Command("seri"))
async def cmd_streak_info(message: Message) -> None:
    if not message.from_user:
        return
    await run_db(upsert_user, message.from_user.id, message.from_user.username, message.from_user.full_name)
    summary = await run_db(get_user_summary, message.from_user.id)
    streak = summary[5] if summary else 0
    await message.answer(
        f"Gunluk Seri Durumun: {streak} gun\n"
        "- 3+ gun seri: Gunluk odulde +0.5 ekstra puan\n"
        "- 7+ gun seri: Gunluk odulde +2 ekstra puan\n"
        "48 saat icinde /gunluk almazsan seri 1'e doner.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Gunluk Odulu Al", callback_data="umenu:daily")]]
        ),
    )


@router.message(Command("kutu"))
async def cmd_mystery_box(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    await _run_mystery_box(
        bot=bot,
        chat_id=message.chat.id,
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )


@router.message(Command("puanver"))
async def cmd_transfer_points(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    sender_id = message.from_user.id
    if await run_db(is_user_banned, sender_id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(upsert_user, sender_id, message.from_user.username, message.from_user.full_name)

    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        recent = await run_db(get_recent_users, 6)
        btns = [
            [InlineKeyboardButton(text=fmt_telegram_name(u_id, u_name, f_name)[:48], callback_data=f"trpick:{u_id}")]
            for u_id, u_name, f_name, _, is_b in recent
            if u_id != sender_id and not is_b
        ]
        if not btns:
            await message.answer("Kullanim: /puanver <id|@kullaniciadi> <puan>")
            return
        await message.answer("Puan gondermek istedigin kisiyi sec:", reply_markup=InlineKeyboardMarkup(inline_keyboard=btns))
        return

    target = await run_db(resolve_user_by_query, parts[1])
    if not target:
        await message.answer("Hedef kullanici bulunamadi.")
        return
    target_uid = target[0]
    if len(parts) < 3 or _parse_float(parts[2]) is None:
        pending_user_transfer_target[sender_id] = target_uid
        await message.answer(
            f"Hedef: {fmt_user_with_username(target[0], target[1], target[2])}\n"
            f"Gondermek istedigin puan miktarini yaz (komisyon: {fmt_pts(TRANSFER_FEE_POINTS)} puan):",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )
        return

    amount = _parse_float(parts[2])
    if amount is None or amount <= 0:
        await message.answer("Gecerli pozitif bir puan gir.")
        return
    ok, msg = await run_db(transfer_user_points, sender_id, target_uid, amount)
    await message.answer(msg)
    if ok:
        try:
            await bot.send_message(
                chat_id=target_uid,
                text=f"{fmt_telegram_name(sender_id, message.from_user.username, message.from_user.full_name)} sana {fmt_pts(amount)} puan gonderdi!",
            )
        except Exception:
            pass


@router.callback_query(F.data.startswith("trpick:"))
async def cb_transfer_pick(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    uid = callback.from_user.id
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz secim.", show_alert=True)
        return
    target_uid = int(parts[1])
    pending_user_transfer_target[uid] = target_uid
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"ID:{target_uid} icin gondermek istedigin puan miktarini yaz (komisyon: {fmt_pts(TRANSFER_FEE_POINTS)} puan):",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )


@router.message(Command("admindestek"))
async def cmd_user_support(message: Message) -> None:
    if not message.from_user:
        return
    if await run_db(is_user_banned, message.from_user.id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return

    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )

    raw_text = (message.text or "").strip()
    parts = raw_text.split(maxsplit=1)
    support_msg = parts[1].strip() if len(parts) >= 2 and parts[1].strip() else ""
    if not support_msg:
        await message.answer(
            "Destek, sikayet veya yorum kategorisini sec (veya /admindestek <mesajin> yaz):",
            reply_markup=build_support_category_keyboard(),
        )
        return

    ticket_id = await run_db(create_support_ticket, message.from_user.id, support_msg)
    await message.answer(
        f"Destek/yorum talebin (#{ticket_id}) kaydedildi. "
        "Acik talepler her 2 saatte bir admine iletilmektedir."
    )


@router.callback_query(F.data.startswith("supcat:"))
async def cb_support_category(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    user_id = callback.from_user.id
    if await run_db(is_user_banned, user_id):
        await callback.answer("Hesabin bot kullanimina kapatilmistir.", show_alert=True)
        return

    cat_key = (callback.data or "").split(":", 1)[1] if ":" in (callback.data or "") else ""
    cat_label = SUPPORT_CATEGORIES.get(cat_key)
    if not cat_label:
        await callback.answer("Gecersiz kategori.", show_alert=True)
        return

    pending_support_category[user_id] = cat_label
    pending_custom_delete_sub.pop(user_id, None)
    pending_user_media_comment_sub.pop(user_id, None)
    pending_number_pick_user.discard(user_id)
    pending_arouse_media_user.discard(user_id)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"[{cat_label}] kategorisi secildi. Simdi mesajini yazip gonderebilirsin:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
            ),
        )


@router.callback_query(F.data.startswith("supreply:"))
async def cb_support_reply(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz destek ID.", show_alert=True)
        return

    ticket_id = int(parts[1])
    target_uid = await run_db(get_support_ticket_user_id, ticket_id)
    if not target_uid:
        await callback.answer("Destek kaydi bulunamadi.", show_alert=True)
        return

    pending_admin_reply_ticket[ADMIN_ID] = ticket_id
    pending_admin_dm_user.pop(ADMIN_ID, None)
    pending_admin_dm_lookup.discard(ADMIN_ID)
    pending_admin_gift_note_sub.pop(ADMIN_ID, None)
    pending_admin_broadcast.discard(ADMIN_ID)
    pending_admin_goal_set.discard(ADMIN_ID)
    await callback.answer()
    chat_id = callback.message.chat.id if callback.message else ADMIN_ID
    await bot.send_message(
        chat_id=chat_id,
        text=f"Destek #{ticket_id} (Kullanici ID:{target_uid}) icin cevabini yazip gonder:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
        ),
    )


@router.callback_query(F.data.startswith("supclose:"))
async def cb_close_support_ticket(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz destek ID.", show_alert=True)
        return

    ticket_id = int(parts[1])
    target_uid = await run_db(get_support_ticket_user_id, ticket_id)
    ok, msg = await run_db(close_support_ticket, ticket_id)
    if not ok:
        await callback.answer(msg, show_alert=True)
        return

    if target_uid:
        try:
            await bot.send_message(chat_id=target_uid, text=f"Destek talebin #{ticket_id} yonetici tarafindan kapatildi.")
        except Exception:
            pass

    if callback.message:
        updated_text = ((callback.message.text or "") + "\n\nDurum: DESTEK BITIRILDI")[:4096]
        await callback.message.edit_text(updated_text, reply_markup=None)

    await callback.answer("Destek bitirildi.")


@router.message(Command("istatistik"))
async def cmd_stats(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await message.answer(await _build_stats_text(), reply_markup=build_admin_panel_keyboard())


@router.message(Command("fotosil"))
async def cmd_delete_photos_by_id(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    raw_args = (message.text or "").strip().split(maxsplit=1)
    arg_str = raw_args[1].strip() if len(raw_args) > 1 else ""
    tokens = re.findall(r"\d+", arg_str)
    if not tokens:
        await message.answer("Kullanim: /fotosil <gonderi_id> [gonderi_id2 ...]\nOrnek: /fotosil 42 veya /fotosil 42 43 44")
        return

    seen_ids: set[int] = set()
    target_ids: list[int] = []
    for tok in tokens:
        val = int(tok)
        if val not in seen_ids:
            seen_ids.add(val)
            target_ids.append(val)

    result = await run_db(delete_photo_submissions_by_ids, target_ids)
    deleted_ids = result["deleted"]
    already_ids = result["already_deleted"]
    missing_ids = result["not_found"]

    lines = []
    if deleted_ids:
        lines.append("Silindi (havuzdan cikarildi): " + ", ".join(f"#{i}" for i in deleted_ids))
    if already_ids:
        lines.append("Zaten silinmis: " + ", ".join(f"#{i}" for i in already_ids))
    if missing_ids:
        lines.append("Fotograf kaydi bulunamadi: " + ", ".join(f"#{i}" for i in missing_ids))

    await message.answer("\n".join(lines) if lines else "Islem yapilmadi.")


@router.message(Command("rastgelefoto"))
async def cmd_random_photos(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").strip().split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            f"Kullanim: /rastgelefoto <adet> (1-{MAX_RANDOM_PHOTOS})\nOrnek: /rastgelefoto 5"
        )
        return

    requested_count = int(parts[1])
    if requested_count < 1:
        await message.answer("En az 1 adet girmelisin. Ornek: /rastgelefoto 3")
        return

    await _send_random_photos_batch(bot, message.chat.id, requested_count)


@router.message(Command("gecmis"))
async def cmd_history(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").strip().split()
    limit = DEFAULT_HISTORY_LIMIT
    if len(parts) >= 2 and parts[1].isdigit():
        limit = clamp_history_limit(int(parts[1]))

    await message.answer(
        f"Gecmis Limiti: {limit} kayit (maks {MAX_HISTORY_LIMIT})\n"
        "Hangi zaman araligindaki gecmisi gormek istiyorsun?",
        reply_markup=build_gecmis_period_keyboard(limit),
    )


@router.callback_query(F.data.startswith("gh_p:"))
async def cb_gecmis_period(callback: CallbackQuery) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 3 or parts[1] not in HISTORY_PERIODS or not parts[2].isdigit():
        await callback.answer("Gecersiz secim.", show_alert=True)
        return

    period_key = parts[1]
    limit = clamp_history_limit(int(parts[2]))
    period_label = HISTORY_PERIODS[period_key][0]

    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"Zaman araligi: {period_label} | Limit: {limit}\n"
            "Fotograf olarak mi, hizli metin listesi olarak mi gelsin?",
            reply_markup=build_gecmis_direction_keyboard(period_key, limit),
        )


@router.callback_query(F.data.startswith("gh_d:"))
async def cb_gecmis_direction(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if (
        len(parts) != 4
        or parts[1] not in HISTORY_PERIODS
        or parts[2] not in ("up", "out", "up_txt", "out_txt")
        or not parts[3].isdigit()
    ):
        await callback.answer("Gecersiz secim.", show_alert=True)
        return

    period_key = parts[1]
    mode = parts[2]
    limit = clamp_history_limit(int(parts[3]))
    period_label, delta = HISTORY_PERIODS[period_key]
    since_dt = datetime.now(timezone.utc) - delta

    chat_id = callback.message.chat.id if callback.message else ADMIN_ID
    await callback.answer("Yukleniyor...")

    is_upload = mode.startswith("up")
    is_text_only = mode.endswith("_txt")

    if is_upload:
        rows = await run_db(get_all_uploaded_photos_since, since_dt=since_dt, limit=limit)
        if not rows:
            await bot.send_message(
                chat_id=chat_id,
                text=f"{period_label} icinde havuza eklenen fotograf bulunmuyor.",
            )
            return

        if is_text_only:
            lines = [f"{period_label} - HAVUZA EKLENEN RESIMLER ({len(rows)} kayit):"]
            for sub_id, _, caption, status, o_uid, o_user, o_name, created_at in rows:
                owner_label = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
                tarih = created_at.strftime("%d.%m %H:%M") if hasattr(created_at, "strftime") else str(created_at)
                not_part = f" | Not: {caption}" if caption else ""
                lines.append(f"- #{sub_id} [{status}] [{tarih}] Ekleyen: {owner_label}{not_part}")
            await _send_chunked_messages(bot, chat_id, lines)
            return

        await bot.send_message(
            chat_id=chat_id,
            text=f"{period_label} - HAVUZA EKLENEN RESIMLER ({len(rows)} adet):",
        )
        for sub_id, file_id, caption, status, o_uid, o_user, o_name, created_at in rows:
            owner_label = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
            tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            photo_caption = (
                f"[{period_label} | Havuza Eklenen] Gonderi #{sub_id} ({status})\n"
                f"Ekleyen: {owner_label}\n"
                f"Tarih: {tarih}"
                + (f"\nNot: {caption}" if caption else "")
            )
            try:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=photo_caption[:1024],
                )
                await asyncio.sleep(0.25)
            except Exception as exc:
                logger.warning("Gecmis (havuza eklenen) fotografi (#%s) gonderilemedi: %s", sub_id, exc)
    else:
        rows = await run_db(get_all_sent_photos_since, since_dt=since_dt, limit=limit)
        if not rows:
            await bot.send_message(
                chat_id=chat_id,
                text=f"{period_label} icinde havuzdan cikan fotograf bulunmuyor.",
            )
            return

        if is_text_only:
            lines = [f"{period_label} - HAVUZDAN CIKAN RESIMLER ({len(rows)} kayit):"]
            for _, sub_id, _, caption, r_uid, r_user, r_name, o_uid, o_user, o_name, sent_at in rows:
                alici_label = fmt_user_with_username(int(r_uid), r_user, r_name) if r_uid is not None else "-"
                owner_label = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
                tarih = sent_at.strftime("%d.%m %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
                not_part = f" | Not: {caption}" if caption else ""
                lines.append(
                    f"- Galeri #{sub_id} [{tarih}] Alan: {alici_label} | Ekleyen: {owner_label}{not_part}"
                )
            await _send_chunked_messages(bot, chat_id, lines)
            return

        await bot.send_message(
            chat_id=chat_id,
            text=f"{period_label} - HAVUZDAN CIKAN RESIMLER ({len(rows)} adet):",
        )
        for _, sub_id, file_id, caption, r_uid, r_user, r_name, o_uid, o_user, o_name, sent_at in rows:
            alici_label = fmt_user_with_username(int(r_uid), r_user, r_name) if r_uid is not None else "-"
            owner_label = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
            tarih = sent_at.strftime("%d.%m.%Y %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
            photo_caption = (
                f"[{period_label} | Havuzdan Cikan] Galeri #{sub_id}\n"
                f"Alan Kisi: {alici_label}\n"
                f"Ekleyen: {owner_label}\n"
                f"Tarih: {tarih}"
                + (f"\nNot: {caption}" if caption else "")
            )
            try:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=photo_caption[:1024],
                )
                await asyncio.sleep(0.25)
            except Exception as exc:
                logger.warning("Gecmis (havuzdan cikan) fotografi (#%s) gonderilemedi: %s", sub_id, exc)


@router.message(Command("galerigecmis"))
async def cmd_gallery_history(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").strip().split()
    recipient_filter: int | None = None
    limit = 15

    if len(parts) >= 2:
        resolved = await run_db(resolve_user_by_query, parts[1])
        if parts[1].isdigit() and int(parts[1]) < 100000:
            limit = clamp_history_limit(int(parts[1]))
        elif resolved is not None:
            recipient_filter = resolved[0]
            if len(parts) >= 3 and parts[2].isdigit():
                limit = clamp_history_limit(int(parts[2]))
        else:
            await message.answer("Kullanici bulunamadi. Ornek: /galerigecmis @kullaniciadi veya /galerigecmis 15")
            return

    rows = await run_db(get_gallery_history_logs, limit=limit, recipient_user_id=recipient_filter)
    if not rows:
        await message.answer("Kayitli galeri gonderim gecmisi bulunamadi.")
        return

    header = (
        f"Galeri Gonderim Gecmisi (Kullanici {recipient_filter}, Son {len(rows)}):"
        if recipient_filter is not None
        else f"Galeri Gonderim Gecmisi (Son {len(rows)}):"
    )
    await _send_gallery_logs_visual(bot=message.bot, chat_id=message.chat.id, rows=rows, header=header)


@router.message(Command("kisigecmis"))
async def cmd_user_gallery_history(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        recent_users = await run_db(get_recent_users, 8)
        if not recent_users:
            await message.answer("Henuz kayitli kullanici bulunmuyor.")
            return
        await message.answer(
            f"Son Kullanicilar (Limit: {DEFAULT_HISTORY_LIMIT})\n"
            "Gecmisini gormek istedigin kisiyi sec:",
            reply_markup=build_recent_users_keyboard(recent_users, next_prefix="kh_pick", limit=DEFAULT_HISTORY_LIMIT),
        )
        return

    target = await run_db(resolve_user_by_query, parts[1])
    if target is None:
        await message.answer("Bu kullanici adi veya ID ile kayit bulunamadi.")
        return

    target_uid, target_uname, target_fname = target
    limit = DEFAULT_HISTORY_LIMIT
    if len(parts) >= 3 and parts[2].isdigit():
        limit = clamp_history_limit(int(parts[2]))

    target_label = fmt_user_with_username(target_uid, target_uname, target_fname)
    await message.answer(
        f"Kisi: {target_label} | Limit: {limit}\n"
        "Hangi gecmisi ve hangi formatta gormek istiyorsun?",
        reply_markup=build_kisi_gecmis_keyboard(target_uid, limit),
    )


@router.callback_query(F.data.startswith("kh_pick:"))
async def cb_kisi_gecmis_pick(callback: CallbackQuery) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await callback.answer("Gecersiz secim.", show_alert=True)
        return

    target_uid = int(parts[1])
    limit = clamp_history_limit(int(parts[2]))
    resolved = await run_db(resolve_user_by_query, str(target_uid))
    target_label = (
        fmt_user_with_username(resolved[0], resolved[1], resolved[2])
        if resolved is not None
        else f"ID:{target_uid}"
    )

    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"Kisi: {target_label} | Limit: {limit}\n"
            "Hangi gecmisi ve hangi formatta gormek istiyorsun?",
            reply_markup=build_kisi_gecmis_keyboard(target_uid, limit),
        )


@router.callback_query(F.data.startswith("kh:"))
async def cb_kisi_gecmis_choice(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if (
        len(parts) != 4
        or parts[1] not in ("up", "rec", "up_txt", "rec_txt")
        or not parts[2].isdigit()
        or not parts[3].isdigit()
    ):
        await callback.answer("Gecersiz secim.", show_alert=True)
        return

    mode = parts[1]
    target_uid = int(parts[2])
    limit = clamp_history_limit(int(parts[3]))

    resolved = await run_db(resolve_user_by_query, str(target_uid))
    target_label = (
        fmt_user_with_username(resolved[0], resolved[1], resolved[2])
        if resolved is not None
        else f"ID:{target_uid}"
    )

    chat_id = callback.message.chat.id if callback.message else ADMIN_ID
    await callback.answer("Yukleniyor...")

    is_upload = mode.startswith("up")
    is_text_only = mode.endswith("_txt")

    if is_upload:
        uploaded_rows = await run_db(get_photos_uploaded_by_user, owner_user_id=target_uid, limit=limit)
        if not uploaded_rows:
            await bot.send_message(
                chat_id=chat_id,
                text=f"{target_label} kullanicisinin havuza ekledigi kayitli fotograf bulunmuyor.",
            )
            return

        if is_text_only:
            lines = [f"HAVUZA EKLENEN RESIMLER ({target_label}) - {len(uploaded_rows)} kayit:"]
            for sub_id, _, caption, status, created_at in uploaded_rows:
                tarih = created_at.strftime("%d.%m %H:%M") if hasattr(created_at, "strftime") else str(created_at)
                not_part = f" | Not: {caption}" if caption else ""
                lines.append(f"- #{sub_id} [{status}] [{tarih}]{not_part}")
            await _send_chunked_messages(bot, chat_id, lines)
            return

        await bot.send_message(
            chat_id=chat_id,
            text=f"HAVUZA EKLENEN RESIMLER ({target_label}) - {len(uploaded_rows)} adet:",
        )
        for sub_id, file_id, caption, status, created_at in uploaded_rows:
            tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)
            photo_caption = (
                f"[Havuza Eklenen] Gonderi #{sub_id} ({status})\n"
                f"Ekleyen: {target_label}\n"
                f"Tarih: {tarih}"
                + (f"\nNot: {caption}" if caption else "")
            )
            try:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=photo_caption[:1024],
                )
                await asyncio.sleep(0.25)
            except Exception as exc:
                logger.warning("Kisi gecmisi (eklenen) fotografi (#%s) gonderilemedi: %s", sub_id, exc)
    else:
        received_rows = await run_db(get_photos_sent_to_user, recipient_user_id=target_uid, limit=limit)
        if not received_rows:
            await bot.send_message(
                chat_id=chat_id,
                text=f"{target_label} kullanicisina havuzdan atilan kayitli fotograf bulunmuyor.",
            )
            return

        if is_text_only:
            lines = [f"HAVUZDAN ALINAN RESIMLER ({target_label}) - {len(received_rows)} kayit:"]
            for _, sub_id, _, caption, o_uid, o_user, o_name, sent_at in received_rows:
                owner_label = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
                tarih = sent_at.strftime("%d.%m %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
                not_part = f" | Not: {caption}" if caption else ""
                lines.append(f"- Galeri #{sub_id} [{tarih}] Ekleyen: {owner_label}{not_part}")
            await _send_chunked_messages(bot, chat_id, lines)
            return

        await bot.send_message(
            chat_id=chat_id,
            text=f"HAVUZDAN ALINAN RESIMLER ({target_label}) - {len(received_rows)} adet:",
        )
        for _, sub_id, file_id, caption, o_uid, o_user, o_name, sent_at in received_rows:
            owner_label = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
            tarih = sent_at.strftime("%d.%m.%Y %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
            photo_caption = (
                f"[Havuzdan Alinan] Galeri #{sub_id}\n"
                f"Alan Kisi: {target_label}\n"
                f"Ekleyen: {owner_label}\n"
                f"Tarih: {tarih}"
                + (f"\nNot: {caption}" if caption else "")
            )
            try:
                await bot.send_photo(
                    chat_id=chat_id,
                    photo=file_id,
                    caption=photo_caption[:1024],
                )
                await asyncio.sleep(0.25)
            except Exception as exc:
                logger.warning("Kisi gecmisi (alinan) fotografi (#%s) gonderilemedi: %s", sub_id, exc)


async def _send_who_submitted(bot: Bot, chat_id: int, sub_id: int) -> None:
    sub_row = await run_db(get_submission_owner_info, sub_id)
    if not sub_row:
        await bot.send_message(chat_id=chat_id, text=f"#{sub_id} numarali gonderi bulunamadi.")
        return

    _, owner_id, owner_user, owner_name, media_type, status, caption, file_id, created_at = sub_row
    tg_name = fmt_telegram_name(int(owner_id), owner_user, owner_name)
    uname_str = f"@{owner_user.lstrip('@')}" if owner_user else "yok"
    tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)

    info_text = (
        f"Gonderi #{sub_id} Bilgisi:\n"
        f"- Atan Kisi: {tg_name} (ID:{owner_id})\n"
        f"- Kullanici Adi: {uname_str}\n"
        f"- Tur: {media_type} | Durum: {status}\n"
        f"- Tarih: {tarih}\n"
        f"- Aciklama: {caption or '-'}"
    )
    if media_type == "photo" and file_id:
        await bot.send_photo(chat_id=chat_id, photo=file_id, caption=info_text[:1024])
    elif media_type == "video" and file_id:
        await bot.send_video(chat_id=chat_id, video=file_id, caption=info_text[:1024], request_timeout=180)
    else:
        await bot.send_message(chat_id=chat_id, text=info_text)


@router.message(Command("kimatti"))
async def cmd_who_submitted(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /kimatti <gonderi_id>")
        return

    await _send_who_submitted(bot, ADMIN_ID, int(parts[1]))


@router.callback_query(F.data.startswith("who:"))
async def cb_who_submitted(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz gonderi ID.", show_alert=True)
        return
    await callback.answer()
    await _send_who_submitted(bot, ADMIN_ID, int(parts[1]))


@router.callback_query(F.data.startswith("banu:"))
async def cb_ban_from_mod(callback: CallbackQuery) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz kullanici ID.", show_alert=True)
        return
    uid = int(parts[1])
    if uid == ADMIN_ID:
        await callback.answer("Admin kullanicisi yasaklanamaz.", show_alert=True)
        return
    await run_db(set_user_ban, uid, True)
    await callback.answer(f"{uid} yasaklandi.", show_alert=True)


@router.message(Command("silincekresimler", "silinecekresimler"))
async def cmd_delete_requests_photos(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await _send_pending_delete_batch(bot, ADMIN_ID)


@router.message(Command("hediye"))
async def cmd_gift_photo_to_all(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    raw_text = (message.text or "").strip()
    parts = raw_text.split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /hediye <gonderi_id> [hediye_notu]")
        return

    sub_id = int(parts[1])
    if len(parts) >= 3 and parts[2].strip():
        await gift_photo_to_all_users(bot, message.chat.id, sub_id, parts[2].strip())
    else:
        await _prompt_gift_message_step(bot, message.chat.id, sub_id)


@router.message(Command("kurallar"))
async def cmd_rules(message: Message) -> None:
    goal = await run_db(get_gallery_goal)
    await message.answer(
        "Galeri ve Puan Kurallari:\n"
        f"- Onaylanan fotograf: +{fmt_pts(PHOTO_REWARD_POINTS)} puan\n"
        f"- Onaylanan video: +{fmt_pts(VIDEO_REWARD_POINTS)} puan\n"
        f"- /fotograf cekim ucreti: -{fmt_pts(PHOTO_COST_POINTS)} puan\n"
        f"- /video cekim ucreti: -{fmt_pts(VIDEO_COST_POINTS)} puan\n"
        f"- Sayi sec (/sayisec): -{fmt_pts(NUMBER_PICK_COST_POINTS)} puan\n"
        f"- Botu azdir (/botuazdir): -{fmt_pts(AROUSE_GAME_COST_POINTS)} puan\n"
        f"- Sans kutusu (/kutu): -{fmt_pts(BOX_COST_POINTS)} puan (%20 kazanma sansi, coklu ihtimal)\n"
        f"- Gunluk odul (/gunluk): +{fmt_pts(DAILY_REWARD_POINTS)} puan + seri bonusu (24 saatte 1)\n"
        f"- Grup paylasimi (/paylas): +{fmt_pts(SHARE_REWARD_POINTS)} puan (24 saatte 1)\n"
        f"- Galeri hedefi: {goal} onayli fotograf\n"
        "- Kuralsiz/spam icerik reddedilir ve kullanici engellenebilir."
    )


@router.message(Command("hedef"))
async def cmd_goal(message: Message) -> None:
    current = await run_db(get_approved_photo_count)
    goal = await run_db(get_gallery_goal)
    remaining = max(0, goal - current)
    pct = min(100.0, (current / goal) * 100.0) if goal > 0 else 0.0
    await message.answer(
        f"Galeri Hedefi: {goal} onayli fotograf\n"
        f"Mevcut onayli fotograf: {current}\n"
        f"Hedefe kalan: {remaining} (%{pct:.1f})"
    )


@router.message(Command("fotograf"))
async def cmd_photo_gallery(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    ok, err_msg = await _deliver_media_to_user(
        bot=bot,
        user_id=message.from_user.id,
        chat_id=message.chat.id,
        media_type="photo",
        full_name=message.from_user.full_name,
        username=message.from_user.username,
    )
    if not ok and err_msg:
        await message.answer(err_msg)


@router.message(Command("video"))
async def cmd_video_gallery(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    ok, err_msg = await _deliver_media_to_user(
        bot=bot,
        user_id=message.from_user.id,
        chat_id=message.chat.id,
        media_type="video",
        full_name=message.from_user.full_name,
        username=message.from_user.username,
    )
    if not ok and err_msg:
        await message.answer(err_msg)


@router.callback_query(F.data.startswith("pick_media:"))
async def cb_pick_media(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user:
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or parts[1] not in ("photo", "video"):
        await callback.answer("Gecersiz secim.", show_alert=True)
        return

    media_type = parts[1]
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    ok, err_msg = await _deliver_media_to_user(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=chat_id,
        media_type=media_type,
        full_name=callback.from_user.full_name,
        username=callback.from_user.username,
    )
    if not ok:
        await callback.answer(err_msg or "Islem tamamlanamadi.", show_alert=True)
        return

    await callback.answer("Video gonderildi." if media_type == "video" else "Fotograf gonderildi.")


@router.message(Command("profil"))
async def cmd_profile(message: Message) -> None:
    if not message.from_user:
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    summary = await run_db(get_user_summary, message.from_user.id)
    pts = summary[3] if summary else 0.0
    streak = summary[5] if summary else 0
    rank, total_users = await run_db(get_user_rank, message.from_user.id)
    pending_cnt, approved_cnt, rejected_cnt = await run_db(get_user_submission_counts, message.from_user.id)
    rank_str = f"#{rank}/{total_users}" if rank else "-"
    await message.answer(
        f"Profil Ozeti ({message.from_user.full_name}):\n"
        f"- Puan: {fmt_pts(pts)}\n"
        f"- Gunluk Seri: {streak} gun\n"
        f"- Siralama: {rank_str}\n"
        f"- Onaylanan: {approved_cnt} | Bekleyen: {pending_cnt} | Reddedilen: {rejected_cnt}",
        reply_markup=build_media_picker_keyboard(),
    )


@router.message(Command("gonderilerim"))
async def cmd_my_submissions(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    await _send_user_submissions_visual(bot, message.chat.id, message.from_user.id)


@router.message(Command("gunluk"))
async def cmd_daily(message: Message) -> None:
    if not message.from_user:
        return
    if await run_db(is_user_banned, message.from_user.id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    _, _, status_msg = await run_db(claim_daily_reward, message.from_user.id)
    await message.answer(status_msg, reply_markup=build_media_picker_keyboard())


@router.message(Command("paylas"))
async def cmd_share(message: Message) -> None:
    if not message.from_user:
        return
    if await run_db(is_user_banned, message.from_user.id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    share_text = (
        f"Grubu paylas ve +{fmt_pts(SHARE_REWARD_POINTS)} puan kazan!\n\n"
        f"Davet baglantisi: {GROUP_INVITE_LINK}\n"
        "Baglantiyi paylastiktan sonra asagidaki butona basarak puanini alabilirsin."
    )
    await message.answer(share_text, reply_markup=build_share_keyboard())


@router.callback_query(F.data == "claim_share")
async def cb_claim_share(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    if await run_db(is_user_banned, callback.from_user.id):
        await callback.answer("Hesabin bot kullanimina kapatilmistir.", show_alert=True)
        return
    await run_db(
        upsert_user,
        callback.from_user.id,
        callback.from_user.username,
        callback.from_user.full_name,
    )
    _, _, status_msg = await run_db(claim_share_reward, callback.from_user.id)
    await callback.answer(status_msg, show_alert=True)


@router.callback_query(F.data.startswith("delpick:"))
async def cb_delete_pick(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    user_id = callback.from_user.id
    if await run_db(is_user_banned, user_id):
        await callback.answer("Hesabin bot kullanimina kapatilmistir.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz gonderi ID.", show_alert=True)
        return
    sub_id = int(parts[1])
    sub = await run_db(get_submission_for_user, sub_id, user_id)
    if not sub:
        await callback.answer("Bu gonderi sana ait degil.", show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"Gonderi #{sub_id} icin silme sebebini sec:",
            reply_markup=build_delete_reason_keyboard(sub_id),
        )


@router.callback_query(F.data.startswith("delreason:"))
async def cb_delete_reason(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user:
        return
    user_id = callback.from_user.id
    if await run_db(is_user_banned, user_id):
        await callback.answer("Hesabin bot kullanimina kapatilmistir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit():
        await callback.answer("Gecersiz secim.", show_alert=True)
        return

    sub_id = int(parts[1])
    reason_key = parts[2]

    if reason_key == "custom":
        pending_custom_delete_sub[user_id] = sub_id
        pending_support_category.pop(user_id, None)
        pending_user_media_comment_sub.pop(user_id, None)
        pending_number_pick_user.discard(user_id)
        pending_arouse_media_user.discard(user_id)
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                f"Gonderi #{sub_id} icin silme aciklamasini yazip gonderebilirsin:",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="Iptal", callback_data="cancel_pending")]]
                ),
            )
        return

    reason_text = DELETE_REASONS.get(reason_key)
    if not reason_text:
        await callback.answer("Gecersiz sebep.", show_alert=True)
        return

    ok, msg = await _create_and_forward_delete_request(
        bot=bot,
        user_id=user_id,
        username=callback.from_user.username,
        full_name=callback.from_user.full_name,
        submission_id=sub_id,
        reason=reason_text,
    )
    await callback.answer("Gonderildi." if ok else "Hata", show_alert=not ok)
    if callback.message:
        await callback.message.answer(msg)


@router.message(Command("resimsil"))
async def cmd_request_delete_photo(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    if await run_db(is_user_banned, message.from_user.id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )

    raw_text = (message.text or "").strip()
    parts = raw_text.split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit():
        await _send_user_submissions_visual(bot, message.chat.id, message.from_user.id)
        return

    sub_id = int(parts[1])
    reason = parts[2].strip() if len(parts) >= 3 else ""
    if not reason:
        sub = await run_db(get_submission_for_user, sub_id, message.from_user.id)
        if not sub:
            await message.answer("Bu ID ile sana ait bir gonderi bulunamadi.")
            return
        await message.answer(
            f"Gonderi #{sub_id} icin silme sebebini sec:",
            reply_markup=build_delete_reason_keyboard(sub_id),
        )
        return

    _, msg = await _create_and_forward_delete_request(
        bot=bot,
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
        submission_id=sub_id,
        reason=reason,
    )
    await message.answer(msg)


@router.message(Command("puan"))
async def cmd_points(message: Message) -> None:
    if not message.from_user:
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    pts = await run_db(get_user_points, message.from_user.id)
    await message.answer(f"Guncel puanin: {fmt_pts(pts)}", reply_markup=build_media_picker_keyboard())


@router.message(Command("durum"))
async def cmd_status(message: Message) -> None:
    if not message.from_user:
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    pending_cnt, approved_cnt, rejected_cnt = await run_db(get_user_submission_counts, message.from_user.id)
    await message.answer(
        f"Gonderi Durumun:\n"
        f"- Bekleyen: {pending_cnt}\n"
        f"- Onaylanan: {approved_cnt}\n"
        f"- Reddedilen: {rejected_cnt}",
        reply_markup=build_media_picker_keyboard(),
    )


@router.message(Command("top"))
async def cmd_top(message: Message) -> None:
    top_rows = await run_db(get_top_users, 10)
    if not top_rows:
        await message.answer("Henuz puan kaydi bulunmuyor.")
        return

    lines = ["En Yuksek Puanlar:"]
    for idx, (uid, username, full_name, pts) in enumerate(top_rows, start=1):
        name = fmt_telegram_name(uid, username, full_name)
        lines.append(f"{idx}. {name} - {fmt_pts(pts)} puan")
    await message.answer("\n".join(lines), reply_markup=build_media_picker_keyboard())


@router.message(Command("bekleyenler"))
async def cmd_pending_list(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    rows = await run_db(get_pending_submissions, limit=20)
    if not rows:
        await message.answer("Onay bekleyen gonderi bulunmuyor.", reply_markup=build_admin_panel_keyboard())
        return
    lines = ["Bekleyen Gonderiler:"]
    for sub_id, uid, username, full_name, media_type, caption in rows:
        sender = fmt_telegram_name(uid, username, full_name)
        pts_str = fmt_pts(get_reward_for_media(media_type))
        lines.append(f"- #{sub_id} [{media_type}, +{pts_str}] {sender}: {caption or '-'}")
    await message.answer("\n".join(lines), reply_markup=build_admin_panel_keyboard())


@router.message(Command("kanalayar"))
async def cmd_set_channel(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2:
        current = await run_db(get_target_channel_id)
        await message.answer(
            f"Mevcut kanal ID: {current or 'Ayarlanmamis'}\n"
            "Kullanim: /kanalayar -1001234567890 veya /kanalayar kapat",
            reply_markup=build_channel_menu_keyboard(current),
        )
        return

    arg = parts[1].lower()
    if arg in ("kapat", "off", "none", "0"):
        await run_db(set_target_channel_id, None)
        await message.answer("Kanala otomatik paylasim kapatildi.", reply_markup=build_channel_menu_keyboard(None))
        return

    parsed = _parse_channel_id(parts[1])
    if parsed is None:
        await message.answer("Gecersiz kanal ID. Ornek: /kanalayar -1001234567890")
        return

    await run_db(set_target_channel_id, parsed)
    await message.answer(
        f"Onaylanan gonderilerin gidecegi kanal ayarlandi: {parsed}",
        reply_markup=build_channel_menu_keyboard(parsed),
    )


@router.message(Command("fotolar"))
async def cmd_photos(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    limit = 10
    if len(parts) >= 2 and parts[1].isdigit():
        limit = max(1, min(50, int(parts[1])))

    rows = await run_db(get_photos_for_admin, limit=limit, only_pending=False)
    if not rows:
        await message.answer("Veritabaninda kayitli fotograf bulunmuyor.")
        return

    await message.answer(f"{len(rows)} adet fotograf gonderiliyor...")
    for sub_id, uid, username, full_name, file_id, caption, status in rows:
        sender = fmt_telegram_name(int(uid), username, full_name)
        info_caption = (
            f"Fotograf #{sub_id} | Durum: {status}\n"
            f"Gonderen: {sender}\n"
            f"Aciklama: {caption or '-'}"
        )
        if status == "pending":
            kb = build_moderation_keyboard(sub_id, "photo", owner_user_id=int(uid))
        elif status == "approved":
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Tum Uyeleri Hediye Et (Mesaj Sor)",
                            callback_data=f"giftnow:{sub_id}",
                        )
                    ]
                ]
            )
        else:
            kb = None

        try:
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=file_id,
                caption=info_caption[:1024],
                reply_markup=kb,
            )
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Fotograf #%s gonderilemedi: %s", sub_id, exc)


@router.message(Command("bekleyenfotolar"))
async def cmd_pending_photos(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    await _send_pending_media_batch(bot, ADMIN_ID)


@router.message(Command("onayla"))
async def cmd_approve_by_id(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /onayla <gonderi_id>")
        return

    submission_id = int(parts[1])
    ok, reward, shared = await approve_single_submission(bot, submission_id, notify_user=True)
    if not ok:
        await message.answer("Gonderi bulunamadi veya zaten islenmis.")
        return

    extra = " ve kanala paylasildi." if shared else "."
    await message.answer(f"Gonderi #{submission_id} (+{fmt_pts(reward)} puan) onaylandi{extra}")


@router.message(Command("topluonayla"))
async def cmd_bulk_approve(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    raw_args = (message.text or "").strip().split(maxsplit=1)
    arg_str = raw_args[1].strip() if len(raw_args) > 1 else ""

    if not arg_str:
        target_ids = await run_db(get_pending_submission_ids, limit=10)
    else:
        tokens = re.findall(r"\d+", arg_str)
        if not tokens:
            await message.answer("Kullanim: /topluonayla [adet] veya /topluonayla <id1> <id2> ...")
            return
        if len(tokens) == 1 and " " not in arg_str and "," not in arg_str:
            count = max(1, min(100, int(tokens[0])))
            target_ids = await run_db(get_pending_submission_ids, limit=count)
        else:
            seen_ids: set[int] = set()
            target_ids = []
            for tok in tokens:
                val = int(tok)
                if val not in seen_ids:
                    seen_ids.add(val)
                    target_ids.append(val)

    if not target_ids:
        await message.answer("Onaylanacak bekleyen gonderi bulunamadi.")
        return

    approved_count = 0
    shared_count = 0
    total_reward = 0.0
    for sub_id in target_ids:
        ok, reward, shared = await approve_single_submission(bot, sub_id, notify_user=True)
        if ok:
            approved_count += 1
            total_reward += reward
            if shared:
                shared_count += 1
        await asyncio.sleep(0.15)

    await message.answer(
        f"Toplu onay tamamlandi.\n"
        f"- Onaylanan: {approved_count}/{len(target_ids)}\n"
        f"- Toplam verilen puan: +{fmt_pts(total_reward)}\n"
        f"- Kanala atilan: {shared_count}"
    )


@router.message(Command("reddet"))
async def cmd_reject_by_id(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /reddet <gonderi_id>")
        return

    submission_id = int(parts[1])
    ok, target_user_id = await run_db(reject_submission, submission_id)
    if not ok:
        await message.answer("Gonderi bulunamadi veya zaten islenmis.")
        return

    if target_user_id:
        try:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} reddedildi.",
            )
        except Exception as exc:
            logger.warning("Kullaniciya red bildirimi gonderilemedi: %s", exc)
    await message.answer(f"Gonderi #{submission_id} reddedildi.")


@router.message(Command("puanekle"))
async def cmd_add_points(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 3 or not parts[1].isdigit():
        await message.answer("Kullanim: /puanekle <kullanici_id> <puan>")
        return
    amount = _parse_float(parts[2])
    if amount is None or amount <= 0:
        await message.answer("Gecerli pozitif bir puan girin (orn: 0.5 veya 10).")
        return

    target_user_id = int(parts[1])
    new_pts = await run_db(adjust_user_points, target_user_id, amount)
    amt_str = fmt_pts(amount)
    new_str = fmt_pts(new_pts)
    try:
        await bot.send_message(
            chat_id=target_user_id,
            text=f"Hesabina +{amt_str} puan eklendi. Yeni puanin: {new_str}",
        )
    except Exception as exc:
        logger.warning("Kullaniciya puan bildirimi gonderilemedi: %s", exc)
    await message.answer(f"{target_user_id} kullanicisina +{amt_str} puan eklendi (Guncel: {new_str}).")


@router.message(Command("puansil"))
async def cmd_remove_points(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 3 or not parts[1].isdigit():
        await message.answer("Kullanim: /puansil <kullanici_id> <puan>")
        return
    amount = _parse_float(parts[2])
    if amount is None or amount <= 0:
        await message.answer("Gecerli pozitif bir puan girin (orn: 0.5 veya 5).")
        return

    target_user_id = int(parts[1])
    new_pts = await run_db(adjust_user_points, target_user_id, -amount)
    amt_str = fmt_pts(amount)
    new_str = fmt_pts(new_pts)
    try:
        await bot.send_message(
            chat_id=target_user_id,
            text=f"Hesabindan {amt_str} puan dusuldu. Yeni puanin: {new_str}",
        )
    except Exception as exc:
        logger.warning("Kullaniciya puan silme bildirimi gonderilemedi: %s", exc)
    await message.answer(f"{target_user_id} kullanicisindan {amt_str} puan dusuldu (Guncel: {new_str}).")


@router.message(Command("sifirla"))
async def cmd_reset_points(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or parts[1].lower() != "onay":
        await message.answer(
            "Tum puanlari sifirlamak icin onayla:",
            reply_markup=build_reset_confirm_keyboard(),
        )
        return
    count = await run_db(reset_all_points)
    await message.answer(f"{count} kullanicinin puani 0 olarak sifirlandi.")


@router.message(Command("duyuru"))
async def cmd_broadcast(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    raw_text = (message.text or "").strip()
    parts = raw_text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "Kullanim: /duyuru <metin> veya asagidaki butonlardan sec:",
            reply_markup=build_broadcast_menu_keyboard(),
        )
        return

    await broadcast_text_to_all(bot, message.chat.id, parts[1].strip())


@router.message(Command("yasakla"))
async def cmd_ban_user(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /yasakla <kullanici_id>")
        return
    uid = int(parts[1])
    if uid == ADMIN_ID:
        await message.answer("Admin kullanicisi yasaklanamaz.")
        return
    await run_db(set_user_ban, uid, True)
    await message.answer(f"{uid} ID'li kullanici yasaklandi.")


@router.message(Command("yasakkaldir"))
async def cmd_unban_user(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /yasakkaldir <kullanici_id>")
        return
    uid = int(parts[1])
    await run_db(set_user_ban, uid, False)
    await message.answer(f"{uid} ID'li kullanicinin yasagi kaldirildi.")


async def _forward_media_to_admin(
    bot: Bot,
    submission_id: int,
    media_type: str,
    file_id: str,
    admin_text: str,
    user_chat_id: int,
    owner_user_id: int,
) -> None:
    try:
        if media_type == "photo":
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=file_id,
                caption=admin_text[:1024],
                reply_markup=build_moderation_keyboard(submission_id, "photo", owner_user_id=owner_user_id),
            )
        else:
            await bot.send_video(
                chat_id=ADMIN_ID,
                video=file_id,
                caption=admin_text[:1024],
                reply_markup=build_moderation_keyboard(submission_id, "video", owner_user_id=owner_user_id),
                request_timeout=180,
            )
    except Exception as exc:
        logger.exception("Admin mesaj gonderim hatasi (#%s): %s", submission_id, exc)
        try:
            await bot.send_message(
                chat_id=user_chat_id,
                text=f"Gonderin #{submission_id} kaydedildi ancak admine iletilirken gecikme/hata olustu.",
            )
        except Exception:
            pass


@router.message(F.photo | F.video)
async def handle_media(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    if await run_db(is_user_banned, user_id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return

    await run_db(
        upsert_user,
        user_id,
        message.from_user.username,
        message.from_user.full_name,
    )

    if message.photo:
        media_type = "photo"
        file_id = message.photo[-1].file_id
    elif message.video:
        media_type = "video"
        file_id = message.video.file_id
    else:
        return

    # Kullanici Botu Azdir oyunundaysa medya sadece admine Azdirici paneline gider
    if user_id in pending_arouse_media_user:
        pending_arouse_media_user.discard(user_id)
        game_sub_id = await run_db(create_game_submission, user_id, media_type, file_id, message.caption)
        sender_label = fmt_user_with_username(user_id, message.from_user.username, message.from_user.full_name)
        admin_cap = (
            f"Azdirici Oyun #{game_sub_id} ({media_type})\n"
            f"Gonderen: {sender_label}\n"
            f"Not: {message.caption or '-'}"
        )
        kb = build_arouse_verdict_keyboard(game_sub_id)
        try:
            if media_type == "video":
                await bot.send_video(
                    chat_id=ADMIN_ID,
                    video=file_id,
                    caption=admin_cap[:1024],
                    reply_markup=kb,
                    request_timeout=180,
                )
            else:
                await bot.send_photo(
                    chat_id=ADMIN_ID,
                    photo=file_id,
                    caption=admin_cap[:1024],
                    reply_markup=kb,
                )
        except Exception as exc:
            logger.warning("Azdirici oyun medyasi admine iletilemedi: %s", exc)
        await message.answer("Medyan bot degerlendirmesine (Azdirici) gonderildi! Sonuc bekleniyor.")
        return

    submission_id = await run_db(
        create_submission,
        user_id=user_id,
        media_type=media_type,
        file_id=file_id,
        caption=message.caption,
    )

    user_label = fmt_telegram_name(
        user_id,
        message.from_user.username,
        message.from_user.full_name,
    )
    pts_str = fmt_pts(get_reward_for_media(media_type))
    admin_text = (
        f"Yeni gonderi #{submission_id} [{media_type}, +{pts_str} puan]\n"
        f"Kullanici: {user_label}\n"
        f"Aciklama: {message.caption or '-'}"
    )

    await message.answer(f"Gonderin #{submission_id} alindi ve admin onayina iletiliyor.")
    asyncio.create_task(
        _forward_media_to_admin(
            bot=bot,
            submission_id=submission_id,
            media_type=media_type,
            file_id=file_id,
            admin_text=admin_text,
            user_chat_id=message.chat.id,
            owner_user_id=user_id,
        )
    )


@router.message(F.text & ~F.text.startswith("/"))
async def handle_pending_text_flows(message: Message, bot: Bot) -> None:
    if not message.from_user or not message.text:
        return
    user_id = message.from_user.id
    text_val = message.text.strip()
    if not text_val:
        return

    if user_id == ADMIN_ID:
        if ADMIN_ID in pending_admin_dm_lookup:
            pending_admin_dm_lookup.discard(ADMIN_ID)
            resolved = await run_db(resolve_user_by_query, text_val)
            if not resolved:
                await message.answer("Bu ID veya kullanici adi ile kullanici bulunamadi.")
                return
            await _start_admin_dm_session(bot, message.chat.id, resolved[0])
            return

        if ADMIN_ID in pending_admin_gift_note_sub:
            sub_id = pending_admin_gift_note_sub.pop(ADMIN_ID)
            await gift_photo_to_all_users(bot, message.chat.id, sub_id, custom_note=text_val)
            return

        if ADMIN_ID in pending_admin_goal_set:
            pending_admin_goal_set.discard(ADMIN_ID)
            if not text_val.isdigit() or int(text_val) < 1:
                await message.answer("Gecerli bir pozitif tam sayi gir.")
                return
            goal_val = int(text_val)
            await run_db(set_gallery_goal, goal_val)
            await message.answer(f"Galeri hedefi {goal_val} olarak guncellendi.")
            return

        if ADMIN_ID in pending_admin_reply_ticket:
            ticket_id = pending_admin_reply_ticket.pop(ADMIN_ID)
            target_uid = await run_db(get_support_ticket_user_id, ticket_id)
            if not target_uid:
                await message.answer("Destek kaydi bulunamadi.")
                return
            try:
                await bot.send_message(
                    chat_id=target_uid,
                    text=f"Destek Talebi #{ticket_id} Yaniti:\n{text_val}",
                )
                await message.answer(f"Destek #{ticket_id} cevabi kullaniciya (ID:{target_uid}) gonderildi.")
            except Exception as exc:
                logger.warning("Destek cevabi gonderilemedi (#%s): %s", ticket_id, exc)
                await message.answer("Cevap kullaniciya iletilemedi.")
            return

        if ADMIN_ID in pending_admin_dm_user:
            target_uid = pending_admin_dm_user.pop(ADMIN_ID)
            try:
                await bot.send_message(
                    chat_id=target_uid,
                    text=f"Yoneticiden Mesaj:\n{text_val}\n\n(Bu mesaja dogrudan yazarak cevap verebilirsin)",
                )
                await message.answer(
                    f"Mesaj kullaniciya (ID:{target_uid}) gonderildi. Mesaj ekranin kapatildi; kullanici yazinca geri gelir."
                )
            except Exception as exc:
                logger.warning("Direkt mesaj gonderilemedi (%s): %s", target_uid, exc)
                await message.answer("Mesaj kullaniciya iletilemedi.")
            return

        if ADMIN_ID in pending_admin_broadcast:
            pending_admin_broadcast.discard(ADMIN_ID)
            await broadcast_text_to_all(bot, message.chat.id, text_val)
            return

    if user_id in pending_number_pick_user:
        if not text_val.isdigit() or int(text_val) < 1:
            await message.answer("Lutfen 1 veya daha buyuk bir tam sayi yaz:")
            return
        picked_num = int(text_val)
        pending_number_pick_user.discard(user_id)
        item = await run_db(get_approved_media_by_number, picked_num)
        if not item:
            await run_db(adjust_user_points, user_id, NUMBER_PICK_COST_POINTS)
            await message.answer("Galeride onayli medya bulunamadi, 2 puanin iade edildi.")
            return
        sub_id, m_type, f_id, cap = item
        kb = build_won_media_keyboard(sub_id)
        out_cap = f"Sayi #{picked_num} Secimi (Galeri #{sub_id})" + (f"\n{cap}" if cap else "")
        try:
            if m_type == "video":
                await bot.send_video(
                    chat_id=message.chat.id,
                    video=f_id,
                    caption=out_cap[:1024],
                    protect_content=True,
                    reply_markup=kb,
                    request_timeout=180,
                )
            else:
                await bot.send_photo(
                    chat_id=message.chat.id,
                    photo=f_id,
                    caption=out_cap[:1024],
                    protect_content=True,
                    reply_markup=kb,
                )
            await run_db(record_gallery_sent, recipient_user_id=user_id, submission_id=sub_id)
        except Exception as exc:
            logger.warning("Sayi sec medyasi gonderilemedi: %s", exc)
            await run_db(adjust_user_points, user_id, NUMBER_PICK_COST_POINTS)
            await message.answer("Medya gonderilirken hata olustu, 2 puanin iade edildi.")
        return

    if user_id in pending_arouse_media_user:
        await message.answer("Bu oyun icin lutfen bir fotograf veya video gonder (veya Iptal'e bas).")
        return

    if await run_db(is_user_banned, user_id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return

    if user_id in pending_user_media_comment_sub:
        sub_id = pending_user_media_comment_sub.pop(user_id)
        comment_id = await run_db(create_media_comment, sub_id, user_id, text_val)
        sender_label = fmt_user_with_username(user_id, message.from_user.username, message.from_user.full_name)
        try:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"Yeni Medya Yorumu #{comment_id} | Gonderi #{sub_id}\n"
                    f"Yazan: {sender_label}\n"
                    f"Yorum: {text_val}"
                ),
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="Begen (+1 Puan)", callback_data=f"mclike:{comment_id}")]
                    ]
                ),
            )
        except Exception as exc:
            logger.warning("Medya yorumu admine iletilemedi: %s", exc)
        await message.answer("Yorumun kaydedildi! Admin tarafindan begenilirse +1 puan kazanacaksin.")
        return

    if user_id in pending_user_transfer_target:
        target_uid = pending_user_transfer_target.pop(user_id)
        amt = _parse_float(text_val)
        if amt is None or amt <= 0:
            await message.answer("Gecerli pozitif bir puan gir.")
            return
        ok, msg = await run_db(transfer_user_points, user_id, target_uid, amt)
        await message.answer(msg)
        if ok:
            try:
                await bot.send_message(
                    chat_id=target_uid,
                    text=f"{fmt_telegram_name(user_id, message.from_user.username, message.from_user.full_name)} sana {fmt_pts(amt)} puan gonderdi!",
                )
            except Exception:
                pass
        return

    if user_id in pending_custom_delete_sub:
        sub_id = pending_custom_delete_sub.pop(user_id)
        _, msg = await _create_and_forward_delete_request(
            bot=bot,
            user_id=user_id,
            username=message.from_user.username,
            full_name=message.from_user.full_name,
            submission_id=sub_id,
            reason=text_val,
        )
        await message.answer(msg)
        return

    if user_id in pending_support_category:
        cat_label = pending_support_category.pop(user_id)
        full_msg = f"[{cat_label}] {text_val}"
        ticket_id = await run_db(create_support_ticket, user_id, full_msg)
        await message.answer(
            f"Destek/yorum talebin (#{ticket_id}) kaydedildi. "
            "Acik talepler her 2 saatte bir admine iletilmektedir."
        )
        return

    # Kullanici adminden gelen mesaja cevap verirse admine bildirim + Sohbeti Ac butonu gider
    if user_id != ADMIN_ID:
        await run_db(upsert_user, user_id, message.from_user.username, message.from_user.full_name)
        sender_label = fmt_user_with_username(user_id, message.from_user.username, message.from_user.full_name)
        try:
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=f"Kullanicidan Cevap / Mesaj:\nKimden: {sender_label}\nMesaj: {text_val}",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="Sohbeti Ac / Cevap Yaz", callback_data=f"dmopen:{user_id}")]
                    ]
                ),
            )
            await message.answer("Mesajin yoneticisine iletildi.")
        except Exception as exc:
            logger.warning("Kullanici cevabi admine iletilemedi: %s", exc)


@router.callback_query(F.data.startswith("approve:"))
async def cb_approve(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) < 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz gonderi ID.", show_alert=True)
        return

    submission_id = int(parts[1])
    custom_reward = _parse_float(parts[2]) if len(parts) >= 3 else None

    ok, target_user_id, media_type, file_id, caption, reward = await run_db(
        approve_submission_and_get_media,
        submission_id,
        custom_reward,
    )
    if not ok:
        await callback.answer("Gonderi bulunamadi veya zaten islenmis.", show_alert=True)
        return

    shared = await publish_to_channel(bot, submission_id, media_type, file_id, caption)
    reward_str = fmt_pts(reward)

    if callback.message:
        status_note = f"\n\nDurum: ONAYLANDI (+{reward_str} puan)" + (" [Kanala Atildi]" if shared else "")
        try:
            await callback.message.edit_caption(
                caption=((callback.message.caption or "") + status_note)[:1024],
                reply_markup=None,
            )
        except Exception:
            try:
                await callback.message.edit_text(
                    ((callback.message.text or "") + status_note)[:4096],
                    reply_markup=None,
                )
            except Exception:
                pass

    if target_user_id:
        try:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} onaylandi ve +{reward_str} puan eklendi.",
            )
        except Exception as exc:
            logger.warning("Kullaniciya onay bildirimi gonderilemedi: %s", exc)

    await callback.answer(f"Onaylandi (+{reward_str} puan).", show_alert=True)


@router.callback_query(F.data.startswith("reject:"))
async def cb_reject(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz gonderi ID.", show_alert=True)
        return

    submission_id = int(parts[1])
    ok, target_user_id = await run_db(reject_submission, submission_id)
    if not ok:
        await callback.answer("Gonderi bulunamadi veya zaten islenmis.", show_alert=True)
        return

    if callback.message:
        try:
            await callback.message.edit_caption(
                caption=((callback.message.caption or "") + "\n\nDurum: REDDEDILDI")[:1024],
                reply_markup=None,
            )
        except Exception:
            try:
                await callback.message.edit_text(
                    ((callback.message.text or "") + "\n\nDurum: REDDEDILDI")[:4096],
                    reply_markup=None,
                )
            except Exception:
                pass

    if target_user_id:
        try:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} reddedildi.",
            )
        except Exception as exc:
            logger.warning("Kullaniciya red bildirimi gonderilemedi: %s", exc)

    await callback.answer("Reddedildi.", show_alert=True)


@router.callback_query(F.data.startswith("delapprove:"))
async def cb_delete_approve(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz talep ID.", show_alert=True)
        return

    request_id = int(parts[1])
    ok, msg, sub_id, requester_id = await run_db(resolve_delete_request, request_id, True)
    if not ok:
        await callback.answer(msg, show_alert=True)
        return

    if callback.message:
        try:
            await callback.message.edit_caption(
                caption=((callback.message.caption or "") + "\n\nDurum: SILME ONAYLANDI")[:1024],
                reply_markup=None,
            )
        except Exception:
            try:
                await callback.message.edit_text(
                    ((callback.message.text or "") + "\n\nDurum: SILME ONAYLANDI")[:4096],
                    reply_markup=None,
                )
            except Exception:
                pass

    if requester_id and sub_id:
        try:
            await bot.send_message(
                chat_id=requester_id,
                text=f"Gonderi #{sub_id} icin silme talebin (#{request_id}) onaylandi ve gonderi silinmis olarak isaretlendi.",
            )
        except Exception as exc:
            logger.warning("Silme onay bildirimi gonderilemedi: %s", exc)

    await callback.answer("Silme onaylandi.", show_alert=True)


@router.callback_query(F.data.startswith("delreject:"))
async def cb_delete_reject(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz talep ID.", show_alert=True)
        return

    request_id = int(parts[1])
    ok, msg, sub_id, requester_id = await run_db(resolve_delete_request, request_id, False)
    if not ok:
        await callback.answer(msg, show_alert=True)
        return

    if callback.message:
        try:
            await callback.message.edit_caption(
                caption=((callback.message.caption or "") + "\n\nDurum: SILME REDDEDILDI")[:1024],
                reply_markup=None,
            )
        except Exception:
            try:
                await callback.message.edit_text(
                    ((callback.message.text or "") + "\n\nDurum: SILME REDDEDILDI")[:4096],
                    reply_markup=None,
                )
            except Exception:
                pass

    if requester_id and sub_id:
        try:
            await bot.send_message(
                chat_id=requester_id,
                text=f"Gonderi #{sub_id} icin silme talebin (#{request_id}) reddedildi.",
            )
        except Exception as exc:
            logger.warning("Silme red bildirimi gonderilemedi: %s", exc)

    await callback.answer("Silme talebi reddedildi.", show_alert=True)


async def main() -> None:
    threading.Thread(target=_start_health_server, daemon=True).start()
    await run_db(init_db)

    session = AiohttpSession(timeout=180)
    bot = Bot(token=BOT_TOKEN, session=session)
    dp = Dispatcher()
    dp.include_router(router)

    keep_alive_task = asyncio.create_task(keep_alive_loop())
    digest_task = asyncio.create_task(support_digest_loop(bot))
    try:
        await dp.start_polling(bot)
    finally:
        keep_alive_task.cancel()
        digest_task.cancel()
        await asyncio.gather(keep_alive_task, digest_task, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
