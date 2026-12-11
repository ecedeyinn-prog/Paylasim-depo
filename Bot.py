from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import asyncio
import os
import random
import threading
import time
import traceback

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)
import psycopg


def log(msg: str) -> None:
    print(msg, flush=True)


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format: str, *args) -> None:
        return


def _run_port_server() -> None:
    try:
        port = int(os.environ.get("PORT", "10000"))
        server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
        log(f"HTTP sağlık sunucusu 0.0.0.0:{port} üzerinde dinlemede.")
        server.serve_forever()
    except Exception as exc:
        log(f"Port sunucusu hatası: {exc!r}")


threading.Thread(target=_run_port_server, daemon=True).start()


def get_env_required(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        raise RuntimeError(f"Eksik ortam değişkeni: {name}")
    return val


try:
    TOKEN = get_env_required("BOT_TOKEN")
    ADMIN_ID = int(get_env_required("ADMIN_ID"))
    ACTIVE_GROUP_LINK = os.environ.get(
        "GROUP_LINK", "https://t.me/grubunuzun_linki"
    ).strip()
    DATABASE_URL = get_env_required("DATABASE_URL")
except Exception as exc:
    log(f"Ortam değişkeni hatası: {exc!r}")
    traceback.print_exc()
    raise

COOLDOWN_SECONDS = 300
PHOTO_REWARD = 0.5
VIDEO_REWARD = 1.0


def init_db(db_url: str):
    conn = psycopg.connect(db_url, autocommit=True, connect_timeout=15)
    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id BIGINT PRIMARY KEY,
            points DOUBLE PRECISION DEFAULT 0,
            last_share_at BIGINT DEFAULT 0
        )
        """)
        cur.execute("""
        ALTER TABLE users
        ALTER COLUMN points TYPE DOUBLE PRECISION
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS images (
            id SERIAL PRIMARY KEY,
            file_id TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT 'photo',
            uploaded_by BIGINT
        )
        """)
        cur.execute("""
        ALTER TABLE images
        ADD COLUMN IF NOT EXISTS media_type TEXT NOT NULL DEFAULT 'photo'
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS pending_media (
            id SERIAL PRIMARY KEY,
            file_id TEXT NOT NULL,
            media_type TEXT NOT NULL,
            uploaded_by BIGINT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at BIGINT NOT NULL
        )
        """)
        cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """)
        cur.execute(
            """
            INSERT INTO settings (key, value)
            VALUES ('group_link', %s)
            ON CONFLICT (key) DO NOTHING
            """,
            (ACTIVE_GROUP_LINK,),
        )
    return conn


try:
    conn = init_db(DATABASE_URL)
    log("Veritabanı bağlantısı ve tablolar hazır.")
except Exception as exc:
    log(f"Veritabanı bağlantı hatası: {exc!r}")
    traceback.print_exc()
    raise

dp = Dispatcher()


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def format_points(val: float) -> str:
    num = float(val or 0)
    return f"{num:g}"


def get_group_link() -> str:
    with conn.cursor() as cur:
        row = cur.execute(
            "SELECT value FROM settings WHERE key = 'group_link'"
        ).fetchone()
    return row[0] if row else ACTIVE_GROUP_LINK


def set_group_link(new_link: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO settings (key, value)
            VALUES ('group_link', %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            (new_link,),
        )


def ensure_user(user_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (user_id, points, last_share_at)
            VALUES (%s, 0, 0)
            ON CONFLICT (user_id) DO NOTHING
            """,
            (user_id,),
        )


def approval_keyboard(pending_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Onayla", callback_data=f"approve:{pending_id}"
                ),
                InlineKeyboardButton(
                    text="❌ Reddet", callback_data=f"reject:{pending_id}"
                ),
            ]
        ]
    )


def approve_pending_item(pending_id: int) -> tuple[bool, str, str, float, int]:
    with conn.cursor() as cur:
        row = cur.execute(
            """
            SELECT id, file_id, media_type, uploaded_by, status
            FROM pending_media
            WHERE id = %s
            """,
            (pending_id,),
        ).fetchone()

        if not row:
            return False, f"Bekleyen #{pending_id} kaydı bulunamadı.", "", 0.0, 0

        _, file_id, media_type, uploader_id, status = row
        if status != "pending":
            return False, f"Bekleyen #{pending_id} zaten '{status}' olarak işlenmiş.", "", 0.0, 0

        reward = VIDEO_REWARD if media_type == "video" else PHOTO_REWARD
        ensure_user(uploader_id)

        cur.execute(
            """
            UPDATE pending_media
            SET status = 'approved'
            WHERE id = %s
            """,
            (pending_id,),
        )
        pool_id = cur.execute(
            """
            INSERT INTO images (file_id, media_type, uploaded_by)
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (file_id, media_type, uploader_id),
        ).fetchone()[0]
        cur.execute(
            """
            UPDATE users
            SET points = points + %s
            WHERE user_id = %s
            """,
            (reward, uploader_id),
        )
        new_points = cur.execute(
            "SELECT points FROM users WHERE user_id = %s",
            (uploader_id,),
        ).fetchone()[0]

    tur_adi = "Video" if media_type == "video" else "Resim"
    return (
        True,
        f"✅ #{pending_id} ({tur_adi}) onaylandı ve havuza #{pool_id} olarak eklendi.\n"
        f"Kullanıcı {uploader_id} +{format_points(reward)} puan kazandı (Yeni puan: {format_points(new_points)}).",
        media_type,
        reward,
        uploader_id,
    )


def reject_pending_item(pending_id: int) -> tuple[bool, str, str, int]:
    with conn.cursor() as cur:
        row = cur.execute(
            """
            SELECT id, media_type, uploaded_by, status
            FROM pending_media
            WHERE id = %s
            """,
            (pending_id,),
        ).fetchone()

        if not row:
            return False, f"Bekleyen #{pending_id} kaydı bulunamadı.", "", 0

        _, media_type, uploader_id, status = row
        if status != "pending":
            return False, f"Bekleyen #{pending_id} zaten '{status}' olarak işlenmiş.", "", 0

        cur.execute(
            """
            UPDATE pending_media
            SET status = 'rejected'
            WHERE id = %s
            """,
            (pending_id,),
        )

    tur_adi = "Video" if media_type == "video" else "Resim"
    return (
        True,
        f"❌ #{pending_id} ({tur_adi}) reddedildi; kullanıcıya puan verilmedi.",
        media_type,
        uploader_id,
    )


def help_text(user_id: int) -> str:
    text = (
        "Hoş geldin! Fotoğraf veya video göndererek onay sonrası puan kazanabilir "
        "ya da grup linkini paylaşarak puan toplayabilirsin.\n\n"
        "Puan Kazanma:\n"
        f"• Onaylanan Resim: +{format_points(PHOTO_REWARD)} puan\n"
        f"• Onaylanan Video: +{format_points(VIDEO_REWARD)} puan\n"
        "• Grup Linki Paylaşımı (/paylastim): +1 puan\n\n"
        "Kullanıcı Komutları:\n"
        "• Fotoğraf veya Video gönder - Onaya gönder\n"
        "• /al - 1 puan harcayarak havuzdan rastgele resim/video al\n"
        "• /puan - Puanını, bekleme süreni ve havuz sayısını gör\n"
        "• /link - Paylaşacağın grup linkini al\n"
        "• /paylastim - Link paylaşımı sonrası +1 puan al\n"
        "• /top - En yüksek puana sahip ilk 10 kullanıcıyı gör\n"
        "• /id - Kendi Telegram ID'ni öğren\n"
        "• /yardim - Komut listesini göster"
    )
    if is_admin(user_id):
        text += (
            "\n\nAdmin Komutları:\n"
            "• Fotoğraf veya Video gönder - Doğrudan onaylı havuza ekler\n"
            "• /bekleyenler - Onay bekleyen içerikleri gör\n"
            "• /onayla <id> - Bekleyen içeriği onayla ve puan ver\n"
            "• /reddet <id> - Bekleyen içeriği reddet\n"
            "• /havuz - Havuzdaki içerikleri ID ve türle tek tek gör\n"
            "• /topluhavuz - Havuzdaki içerikleri toplu gör\n"
            "• /sonresim - Havuza eklenen son içeriği gör\n"
            "• /sil <id> - Seçilen ID'deki içeriği sil\n"
            "• /havuzbosalt onay - Havuzdaki tüm içerikleri temizle\n"
            "• /puanver <id> <miktar> - Kullanıcıya puan ekle/düşür\n"
            "• /puansifirla <id> onay - Kullanıcının puanını sıfırla\n"
            "• /linkdegistir <yeni_link> - Grup linkini güncelle\n"
            "• /durum - Sistem ve havuz istatistiklerini gör"
        )
    return text


@dp.message(Command("start", "yardim"))
async def cmd_start_help(message: Message) -> None:
    ensure_user(message.from_user.id)
    await message.answer(help_text(message.from_user.id))


@dp.message(Command("id"))
async def cmd_id(message: Message) -> None:
    ensure_user(message.from_user.id)
    msg = f"Senin Telegram ID'n: <code>{message.from_user.id}</code>"
    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user
        msg += f"\nYanıtlanan kullanıcının ID'si: <code>{target.id}</code>"
    await message.answer(msg, parse_mode="HTML")


@dp.message(Command("link"))
async def cmd_link(message: Message) -> None:
    ensure_user(message.from_user.id)
    link = get_group_link()
    await message.answer(
        f"Paylaşman gereken grup linki:\n{link}\n\n"
        "Linki paylaştıktan sonra puan almak için /paylastim yazabilirsin."
    )


@dp.message(Command("paylastim"))
async def cmd_shared(message: Message) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)

    now = int(time.time())
    with conn.cursor() as cur:
        last_share = cur.execute(
            "SELECT last_share_at FROM users WHERE user_id = %s",
            (user_id,),
        ).fetchone()[0]

        remaining_wait = COOLDOWN_SECONDS - (now - last_share)
        if remaining_wait > 0:
            await message.answer(
                f"Puan alabilmek için {remaining_wait} saniye daha beklemelisin."
            )
            return

        cur.execute(
            "UPDATE users SET points = points + 1, last_share_at = %s WHERE user_id = %s",
            (now, user_id),
        )
        points = cur.execute(
            "SELECT points FROM users WHERE user_id = %s",
            (user_id,),
        ).fetchone()[0]

    await message.answer(
        f"Paylaşımın için +1 puan eklendi! Güncel puanın: {format_points(points)}"
    )


@dp.message(Command("puan"))
async def cmd_points(message: Message) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)

    now = int(time.time())
    with conn.cursor() as cur:
        points, last_share = cur.execute(
            "SELECT points, last_share_at FROM users WHERE user_id = %s",
            (user_id,),
        ).fetchone()
        pool_count = cur.execute("SELECT COUNT(*) FROM images").fetchone()[0]
        pending_count = cur.execute(
            "SELECT COUNT(*) FROM pending_media WHERE uploaded_by = %s AND status = 'pending'",
            (user_id,),
        ).fetchone()[0]

    remaining_wait = max(0, COOLDOWN_SECONDS - (now - last_share))
    wait_info = (
        "Hazır (/paylastim kullanabilirsin)"
        if remaining_wait == 0
        else f"{remaining_wait} saniye kaldı"
    )
    await message.answer(
        f"Puanın: {format_points(points)}\n"
        f"Havuzdaki onaylı içerik sayısı: {pool_count}\n"
        f"Onay bekleyen gönderin: {pending_count}\n"
        f"Paylaşım bekleme durumu: {wait_info}"
    )


@dp.message(Command("top"))
async def cmd_top(message: Message) -> None:
    ensure_user(message.from_user.id)
    with conn.cursor() as cur:
        rows = cur.execute(
            """
            SELECT user_id, points
            FROM users
            WHERE points > 0
            ORDER BY points DESC, user_id ASC
            LIMIT 10
            """
        ).fetchall()

    if not rows:
        await message.answer("Henüz puanı olan kullanıcı bulunmuyor.")
        return

    lines = ["🏆 En Yüksek Puanlı Kullanıcılar (İlk 10):"]
    for idx, (uid, pts) in enumerate(rows, start=1):
        lines.append(f"{idx}. ID {uid} — {format_points(pts)} puan")
    await message.answer("\n".join(lines))


async def send_media_by_type(
    bot: Bot,
    chat_id: int,
    file_id: str,
    media_type: str,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if media_type == "video":
        await bot.send_video(
            chat_id=chat_id,
            video=file_id,
            caption=caption,
            reply_markup=reply_markup,
        )
    else:
        await bot.send_photo(
            chat_id=chat_id,
            photo=file_id,
            caption=caption,
            reply_markup=reply_markup,
        )


@dp.message(F.photo | F.video)
async def handle_media(message: Message, bot: Bot) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)

    if message.photo:
        media_type = "photo"
        file_id = message.photo[-1].file_id
        reward = PHOTO_REWARD
        tur_adi = "Resim"
    elif message.video:
        media_type = "video"
        file_id = message.video.file_id
        reward = VIDEO_REWARD
        tur_adi = "Video"
    else:
        return

    if is_admin(user_id):
        with conn.cursor() as cur:
            new_id = cur.execute(
                """
                INSERT INTO images (file_id, media_type, uploaded_by)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (file_id, media_type, user_id),
            ).fetchone()[0]
            pool_count = cur.execute("SELECT COUNT(*) FROM images").fetchone()[0]

        await message.answer(
            f"{tur_adi} doğrudan onaylı havuza eklendi! (ID: {new_id})\n"
            f"Havuzdaki toplam içerik: {pool_count}"
        )
        return

    now = int(time.time())
    with conn.cursor() as cur:
        pending_id = cur.execute(
            """
            INSERT INTO pending_media (file_id, media_type, uploaded_by, status, created_at)
            VALUES (%s, %s, %s, 'pending', %s)
            RETURNING id
            """,
            (file_id, media_type, user_id, now),
        ).fetchone()[0]

    await message.answer(
        f"📥 {tur_adi}in admin onayına gönderildi (Bekleyen ID: #{pending_id}).\n"
        f"Onaylandığında +{format_points(reward)} puan hesabına eklenecek."
    )

    sender_name = message.from_user.full_name or "Kullanıcı"
    username_txt = f"@{message.from_user.username}" if message.from_user.username else "yok"
    admin_caption = (
        f"🆕 Yeni Onay Talebi (#{pending_id})\n"
        f"Tür: {tur_adi} (Ödül: +{format_points(reward)} puan)\n"
        f"Gönderen: {sender_name} ({username_txt}) — ID: <code>{user_id}</code>\n"
        f"Komutla: /onayla {pending_id} veya /reddet {pending_id}"
    )

    try:
        await send_media_by_type(
            bot=bot,
            chat_id=ADMIN_ID,
            file_id=file_id,
            media_type=media_type,
            caption=admin_caption,
            reply_markup=approval_keyboard(pending_id),
        )
    except Exception:
        await message.answer(
            "İçerik kaydedildi ancak admin bilgilendirme mesajı şu an iletilemedi."
        )


@dp.callback_query(F.data.startswith("approve:") | F.data.startswith("reject:"))
async def handle_approval_callback(callback: CallbackQuery, bot: Bot) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Bu işlem yalnızca admin içindir.", show_alert=True)
        return

    action, raw_id = callback.data.split(":", maxsplit=1)
    if not raw_id.isdigit():
        await callback.answer("Geçersiz ID.", show_alert=True)
        return

    pending_id = int(raw_id)
    if action == "approve":
        ok, msg, _, reward, uploader_id = approve_pending_item(pending_id)
        if ok:
            try:
                await bot.send_message(
                    chat_id=uploader_id,
                    text=f"🎉 Gönderdiğin içerik onaylandı! +{format_points(reward)} puan kazandın.",
                )
            except Exception:
                pass
    else:
        ok, msg, _, uploader_id = reject_pending_item(pending_id)
        if ok:
            try:
                await bot.send_message(
                    chat_id=uploader_id,
                    text="ℹ️ Gönderdiğin içerik admin tarafından reddedildi.",
                )
            except Exception:
                pass

    await callback.answer("İşlem tamamlandı.")
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await callback.message.answer(msg)


@dp.message(Command("bekleyenler"))
async def cmd_pending_list(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return

    with conn.cursor() as cur:
        rows = cur.execute(
            """
            SELECT id, file_id, media_type, uploaded_by
            FROM pending_media
            WHERE status = 'pending'
            ORDER BY id ASC
            LIMIT 20
            """
        ).fetchall()

    if not rows:
        await message.answer("Onay bekleyen içerik bulunmuyor.")
        return

    await message.answer(f"Onay bekleyen içerik sayısı: {len(rows)}")
    for p_id, file_id, media_type, uploader_id in rows:
        tur_adi = "Video" if media_type == "video" else "Resim"
        reward = VIDEO_REWARD if media_type == "video" else PHOTO_REWARD
        caption = (
            f"Bekleyen #{p_id} — {tur_adi} (+{format_points(reward)} puan)\n"
            f"Gönderen ID: {uploader_id}\n"
            f"Komut: /onayla {p_id} veya /reddet {p_id}"
        )
        await send_media_by_type(
            bot=bot,
            chat_id=message.chat.id,
            file_id=file_id,
            media_type=media_type,
            caption=caption,
            reply_markup=approval_keyboard(p_id),
        )


@dp.message(Command("onayla"))
async def cmd_approve_by_id(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanım: /onayla <bekleyen_id>\nÖrnek: /onayla 4")
        return

    pending_id = int(parts[1])
    ok, msg, _, reward, uploader_id = approve_pending_item(pending_id)
    await message.answer(msg)
    if ok:
        try:
            await bot.send_message(
                chat_id=uploader_id,
                text=f"🎉 Gönderdiğin içerik onaylandı! +{format_points(reward)} puan kazandın.",
            )
        except Exception:
            pass


@dp.message(Command("reddet"))
async def cmd_reject_by_id(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanım: /reddet <bekleyen_id>\nÖrnek: /reddet 4")
        return

    pending_id = int(parts[1])
    ok, msg, _, uploader_id = reject_pending_item(pending_id)
    await message.answer(msg)
    if ok:
        try:
            await bot.send_message(
                chat_id=uploader_id,
                text="ℹ️ Gönderdiğin içerik admin tarafından reddedildi.",
            )
        except Exception:
            pass


@dp.message(Command("al"))
async def cmd_get_random_media(message: Message, bot: Bot) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)
    link = get_group_link()

    with conn.cursor() as cur:
        points = cur.execute(
            "SELECT points FROM users WHERE user_id = %s",
            (user_id,),
        ).fetchone()[0]
        if float(points) < 1.0:
            await message.answer(
                f"Yeterli puanın yok (En az 1 puan gerekir). Puan kazanmak için grup linkini paylaş veya içerik gönder:\n{link}"
            )
            return

        rows = cur.execute(
            "SELECT file_id, media_type FROM images"
        ).fetchall()
        if not rows:
            await message.answer("Havuzda henüz hiç onaylı içerik yok.")
            return

        chosen_file_id, chosen_type = random.choice(rows)
        cur.execute(
            "UPDATE users SET points = points - 1 WHERE user_id = %s",
            (user_id,),
        )
        remaining = cur.execute(
            "SELECT points FROM users WHERE user_id = %s",
            (user_id,),
        ).fetchone()[0]

    tur_adi = "video" if chosen_type == "video" else "resim"
    await send_media_by_type(
        bot=bot,
        chat_id=message.chat.id,
        file_id=chosen_file_id,
        media_type=chosen_type,
        caption=f"Havuzdan rastgele bir {tur_adi}! Kalan puanın: {format_points(remaining)}",
    )


@dp.message(Command("havuz"))
async def cmd_list_pool(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return

    with conn.cursor() as cur:
        rows = cur.execute(
            "SELECT id, file_id, media_type FROM images ORDER BY id ASC"
        ).fetchall()

    if not rows:
        await message.answer("Havuzda hiç içerik yok.")
        return

    await message.answer(f"Havuzdaki toplam içerik: {len(rows)}\nİçerikler sırayla gönderiliyor...")
    for img_id, file_id, media_type in rows:
        tur_adi = "VİDEO" if media_type == "video" else "RESİM"
        await send_media_by_type(
            bot=bot,
            chat_id=message.chat.id,
            file_id=file_id,
            media_type=media_type,
            caption=f"ID: {img_id} [{tur_adi}] — Silmek için: /sil {img_id}",
        )


@dp.message(Command("topluhavuz"))
async def cmd_bulk_pool(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return

    with conn.cursor() as cur:
        rows = cur.execute(
            "SELECT id, file_id, media_type FROM images ORDER BY id ASC"
        ).fetchall()

    if not rows:
        await message.answer("Havuzda hiç içerik yok.")
        return

    photos = [(i, f) for i, f, t in rows if t != "video"]
    videos = [(i, f) for i, f, t in rows if t == "video"]

    await message.answer(
        f"Toplam {len(rows)} içerik ({len(photos)} resim, {len(videos)} video) toplu gönderiliyor..."
    )

    chunk_size = 10
    for i in range(0, len(photos), chunk_size):
        chunk = photos[i : i + chunk_size]
        media = []
        for idx, (img_id, file_id) in enumerate(chunk):
            caption = (
                f"RESİM ID: {img_id} (/sil {img_id})"
                if idx == 0
                else f"RESİM ID: {img_id}"
            )
            media.append(InputMediaPhoto(media=file_id, caption=caption))
        await message.answer_media_group(media=media)

    for img_id, file_id in videos:
        await bot.send_video(
            chat_id=message.chat.id,
            video=file_id,
            caption=f"VİDEO ID: {img_id} — Silmek için: /sil {img_id}",
        )


@dp.message(Command("sonresim"))
async def cmd_last_photo(message: Message, bot: Bot) -> None:
    if not is_admin(message.from_user.id):
        return

    with conn.cursor() as cur:
        row = cur.execute(
            "SELECT id, file_id, media_type FROM images ORDER BY id DESC LIMIT 1"
        ).fetchone()

    if not row:
        await message.answer("Havuzda hiç içerik yok.")
        return

    img_id, file_id, media_type = row
    tur_adi = "Video" if media_type == "video" else "Resim"
    await send_media_by_type(
        bot=bot,
        chat_id=message.chat.id,
        file_id=file_id,
        media_type=media_type,
        caption=f"En son eklenen {tur_adi.lower()} — ID: {img_id}\nSilmek için: /sil {img_id}",
    )


@dp.message(Command("sil"))
async def cmd_delete_photo(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanım: /sil <icerik_id>\nÖrnek: /sil 3")
        return

    img_id = int(parts[1])
    with conn.cursor() as cur:
        deleted = cur.execute(
            "DELETE FROM images WHERE id = %s RETURNING id",
            (img_id,),
        ).fetchone()

    if not deleted:
        await message.answer(f"ID {img_id} numaralı içerik bulunamadı.")
        return

    await message.answer(f"ID {img_id} numaralı içerik havuzdan silindi.")


@dp.message(Command("havuzbosalt"))
async def cmd_clear_pool(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 2 or parts[1].lower() != "onay":
        await message.answer(
            "Dikkat: Bu komut havuzdaki TÜM onaylı içerikleri siler.\n"
            "Onaylamak için: /havuzbosalt onay"
        )
        return

    with conn.cursor() as cur:
        deleted_rows = cur.execute("DELETE FROM images RETURNING id").fetchall()

    await message.answer(f"Havuz temizlendi. Silinen içerik sayısı: {len(deleted_rows)}")


@dp.message(Command("puanver"))
async def cmd_give_points(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 3 or not parts[1].isdigit():
        await message.answer("Kullanım: /puanver <kullanici_id> <miktar>\nÖrnek: /puanver 123456789 1.5")
        return

    try:
        amount = float(parts[2].replace(",", "."))
    except ValueError:
        await message.answer("Puan miktarı sayı olmalıdır (örnek: 1, 0.5 veya -1).")
        return

    target_user_id = int(parts[1])
    ensure_user(target_user_id)

    with conn.cursor() as cur:
        new_points = cur.execute(
            """
            UPDATE users
            SET points = GREATEST(0, points + %s)
            WHERE user_id = %s
            RETURNING points
            """,
            (amount, target_user_id),
        ).fetchone()[0]

    await message.answer(
        f"Kullanıcı {target_user_id} için yeni puan: {format_points(new_points)}"
    )


@dp.message(Command("puansifirla"))
async def cmd_reset_points(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 3 or not parts[1].isdigit() or parts[2].lower() != "onay":
        await message.answer(
            "Kullanım: /puansifirla <kullanici_id> onay\n"
            "Örnek: /puansifirla 123456789 onay"
        )
        return

    target_user_id = int(parts[1])
    ensure_user(target_user_id)

    with conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET points = 0 WHERE user_id = %s",
            (target_user_id,),
        )

    await message.answer(f"Kullanıcı {target_user_id} puanı 0 olarak sıfırlandı.")


@dp.message(Command("linkdegistir"))
async def cmd_change_link(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    parts = (message.text or "").strip().split(maxsplit=1)
    if len(parts) != 2 or not (
        parts[1].startswith("https://") or parts[1].startswith("http://")
    ):
        await message.answer(
            "Kullanım: /linkdegistir <https://...>\n"
            "Örnek: /linkdegistir https://t.me/yeni_grup"
        )
        return

    new_link = parts[1].strip()
    set_group_link(new_link)
    await message.answer(f"Grup linki güncellendi:\n{new_link}")


@dp.message(Command("durum"))
async def cmd_status(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    with conn.cursor() as cur:
        user_count = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        total_points = cur.execute(
            "SELECT COALESCE(SUM(points), 0) FROM users"
        ).fetchone()[0]
        image_count = cur.execute("SELECT COUNT(*) FROM images").fetchone()[0]
        pending_count = cur.execute(
            "SELECT COUNT(*) FROM pending_media WHERE status = 'pending'"
        ).fetchone()[0]

    await message.answer(
        "Sistem Durumu:\n"
        f"• Kayıtlı kullanıcı: {user_count}\n"
        f"• Toplam kullanıcı puanı: {format_points(total_points)}\n"
        f"• Havuzdaki onaylı içerik: {image_count}\n"
        f"• Onay bekleyen içerik: {pending_count}\n"
        f"• Aktif grup linki: {get_group_link()}"
    )


async def main() -> None:
    log("Telegram bot başlatılıyor...")
    bot = Bot(token=TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        log(f"Ana döngü hatası: {exc!r}")
        traceback.print_exc()
        raise
