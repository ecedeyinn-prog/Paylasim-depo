import asyncio
import html
import logging
import os
import threading
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import aiohttp
import psycopg
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from psycopg import sql

try:
    from psycopg_pool import ConnectionPool
except ImportError:  # psycopg_pool kurulu degilse tekil baglantiya duser
    ConnectionPool = None

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# --- AYARLAR ---
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.environ.get("ADMIN_ID", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DEFAULT_CHANNEL_ID_RAW = os.environ.get("CHANNEL_ID", "").strip()
GROUP_INVITE_LINK = os.environ.get("GROUP_LINK", "").strip()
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
EVENT_BONUS_MULTIPLIER = 1.5
SURPRISE_EVERY_N_MEDIA = 5
SURPRISE_BONUS_POINTS = 1.0
DEFAULT_GALLERY_GOAL = 500
KEEP_ALIVE_INTERVAL_SECONDS = 600

MAX_OPEN_TICKETS_PER_USER = 3
STATE_TTL_SECONDS = 900
BLOCK_SELF_APPROVE = False  # True yaparsan moderatorler kendi medyasini onaylayamaz

MOD_DAILY_GIFT_LIMIT = 2
MOD_GIFT_MAX_POINTS = 100
MOD_QUOTA_DAYS = 3
MOD_MIN_MEDIA_IN_3_DAYS = 10
MOD_DAILY_PAY_MESSAGE = (
    f"Moderatör kalabilmek için son {MOD_QUOTA_DAYS} günde en az {MOD_MIN_MEDIA_IN_3_DAYS} "
    "medya paylaşmalı veya onaylamalısın."
)

TR_TZ = timezone(timedelta(hours=3))

# komut adi -> (users tablosundaki kolon, gorunen ad)
ROLE_ALIASES: dict[str, tuple[str, str]] = {
    "mod": ("is_admin_role", "Moderatör"),
    "vip": ("is_vip", "VIP"),
    "tribute": ("is_tribute", "Tribute"),
    "yorumcu": ("is_commentator", "Yorumcu"),
}

router = Router()

# Tek kullanici icin tek bekleyen durum (destek, yukleme, yanit, hediye, duyuru, hedef)
user_state: dict[int, dict[str, Any]] = {}


# --- DURUM YONETIMI ---
def set_state(uid: int, kind: str, **data: Any) -> None:
    user_state[uid] = {"kind": kind, "data": data, "ts": time.monotonic()}


def get_state(uid: int) -> dict[str, Any] | None:
    st = user_state.get(uid)
    if not st:
        return None
    if time.monotonic() - st["ts"] > STATE_TTL_SECONDS:
        user_state.pop(uid, None)
        return None
    return st


def clear_state(uid: int) -> None:
    user_state.pop(uid, None)


def cleanup_states() -> None:
    now = time.monotonic()
    for uid in [u for u, s in user_state.items() if now - s["ts"] > STATE_TTL_SECONDS]:
        user_state.pop(uid, None)


# --- GENEL YARDIMCILAR ---
_pool = None


def init_pool() -> None:
    global _pool
    if ConnectionPool is None:
        logger.warning("psycopg_pool bulunamadi, her sorguda yeni baglanti acilacak (pip install psycopg_pool).")
        return
    _pool = ConnectionPool(
        DATABASE_URL,
        min_size=1,
        max_size=5,
        kwargs={"autocommit": True, "connect_timeout": 10},
        open=False,
    )
    _pool.open(wait=True, timeout=30)


def get_db_connection():
    if _pool is not None:
        return _pool.connection()
    return psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=10)


async def run_db(func, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)


def is_super_admin(user_id: int | None) -> bool:
    return user_id is not None and int(user_id) == ADMIN_ID


def fmt_pts(value: float) -> str:
    val = round(float(value), 2)
    return str(int(val)) if val.is_integer() else f"{val:g}"


def _parse_float(raw: str) -> float | None:
    try:
        val = float(raw.replace(",", "."))
        if val != val or val in (float("inf"), float("-inf")):
            return None
        return val
    except ValueError:
        return None


def _parse_channel_id(raw: str | None) -> int | None:
    if not raw:
        return None
    cleaned = raw.strip()
    return int(cleaned) if cleaned.lstrip("-").isdigit() else None


def fmt_copyable_user(user_id: int, username: str | None, full_name: str | None) -> str:
    safe_name = html.escape(full_name or f"ID:{user_id}")
    uname = f"<code>@{html.escape(username.lstrip('@'))}</code>" if username else "kullanıcı adı yok"
    return f"{safe_name} | {uname} | ID: <code>{int(user_id)}</code>"


def with_back(rows: list[list[InlineKeyboardButton]], back_cb: str) -> InlineKeyboardMarkup:
    copied = [list(r) for r in rows]
    copied.append([InlineKeyboardButton(text="⬅️ Geri", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=copied)


async def safe_delete_message(msg: Message | None) -> None:
    if not msg:
        return
    with suppress(Exception):
        await msg.delete()


async def safe_edit(msg: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None, parse_mode: str | None = "HTML") -> None:
    """edit_text; 'message is not modified' hatasini yutar, duzenlenemezse yeni mesaj atar."""
    try:
        await msg.edit_text(text, parse_mode=parse_mode, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        try:
            await msg.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)
        except Exception as exc2:
            logger.warning("Mesaj duzenlenemedi/gonderilemedi: %s", exc2)


# --- HEALTH & KEEP-ALIVE ---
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
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            await asyncio.sleep(KEEP_ALIVE_INTERVAL_SECONDS)
            try:
                async with session.get(ping_url) as resp:
                    logger.info("Keep-alive (%s) -> HTTP %s", ping_url, resp.status)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Keep-alive hatasi: %s", exc)


# --- VERITABANI ---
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
                    is_tribute BOOLEAN NOT NULL DEFAULT FALSE,
                    is_commentator BOOLEAN NOT NULL DEFAULT FALSE,
                    is_admin_role BOOLEAN NOT NULL DEFAULT FALSE,
                    mod_assigned_at TIMESTAMPTZ,
                    tribute_rerolls_left INTEGER NOT NULL DEFAULT 3,
                    commentator_rerolls_left INTEGER NOT NULL DEFAULT 3,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS mod_assigned_at TIMESTAMPTZ;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mod_gift_logs (
                    id SERIAL PRIMARY KEY,
                    mod_user_id BIGINT NOT NULL REFERENCES users(user_id),
                    target_user_id BIGINT NOT NULL REFERENCES users(user_id),
                    gift_label TEXT NOT NULL,
                    points DOUBLE PRECISION NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mod_activity_log (
                    id SERIAL PRIMARY KEY,
                    mod_user_id BIGINT NOT NULL REFERENCES users(user_id),
                    action TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mod_activity_uid_time ON mod_activity_log (mod_user_id, created_at);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mod_media_actions (
                    id SERIAL PRIMARY KEY,
                    mod_user_id BIGINT NOT NULL REFERENCES users(user_id),
                    submission_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mod_media_actions_mod ON mod_media_actions (mod_user_id, id);")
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
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_unique ON submissions (file_unique_id);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_user_status ON submissions (user_id, status);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_submissions_status_id ON submissions (status, id);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS support_tickets (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(user_id),
                    message_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    reply_text TEXT,
                    answered_by BIGINT,
                    answered_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    closed_at TIMESTAMPTZ
                );
                """
            )
            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS reply_text TEXT;")
            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS answered_by BIGINT;")
            cur.execute("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS answered_at TIMESTAMPTZ;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            env_ch = _parse_channel_id(DEFAULT_CHANNEL_ID_RAW)
            if env_ch is not None:
                cur.execute(
                    "INSERT INTO bot_settings (key, value) VALUES ('channel_id', %s) ON CONFLICT (key) DO NOTHING;",
                    (str(env_ch),),
                )
            cur.execute(
                "INSERT INTO bot_settings (key, value) VALUES ('gallery_goal', %s) ON CONFLICT (key) DO NOTHING;",
                (str(DEFAULT_GALLERY_GOAL),),
            )
            cur.execute("INSERT INTO bot_settings (key, value) VALUES ('event_active', '0') ON CONFLICT (key) DO NOTHING;")


def upsert_user(user_id: int, username: str | None, full_name: str | None) -> tuple[bool, bool]:
    """Kullaniciyi kaydeder/gunceller; (engelli_mi, moderator_mu) dondurur."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (user_id, username, full_name)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE
                SET username = EXCLUDED.username,
                    full_name = COALESCE(EXCLUDED.full_name, users.full_name),
                    updated_at = NOW()
                RETURNING is_banned, is_admin_role;
                """,
                (int(user_id), username, full_name),
            )
            row = cur.fetchone()
            return bool(row[0]), bool(row[1])


def get_user_profile(user_id: int) -> dict[str, Any] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.points, u.is_vip, u.is_tribute, u.is_commentator, u.is_admin_role, u.is_banned,
                       u.username, u.full_name,
                       (SELECT COUNT(*) FROM submissions s WHERE s.user_id = u.user_id AND s.status = 'approved'),
                       (SELECT COUNT(*) FROM submissions s WHERE s.user_id = u.user_id AND s.status = 'pending'),
                       (SELECT COUNT(*) + 1 FROM users o WHERE o.points > u.points AND o.is_banned = FALSE)
                FROM users u WHERE u.user_id = %s;
                """,
                (int(user_id),),
            )
            r = cur.fetchone()
            if not r:
                return None
            return {
                "points": float(r[0]), "vip": bool(r[1]), "tribute": bool(r[2]), "commentator": bool(r[3]),
                "mod": bool(r[4]), "banned": bool(r[5]), "username": r[6], "full_name": r[7],
                "approved": int(r[8]), "pending": int(r[9]), "rank": int(r[10]),
            }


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
    if get_setting("event_active") != "1":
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


def describe_event() -> str:
    if not is_event_active():
        return "Kapalı"
    ends_raw = get_setting("event_ends_at")
    if ends_raw:
        try:
            ends_dt = datetime.fromisoformat(ends_raw)
            if ends_dt.tzinfo is None:
                ends_dt = ends_dt.replace(tzinfo=timezone.utc)
            return f"AKTİF (bitiş: {ends_dt.astimezone(TR_TZ):%d.%m %H:%M})"
        except Exception:
            pass
    return "AKTİF"


def activate_timed_event(hours: int) -> datetime:
    safe_h = max(1, min(72, int(hours)))
    ends_dt = datetime.now(timezone.utc) + timedelta(hours=safe_h)
    set_setting("event_active", "1")
    set_setting("event_ends_at", ends_dt.isoformat())
    return ends_dt


def stop_event() -> None:
    set_setting("event_active", "0")
    set_setting("event_ends_at", None)


def set_user_role_flag(user_id: int, flag_col: str, enabled: bool) -> bool:
    """Rolu acar/kapatir. Kullanici kayitli degilse False dondurur."""
    allowed = {v[0] for v in ROLE_ALIASES.values()}
    if flag_col not in allowed:
        return False
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM users WHERE user_id = %s FOR UPDATE;", (int(user_id),))
                if not cur.fetchone():
                    return False
                cur.execute(
                    sql.SQL("UPDATE users SET {col} = %s, updated_at = NOW() WHERE user_id = %s;").format(col=sql.Identifier(flag_col)),
                    (enabled, int(user_id)),
                )
                if flag_col == "is_admin_role":
                    cur.execute(
                        """
                        UPDATE users
                        SET mod_assigned_at = CASE WHEN %s::boolean THEN COALESCE(mod_assigned_at, NOW()) ELSE NULL END
                        WHERE user_id = %s;
                        """,
                        (enabled, int(user_id)),
                    )
    return True


def set_ban(user_id: int, banned: bool) -> bool:
    if int(user_id) == ADMIN_ID:
        return False
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET is_banned = %s, updated_at = NOW() WHERE user_id = %s RETURNING user_id;", (banned, int(user_id)))
            return cur.fetchone() is not None


def add_points(user_id: int, delta: float) -> float | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET points = GREATEST(0, points + %s), updated_at = NOW() WHERE user_id = %s RETURNING points;",
                (float(delta), int(user_id)),
            )
            row = cur.fetchone()
            return float(row[0]) if row else None


def get_moderator_ids() -> list[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM users WHERE is_admin_role = TRUE AND is_banned = FALSE AND user_id <> %s;", (ADMIN_ID,))
            return [int(r[0]) for r in cur.fetchall()]


def get_broadcast_targets() -> list[int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM users WHERE is_banned = FALSE;")
            return [int(r[0]) for r in cur.fetchall()]


def get_leaderboard(limit: int = 10):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, full_name, username, points FROM users
                WHERE is_banned = FALSE AND points > 0 ORDER BY points DESC, user_id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def log_mod_activity(mod_user_id: int, action: str) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, %s);", (int(mod_user_id), action))


def get_mod_daily_gifts_used(mod_user_id: int) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            return _count_gifts_today(cur, mod_user_id)


def _count_gifts_today(cur, mod_user_id: int) -> int:
    cur.execute(
        """
        SELECT COUNT(*) FROM mod_gift_logs
        WHERE mod_user_id = %s
          AND (created_at AT TIME ZONE 'Europe/Istanbul')::date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date;
        """,
        (int(mod_user_id),),
    )
    row = cur.fetchone()
    return int(row[0] if row else 0)


def _count_mod_media_activity(cur, mod_user_id: int) -> int:
    """Son 3 gunde: kendi paylastigi (reddedilmemis) medya + onayladigi medya."""
    cur.execute(
        """
        SELECT
          (SELECT COUNT(*) FROM mod_activity_log
            WHERE mod_user_id = %s AND action = 'media_approve' AND created_at >= NOW() - INTERVAL '3 days')
          +
          (SELECT COUNT(*) FROM submissions
            WHERE user_id = %s AND status <> 'rejected' AND created_at >= NOW() - INTERVAL '3 days');
        """,
        (int(mod_user_id), int(mod_user_id)),
    )
    row = cur.fetchone()
    return int(row[0] if row else 0)


def count_mod_media_last_3_days(mod_user_id: int) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            return _count_mod_media_activity(cur, mod_user_id)


def enforce_moderator_quota_db(mod_user_id: int) -> tuple[bool, int]:
    if int(mod_user_id) == ADMIN_ID:
        return False, 0
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_admin_role, mod_assigned_at FROM users WHERE user_id = %s;", (int(mod_user_id),))
            row = cur.fetchone()
            if not row or not bool(row[0]):
                return False, 0
            assigned_at = row[1]
            if assigned_at is None:
                cur.execute("UPDATE users SET mod_assigned_at = NOW() WHERE user_id = %s;", (int(mod_user_id),))
                return False, 0
            if assigned_at.tzinfo is None:
                assigned_at = assigned_at.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - assigned_at) < timedelta(days=MOD_QUOTA_DAYS):
                return False, 0
            media_cnt = _count_mod_media_activity(cur, mod_user_id)
            if media_cnt < MOD_MIN_MEDIA_IN_3_DAYS:
                cur.execute(
                    "UPDATE users SET is_admin_role = FALSE, mod_assigned_at = NULL, updated_at = NOW() WHERE user_id = %s;",
                    (int(mod_user_id),),
                )
                return True, media_cnt
            return False, media_cnt


def enforce_all_moderators_quota_db() -> list[tuple[int, int]]:
    revoked: list[tuple[int, int]] = []
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id FROM users WHERE is_admin_role = TRUE AND user_id <> %s;", (ADMIN_ID,))
            mod_ids = [int(r[0]) for r in cur.fetchall()]
    for m_uid in mod_ids:
        dropped, cnt = enforce_moderator_quota_db(m_uid)
        if dropped:
            revoked.append((m_uid, cnt))
    return revoked


def send_mod_gift_db(mod_user_id: int, target_user_id: int, points: float, gift_label: str) -> tuple[bool, str, int]:
    if int(mod_user_id) == int(target_user_id):
        return False, "Kendine hediye gönderemezsin.", 0
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                # Ayni moderatorun eszamanli isteklerini sirala (limit asimini onler)
                cur.execute("SELECT pg_advisory_xact_lock(%s);", (int(mod_user_id),))
                used = _count_gifts_today(cur, mod_user_id)
                if used >= MOD_DAILY_GIFT_LIMIT:
                    return False, f"Günlük hediye limitin doldu ({MOD_DAILY_GIFT_LIMIT}/{MOD_DAILY_GIFT_LIMIT}).", used
                cur.execute("SELECT is_banned FROM users WHERE user_id = %s;", (int(target_user_id),))
                row = cur.fetchone()
                if not row:
                    return False, "Bu ID ile kayıtlı kullanıcı yok (kullanıcı botu en az bir kez başlatmış olmalı).", used
                if row[0]:
                    return False, "Bu kullanıcı engelli.", used
                cur.execute(
                    "UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;",
                    (float(points), int(target_user_id)),
                )
                cur.execute(
                    "INSERT INTO mod_gift_logs (mod_user_id, target_user_id, gift_label, points) VALUES (%s, %s, %s, %s);",
                    (int(mod_user_id), int(target_user_id), gift_label, float(points)),
                )
                cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, 'gift_send');", (int(mod_user_id),))
                return True, "Hediye gönderildi.", used + 1


def create_submission(user_id: int, media_type: str, file_id: str, file_unique_id: str | None, caption: str | None) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO submissions (user_id, media_type, file_id, file_unique_id, caption, status)
                VALUES (%s, %s, %s, %s, %s, 'pending') RETURNING id;
                """,
                (int(user_id), media_type, file_id, file_unique_id, caption),
            )
            return int(cur.fetchone()[0])


def approve_submission_db(submission_id: int, approver_uid: int) -> dict[str, Any]:
    event = is_event_active()
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT user_id, status FROM submissions WHERE id = %s FOR UPDATE;", (submission_id,))
                row = cur.fetchone()
                if not row or row[1] != "pending":
                    return {"ok": False, "reason": "Bu medya zaten işlenmiş.", "stale": True}
                target_uid = int(row[0])
                if BLOCK_SELF_APPROVE and target_uid == int(approver_uid) and int(approver_uid) != ADMIN_ID:
                    return {"ok": False, "reason": "Kendi medyanı onaylayamazsın.", "stale": False}
                cur.execute(
                    "UPDATE submissions SET status = 'approved' WHERE id = %s RETURNING media_type, file_id, caption;",
                    (submission_id,),
                )
                m_type, f_id, cap = cur.fetchone()
                base = VIDEO_REWARD_POINTS if m_type == "video" else PHOTO_REWARD_POINTS
                reward = round(base * EVENT_BONUS_MULTIPLIER, 2) if event else base
                cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (reward, target_uid))
                cur.execute("SELECT COUNT(*) FROM submissions WHERE user_id = %s AND status = 'approved';", (target_uid,))
                cnt = int(cur.fetchone()[0] or 0)
                surprise = cnt % SURPRISE_EVERY_N_MEDIA == 0
                if surprise:
                    cur.execute("UPDATE users SET points = points + %s, updated_at = NOW() WHERE user_id = %s;", (SURPRISE_BONUS_POINTS, target_uid))
                if int(approver_uid) != ADMIN_ID:
                    cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, 'media_approve');", (int(approver_uid),))
                    cur.execute(
                        "INSERT INTO mod_media_actions (mod_user_id, submission_id, action) VALUES (%s, %s, 'approve');",
                        (int(approver_uid), submission_id),
                    )
                return {
                    "ok": True, "target_uid": target_uid, "media_type": m_type, "file_id": f_id,
                    "caption": cap, "reward": reward, "surprise": surprise,
                }


def reject_submission_db(submission_id: int, rejecter_uid: int | None = None) -> int | None:
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE submissions SET status = 'rejected' WHERE id = %s AND status = 'pending' RETURNING user_id;",
                    (submission_id,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                if rejecter_uid is not None and int(rejecter_uid) != ADMIN_ID:
                    cur.execute(
                        "INSERT INTO mod_media_actions (mod_user_id, submission_id, action) VALUES (%s, %s, 'reject');",
                        (int(rejecter_uid), submission_id),
                    )
                return int(row[0])


_TODAY_SQL = "(%s AT TIME ZONE 'Europe/Istanbul')::date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date"


def get_moderators_overview():
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.user_id, u.full_name, u.username,
                  (SELECT COUNT(*) FROM mod_media_actions a
                    WHERE a.mod_user_id = u.user_id
                      AND (a.created_at AT TIME ZONE 'Europe/Istanbul')::date = (NOW() AT TIME ZONE 'Europe/Istanbul')::date)
                FROM users u
                WHERE u.is_admin_role = TRUE AND u.user_id <> %s
                ORDER BY u.full_name NULLS LAST, u.user_id LIMIT 40;
                """,
                (ADMIN_ID,),
            )
            return cur.fetchall()


def get_mod_detail(mod_id: int) -> dict[str, Any] | None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT full_name, username, is_admin_role, mod_assigned_at FROM users WHERE user_id = %s;",
                (int(mod_id),),
            )
            u = cur.fetchone()
            if not u:
                return None
            cur.execute(
                f"""
                SELECT
                  COUNT(*) FILTER (WHERE action = 'approve' AND {_TODAY_SQL % 'created_at'}),
                  COUNT(*) FILTER (WHERE action = 'reject' AND {_TODAY_SQL % 'created_at'}),
                  COUNT(*) FILTER (WHERE action = 'approve'),
                  COUNT(*) FILTER (WHERE action = 'reject')
                FROM mod_media_actions WHERE mod_user_id = %s;
                """,
                (int(mod_id),),
            )
            ap_t, rj_t, ap_all, rj_all = [int(x or 0) for x in cur.fetchone()]
            cur.execute(
                f"SELECT COUNT(*) FROM submissions WHERE user_id = %s AND {_TODAY_SQL % 'created_at'};",
                (int(mod_id),),
            )
            own_today = int(cur.fetchone()[0] or 0)
            cur.execute(
                f"SELECT COUNT(*) FROM mod_activity_log WHERE mod_user_id = %s AND action = 'ticket_reply' AND {_TODAY_SQL % 'created_at'};",
                (int(mod_id),),
            )
            tickets_today = int(cur.fetchone()[0] or 0)
            cur.execute(
                f"""
                SELECT g.gift_label, g.points, g.target_user_id, g.created_at
                FROM mod_gift_logs g WHERE g.mod_user_id = %s AND {_TODAY_SQL % 'g.created_at'}
                ORDER BY g.id DESC;
                """,
                (int(mod_id),),
            )
            gifts = cur.fetchall()
            cur.execute(
                """
                SELECT GREATEST(
                  (SELECT MAX(created_at) FROM mod_activity_log WHERE mod_user_id = %s),
                  (SELECT MAX(created_at) FROM mod_media_actions WHERE mod_user_id = %s)
                );
                """,
                (int(mod_id), int(mod_id)),
            )
            last_act = cur.fetchone()[0]
            quota_cnt = _count_mod_media_activity(cur, mod_id)
    return {
        "full_name": u[0], "username": u[1], "is_mod": bool(u[2]), "assigned_at": u[3],
        "approved_today": ap_t, "rejected_today": rj_t, "approved_all": ap_all, "rejected_all": rj_all,
        "own_today": own_today, "tickets_today": tickets_today, "gifts": gifts,
        "last_activity": last_act, "quota": quota_cnt,
    }


def get_mod_media_history(mod_id: int, today_only: bool, offset: int, limit: int):
    cond = f" AND {_TODAY_SQL % 'a.created_at'}" if today_only else ""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT a.submission_id, a.action, a.created_at, s.media_type, s.file_id, s.caption,
                       s.user_id, u.username, u.full_name
                FROM mod_media_actions a
                JOIN submissions s ON s.id = a.submission_id
                LEFT JOIN users u ON u.user_id = s.user_id
                WHERE a.mod_user_id = %s{cond}
                ORDER BY a.id DESC OFFSET %s LIMIT %s;
                """,
                (int(mod_id), int(offset), int(limit)),
            )
            return cur.fetchall()


def get_pending_submissions(limit: int = 10):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, u.username, u.full_name, s.media_type, s.file_id, s.caption
                FROM submissions s LEFT JOIN users u ON u.user_id = s.user_id
                WHERE s.status = 'pending' ORDER BY s.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def get_gallery_progress() -> tuple[int, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM submissions WHERE status = 'approved';")
            total = int(cur.fetchone()[0] or 0)
    goal_raw = get_setting("gallery_goal")
    goal = int(goal_raw) if goal_raw and goal_raw.isdigit() and int(goal_raw) > 0 else DEFAULT_GALLERY_GOAL
    return total, goal


def check_gallery_goal() -> tuple[bool, int, int]:
    total, goal = get_gallery_progress()
    if total >= goal and get_setting("goal_notified") != str(goal):
        set_setting("goal_notified", str(goal))
        return True, total, goal
    return False, total, goal


def create_support_ticket(user_id: int, message_text: str) -> tuple[int | None, str | None]:
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(%s);", (int(user_id),))
                cur.execute("SELECT COUNT(*) FROM support_tickets WHERE user_id = %s AND status = 'open';", (int(user_id),))
                if int(cur.fetchone()[0]) >= MAX_OPEN_TICKETS_PER_USER:
                    return None, "ticket_limit"
                cur.execute(
                    "INSERT INTO support_tickets (user_id, message_text, status) VALUES (%s, %s, 'open') RETURNING id;",
                    (int(user_id), message_text),
                )
                return int(cur.fetchone()[0]), None


def get_open_support_tickets(limit: int = 15):
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id, t.user_id, u.username, u.full_name, t.message_text, t.created_at
                FROM support_tickets t LEFT JOIN users u ON u.user_id = t.user_id
                WHERE t.status = 'open' ORDER BY t.id ASC LIMIT %s;
                """,
                (limit,),
            )
            return cur.fetchall()


def answer_support_ticket_db(ticket_id: int, answerer_uid: int, reply_text: str) -> tuple[bool, int | None]:
    with get_db_connection() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE support_tickets
                    SET status = 'answered', reply_text = %s, answered_by = %s, answered_at = NOW(), closed_at = NOW()
                    WHERE id = %s AND status = 'open' RETURNING user_id;
                    """,
                    (reply_text, int(answerer_uid), int(ticket_id)),
                )
                row = cur.fetchone()
                if not row:
                    return False, None
                if int(answerer_uid) != ADMIN_ID:
                    cur.execute("INSERT INTO mod_activity_log (mod_user_id, action) VALUES (%s, 'ticket_reply');", (int(answerer_uid),))
                return True, int(row[0])


def close_support_ticket_db(ticket_id: int) -> bool:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE support_tickets SET status = 'closed', closed_at = NOW() WHERE id = %s AND status = 'open';",
                (int(ticket_id),),
            )
            return cur.rowcount > 0


def get_bot_stats() -> dict[str, int]:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  (SELECT COUNT(*) FROM users),
                  (SELECT COUNT(*) FROM users WHERE is_banned),
                  (SELECT COUNT(*) FROM users WHERE is_admin_role AND user_id <> %s),
                  (SELECT COUNT(*) FROM submissions WHERE status = 'pending'),
                  (SELECT COUNT(*) FROM submissions WHERE status = 'approved'),
                  (SELECT COUNT(*) FROM support_tickets WHERE status = 'open');
                """,
                (ADMIN_ID,),
            )
            r = cur.fetchone()
    return {
        "users": int(r[0]), "banned": int(r[1]), "mods": int(r[2]),
        "pending_subs": int(r[3]), "approved_subs": int(r[4]), "open_tickets": int(r[5]),
    }


# --- MENULER ---
def _group_link_ok() -> bool:
    return GROUP_INVITE_LINK.startswith("http") and GROUP_INVITE_LINK.rstrip("/") not in ("https://t.me", "http://t.me")


def build_main_menu_kb(is_mod: bool, is_admin: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="📤 Medya Gönder", callback_data="menu:send_media"),
            InlineKeyboardButton(text="🆘 Destek Talebi", callback_data="menu:support"),
        ],
        [
            InlineKeyboardButton(text="👤 Profilim", callback_data="menu:profile"),
            InlineKeyboardButton(text="🏆 Sıralama", callback_data="menu:leaderboard"),
        ],
    ]
    if _group_link_ok():
        rows.append([InlineKeyboardButton(text="👥 Gruba Katıl", url=GROUP_INVITE_LINK)])
    if is_mod:
        rows.append([InlineKeyboardButton(text="🛡 Moderatör Paneli", callback_data="menu:mod")])
    if is_admin:
        rows.append([InlineKeyboardButton(text="⚙️ Admin Paneli", callback_data="menu:admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_mod_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏱ Saatlik Etkinlik", callback_data="mpanel:hourly")],
            [InlineKeyboardButton(text="🖼 Resim/Video Onayı", callback_data="mpanel:media")],
            [InlineKeyboardButton(text="📩 Destek Talepleri", callback_data="mpanel:tickets")],
            [InlineKeyboardButton(text=f"🎁 Hediye Gönder ({MOD_DAILY_GIFT_LIMIT}/gün)", callback_data="mpanel:gift")],
            [InlineKeyboardButton(text="💰 Günlük Ödemen", callback_data="mpanel:daily_pay")],
            [InlineKeyboardButton(text="⬅️ Geri", callback_data="menu:main")],
        ]
    )


def build_admin_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Bekleyen Medyalar", callback_data="apanel:media"),
                InlineKeyboardButton(text="Destek Talepleri", callback_data="apanel:tickets"),
            ],
            [
                InlineKeyboardButton(text="Saatlik Etkinlik", callback_data="apanel:hourly"),
                InlineKeyboardButton(text="Duyuru Gönder", callback_data="apanel:broadcast"),
            ],
            [InlineKeyboardButton(text="🛡 Moderatörler", callback_data="apanel:mods")],
            [
                InlineKeyboardButton(text="Galeri Hedefi", callback_data="apanel:goal"),
                InlineKeyboardButton(text="⬅️ Geri", callback_data="menu:main"),
            ],
        ]
    )


def build_event_kb(prefix: str, back_cb: str) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="1 Saat", callback_data=f"{prefix}:start:1"),
            InlineKeyboardButton(text="3 Saat", callback_data=f"{prefix}:start:3"),
        ],
        [
            InlineKeyboardButton(text="6 Saat", callback_data=f"{prefix}:start:6"),
            InlineKeyboardButton(text="12 Saat", callback_data=f"{prefix}:start:12"),
        ],
        [InlineKeyboardButton(text="⏹ Etkinliği Kapat", callback_data=f"{prefix}:stop")],
    ]
    return with_back(rows, back_cb)


async def send_main_menu(bot: Bot, chat_id: int, user_id: int, full_name: str | None, is_mod: bool, edit_msg: Message | None = None) -> None:
    ev_on = await run_db(is_event_active)
    total, goal = await run_db(get_gallery_progress)
    ev = f"\n⚡ Aktif Etkinlik: <b>{EVENT_BONUS_MULTIPLIER}x Puan</b>" if ev_on else ""
    txt = (
        f"Selam {html.escape(full_name or 'Kullanıcı')}!{ev}\n"
        f"🖼 Galeri hedefi: <b>{total}/{goal}</b>\n"
        "Aşağıdaki butonlardan devam edebilirsin."
    )
    kb = build_main_menu_kb(is_mod, is_super_admin(user_id))
    if edit_msg:
        await safe_edit(edit_msg, txt, kb)
        return
    await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)


async def send_mod_panel(bot: Bot, chat_id: int, mod_uid: int, edit_msg: Message | None = None) -> None:
    dropped, cnt = await run_db(enforce_moderator_quota_db, mod_uid)
    if dropped:
        txt = (
            f"⚠️ Son {MOD_QUOTA_DAYS} günde toplam {cnt}/{MOD_MIN_MEDIA_IN_3_DAYS} medya "
            "paylaşımı/onayı yapmadığın için moderatör yetkin otomatik alındı."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Ana Menü", callback_data="menu:main")]])
        if edit_msg:
            await safe_edit(edit_msg, txt, kb, parse_mode=None)
        else:
            await bot.send_message(chat_id=chat_id, text=txt, reply_markup=kb)
        return

    gifts_used = await run_db(get_mod_daily_gifts_used, mod_uid)
    media_3d = await run_db(count_mod_media_last_3_days, mod_uid)
    stats = await run_db(get_bot_stats)
    ev_status = await run_db(describe_event)
    txt = (
        "<b>🛡 Moderatör Paneli</b>\n"
        f"• Saatlik Etkinlik: <b>{html.escape(ev_status)}</b>\n"
        f"• Bekleyen Resim/Video: <b>{stats['pending_subs']}</b>\n"
        f"• Açık Destek Talebi: <b>{stats['open_tickets']}</b>\n"
        f"• Hediye Hakkı (Bugün): <b>{gifts_used}/{MOD_DAILY_GIFT_LIMIT}</b>\n"
        f"• Son {MOD_QUOTA_DAYS} Gün Medya: <b>{media_3d}/{MOD_MIN_MEDIA_IN_3_DAYS}</b>"
    )
    kb = build_mod_panel_kb()
    if edit_msg:
        await safe_edit(edit_msg, txt, kb)
        return
    await bot.send_message(chat_id=chat_id, text=txt, parse_mode="HTML", reply_markup=kb)


async def render_admin_home(msg: Message) -> None:
    stats = await run_db(get_bot_stats)
    ev_status = await run_db(describe_event)
    txt = (
        "<b>Admin Paneli</b>\n"
        f"Kullanıcı: {stats['users']} (engelli: {stats['banned']}) | Moderatör: {stats['mods']}\n"
        f"Bekleyen Medya: {stats['pending_subs']} | Onaylı Medya: {stats['approved_subs']} | Açık Talep: {stats['open_tickets']}\n"
        f"Etkinlik: {html.escape(ev_status)}"
    )
    await safe_edit(msg, txt, build_admin_panel_kb())


async def send_pending_media_batch(bot: Bot, chat_id: int, mod_only: bool = False) -> None:
    rows = await run_db(get_pending_submissions, 10)
    back_cb = "menu:mod" if mod_only else "menu:admin"
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Bekleyen resim/video bulunmuyor.", reply_markup=with_back([], back_cb))
        return
    for sub_id, u_id, uname, fname, m_type, f_id, cap in rows:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Onayla", callback_data=f"media:app:{sub_id}"),
                    InlineKeyboardButton(text="❌ Reddet", callback_data=f"media:rej:{sub_id}"),
                ]
            ]
        )
        caption = f"Medya #{sub_id} | {fmt_copyable_user(int(u_id), uname, fname)}\n{html.escape((cap or '')[:500])}"
        try:
            if m_type == "video":
                await bot.send_video(chat_id=chat_id, video=f_id, caption=caption[:1024], parse_mode="HTML", reply_markup=kb)
            else:
                await bot.send_photo(chat_id=chat_id, photo=f_id, caption=caption[:1024], parse_mode="HTML", reply_markup=kb)
        except Exception as exc:
            logger.warning("Bekleyen medya #%s gonderilemedi: %s", sub_id, exc)
        await asyncio.sleep(0.15)
    await bot.send_message(chat_id=chat_id, text="Liste sonu (en eski 10 medya gösterildi).", reply_markup=with_back([], back_cb))


async def send_tickets_batch(bot: Bot, chat_id: int, mod_only: bool = False) -> None:
    rows = await run_db(get_open_support_tickets, 15)
    back_cb = "menu:mod" if mod_only else "menu:admin"
    if not rows:
        await bot.send_message(chat_id=chat_id, text="Açık destek talebi bulunmuyor.", reply_markup=with_back([], back_cb))
        return
    prefix = "mticket" if mod_only else "aticket"
    for ticket_id, t_uid, t_uname, t_fname, msg_text, created_at in rows:
        ts = created_at.astimezone(TR_TZ).strftime("%d.%m.%Y %H:%M") if hasattr(created_at, "astimezone") else str(created_at)
        txt = (
            f"<b>Destek Talebi #{ticket_id}</b> [AÇIK]\n"
            f"Kullanıcı: {fmt_copyable_user(int(t_uid), t_uname, t_fname)}\n"
            f"Tarih: {html.escape(ts)}\n"
            f"Mesaj: {html.escape(msg_text[:1500])}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="💬 Yanıtla", callback_data=f"{prefix}:reply:{ticket_id}"),
                    InlineKeyboardButton(text="🗑 Kapat", callback_data=f"{prefix}:close:{ticket_id}"),
                ]
            ]
        )
        await bot.send_message(chat_id=chat_id, text=txt[:4000], parse_mode="HTML", reply_markup=kb)
        await asyncio.sleep(0.15)
    await bot.send_message(chat_id=chat_id, text="Liste sonu.", reply_markup=with_back([], back_cb))


async def notify_staff(bot: Bot, text: str, exclude: int | None = None) -> None:
    ids = {ADMIN_ID}
    with suppress(Exception):
        ids.update(await run_db(get_moderator_ids))
    if exclude is not None:
        ids.discard(int(exclude))
    for target in ids:
        with suppress(Exception):
            await bot.send_message(chat_id=target, text=text, parse_mode="HTML")


async def notify_staff_media(bot: Bot, sub_id: int, media_type: str, file_id: str, uid: int, username: str | None, full_name: str | None) -> None:
    ids = {ADMIN_ID}
    with suppress(Exception):
        ids.update(await run_db(get_moderator_ids))
    ids.discard(int(uid))  # kimse kendi medyasi icin bildirim almaz
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Onayla", callback_data=f"media:app:{sub_id}"),
                InlineKeyboardButton(text="❌ Reddet", callback_data=f"media:rej:{sub_id}"),
            ]
        ]
    )
    cap = f"Yeni {media_type} #{sub_id} | {fmt_copyable_user(uid, username, full_name)}"
    for target in ids:
        try:
            if media_type == "video":
                await bot.send_video(chat_id=target, video=file_id, caption=cap, parse_mode="HTML", reply_markup=kb)
            else:
                await bot.send_photo(chat_id=target, photo=file_id, caption=cap, parse_mode="HTML", reply_markup=kb)
        except Exception as exc:
            logger.warning("Medya bildirimi %s kisisine gonderilemedi: %s", target, exc)


# --- ENGEL / KAYIT MIDDLEWARE ---
class UserGuardMiddleware(BaseMiddleware):
    """Her guncellemede kullaniciyi kaydeder, engelliyse durdurur, moderator bilgisini handler'a verir."""

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return await handler(event, data)
        try:
            banned, is_mod = await run_db(upsert_user, user.id, user.username, user.full_name)
        except Exception:
            logger.exception("Kullanici kaydi basarisiz")
            banned, is_mod = False, False
        if is_super_admin(user.id):
            banned, is_mod = False, False
        if banned:
            with suppress(Exception):
                if isinstance(event, CallbackQuery):
                    await event.answer("Hesabın engellendi.", show_alert=True)
                elif isinstance(event, Message):
                    await event.answer("Hesabın engellendi.")
            return None
        data["is_mod"] = is_mod
        return await handler(event, data)


# --- KOMUTLAR ---
@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot, is_mod: bool) -> None:
    user = message.from_user
    if not user:
        return
    clear_state(user.id)
    await send_main_menu(bot, message.chat.id, user.id, user.full_name, is_mod)


@router.message(Command("yardim"))
async def cmd_help(message: Message) -> None:
    user = message.from_user
    if not user:
        return
    if not is_super_admin(user.id):
        await message.answer("Menü için /start yaz.")
        return
    await message.answer(
        "<b>Admin komutları</b>\n"
        "/rol ekle|kaldir mod|vip|tribute|yorumcu &lt;id&gt;\n"
        "/ban &lt;id&gt; | /unban &lt;id&gt;\n"
        "/puan &lt;id&gt; &lt;+/-miktar&gt;\n"
        "/kullanici &lt;id&gt;\n"
        "/istatistik\n"
        "/kanal [&lt;kanal_id&gt;|kapat]",
        parse_mode="HTML",
    )


def _admin_args(message: Message, command: CommandObject) -> list[str] | None:
    if not message.from_user or not is_super_admin(message.from_user.id):
        return None
    return (command.args or "").split()


@router.message(Command("rol"))
async def cmd_role(message: Message, command: CommandObject, bot: Bot) -> None:
    args = _admin_args(message, command)
    if args is None:
        return
    if len(args) != 3 or args[0] not in ("ekle", "kaldir") or args[1] not in ROLE_ALIASES or not args[2].isdigit():
        await message.answer("Kullanım: /rol ekle|kaldir mod|vip|tribute|yorumcu <kullanıcı_id>")
        return
    enabled = args[0] == "ekle"
    flag_col, label = ROLE_ALIASES[args[1]]
    target = int(args[2])
    if target == ADMIN_ID:
        await message.answer("Admin zaten tüm yetkilere sahip.")
        return
    ok = await run_db(set_user_role_flag, target, flag_col, enabled)
    if not ok:
        await message.answer("Kullanıcı bulunamadı (botu en az bir kez başlatmış olmalı).")
        return
    await message.answer(f"{label} rolü {'verildi' if enabled else 'alındı'}: <code>{target}</code>", parse_mode="HTML")
    if args[1] == "mod" and enabled:
        with suppress(Exception):
            await bot.send_message(
                chat_id=target,
                text=f"🛡 Moderatör yetkisi verildi.\n{MOD_DAILY_PAY_MESSAGE}\nMenü için /start yaz.",
            )
    elif enabled:
        with suppress(Exception):
            await bot.send_message(chat_id=target, text=f"Hesabına <b>{label}</b> rolü tanımlandı.", parse_mode="HTML")


@router.message(Command("ban"))
async def cmd_ban(message: Message, command: CommandObject) -> None:
    args = _admin_args(message, command)
    if args is None:
        return
    if len(args) != 1 or not args[0].isdigit():
        await message.answer("Kullanım: /ban <kullanıcı_id>")
        return
    ok = await run_db(set_ban, int(args[0]), True)
    await message.answer("Kullanıcı engellendi." if ok else "Kullanıcı bulunamadı veya engellenemez.")


@router.message(Command("unban"))
async def cmd_unban(message: Message, command: CommandObject) -> None:
    args = _admin_args(message, command)
    if args is None:
        return
    if len(args) != 1 or not args[0].isdigit():
        await message.answer("Kullanım: /unban <kullanıcı_id>")
        return
    ok = await run_db(set_ban, int(args[0]), False)
    await message.answer("Engel kaldırıldı." if ok else "Kullanıcı bulunamadı.")


@router.message(Command("puan"))
async def cmd_points(message: Message, command: CommandObject) -> None:
    args = _admin_args(message, command)
    if args is None:
        return
    delta = _parse_float(args[1]) if len(args) == 2 else None
    if len(args) != 2 or not args[0].isdigit() or delta is None or delta == 0 or abs(delta) > 100000:
        await message.answer("Kullanım: /puan <kullanıcı_id> <+/-miktar>  (örn: /puan 123456 25)")
        return
    new_pts = await run_db(add_points, int(args[0]), delta)
    if new_pts is None:
        await message.answer("Kullanıcı bulunamadı.")
        return
    await message.answer(f"Güncel puan: <b>{fmt_pts(new_pts)}</b>", parse_mode="HTML")


@router.message(Command("kullanici"))
async def cmd_user_info(message: Message, command: CommandObject) -> None:
    args = _admin_args(message, command)
    if args is None:
        return
    if len(args) != 1 or not args[0].isdigit():
        await message.answer("Kullanım: /kullanici <kullanıcı_id>")
        return
    prof = await run_db(get_user_profile, int(args[0]))
    if not prof:
        await message.answer("Kullanıcı bulunamadı.")
        return
    roles = [name for key, name in (("mod", "Moderatör"), ("vip", "VIP"), ("tribute", "Tribute"), ("commentator", "Yorumcu")) if prof[key]]
    await message.answer(
        f"{fmt_copyable_user(int(args[0]), prof['username'], prof['full_name'])}\n"
        f"Puan: <b>{fmt_pts(prof['points'])}</b> | Sıra: {prof['rank']}\n"
        f"Onaylı: {prof['approved']} | Bekleyen: {prof['pending']}\n"
        f"Roller: {', '.join(roles) if roles else 'yok'}\n"
        f"Engelli: {'evet' if prof['banned'] else 'hayır'}",
        parse_mode="HTML",
    )


@router.message(Command("istatistik"))
async def cmd_stats(message: Message, command: CommandObject) -> None:
    if _admin_args(message, command) is None:
        return
    s = await run_db(get_bot_stats)
    await message.answer(
        f"Kullanıcı: {s['users']} (engelli: {s['banned']})\nModeratör: {s['mods']}\n"
        f"Bekleyen medya: {s['pending_subs']} | Onaylı medya: {s['approved_subs']}\nAçık talep: {s['open_tickets']}"
    )


@router.message(Command("kanal"))
async def cmd_channel(message: Message, command: CommandObject, bot: Bot) -> None:
    args = _admin_args(message, command)
    if args is None:
        return
    if not args:
        cur = await run_db(get_setting, "channel_id")
        await message.answer(f"Mevcut kanal: {cur or 'ayarlı değil'}\nKullanım: /kanal <kanal_id> | /kanal kapat")
        return
    if args[0] == "kapat":
        await run_db(set_setting, "channel_id", None)
        await message.answer("Kanal yayını kapatıldı.")
        return
    ch = _parse_channel_id(args[0])
    if ch is None:
        await message.answer("Geçerli bir kanal ID gir (örn: -1001234567890).")
        return
    try:
        chat = await bot.get_chat(ch)
    except Exception as exc:
        await message.answer(f"Kanala erişilemedi (bot kanalda yönetici mi?): {html.escape(str(exc))}", parse_mode="HTML")
        return
    await run_db(set_setting, "channel_id", str(ch))
    await message.answer(f"Kanal ayarlandı: {html.escape(chat.title or str(ch))}", parse_mode="HTML")


# --- CALLBACK YONETIMI ---
@router.callback_query()
async def handle_callbacks(callback: CallbackQuery, bot: Bot, is_mod: bool) -> None:
    user = callback.from_user
    data = callback.data or ""
    msg = callback.message if isinstance(callback.message, Message) else None
    if not user or not msg:
        await callback.answer()
        return

    uid = user.id
    chat_id = msg.chat.id
    is_admin = is_super_admin(uid)
    head = data.split(":")[0]

    # Yetki kontrolleri (tum admin / moderator / medya callback'leri)
    if head in ("apanel", "aticket", "aev") or data == "menu:admin":
        if not is_admin:
            await callback.answer("Bu panel sadece admine özeldir.", show_alert=True)
            return
    if head in ("mpanel", "mticket", "mev") or data == "menu:mod":
        if not is_mod:
            await callback.answer("Bu panel moderatörlere özeldir.", show_alert=True)
            return
    if head == "media" and not (is_admin or is_mod):
        await callback.answer("Yetkisiz.", show_alert=True)
        return

    # --- Moderator paneli ---
    if data in ("menu:mod", "mpanel:home"):
        clear_state(uid)
        await callback.answer()
        await send_mod_panel(bot, chat_id, uid, edit_msg=msg)
        return

    if data == "mpanel:daily_pay":
        media_3d = await run_db(count_mod_media_last_3_days, uid)
        await callback.answer()
        txt = (
            "<b>Günlük Ödemen</b>\n\n"
            f"{html.escape(MOD_DAILY_PAY_MESSAGE)}\n\n"
            f"• Son {MOD_QUOTA_DAYS} Gün Medya (paylaştığın + onayladığın): <b>{media_3d}/{MOD_MIN_MEDIA_IN_3_DAYS}</b>\n"
            f"• Kural: {MOD_QUOTA_DAYS} günde toplam {MOD_MIN_MEDIA_IN_3_DAYS} medya yapmazsan yetkin otomatik alınır."
        )
        await safe_edit(msg, txt, build_mod_panel_kb())
        return

    if data == "mpanel:hourly":
        await callback.answer()
        ev = await run_db(describe_event)
        await safe_edit(
            msg,
            f"<b>Saatlik Etkinlik</b>\nDurum: <b>{html.escape(ev)}</b> ({EVENT_BONUS_MULTIPLIER}x puan)",
            build_event_kb("mev", "menu:mod"),
        )
        return

    if data == "mpanel:media":
        await callback.answer()
        await send_pending_media_batch(bot, chat_id, mod_only=True)
        return

    if data == "mpanel:tickets":
        await callback.answer()
        await send_tickets_batch(bot, chat_id, mod_only=True)
        return

    if data == "mpanel:gift":
        used = await run_db(get_mod_daily_gifts_used, uid)
        if used >= MOD_DAILY_GIFT_LIMIT:
            await callback.answer(f"Günlük hediye limitin doldu ({MOD_DAILY_GIFT_LIMIT}/{MOD_DAILY_GIFT_LIMIT}).", show_alert=True)
            return
        clear_state(uid)
        set_state(uid, "gift")
        await callback.answer()
        await bot.send_message(
            chat_id=chat_id,
            text=(
                f"Hediye göndermek için şu formatta yaz (Kalan: {MOD_DAILY_GIFT_LIMIT - used}, en fazla {MOD_GIFT_MAX_POINTS} puan):\n"
                "<code>kullanici_id puan hediye_adi</code>\nÖrnek: <code>123456789 50 Gül</code>"
            ),
            parse_mode="HTML",
            reply_markup=with_back([], "menu:mod"),
        )
        return

    # --- Etkinlik (moderator ve admin ortak) ---
    if head in ("mev", "aev"):
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        if action == "start":
            hrs = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
            await run_db(activate_timed_event, hrs)
            if head == "mev":
                await run_db(log_mod_activity, uid, "event_start")
            await callback.answer(f"{hrs} saatlik etkinlik başlatıldı.", show_alert=True)
        elif action == "stop":
            await run_db(stop_event)
            if head == "mev":
                await run_db(log_mod_activity, uid, "event_stop")
            await callback.answer("Etkinlik kapatıldı.", show_alert=True)
        else:
            await callback.answer()
            return
        if head == "mev":
            await send_mod_panel(bot, chat_id, uid, edit_msg=msg)
        else:
            await render_admin_home(msg)
        return

    # --- Destek talebi islemleri (moderator ve admin ortak) ---
    if head in ("mticket", "aticket"):
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        tid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if action == "close":
            ok = await run_db(close_support_ticket_db, tid)
            await callback.answer("Kapatıldı." if ok else "Zaten kapalı.", show_alert=True)
            await safe_delete_message(msg)
        elif action == "reply" and tid:
            clear_state(uid)
            set_state(uid, "ticket_reply", tid=tid)
            await callback.answer()
            back = "menu:admin" if head == "aticket" else "menu:mod"
            await bot.send_message(chat_id=chat_id, text=f"Destek talebi #{tid} için yanıtını yaz:", reply_markup=with_back([], back))
        else:
            await callback.answer()
        return

    # --- Medya onay / red ---
    if head == "media":
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        sub_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if action == "app":
            res = await run_db(approve_submission_db, sub_id, uid)
            if not res["ok"]:
                await callback.answer(res["reason"], show_alert=True)
                if res.get("stale"):
                    await safe_delete_message(msg)
                return
            await callback.answer("Onaylandı.")
            await safe_delete_message(msg)
            target_uid = res["target_uid"]
            extra = f"\nSürpriz bonus: +{fmt_pts(SURPRISE_BONUS_POINTS)} puan!" if res["surprise"] else ""
            with suppress(Exception):
                await bot.send_message(chat_id=target_uid, text=f"✅ Medyan onaylandı! +{fmt_pts(res['reward'])} puan eklendi.{extra}")
            channel = _parse_channel_id(await run_db(get_setting, "channel_id"))
            if channel is not None:
                cap = (res["caption"] or "")[:1024] or None
                try:
                    if res["media_type"] == "video":
                        await bot.send_video(chat_id=channel, video=res["file_id"], caption=cap)
                    else:
                        await bot.send_photo(chat_id=channel, photo=res["file_id"], caption=cap)
                except Exception as exc:
                    logger.warning("Kanala yayin basarisiz: %s", exc)
                    with suppress(Exception):
                        await bot.send_message(chat_id=ADMIN_ID, text=f"⚠️ Medya #{sub_id} kanala gönderilemedi: {exc}")
            reached, total, goal = await run_db(check_gallery_goal)
            if reached:
                with suppress(Exception):
                    await bot.send_message(chat_id=ADMIN_ID, text=f"🎉 Galeri hedefi tamamlandı! ({total}/{goal})")
        elif action == "rej":
            owner = await run_db(reject_submission_db, sub_id, uid)
            if owner is None:
                await callback.answer("Bu medya zaten işlenmiş.", show_alert=True)
                await safe_delete_message(msg)
                return
            await callback.answer("Reddedildi.")
            await safe_delete_message(msg)
            with suppress(Exception):
                await bot.send_message(chat_id=owner, text=f"❌ Medyan (#{sub_id}) reddedildi.")
        else:
            await callback.answer()
        return

    # --- Admin paneli ---
    if data == "menu:admin":
        clear_state(uid)
        await callback.answer()
        await render_admin_home(msg)
        return

    if data == "apanel:mods":
        rows = await run_db(get_moderators_overview)
        await callback.answer()
        if not rows:
            await safe_edit(msg, "Henüz moderatör yok. /rol ekle mod &lt;id&gt; ile ekleyebilirsin.", with_back([], "menu:admin"))
            return
        kb_rows = [
            [InlineKeyboardButton(text=f"{(fname or uname or str(m_uid))[:22]} • bugün {today_cnt}", callback_data=f"apanel:mod:{m_uid}")]
            for m_uid, fname, uname, today_cnt in rows
        ]
        await safe_edit(
            msg,
            "<b>🛡 Moderatörler</b>\nBir moderatöre basarak detayını gör.\n(Butondaki sayı: bugün baktığı medya)",
            with_back(kb_rows, "menu:admin"),
        )
        return

    if data.startswith("apanel:mod:") or data.startswith("apanel:mrv:") or data.startswith("apanel:mrvok:"):
        parts = data.split(":")
        m_uid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if parts[1] == "mrv":
            await callback.answer()
            await safe_edit(
                msg,
                f"<code>{m_uid}</code> kullanıcısının moderatör yetkisi alınsın mı?",
                InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="Evet, al", callback_data=f"apanel:mrvok:{m_uid}"),
                    InlineKeyboardButton(text="Vazgeç", callback_data=f"apanel:mod:{m_uid}"),
                ]]),
            )
            return
        if parts[1] == "mrvok":
            ok = await run_db(set_user_role_flag, m_uid, "is_admin_role", False)
            await callback.answer("Yetki alındı." if ok else "Kullanıcı bulunamadı.", show_alert=True)
            if ok:
                with suppress(Exception):
                    await bot.send_message(chat_id=m_uid, text="Moderatör yetkin admin tarafından alındı.")
            await safe_edit(msg, "Moderatör yetkisi alındı.", with_back([], "apanel:mods"))
            return
        d = await run_db(get_mod_detail, m_uid)
        await callback.answer()
        if not d:
            await safe_edit(msg, "Moderatör bulunamadı.", with_back([], "apanel:mods"))
            return

        def _dt(v) -> str:
            return v.astimezone(TR_TZ).strftime("%d.%m.%Y %H:%M") if v else "-"

        gift_lines = "".join(
            f"\n   • {html.escape(g[0])} (+{fmt_pts(g[1])}) → <code>{g[2]}</code> ({_dt(g[3])[-5:]})" for g in d["gifts"]
        )
        txt = (
            "<b>🛡 Moderatör Detayı</b>\n"
            f"{fmt_copyable_user(m_uid, d['username'], d['full_name'])}\n"
            f"Durum: <b>{'Moderatör' if d['is_mod'] else 'Yetkisi alınmış'}</b> | Yetki tarihi: {_dt(d['assigned_at'])}\n"
            f"Son işlem: {_dt(d['last_activity'])}\n\n"
            f"<b>Bugün</b>\n"
            f"• Onayladığı: <b>{d['approved_today']}</b> | Reddettiği: <b>{d['rejected_today']}</b> "
            f"(baktığı toplam: <b>{d['approved_today'] + d['rejected_today']}</b>)\n"
            f"• Kendi paylaştığı medya: <b>{d['own_today']}</b>\n"
            f"• Yanıtladığı destek talebi: <b>{d['tickets_today']}</b>\n"
            f"• Gönderdiği hediye: <b>{len(d['gifts'])}/{MOD_DAILY_GIFT_LIMIT}</b>{gift_lines}\n\n"
            f"<b>Genel</b>\n"
            f"• Tüm zamanlar: {d['approved_all']} onay | {d['rejected_all']} red\n"
            f"• Son {MOD_QUOTA_DAYS} gün kota: <b>{d['quota']}/{MOD_MIN_MEDIA_IN_3_DAYS}</b>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="📅 Bugünkü Medyalar", callback_data=f"apanel:mh:{m_uid}:t:0"),
                    InlineKeyboardButton(text="🗂 Tüm Geçmiş", callback_data=f"apanel:mh:{m_uid}:a:0"),
                ],
                [InlineKeyboardButton(text="🚫 Yetkiyi Al", callback_data=f"apanel:mrv:{m_uid}")],
                [InlineKeyboardButton(text="⬅️ Geri", callback_data="apanel:mods")],
            ]
        )
        await safe_edit(msg, txt, kb)
        return

    if data.startswith("apanel:mh:"):
        parts = data.split(":")
        if len(parts) != 5 or not parts[2].isdigit() or not parts[4].isdigit():
            await callback.answer()
            return
        m_uid, today_only, offset = int(parts[2]), parts[3] == "t", int(parts[4])
        page = 5
        rows = await run_db(get_mod_media_history, m_uid, today_only, offset, page)
        await callback.answer()
        scope_txt = "bugün" if today_only else "tüm zamanlar"
        back_kb = with_back([], f"apanel:mod:{m_uid}")
        if not rows:
            await bot.send_message(
                chat_id=chat_id,
                text="Kayıt yok." if offset == 0 else "Liste sonu.",
                reply_markup=back_kb,
            )
            return
        await bot.send_message(chat_id=chat_id, text=f"<b>Medya geçmişi</b> ({scope_txt}) — <code>{m_uid}</code>, {offset + 1}-{offset + len(rows)}", parse_mode="HTML")
        for sub_id, action, created_at, m_type, f_id, cap, s_uid, s_uname, s_fname in rows:
            when = created_at.astimezone(TR_TZ).strftime("%d.%m %H:%M")
            verdict = "✅ Onayladı" if action == "approve" else "❌ Reddetti"
            caption = (
                f"#{sub_id} | {verdict} | {when}\n"
                f"Gönderen: {fmt_copyable_user(int(s_uid), s_uname, s_fname)}\n"
                f"{html.escape((cap or '')[:300])}"
            )
            try:
                if m_type == "video":
                    await bot.send_video(chat_id=chat_id, video=f_id, caption=caption[:1024], parse_mode="HTML")
                else:
                    await bot.send_photo(chat_id=chat_id, photo=f_id, caption=caption[:1024], parse_mode="HTML")
            except Exception as exc:
                logger.warning("Gecmis medya #%s gonderilemedi: %s", sub_id, exc)
                with suppress(Exception):
                    await bot.send_message(chat_id=chat_id, text=f"#{sub_id} | {verdict} | {when} (medya gönderilemedi)")
            await asyncio.sleep(0.15)
        nav = []
        if len(rows) == page:
            nav.append([InlineKeyboardButton(text="➡️ Daha fazla", callback_data=f"apanel:mh:{m_uid}:{'t' if today_only else 'a'}:{offset + page}")])
        await bot.send_message(
            chat_id=chat_id,
            text="Devamı var." if nav else "Liste sonu.",
            reply_markup=with_back(nav, f"apanel:mod:{m_uid}"),
        )
        return

    if data == "apanel:media":
        await callback.answer()
        await send_pending_media_batch(bot, chat_id, mod_only=False)
        return

    if data == "apanel:tickets":
        await callback.answer()
        await send_tickets_batch(bot, chat_id, mod_only=False)
        return

    if data == "apanel:hourly":
        await callback.answer()
        ev = await run_db(describe_event)
        await safe_edit(
            msg,
            f"<b>Saatlik Etkinlik</b>\nDurum: <b>{html.escape(ev)}</b> ({EVENT_BONUS_MULTIPLIER}x puan)",
            build_event_kb("aev", "menu:admin"),
        )
        return

    if data == "apanel:broadcast":
        clear_state(uid)
        set_state(uid, "broadcast")
        await callback.answer()
        await bot.send_message(chat_id=chat_id, text="Duyuru metnini yaz:", reply_markup=with_back([], "menu:admin"))
        return

    if data == "apanel:goal":
        clear_state(uid)
        set_state(uid, "goal")
        await callback.answer()
        total, goal = await run_db(get_gallery_progress)
        await bot.send_message(
            chat_id=chat_id,
            text=f"Mevcut hedef: {goal} (onaylı: {total}).\nYeni galeri hedefini sayısal gir:",
            reply_markup=with_back([], "menu:admin"),
        )
        return

    # --- Kullanici menuleri ---
    if data == "menu:main":
        clear_state(uid)
        await callback.answer()
        await send_main_menu(bot, chat_id, uid, user.full_name, is_mod, edit_msg=msg)
        return

    if data == "menu:profile":
        prof = await run_db(get_user_profile, uid)
        await callback.answer()
        if not prof:
            await safe_edit(msg, "Profil bulunamadı.", with_back([], "menu:main"))
            return
        role_txt = "Admin" if is_admin else ("Moderatör" if prof["mod"] else "Kullanıcı")
        extras = [name for key, name in (("vip", "VIP"), ("tribute", "Tribute"), ("commentator", "Yorumcu")) if prof[key]]
        txt = (
            "<b>Profilim</b>\n"
            f"Rol: <b>{role_txt}</b>{' + ' + ', '.join(extras) if extras else ''}\n"
            f"Puan: <b>{fmt_pts(prof['points'])}</b>\n"
            f"Sıralama: <b>#{prof['rank']}</b>\n"
            f"Onaylı medya: <b>{prof['approved']}</b> | Bekleyen: <b>{prof['pending']}</b>"
        )
        await safe_edit(msg, txt, with_back([], "menu:main"))
        return

    if data == "menu:leaderboard":
        rows = await run_db(get_leaderboard, 10)
        await callback.answer()
        if not rows:
            txt = "<b>🏆 Sıralama</b>\nHenüz puanı olan kullanıcı yok."
        else:
            medals = ["🥇", "🥈", "🥉"]
            lines = ["<b>🏆 Sıralama</b>"]
            for i, (r_uid, fname, uname, pts) in enumerate(rows):
                label = html.escape((fname or uname or f"ID:{r_uid}")[:24])
                lines.append(f"{medals[i] if i < 3 else f'{i + 1}.'} {label} — <b>{fmt_pts(pts)}</b>")
            txt = "\n".join(lines)
        await safe_edit(msg, txt, with_back([], "menu:main"))
        return

    if data == "menu:send_media":
        clear_state(uid)
        set_state(uid, "upload")
        await callback.answer()
        await safe_edit(
            msg,
            "Onaya göndermek için bir foto veya video gönder.",
            with_back([], "menu:main"),
        )
        return

    if data == "menu:support":
        clear_state(uid)
        set_state(uid, "support")
        await callback.answer()
        await safe_edit(msg, "Destek mesajını yaz:", with_back([], "menu:main"))
        return

    await callback.answer()


# --- METIN & MEDYA ---
@router.message(F.text)
async def handle_text(message: Message, bot: Bot, is_mod: bool) -> None:
    user = message.from_user
    if not user or not message.text:
        return
    uid = user.id
    text = message.text.strip()
    is_admin = is_super_admin(uid)
    st = get_state(uid)

    if st:
        kind = st["kind"]

        if kind == "ticket_reply" and (is_admin or is_mod):
            tid = st["data"]["tid"]
            clear_state(uid)
            reply = text[:3000]
            ok, target_uid = await run_db(answer_support_ticket_db, tid, uid, reply)
            back = with_back([], "menu:admin" if is_admin else "menu:mod")
            if ok and target_uid:
                with suppress(Exception):
                    await bot.send_message(chat_id=target_uid, text=f"📩 Destek talebin #{tid} yanıtlandı:\n\n{html.escape(reply)}", parse_mode="HTML")
                await message.answer(f"Talep #{tid} yanıtlandı.", reply_markup=back)
            else:
                await message.answer("Talep zaten kapalı veya yanıtlanmış.", reply_markup=back)
            return

        if kind == "gift" and is_mod:
            parts = text.split(maxsplit=2)
            parsed = _parse_float(parts[1]) if len(parts) >= 3 else None
            if len(parts) < 3 or not parts[0].isdigit() or parsed is None or parsed <= 0 or parsed > MOD_GIFT_MAX_POINTS:
                await message.answer(
                    f"Format hatalı. Örnek: <code>123456789 50 Gül</code> (en fazla {MOD_GIFT_MAX_POINTS} puan)",
                    parse_mode="HTML",
                    reply_markup=with_back([], "menu:mod"),
                )
                return
            target_uid = int(parts[0])
            gift_label = parts[2].strip()[:40]
            clear_state(uid)
            ok, status_msg, used = await run_db(send_mod_gift_db, uid, target_uid, float(parsed), gift_label)
            if ok:
                with suppress(Exception):
                    await bot.send_message(
                        chat_id=target_uid,
                        text=f"🎁 Moderatörden hediye aldın: <b>{html.escape(gift_label)}</b> (+{fmt_pts(float(parsed))} puan)",
                        parse_mode="HTML",
                    )
                await message.answer(f"{status_msg} ({used}/{MOD_DAILY_GIFT_LIMIT})", reply_markup=with_back([], "menu:mod"))
            else:
                await message.answer(status_msg, reply_markup=with_back([], "menu:mod"))
            return

        if kind == "broadcast" and is_admin:
            clear_state(uid)
            uids = await run_db(get_broadcast_targets)
            await message.answer(f"Duyuru {len(uids)} kişiye gönderiliyor...")
            sent = blocked = failed = 0
            body = f"<b>📢 Duyuru</b>\n{html.escape(text)}"
            for target in uids:
                try:
                    await bot.send_message(chat_id=target, text=body, parse_mode="HTML")
                    sent += 1
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after + 1)
                    try:
                        await bot.send_message(chat_id=target, text=body, parse_mode="HTML")
                        sent += 1
                    except Exception:
                        failed += 1
                except TelegramForbiddenError:
                    blocked += 1
                except Exception:
                    failed += 1
                await asyncio.sleep(0.05)
            await message.answer(
                f"Duyuru tamamlandı. Gönderilen: {sent} | Botu engelleyen: {blocked} | Hata: {failed}",
                reply_markup=with_back([], "menu:admin"),
            )
            return

        if kind == "goal" and is_admin:
            if text.isdigit() and 0 < int(text) <= 10_000_000:
                clear_state(uid)
                await run_db(set_setting, "gallery_goal", str(int(text)))
                await message.answer(f"Galeri hedefi {int(text)} olarak güncellendi.", reply_markup=with_back([], "menu:admin"))
            else:
                await message.answer("Geçerli bir pozitif sayı gir.")
            return

        if kind == "support":
            clear_state(uid)
            body = text[:1000]
            tid, err = await run_db(create_support_ticket, uid, body)
            if err == "ticket_limit":
                await message.answer(
                    f"En fazla {MAX_OPEN_TICKETS_PER_USER} açık destek talebin olabilir. Yanıt gelmesini bekle.",
                    reply_markup=with_back([], "menu:main"),
                )
                return
            await message.answer(f"Destek talebin #{tid} oluşturuldu.", reply_markup=with_back([], "menu:main"))
            await notify_staff(
                bot,
                f"🆘 Yeni destek talebi #{tid} | {fmt_copyable_user(uid, user.username, user.full_name)}\n{html.escape(body)}",
                exclude=uid,
            )
            return

    await send_main_menu(bot, message.chat.id, uid, user.full_name, is_mod)


@router.message(F.photo | F.video)
async def handle_media(message: Message, bot: Bot, is_mod: bool) -> None:
    user = message.from_user
    if not user:
        return
    uid = user.id

    if message.photo:
        media_type = "photo"
        item = message.photo[-1]
    elif message.video:
        media_type = "video"
        item = message.video
    else:
        return

    sub_id = await run_db(create_submission, uid, media_type, item.file_id, item.file_unique_id, (message.caption or "")[:500] or None)
    st = get_state(uid)
    if st and st["kind"] == "upload":
        clear_state(uid)
    await message.answer(f"Medyan (#{sub_id}) onay kuyruğuna alındı.")
    await notify_staff_media(bot, sub_id, media_type, item.file_id, uid, user.username, user.full_name)


# --- HATA YONETIMI ---
async def on_error(event: ErrorEvent) -> bool:
    exc = event.exception
    if isinstance(exc, TelegramBadRequest) and "message is not modified" in str(exc).lower():
        return True
    logger.error("Islenmeyen hata: %s", exc, exc_info=exc)
    cb = event.update.callback_query
    if cb:
        with suppress(Exception):
            await cb.answer("Bir hata oluştu, lütfen tekrar dene.", show_alert=True)
    return True


# --- ARKA PLAN KOTA KONTROLU ---
async def moderator_quota_worker(bot: Bot) -> None:
    while True:
        await asyncio.sleep(3600)
        cleanup_states()
        try:
            revoked = await run_db(enforce_all_moderators_quota_db)
            for m_uid, cnt in revoked:
                with suppress(Exception):
                    await bot.send_message(
                        chat_id=m_uid,
                        text=(
                            f"Son {MOD_QUOTA_DAYS} günde toplam {cnt}/{MOD_MIN_MEDIA_IN_3_DAYS} medya "
                            "paylaşımı/onayı yaptığın için moderatör yetkin otomatik alındı."
                        ),
                    )
                with suppress(Exception):
                    await bot.send_message(
                        chat_id=ADMIN_ID,
                        text=f"Moderatör kota ihlali: ID <code>{m_uid}</code> ({cnt}/{MOD_MIN_MEDIA_IN_3_DAYS}) yetkisi alındı.",
                        parse_mode="HTML",
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Kota kontrol hatasi: %s", exc)


async def main() -> None:
    await run_db(init_pool)
    await run_db(init_db)
    threading.Thread(target=_start_health_server, daemon=True).start()

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.message.outer_middleware(UserGuardMiddleware())
    dp.callback_query.outer_middleware(UserGuardMiddleware())
    dp.errors.register(on_error)
    dp.include_router(router)

    tasks = [asyncio.create_task(moderator_quota_worker(bot))]
    if RENDER_EXTERNAL_URL:
        tasks.append(asyncio.create_task(keep_alive_loop()))

    try:
        await dp.start_polling(bot)
    finally:
        for t in tasks:
            t.cancel()
        with suppress(Exception):
            await bot.session.close()
        if _pool is not None:
            with suppress(Exception):
                _pool.close()


if __name__ == "__main__":
    asyncio.run(main())
