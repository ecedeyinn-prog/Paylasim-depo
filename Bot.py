import asyncio
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import os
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
GALLERY_COST_POINTS = 1.0
SHARE_COOLDOWN_HOURS = 24
DAILY_COOLDOWN_HOURS = 24
DEFAULT_GALLERY_GOAL = 500
KEEP_ALIVE_INTERVAL_SECONDS = 600  # 10 dakika
SUPPORT_DIGEST_INTERVAL_SECONDS = 7200  # 2 saat
DEFAULT_HISTORY_LIMIT = 100
MAX_HISTORY_LIMIT = 200
MAX_RANDOM_PHOTOS = 30

HISTORY_PERIODS: dict[str, tuple[str, timedelta]] = {
    "10m": ("Son 10 Dakika", timedelta(minutes=10)),
    "1h": ("Son 1 Saat", timedelta(hours=1)),
    "2h": ("Son 2 Saat", timedelta(hours=2)),
    "1d": ("Son 1 Gun", timedelta(days=1)),
    "7d": ("Son 7 Gun", timedelta(days=7)),
    "all": ("Tum Zamanlar", timedelta(days=36500)),
}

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
                    last_share_at TIMESTAMPTZ,
                    last_daily_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("ALTER TABLE users ALTER COLUMN points TYPE DOUBLE PRECISION;")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned BOOLEAN NOT NULL DEFAULT FALSE;")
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


def spend_gallery_points(user_id: int, cost: float = GALLERY_COST_POINTS) -> tuple[bool, float]:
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
            cur.execute("UPDATE users SET points = 0, updated_at = NOW();")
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
    return _claim_cooldown_reward(
        user_id=user_id,
        col_name="last_daily_at",
        cooldown_hours=DAILY_COOLDOWN_HOURS,
        reward_points=DAILY_REWARD_POINTS,
        already_msg_prefix="Gunluk odulunu zaten aldin.",
        success_msg_prefix="Gunluk giris odulu olarak",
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


def get_user_submissions(user_id: int, limit: int = 10) -> list[tuple[int, str, str]]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, media_type, status
                FROM submissions
                WHERE user_id = %s
                ORDER BY id DESC
                LIMIT %s;
                """,
                (user_id, limit),
            )
            return [(int(r[0]), r[1], r[2]) for r in cur.fetchall()]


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


def get_approved_photo_count() -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM submissions
                WHERE media_type = 'photo' AND status = 'approved';
                """
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0


def get_random_approved_photo(recipient_user_id: int) -> tuple[int, str, str | None] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.id,
                    s.file_id,
                    s.caption
                FROM submissions s
                WHERE s.media_type = 'photo'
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
                (recipient_user_id,),
            )
            row = cur.fetchone()

            if not row:
                cur.execute(
                    "DELETE FROM gallery_logs WHERE recipient_user_id = %s;",
                    (recipient_user_id,),
                )
                cur.execute(
                    """
                    SELECT
                        s.id,
                        s.file_id,
                        s.caption
                    FROM submissions s
                    WHERE s.media_type = 'photo'
                      AND s.status = 'approved'
                    ORDER BY RANDOM()
                    LIMIT 1;
                    """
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


def build_support_close_keyboard(ticket_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Destek Bitir", callback_data=f"supclose:{ticket_id}")]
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
                reply_markup=build_support_close_keyboard(int(ticket_id)),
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


def build_moderation_keyboard(submission_id: int, media_type: str = "photo") -> InlineKeyboardMarkup:
    pts = get_reward_for_media(media_type)
    pts_str = fmt_pts(pts)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Onayla (+{pts_str})",
                    callback_data=f"approve:{submission_id}:{pts_str}",
                ),
                InlineKeyboardButton(text="Reddet", callback_data=f"reject:{submission_id}"),
            ]
        ]
    )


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
        f"Galeri cekim ucreti: -{fmt_pts(GALLERY_COST_POINTS)} puan (/galeri).\n"
        "Komutlari gormek icin /yardim yazabilirsin."
    )


@router.message(Command("yardim"))
async def cmd_help(message: Message) -> None:
    is_admin = bool(message.from_user and message.from_user.id == ADMIN_ID)
    text = (
        "Kullanici Komutlari:\n"
        "/start - Botu baslatir, kullaniciyi kaydeder ve kisa bilgilendirme verir\n"
        "/yardim - Kullanicinin yetkisine gore komut listesini gosterir\n"
        "/puan - Kullanicinin guncel puanini gosterir\n"
        "/durum - Bekleyen, onaylanan ve reddedilen gonderi sayilarini gosterir\n"
        "/top - En yuksek puanli kullanicilari sirali listeler\n"
        f"/galeri - {fmt_pts(GALLERY_COST_POINTS)} puan karsiligi onaylanmis gorsellerden rastgele bir resim gosterir\n"
        "/hedef - Galerideki mevcut onayli gorsel sayisini ve belirlenen hedefe kalan miktari gosterir\n"
        "/profil - Kullanicinin puan, siralama ve gonderi istatistiklerini ozetler\n"
        "/gonderilerim - Kullanicinin gonderdigi icerikleri ID ve durumlariyla listeler\n"
        "/gunluk - Gunluk odul/puan hakkini kontrol eder veya kazandirir\n"
        "/kurallar - Galeri ve puan sistemi kurallarini gosterir\n"
        "/paylas - Grup davet baglantisini sunar ve paylasim puani kazandirir\n"
        "/resimsil <gonderi_id> <aciklama> - Aciklama girerek admine silme talebi gonderir\n"
        "/admindestek <mesaj> - Destek, sikayet veya yorum talebini admine iletir"
    )
    if is_admin:
        text += (
            "\n\nAdmin Komutlari:\n"
            "/istatistik - Bot, kullanici ve gonderi istatistiklerini gosterir\n"
            f"/gecmis [adet] - Zaman dilimi ve foto/liste secenegiyle gecmis resimleri gosterir (varsayilan {DEFAULT_HISTORY_LIMIT}, maks {MAX_HISTORY_LIMIT})\n"
            f"/rastgelefoto [adet] - Galeriden onayli fotograflardan istenen adet kadar rastgele atar (1-{MAX_RANDOM_PHOTOS})\n"
            "/fotosil <id1> [id2 ...] - ID'si verilen fotograflari havuzdan silinmis olarak isaretler\n"
            "/galerigecmis [adet|kullanici_id] - Botun kime hangi resmi attigini kullanici adlariyla gosterir\n"
            "/kisigecmis <kullanici_adi|id> [adet] - Hangi gecmisi gormek istedigini secenekle sorar\n"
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
            "/kanalayar <kanal_id|kapat> - Onaylanan gonderilerin otomatik dusecegi kanali ayarlar veya kapatir\n"
            "/sifirla - Puanlari sifirlamak icin kullanilir\n"
            "/duyuru <metin> - Bot kullanicilarina toplu duyuru gonderir\n"
            "/yasakla <kullanici_id> - Kullanicinin botu veya gonderi sistemini kullanmasini engeller\n"
            "/yasakkaldir <kullanici_id> - Kullanicinin engelini kaldirir"
        )
    await message.answer(text)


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
            "Destek, sikayet veya yorumunu yazmak icin:\n"
            "/admindestek <mesajin>\n"
            "Ornek: /admindestek Galeri puanim eksik gorunuyor"
        )
        return

    ticket_id = await run_db(create_support_ticket, message.from_user.id, support_msg)
    await message.answer(
        f"Destek/yorum talebin (#{ticket_id}) kaydedildi. "
        "Acik talepler her 2 saatte bir admine iletilmektedir."
    )


@router.callback_query(F.data.startswith("supclose:"))
async def cb_close_support_ticket(callback: CallbackQuery) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz destek ID.", show_alert=True)
        return

    ticket_id = int(parts[1])
    ok, msg = await run_db(close_support_ticket, ticket_id)
    if not ok:
        await callback.answer(msg, show_alert=True)
        return

    if callback.message:
        updated_text = ((callback.message.text or "") + "\n\nDurum: DESTEK BITIRILDI")[:4096]
        await callback.message.edit_text(updated_text, reply_markup=None)

    await callback.answer("Destek bitirildi.")


@router.message(Command("istatistik"))
async def cmd_stats(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    stats = await run_db(get_bot_stats)
    channel_id = await run_db(get_target_channel_id)
    goal = await run_db(get_gallery_goal)
    await message.answer(
        "Bot Istatistikleri:\n"
        f"- Toplam kullanici: {stats['total_users']} (Yasakli: {stats['banned_users']})\n"
        f"- Toplam puan: {fmt_pts(stats['total_points'])}\n"
        f"- Toplam gonderi: {stats['total_subs']}\n"
        f"- Onaylanan: {stats['approved_subs']} (Foto: {stats['approved_photos']}, Video: {stats['approved_videos']})\n"
        f"- Bekleyen: {stats['pending_subs']} | Reddedilen: {stats['rejected_subs']} | Silinen: {stats['deleted_subs']}\n"
        f"- Acik destek/yorum talebi: {stats['open_tickets']}\n"
        f"- Bekleyen silme talebi: {stats['pending_deletes']}\n"
        f"- Galeri gonderim kaydi: {stats['gallery_sent_count']}\n"
        f"- Galeri hedefi: {stats['approved_photos']}/{goal}\n"
        f"- Hedef kanal: {channel_id or 'Ayarlanmamis'}"
    )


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

    count = clamp_random_count(requested_count)
    rows = await run_db(get_random_approved_photos_batch, count)
    if not rows:
        await message.answer("Galeride onaylanmis fotograf bulunmuyor.")
        return

    chat_id = message.chat.id
    note = f" (en fazla {MAX_RANDOM_PHOTOS} adet gonderilir)" if requested_count > MAX_RANDOM_PHOTOS else ""
    await message.answer(f"Galeriden {len(rows)} adet rastgele fotograf gonderiliyor{note}...")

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

    await message.answer(
        f"Rastgele foto islemi tamamlandi: {sent_count}/{len(rows)} gonderildi"
        + (f" (Hata: {failed_count})" if failed_count else ".")
    )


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
    limit = DEFAULT_HISTORY_LIMIT

    if len(parts) >= 2:
        resolved = await run_db(resolve_user_by_query, parts[1])
        if parts[1].isdigit() and int(parts[1]) < 100000:
            limit = clamp_history_limit(int(parts[1]))
        elif resolved is not None:
            recipient_filter = resolved[0]
            if len(parts) >= 3 and parts[2].isdigit():
                limit = clamp_history_limit(int(parts[2]))
        else:
            await message.answer("Kullanici bulunamadi. Ornek: /galerigecmis @kullaniciadi veya /galerigecmis 50")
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
    lines = [header]
    for _, r_uid, r_user, r_name, sub_id, o_uid, o_user, o_name, sent_at in rows:
        alici = fmt_user_with_username(int(r_uid), r_user, r_name)
        gonderen = fmt_user_with_username(int(o_uid), o_user, o_name) if o_uid is not None else "-"
        zaman = sent_at.strftime("%d.%m %H:%M") if hasattr(sent_at, "strftime") else str(sent_at)
        lines.append(f"- [{zaman}] {alici} <- Galeri #{sub_id} (Atan: {gonderen})")

    await _send_chunked_messages(bot=message.bot, chat_id=message.chat.id, lines=lines)


@router.message(Command("kisigecmis"))
async def cmd_user_gallery_history(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        await message.answer("Kullanim: /kisigecmis <kullanici_adi|id> [adet]")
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


@router.message(Command("kimatti"))
async def cmd_who_submitted(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanim: /kimatti <gonderi_id>")
        return

    sub_id = int(parts[1])
    sub_row = await run_db(get_submission_owner_info, sub_id)
    if not sub_row:
        await message.answer(f"#{sub_id} numarali gonderi bulunamadi.")
        return

    _, owner_id, owner_user, owner_name, media_type, status, caption, file_id, created_at = sub_row
    tg_name = fmt_telegram_name(int(owner_id), owner_user, owner_name)
    uname_str = f"@{owner_user.lstrip('@')}" if owner_user else "yok"
    tarih = created_at.strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "strftime") else str(created_at)

    info_text = (
        f"Gonderi #{sub_id} Bilgisi:\n"
        f"- Atan Kisi: {tg_name}\n"
        f"- Kullanici Adi: {uname_str}\n"
        f"- Tur: {media_type} | Durum: {status}\n"
        f"- Tarih: {tarih}\n"
        f"- Aciklama: {caption or '-'}"
    )
    if media_type == "photo" and file_id:
        await bot.send_photo(chat_id=ADMIN_ID, photo=file_id, caption=info_text[:1024])
    elif media_type == "video" and file_id:
        await bot.send_video(chat_id=ADMIN_ID, video=file_id, caption=info_text[:1024], request_timeout=180)
    else:
        await message.answer(info_text)


@router.message(Command("silincekresimler", "silinecekresimler"))
async def cmd_delete_requests_photos(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    rows = await run_db(get_pending_delete_photos, limit=25)
    if not rows:
        await message.answer("Silinmek istenen bekleyen fotograf bulunmuyor.")
        return

    await message.answer(f"{len(rows)} adet silinmek istenen fotograf gonderiliyor...")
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
                chat_id=ADMIN_ID,
                photo=file_id,
                caption=info_caption[:1024],
                reply_markup=build_delete_request_keyboard(int(req_id)),
            )
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Silme talebi #%s fotografi gonderilemedi: %s", req_id, exc)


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
    custom_note = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else None

    photo_row = await run_db(get_photo_submission_by_id, sub_id)
    if not photo_row:
        await message.answer(f"#{sub_id} numarali bir fotograf kaydi bulunamadi.")
        return

    _, file_id, original_caption, status = photo_row
    if status != "approved":
        await message.answer(
            f"Gonderi #{sub_id} onayli degil (mevcut durum: {status}). Once onaylaman gerekir."
        )
        return

    user_ids = await run_db(get_active_recipient_user_ids)
    if not user_ids:
        await message.answer("Hediye gonderilecek aktif kullanici bulunamadi.")
        return

    caption_lines = [f"Hediye Galeri #{sub_id}"]
    if custom_note:
        caption_lines.append(custom_note)
    elif original_caption:
        caption_lines.append(original_caption)
    gift_caption = "\n".join(caption_lines)[:1024]

    await message.answer(f"Galeri #{sub_id} {len(user_ids)} uyeye hediye olarak gonderiliyor...")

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

    await message.answer(
        f"Hediye dagitimi tamamlandi (#{sub_id}).\n"
        f"- Gonderilen: {sent_count}\n"
        f"- Ulasamayan/Hata: {failed_count}"
    )


@router.message(Command("kurallar"))
async def cmd_rules(message: Message) -> None:
    goal = await run_db(get_gallery_goal)
    await message.answer(
        "Galeri ve Puan Kurallari:\n"
        f"- Onaylanan fotograf: +{fmt_pts(PHOTO_REWARD_POINTS)} puan\n"
        f"- Onaylanan video: +{fmt_pts(VIDEO_REWARD_POINTS)} puan\n"
        f"- /galeri cekim ucreti: -{fmt_pts(GALLERY_COST_POINTS)} puan\n"
        f"- Gunluk odul (/gunluk): +{fmt_pts(DAILY_REWARD_POINTS)} puan (24 saatte 1)\n"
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


@router.message(Command("galeri"))
async def cmd_gallery(message: Message, bot: Bot) -> None:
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

    if await run_db(get_approved_photo_count) == 0:
        await message.answer("Galeride henuz onaylanmis fotograf bulunmuyor.")
        return

    paid, remaining_pts = await run_db(spend_gallery_points, message.from_user.id, GALLERY_COST_POINTS)
    if not paid:
        await message.answer(
            f"/galeri kullanmak icin en az {fmt_pts(GALLERY_COST_POINTS)} puan gerekli.\n"
            f"Mevcut puanin: {fmt_pts(remaining_pts)}"
        )
        return

    item = await run_db(get_random_approved_photo, recipient_user_id=message.from_user.id)
    if not item:
        await run_db(adjust_user_points, message.from_user.id, GALLERY_COST_POINTS)
        await message.answer("Galeride henuz onaylanmis fotograf bulunmuyor.")
        return

    sub_id, file_id, caption = item
    text = (
        f"Galeri #{sub_id} (-{fmt_pts(GALLERY_COST_POINTS)} puan | Kalan: {fmt_pts(remaining_pts)})"
        + (f"\n{caption}" if caption else "")
    )

    try:
        await bot.send_photo(
            chat_id=message.chat.id,
            photo=file_id,
            caption=text,
            protect_content=True,
        )
        await run_db(record_gallery_sent, recipient_user_id=message.from_user.id, submission_id=sub_id)
    except Exception:
        await run_db(adjust_user_points, message.from_user.id, GALLERY_COST_POINTS)
        raise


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
    pts = await run_db(get_user_points, message.from_user.id)
    rank, total_users = await run_db(get_user_rank, message.from_user.id)
    pending_cnt, approved_cnt, rejected_cnt = await run_db(get_user_submission_counts, message.from_user.id)
    rank_str = f"#{rank}/{total_users}" if rank else "-"
    await message.answer(
        f"Profil Ozeti ({message.from_user.full_name}):\n"
        f"- Puan: {fmt_pts(pts)}\n"
        f"- Siralama: {rank_str}\n"
        f"- Onaylanan: {approved_cnt} | Bekleyen: {pending_cnt} | Reddedilen: {rejected_cnt}"
    )


@router.message(Command("gonderilerim"))
async def cmd_my_submissions(message: Message) -> None:
    if not message.from_user:
        return
    await run_db(
        upsert_user,
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    rows = await run_db(get_user_submissions, message.from_user.id, limit=10)
    if not rows:
        await message.answer("Henuz gonderin bulunmuyor.")
        return
    lines = ["Son Gonderilerin:"]
    for sub_id, media_type, status in rows:
        lines.append(f"- #{sub_id} ({media_type}) -> {status}")
    await message.answer("\n".join(lines))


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
    await message.answer(status_msg)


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
        await message.answer("Kullanim: /resimsil <gonderi_id> <aciklama>")
        return

    reason = parts[2].strip() if len(parts) >= 3 else ""
    if not reason:
        await message.answer("Silme talebi icin aciklama yazmak zorunludur.\nKullanim: /resimsil <gonderi_id> <aciklama>")
        return

    sub_id = int(parts[1])
    sub = await run_db(get_submission_for_user, sub_id, message.from_user.id)
    if not sub:
        await message.answer("Bu ID ile sana ait bir gonderi bulunamadi.")
        return

    _, media_type, file_id, status = sub
    req_id = await run_db(
        create_delete_request,
        submission_id=sub_id,
        requester_user_id=message.from_user.id,
        reason=reason,
    )
    sender = fmt_telegram_name(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    admin_msg = (
        f"Silme Istegi #{req_id} - Gonderi #{sub_id}\n"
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
        await message.answer(f"Gonderi #{sub_id} icin silme istegin (Talep #{req_id}) admine iletildi.")
    except Exception as exc:
        logger.warning("Silme istegi admine iletilemedi (#%s): %s", sub_id, exc)
        await message.answer("Silme istegi gonderilirken bir sorun olustu.")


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
    await message.answer(f"Guncel puanin: {fmt_pts(pts)}")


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
        f"- Reddedilen: {rejected_cnt}"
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
    await message.answer("\n".join(lines))


@router.message(Command("bekleyenler"))
async def cmd_pending_list(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    rows = await run_db(get_pending_submissions, limit=20)
    if not rows:
        await message.answer("Onay bekleyen gonderi bulunmuyor.")
        return
    lines = ["Bekleyen Gonderiler:"]
    for sub_id, uid, username, full_name, media_type, caption in rows:
        sender = fmt_telegram_name(uid, username, full_name)
        pts_str = fmt_pts(get_reward_for_media(media_type))
        lines.append(f"- #{sub_id} [{media_type}, +{pts_str}] {sender}: {caption or '-'}")
    await message.answer("\n".join(lines))


@router.message(Command("kanalayar"))
async def cmd_set_channel(message: Message) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2:
        current = await run_db(get_target_channel_id)
        await message.answer(
            f"Mevcut kanal ID: {current or 'Ayarlanmamis'}\n"
            "Kullanim: /kanalayar -1001234567890 veya /kanalayar kapat"
        )
        return

    arg = parts[1].lower()
    if arg in ("kapat", "off", "none", "0"):
        await run_db(set_target_channel_id, None)
        await message.answer("Kanala otomatik paylasim kapatildi.")
        return

    parsed = _parse_channel_id(parts[1])
    if parsed is None:
        await message.answer("Gecersiz kanal ID. Ornek: /kanalayar -1001234567890")
        return

    await run_db(set_target_channel_id, parsed)
    await message.answer(f"Onaylanan gonderilerin gidecegi kanal ayarlandi: {parsed}")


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
        try:
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=file_id,
                caption=info_caption[:1024],
                reply_markup=build_moderation_keyboard(sub_id, "photo") if status == "pending" else None,
            )
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Fotograf #%s gonderilemedi: %s", sub_id, exc)


@router.message(Command("bekleyenfotolar"))
async def cmd_pending_photos(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != ADMIN_ID:
        return

    rows = await run_db(get_pending_media_for_admin, limit=25)
    if not rows:
        await message.answer("Onay bekleyen fotograf veya video bulunmuyor.")
        return

    await message.answer(f"{len(rows)} adet onay bekleyen icerik gonderiliyor...")
    for sub_id, uid, username, full_name, media_type, file_id, caption in rows:
        sender = fmt_telegram_name(int(uid), username, full_name)
        tur_etiket = "Video" if media_type == "video" else "Fotograf"
        info_caption = (
            f"Bekleyen {tur_etiket} #{sub_id}\n"
            f"Gonderen: {sender}\n"
            f"Aciklama: {caption or '-'}"
        )
        try:
            if media_type == "video":
                await bot.send_video(
                    chat_id=ADMIN_ID,
                    video=file_id,
                    caption=info_caption[:1024],
                    reply_markup=build_moderation_keyboard(int(sub_id), "video"),
                    request_timeout=180,
                )
            else:
                await bot.send_photo(
                    chat_id=ADMIN_ID,
                    photo=file_id,
                    caption=info_caption[:1024],
                    reply_markup=build_moderation_keyboard(int(sub_id), "photo"),
                )
            await asyncio.sleep(0.25)
        except Exception as exc:
            logger.warning("Bekleyen icerik #%s gonderilemedi: %s", sub_id, exc)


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
        await message.answer("Tum puanlari sifirlamak icin: /sifirla onay")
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
        await message.answer("Kullanim: /duyuru <metin>")
        return

    announcement = parts[1].strip()
    user_ids = await run_db(get_all_user_ids)
    sent = 0
    for uid in user_ids:
        try:
            await bot.send_message(chat_id=uid, text=f"Duyuru:\n{announcement}")
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            continue
    await message.answer(f"Duyuru {sent}/{len(user_ids)} kullaniciya gonderildi.")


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
) -> None:
    try:
        if media_type == "photo":
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=file_id,
                caption=admin_text[:1024],
                reply_markup=build_moderation_keyboard(submission_id, "photo"),
            )
        else:
            await bot.send_video(
                chat_id=ADMIN_ID,
                video=file_id,
                caption=admin_text[:1024],
                reply_markup=build_moderation_keyboard(submission_id, "video"),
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
    if await run_db(is_user_banned, message.from_user.id):
        await message.answer("Hesabin bot kullanimina kapatilmistir.")
        return

    await run_db(
        upsert_user,
        message.from_user.id,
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

    submission_id = await run_db(
        create_submission,
        user_id=message.from_user.id,
        media_type=media_type,
        file_id=file_id,
        caption=message.caption,
    )

    user_label = fmt_telegram_name(
        message.from_user.id,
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
        )
    )


@router.callback_query(F.data.startswith("approve:"))
async def cb_approve(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit():
        await callback.answer("Gecersiz veri.", show_alert=True)
        return

    submission_id = int(parts[1])
    parsed_reward = _parse_float(parts[2])
    ok, target_user_id, media_type, file_id, caption, reward = await run_db(
        approve_submission_and_get_media,
        submission_id,
        custom_reward=parsed_reward if parsed_reward is not None else None,
    )

    if not ok:
        await callback.answer("Bu gonderi zaten islenmis veya bulunamadi.", show_alert=True)
        return

    reward_str = fmt_pts(reward)
    shared = await publish_to_channel(bot, submission_id, media_type, file_id, caption)
    if callback.message:
        suffix = " (Kanala atildi)" if shared else ""
        await callback.message.edit_caption(
            caption=((callback.message.caption or "") + f"\n\nDurum: ONAYLANDI (+{reward_str} puan){suffix}")[:1024]
        )
    if target_user_id:
        try:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} onaylandi ve +{reward_str} puan eklendi.",
            )
        except Exception as exc:
            logger.warning("Kullaniciya onay bildirimi gonderilemedi: %s", exc)

    await callback.answer("Onaylandi.")


@router.callback_query(F.data.startswith("reject:"))
async def cb_reject(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz veri.", show_alert=True)
        return

    submission_id = int(parts[1])
    ok, target_user_id = await run_db(reject_submission, submission_id)

    if not ok:
        await callback.answer("Bu gonderi zaten islenmis veya bulunamadi.", show_alert=True)
        return

    if callback.message:
        await callback.message.edit_caption(
            caption=((callback.message.caption or "") + "\n\nDurum: REDDEDILDI")[:1024]
        )
    if target_user_id:
        try:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} reddedildi.",
            )
        except Exception as exc:
            logger.warning("Kullaniciya red bildirimi gonderilemedi: %s", exc)

    await callback.answer("Reddedildi.")


@router.callback_query(F.data.startswith(("delapprove:", "delreject:")))
async def cb_delete_request_action(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        await callback.answer("Gecersiz veri.", show_alert=True)
        return

    action, req_id = parts[0], int(parts[1])
    approve_delete = action == "delapprove"
    ok, result_msg, sub_id, requester_id = await run_db(
        resolve_delete_request,
        req_id,
        approve_delete=approve_delete,
    )
    if not ok:
        await callback.answer(result_msg, show_alert=True)
        return

    status_tag = "SILME ONAYLANDI" if approve_delete else "SILME REDDEDILDI"
    if callback.message:
        await callback.message.edit_caption(
            caption=((callback.message.caption or "") + f"\n\nDurum: {status_tag}")[:1024]
        )

    if requester_id and sub_id:
        user_note = (
            f"Gonderi #{sub_id} icin silme talebin (#{req_id}) onaylandi."
            if approve_delete
            else f"Gonderi #{sub_id} icin silme talebin (#{req_id}) reddedildi."
        )
        try:
            await bot.send_message(chat_id=requester_id, text=user_note)
        except Exception as exc:
            logger.warning("Kullaniciya silme talebi sonucu gonderilemedi: %s", exc)

    await callback.answer(status_tag)


async def main() -> None:
    await run_db(init_db)
    session = AiohttpSession(timeout=180)
    bot = Bot(token=BOT_TOKEN, session=session)
    dp = Dispatcher()
    dp.include_router(router)

    keep_alive_task = asyncio.create_task(keep_alive_loop())
    support_digest_task = asyncio.create_task(support_digest_loop(bot))
    try:
        await dp.start_polling(bot, polling_timeout=30)
    finally:
        keep_alive_task.cancel()
        support_digest_task.cancel()
        await asyncio.gather(keep_alive_task, support_digest_task, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    threading.Thread(target=_start_health_server, daemon=True).start()
    asyncio.run(main())
