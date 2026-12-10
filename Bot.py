import asyncio
import os
import random
import sqlite3
import time
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message

TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
GROUP_LINK = os.environ.get("GROUP_LINK", "https://t.me/grubunuzun_linki")
COOLDOWN_SECONDS = 300  # Spam önlemek için paylaşım puanları arası bekleme (sn)

conn = sqlite3.connect("bot_data.db")
cur = conn.cursor()

cur.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    points INTEGER DEFAULT 0,
    last_share_at INTEGER DEFAULT 0
)
""")
cur.execute("""
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT NOT NULL,
    uploaded_by INTEGER
)
""")
conn.commit()

dp = Dispatcher()


def ensure_user(user_id: int) -> None:
    cur.execute(
        "INSERT OR IGNORE INTO users (user_id, points, last_share_at) VALUES (?, 0, 0)",
        (user_id,),
    )
    conn.commit()


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    ensure_user(message.from_user.id)
    await message.answer(
        "Hoş geldin! Grubun linkini paylaşarak her paylaşımda +1 puan kazanabilirsin.\n\n"
        "Komutlar:\n"
        "/link - Paylaşacağın grup linkini al\n"
        "/paylastim - Linki paylaştıktan sonra +1 puan al\n"
        "/al - 1 puan harcayarak havuzdan rastgele resim al\n"
        "/puan - Puanını ve havuzdaki resim sayısını gör"
    )


@dp.message(Command("link"))
async def cmd_link(message: Message) -> None:
    ensure_user(message.from_user.id)
    await message.answer(
        f"Paylaşman gereken grup linki:\n{GROUP_LINK}\n\n"
        "Linki paylaştıktan sonra puan almak için /paylastim yazabilirsin."
    )


@dp.message(Command("paylastim"))
async def cmd_shared(message: Message) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)

    now = int(time.time())
    last_share = cur.execute(
        "SELECT last_share_at FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()[0]

    remaining_wait = COOLDOWN_SECONDS - (now - last_share)
    if remaining_wait > 0:
        await message.answer(
            f"Puan alabilmek için {remaining_wait} saniye daha beklemelisin."
        )
        return

    cur.execute(
        "UPDATE users SET points = points + 1, last_share_at = ? WHERE user_id = ?",
        (now, user_id),
    )
    conn.commit()

    points = cur.execute("SELECT points FROM users WHERE user_id = ?", (user_id,)).fetchone()[0]
    await message.answer(f"Paylaşımın için +1 puan eklendi! Güncel puanın: {points}")


@dp.message(Command("puan"))
async def cmd_points(message: Message) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)
    points = cur.execute("SELECT points FROM users WHERE user_id = ?", (user_id,)).fetchone()[0]
    pool_count = cur.execute("SELECT COUNT(*) FROM images").fetchone()[0]
    await message.answer(f"Puanın: {points}\nHavuzdaki resim sayısı: {pool_count}")


@dp.message(F.photo)
async def handle_photo(message: Message) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)

    # Yalnızca admin (sen) havuza doğrudan resim ekleyebilir
    if user_id != ADMIN_ID:
        await message.answer(
            f"Havuzdaki resimler admin tarafından eklenir. Puan kazanmak için grubun linkini paylaş:\n{GROUP_LINK}"
        )
        return

    file_id = message.photo[-1].file_id
    cur.execute("INSERT INTO images (file_id, uploaded_by) VALUES (?, ?)", (file_id, user_id))
    conn.commit()

    pool_count = cur.execute("SELECT COUNT(*) FROM images").fetchone()[0]
    await message.answer(f"Resim havuza eklendi! Havuzdaki toplam resim: {pool_count}")


@dp.message(Command("al"))
async def cmd_get_random_photo(message: Message) -> None:
    user_id = message.from_user.id
    ensure_user(user_id)

    points = cur.execute("SELECT points FROM users WHERE user_id = ?", (user_id,)).fetchone()[0]
    if points < 1:
        await message.answer(
            f"Yeterli puanın yok. Puan kazanmak için grup linkini paylaş:\n{GROUP_LINK}"
        )
        return

    rows = cur.execute("SELECT file_id FROM images").fetchall()
    if not rows:
        await message.answer("Havuzda henüz hiç resim yok.")
        return

    chosen_file_id = random.choice(rows)[0]
    cur.execute("UPDATE users SET points = points - 1 WHERE user_id = ?", (user_id,))
    conn.commit()

    remaining = cur.execute("SELECT points FROM users WHERE user_id = ?", (user_id,)).fetchone()[0]
    await message.answer_photo(
        photo=chosen_file_id,
        caption=f"Havuzdan rastgele bir resim! Kalan puanın: {remaining}",
    )


async def main() -> None:
    bot = Bot(token=TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
