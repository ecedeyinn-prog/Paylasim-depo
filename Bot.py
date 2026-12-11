import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import os
import threading

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
import psycopg

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.environ.get("ADMIN_ID", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN ortam degiskeni eksik.")
if not ADMIN_ID_RAW.isdigit():
    raise RuntimeError("ADMIN_ID sayisal bir Telegram kullanici ID olmalidir.")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL ortam degiskeni eksik.")

ADMIN_ID = int(ADMIN_ID_RAW)
router = Router()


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


def get_db_connection():
    return psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=15)


def init_db() -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    username TEXT,
                    full_name TEXT,
                    points INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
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


def get_user_points(user_id: int) -> int:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT points FROM users WHERE user_id = %s;", (user_id,))
            row = cur.fetchone()
            return int(row[0]) if row else 0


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


def set_submission_status(submission_id: int, new_status: str, reward_points: int = 0) -> tuple[bool, int | None]:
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
                "UPDATE submissions SET status = %s WHERE id = %s;",
                (new_status, submission_id),
            )
            if new_status == "approved" and reward_points > 0:
                cur.execute(
                    """
                    UPDATE users
                    SET points = points + %s,
                        updated_at = NOW()
                    WHERE user_id = %s;
                    """,
                    (reward_points, target_user_id),
                )
            return True, target_user_id


def build_moderation_keyboard(submission_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Onayla (+10)", callback_data=f"approve:{submission_id}:10"),
                InlineKeyboardButton(text="Reddet", callback_data=f"reject:{submission_id}"),
            ]
        ]
    )


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    if not message.from_user:
        return
    upsert_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    await message.answer(
        "Bot aktif.\n"
        "Gondermek istedigin fotograf veya videoyu buraya at; onaylaninca puan kazanirsin.\n"
        "Puanini gormek icin /puan yazabilirsin."
    )


@router.message(Command("puan"))
async def cmd_points(message: Message) -> None:
    if not message.from_user:
        return
    upsert_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )
    pts = get_user_points(message.from_user.id)
    await message.answer(f"Guncel puanin: {pts}")


@router.message(F.photo | F.video)
async def handle_media(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    upsert_user(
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

    submission_id = create_submission(
        user_id=message.from_user.id,
        media_type=media_type,
        file_id=file_id,
        caption=message.caption,
    )

    user_label = (
        f"@{message.from_user.username}"
        if message.from_user.username
        else f"{message.from_user.full_name} ({message.from_user.id})"
    )
    admin_text = (
        f"Yeni gonderi #{submission_id}\n"
        f"Kullanici: {user_label} [ID: {message.from_user.id}]\n"
        f"Aciklama: {message.caption or '-'}"
    )

    try:
        if media_type == "photo":
            await bot.send_photo(
                chat_id=ADMIN_ID,
                photo=file_id,
                caption=admin_text,
                reply_markup=build_moderation_keyboard(submission_id),
            )
        else:
            await bot.send_video(
                chat_id=ADMIN_ID,
                video=file_id,
                caption=admin_text,
                reply_markup=build_moderation_keyboard(submission_id),
            )
        await message.answer(f"Gonderin #{submission_id} alindi ve admin onayina iletildi.")
    except Exception as exc:
        logger.exception("Admin mesaj gonderim hatasi: %s", exc)
        await message.answer("Gonderi kaydedildi ancak admine iletilirken bir sorun olustu.")


@router.callback_query(F.data.startswith("approve:"))
async def cb_approve(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or callback.from_user.id != ADMIN_ID:
        await callback.answer("Bu islem sadece admin icindir.", show_alert=True)
        return

    parts = (callback.data or "").split(":")
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await callback.answer("Gecersiz veri.", show_alert=True)
        return

    submission_id = int(parts[1])
    reward_points = int(parts[2])
    ok, target_user_id = set_submission_status(submission_id, "approved", reward_points)

    if not ok:
        await callback.answer("Bu gonderi zaten islenmis veya bulunamadi.", show_alert=True)
        return

    if callback.message:
        await callback.message.edit_caption(
            caption=(callback.message.caption or "") + f"\n\nDurum: ONAYLANDI (+{reward_points} puan)"
        )
    if target_user_id:
        try:
            await bot.send_message(
                chat_id=target_user_id,
                text=f"Gonderin #{submission_id} onaylandi ve +{reward_points} puan eklendi.",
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
    ok, target_user_id = set_submission_status(submission_id, "rejected", 0)

    if not ok:
        await callback.answer("Bu gonderi zaten islenmis veya bulunamadi.", show_alert=True)
        return

    if callback.message:
        await callback.message.edit_caption(
            caption=(callback.message.caption or "") + "\n\nDurum: REDDEDILDI"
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


async def main() -> None:
    init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    threading.Thread(target=_start_health_server, daemon=True).start()
    asyncio.run(main())
