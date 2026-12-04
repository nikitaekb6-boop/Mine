import asyncio
import logging
import os
import re
import secrets
from datetime import datetime, timezone

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

# ============================================================
# CONFIGURATION
# Railway Variables:
# BOT_TOKEN = Telegram bot token
# ADMIN_IDS = 123456789,987654321
# DB_PATH = /data/database.db  (attach a Railway Volume at /data)
# ============================================================

TOKEN = os.getenv("BOT_TOKEN", "9000885326:AAEw1gy5hADNfUokfWrO4QvS6aWI8R8vQ9o").strip()
ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "9155739303").split(",")
    if value.strip().isdigit()
}
DB_PATH = os.getenv("DB_PATH", "database.db")
CURRENCY = "USDT"  # The bot uses USDT exclusively.
REQUIRED_CHANNEL = "@deko_skup_reputatoin"
REQUIRED_CHANNEL_URL = "https://t.me/deko_skup_reputatoin"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger(__name__)
ADMIN_ROLES = {}  # user_id -> role, loaded from SQLite

if not TOKEN:
    raise RuntimeError("Set BOT_TOKEN environment variable.")
if not ADMIN_IDS:
    raise RuntimeError("Set ADMIN_IDS environment variable with at least one Telegram ID.")

bot = Bot(TOKEN)
dp = Dispatcher()


# ============================= STATES =============================

class UserStates(StatesGroup):
    phone = State()
    confirmation = State()
    withdraw_amount = State()
    withdraw_details = State()
    promo_code = State()
    support_message = State()


class ExtraAdminStates(StatesGroup):
    balance_user = State()
    balance_amount = State()
    promo_create = State()
    admin_add_id = State()
    admin_add_role = State()
    support_reply = State()


class AdminStates(StatesGroup):
    price_kz = State()
    price_kg = State()
    min_withdraw = State()
    referral_reward = State()


# ============================= HELPERS =============================

def now():
    return datetime.now(timezone.utc).isoformat()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS or user_id in ADMIN_ROLES


def admin_role(user_id: int) -> str:
    if user_id in ADMIN_IDS:
        return "owner"
    return ADMIN_ROLES.get(user_id, "")


def role_allowed(user_id: int, *roles: str) -> bool:
    return is_admin(user_id) and admin_role(user_id) in roles


def new_referral_code() -> str:
    return secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8].upper()


def money(value) -> str:
    return f"{float(value):,.2f}".replace(",", " ")


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    return "+" + digits


def valid_phone(value: str, country: str) -> bool:
    digits = re.sub(r"\D", "", value or "")
    if country == "KZ":
        # Kazakhstan: +7 followed by 10 digits
        return bool(re.fullmatch(r"7\d{10}", digits))
    if country == "KRG":
        # Kyrgyzstan: +996 followed by 9 digits
        return bool(re.fullmatch(r"996\d{9}", digits))
    return False


def main_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📲 Сдать номер", callback_data="submit")],
        [
            InlineKeyboardButton(text="👤 Профиль", callback_data="profile"),
            InlineKeyboardButton(text="💸 Вывод", callback_data="withdraw"),
        ],
        [InlineKeyboardButton(text="📊 Информация", callback_data="info")],
        [
            InlineKeyboardButton(text="📜 История", callback_data="history"),
            InlineKeyboardButton(text="🎟 Промокод", callback_data="promo"),
        ],
        [InlineKeyboardButton(text="🆘 Поддержка", callback_data="support")],
        [InlineKeyboardButton(text="👥 Рефералы", callback_data="referrals")],
    ])


def admin_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📥 Взять номер", callback_data="take")],
        [InlineKeyboardButton(text="📋 Очереди", callback_data="queues")],
        [InlineKeyboardButton(text="💰 Настройки цен", callback_data="prices")],
        [InlineKeyboardButton(text="💸 Заявки на вывод", callback_data="withdrawals")],
        [InlineKeyboardButton(text="👥 Статистика", callback_data="users")],
        [InlineKeyboardButton(text="💳 Управление балансом", callback_data="balance_manage")],
        [InlineKeyboardButton(text="🎟 Промокоды", callback_data="promo_manage")],
        [InlineKeyboardButton(text="🛡 Администраторы и роли", callback_data="admins_manage")],
        [InlineKeyboardButton(text="🚫 Чёрный список", callback_data="blacklist_manage")],
        [InlineKeyboardButton(text="🆘 Поддержка", callback_data="support_admin")],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="home")],
    ])


def country_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🇰🇿 Казахстан (KZ)", callback_data="country_KZ")],
        [InlineKeyboardButton(text="🇰🇬 Кыргызстан (KRG)", callback_data="country_KRG")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="home")],
    ])


def subscription_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=REQUIRED_CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ Я подписался", callback_data="check_subscription")],
    ])


async def is_subscribed(user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(REQUIRED_CHANNEL, user_id)
        return member.status in {"creator", "administrator", "member"} or (
            member.status == "restricted" and getattr(member, "is_member", False)
        )
    except Exception:
        logger.exception("Could not check subscription for user %s", user_id)
        return False


async def send_subscription_prompt(message: Message):
    await message.answer(
        "🔒 <b>Для использования бота необходимо подписаться на наш канал.</b>\n\n"
        "1. Нажмите «Подписаться на канал».\n"
        "2. Подпишитесь и вернитесь в бот.\n"
        "3. Нажмите «Я подписался» для проверки.",
        reply_markup=subscription_keyboard(),
        parse_mode="HTML"
    )


async def db_connect():
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    return db


async def notify_admins(text: str, keyboard=None):
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id, text, reply_markup=keyboard, parse_mode="HTML"
            )
        except Exception:
            logger.exception("Could not notify admin %s", admin_id)


async def notify_user(user_id: int, text: str, keyboard=None):
    try:
        await bot.send_message(
            user_id, text, reply_markup=keyboard, parse_mode="HTML"
        )
    except Exception:
        logger.exception("Could not notify user %s", user_id)


# ============================= DATABASE =============================

async def init_db():
    async with await db_connect() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT DEFAULT '',
                balance REAL NOT NULL DEFAULT 0,
                total_success INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                country TEXT NOT NULL,
                phone TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                admin_id INTEGER,
                confirmation TEXT,
                price REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                details TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                description TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        # Add-on tables for v2 features.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                role TEXT NOT NULL,
                added_by INTEGER,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS blacklist (
                user_id INTEGER PRIMARY KEY,
                reason TEXT NOT NULL,
                added_by INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                amount REAL NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 1,
                uses INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS promo_uses (
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                used_at TEXT NOT NULL,
                PRIMARY KEY(code, user_id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                admin_id INTEGER,
                reply TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        # Migrations for existing installations.
        for statement in (
            "ALTER TABLE users ADD COLUMN referral_code TEXT",
            "ALTER TABLE users ADD COLUMN referred_by INTEGER",
            "ALTER TABLE users ADD COLUMN referral_rewarded INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                await db.execute(statement)
            except Exception:
                pass
        cur = await db.execute("SELECT user_id FROM users WHERE referral_code IS NULL OR referral_code=''")
        missing_codes = await cur.fetchall()
        await cur.close()
        for missing in missing_codes:
            await db.execute(
                "UPDATE users SET referral_code=? WHERE user_id=?",
                (new_referral_code(), missing["user_id"])
            )

        defaults = {
            "price_kz": "100",
            "price_kg": "100",
            "currency": "USDT",
            "min_withdraw": "500",
            "referral_reward": "10",
        }
        for key, value in defaults.items():
            await db.execute(
                "INSERT OR IGNORE INTO settings(name, value) VALUES(?, ?)",
                (key, value)
            )
        # Currency is fixed: all displayed and entered monetary values are USDT.
        await db.execute("UPDATE settings SET value='USDT' WHERE name='currency'")
        await db.commit()

    # Keep environment admins as owners and load database admins.
    async with await db_connect() as db:
        cur = await db.execute("SELECT user_id, role FROM admins")
        rows = await cur.fetchall()
        await cur.close()
        for row in rows:
            ADMIN_ROLES[row["user_id"]] = row["role"]


async def get_setting(name: str) -> str:
    async with await db_connect() as db:
        cur = await db.execute("SELECT value FROM settings WHERE name=?", (name,))
        row = await cur.fetchone()
        await cur.close()
        return row["value"] if row else ""


async def set_setting(name: str, value):
    async with await db_connect() as db:
        await db.execute(
            "INSERT INTO settings(name, value) VALUES(?, ?) "
            "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
            (name, str(value))
        )
        await db.commit()


async def register_user(user):
    async with await db_connect() as db:
        await db.execute("""
            INSERT INTO users(user_id, username, created_at, referral_code)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET username=excluded.username
        """, (user.id, user.username or "", now(), new_referral_code()))
        await db.commit()


async def get_user(user_id: int):
    async with await db_connect() as db:
        cur = await db.execute(
            "SELECT * FROM users WHERE user_id=?", (user_id,)
        )
        row = await cur.fetchone()
        await cur.close()
        return row


async def is_blacklisted(user_id: int) -> bool:
    async with await db_connect() as db:
        cur = await db.execute("SELECT 1 FROM blacklist WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        await cur.close()
        return row is not None


async def get_order(order_id: int):
    async with await db_connect() as db:
        cur = await db.execute("SELECT * FROM orders WHERE id=?", (order_id,))
        row = await cur.fetchone()
        await cur.close()
        return row


async def create_order(user_id: int, country: str, phone: str):
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT id FROM orders
            WHERE user_id=? AND phone=?
              AND status IN ('pending', 'assigned', 'awaiting')
            LIMIT 1
        """, (user_id, phone))
        duplicate = await cur.fetchone()
        await cur.close()
        if duplicate:
            return None

        cur = await db.execute("""
            INSERT INTO orders(user_id, country, phone, status, created_at, updated_at)
            VALUES(?, ?, ?, 'pending', ?, ?)
        """, (user_id, country, phone, now(), now()))
        order_id = cur.lastrowid
        await db.commit()
        return order_id


# ============================= START / MENUS =============================

@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await register_user(message.from_user)
    # Optional referral deep-link: /start REFERRALCODE
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2:
        ref_code = parts[1].strip().upper()
        async with await db_connect() as db:
            cur = await db.execute(
                "SELECT user_id FROM users WHERE referral_code=?",
                (ref_code,)
            )
            referrer = await cur.fetchone()
            await cur.close()
            cur = await db.execute(
                "SELECT referred_by FROM users WHERE user_id=?",
                (message.from_user.id,)
            )
            already = await cur.fetchone()
            await cur.close()
            if (referrer and referrer["user_id"] != message.from_user.id
                    and already and already["referred_by"] is None):
                await db.execute(
                    "UPDATE users SET referred_by=? WHERE user_id=?",
                    (referrer["user_id"], message.from_user.id)
                )
                await db.commit()
    if await is_blacklisted(message.from_user.id):
        await message.answer("🚫 Ваш доступ к боту ограничен. Если считаете это ошибкой, обратитесь к поддержке.")
        return
    if not await is_subscribed(message.from_user.id):
        await send_subscription_prompt(message)
        return
    await message.answer(
        "👋 <b>Добро пожаловать!</b>\n\n"
        "Выберите нужный раздел:",
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "check_subscription")
async def check_subscription_callback(call: CallbackQuery):
    if not await is_subscribed(call.from_user.id):
        await call.answer("Подписка пока не найдена. Подпишитесь и нажмите ещё раз.", show_alert=True)
        return
    await call.answer("Подписка подтверждена!")
    await call.message.answer(
        "👋 <b>Добро пожаловать!</b>\n\n"
        "Выберите нужный раздел:",
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )


@dp.message(Command("admin"))
async def admin_command(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer(
        "🛠 <b>Административная панель</b>",
        reply_markup=admin_keyboard(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "home")
async def home(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.answer("🏠 <b>Главное меню</b>", reply_markup=main_keyboard(),
                              parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data == "admin")
async def admin_panel(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await call.message.answer("🛠 <b>Админ-панель</b>",
                              reply_markup=admin_keyboard(), parse_mode="HTML")
    await call.answer()


# ============================= USER: SUBMIT NUMBER =============================

@dp.callback_query(F.data == "submit")
async def submit_start(call: CallbackQuery):
    if await is_blacklisted(call.from_user.id):
        await call.answer("Доступ ограничен", show_alert=True)
        return
    await call.message.answer(
        "🌍 <b>Выберите страну:</b>",
        reply_markup=country_keyboard(),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("country_"))
async def choose_country(call: CallbackQuery, state: FSMContext):
    country = call.data.removeprefix("country_")
    if country not in ("KZ", "KRG"):
        await call.answer("Неизвестная страна", show_alert=True)
        return
    # Показываем фиксированную цену выбранной страны до ввода номера.
    price_key = "price_kz" if country == "KZ" else "price_kg"
    price = await get_setting(price_key)
    await state.update_data(country=country)
    await state.set_state(UserStates.phone)
    example = "+77001234567" if country == "KZ" else "+996700123456"
    country_name = "Казахстан (KZ)" if country == "KZ" else "Кыргызстан (KRG)"
    await call.message.answer(
        f"🌍 Страна: <b>{country_name}</b>\n"
        f"💰 Фиксированная цена скупки: <b>{money(price)} {CURRENCY}</b>\n\n"
        f"📲 Теперь введите номер телефона.\n"
        f"Пример: <code>{example}</code>",
        parse_mode="HTML"
    )
    await call.answer()


@dp.message(UserStates.phone)
async def receive_phone(message: Message, state: FSMContext):
    if await is_blacklisted(message.from_user.id):
        await state.clear()
        await message.answer("🚫 Ваш доступ ограничен.")
        return
    if not message.text:
        await message.answer("Отправьте номер текстом.")
        return
    data = await state.get_data()
    country = data.get("country")
    if not valid_phone(message.text, country):
        example = "+77001234567" if country == "KZ" else "+996700123456"
        await message.answer(f"❌ Неверный формат. Пример: {example}")
        return

    phone = normalize_phone(message.text)
    await register_user(message.from_user)
    order_id = await create_order(message.from_user.id, country, phone)
    await state.clear()

    if order_id is None:
        await message.answer(
            "⚠️ У вас уже есть активная заявка с этим номером.",
            reply_markup=main_keyboard()
        )
        return

    await message.answer(
        f"✅ <b>Заявка #{order_id} создана!</b>\n\n"
        f"Страна: {country}\n"
        f"Номер: <code>{phone}</code>\n"
        "Статус: ожидает администратора.",
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )

    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="📋 Открыть заявку",
            callback_data=f"admin_order_{order_id}"
        )
    ]])
    await notify_admins(
        f"📥 <b>Новая заявка #{order_id}</b>\n"
        f"Страна: {country}\n"
        f"Номер: <code>{phone}</code>\n"
        f"Пользователь: <code>{message.from_user.id}</code>\n"
        "Статус: ожидает",
        keyboard
    )


# ============================= USER: PROFILE / INFO =============================

@dp.callback_query(F.data == "profile")
async def profile(call: CallbackQuery):
    await register_user(call.from_user)
    user = await get_user(call.from_user.id)
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT COUNT(*) AS count FROM orders
            WHERE user_id=? AND status='confirmed'
        """, (call.from_user.id,))
        row = await cur.fetchone()
        await cur.close()
    await call.message.answer(
        "👤 <b>ВАШ ПРОФИЛЬ</b>\n\n"
        f"🆔 ID: <code>{call.from_user.id}</code>\n"
        f"💰 Баланс: <b>{money(user['balance'])} {CURRENCY}</b>\n"
        f"🎁 Успешных заявок: <b>{row['count']}</b>\n"
        f"📅 Регистрация: {user['created_at'][:10]}",
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data == "info")
async def info(call: CallbackQuery):
    await call.message.answer(
        "📊 <b>Информация</b>\n\n"
        "🇰🇿 KZ — Казахстан\n"
        "🇰🇬 KRG — Кыргызстан\n\n"
        "Заявки проверяются администраторами. Начисление производится "
        "после подтверждения результата проверки.",
        reply_markup=main_keyboard(),
        parse_mode="HTML"
    )
    await call.answer()


# ============================= ADMIN: QUEUES / CLAIM =============================

@dp.callback_query(F.data == "take")
async def take_menu(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🇰🇿 Взять KZ", callback_data="take_country_KZ")],
        [InlineKeyboardButton(text="🇰🇬 Взять KRG", callback_data="take_country_KRG")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin")],
    ])
    await call.message.answer("📥 <b>Выберите очередь:</b>",
                              reply_markup=keyboard, parse_mode="HTML")
    await call.answer()


@dp.callback_query(F.data.startswith("take_country_"))
async def take_country(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    country = call.data.removeprefix("take_country_")
    if country not in ("KZ", "KRG"):
        await call.answer("Неизвестная очередь", show_alert=True)
        return

    async with await db_connect() as db:
        # Atomic claim prevents two admins from taking the same pending order.
        cur = await db.execute("""
            SELECT id FROM orders
            WHERE country=? AND status='pending'
            ORDER BY id ASC LIMIT 1
        """, (country,))
        row = await cur.fetchone()
        await cur.close()
        if not row:
            await call.answer("Очередь пуста", show_alert=True)
            return
        order_id = row["id"]
        cur = await db.execute("""
            UPDATE orders SET status='assigned', admin_id=?, updated_at=?
            WHERE id=? AND status='pending'
        """, (call.from_user.id, now(), order_id))
        await db.commit()
        if cur.rowcount != 1:
            await call.answer("Заявку уже забрал другой администратор", show_alert=True)
            return

    order = await get_order(order_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔔 Запросить подтверждение",
                              callback_data=f"request_{order_id}")],
        [InlineKeyboardButton(text="↩️ Вернуть в очередь",
                              callback_data=f"release_{order_id}")],
        [InlineKeyboardButton(text="⬅️ Админ-панель", callback_data="admin")],
    ])
    await call.message.answer(
        f"📲 <b>Заявка #{order_id}</b>\n\n"
        f"Страна: {order['country']}\n"
        f"Номер: <code>{order['phone']}</code>\n"
        f"Пользователь: <code>{order['user_id']}</code>\n"
        "Статус: в работе",
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    await notify_user(order["user_id"],
                      f"📥 Ваша заявка #{order_id} взята администратором. Ожидайте.")
    await call.answer("Заявка назначена вам")


@dp.callback_query(F.data == "queues")
async def queues(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    async with await db_connect() as db:
        counts = {}
        for country in ("KZ", "KRG"):
            cur = await db.execute(
                "SELECT COUNT(*) AS n FROM orders WHERE country=? AND status='pending'",
                (country,)
            )
            row = await cur.fetchone()
            await cur.close()
            counts[country] = row["n"]
    await call.message.answer(
        "📋 <b>ОЧЕРЕДИ</b>\n\n"
        f"🇰🇿 KZ: {counts['KZ']} заявок\n"
        f"🇰🇬 KRG: {counts['KRG']} заявок",
        reply_markup=admin_keyboard(),
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("admin_order_"))
async def admin_order_details(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    order_id = int(call.data.rsplit("_", 1)[1])
    order = await get_order(order_id)
    if not order:
        await call.answer("Заявка не найдена", show_alert=True)
        return
    keyboard = None
    if order["status"] == "pending":
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📥 Забрать заявку",
                                 callback_data=f"claim_{order_id}")
        ]])
    await call.message.answer(
        f"📋 <b>Заявка #{order_id}</b>\n"
        f"Страна: {order['country']}\n"
        f"Номер: <code>{order['phone']}</code>\n"
        f"Пользователь: <code>{order['user_id']}</code>\n"
        f"Статус: {order['status']}",
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("claim_"))
async def claim_order(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    order_id = int(call.data.split("_", 1)[1])
    async with await db_connect() as db:
        cur = await db.execute("""
            UPDATE orders SET status='assigned', admin_id=?, updated_at=?
            WHERE id=? AND status='pending'
        """, (call.from_user.id, now(), order_id))
        await db.commit()
        claimed = cur.rowcount == 1
    if not claimed:
        await call.answer("Заявка уже занята или закрыта", show_alert=True)
        return
    order = await get_order(order_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔔 Запросить подтверждение",
                              callback_data=f"request_{order_id}")],
        [InlineKeyboardButton(text="↩️ Вернуть в очередь",
                              callback_data=f"release_{order_id}")],
    ])
    await call.message.answer(
        f"✅ Заявка #{order_id} закреплена за вами.\n"
        f"Номер: <code>{order['phone']}</code>",
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    await call.answer("Заявка закреплена")


# ============================= CONFIRMATION REQUEST / REPLY =============================

async def send_confirmation_request(call: CallbackQuery, order_id: int):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    order = await get_order(order_id)
    if not order:
        await call.answer("Заявка не найдена", show_alert=True)
        return
    if order["admin_id"] != call.from_user.id:
        await call.answer("Заявка назначена другому администратору", show_alert=True)
        return
    if order["status"] not in ("assigned", "awaiting"):
        await call.answer("Заявка уже закрыта", show_alert=True)
        return

    async with await db_connect() as db:
        await db.execute("""
            UPDATE orders SET status='awaiting', updated_at=?
            WHERE id=? AND admin_id=? AND status IN ('assigned','awaiting')
        """, (now(), order_id, call.from_user.id))
        await db.commit()

    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✍️ Отправить подтверждение",
                             callback_data=f"confirm_text_{order_id}")
    ]])
    try:
        await bot.send_message(
            order["user_id"],
            f"🔔 <b>Запрос по заявке #{order_id}</b>\n\n"
            "Нажмите кнопку ниже и отправьте текстовое подтверждение "
            "результата проверки. Не отправляйте пароли, SMS-коды "
            "или коды авторизации.",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
        await call.answer("Запрос отправлен пользователю")
    except Exception:
        await call.answer("Не удалось написать пользователю. Он должен сначала открыть бота.",
                          show_alert=True)


@dp.callback_query(F.data.startswith("request_"))
async def request_confirmation(call: CallbackQuery):
    await send_confirmation_request(call, int(call.data.split("_", 1)[1]))


@dp.callback_query(F.data.startswith("confirm_text_"))
async def ask_confirmation_text(call: CallbackQuery, state: FSMContext):
    order_id = int(call.data.rsplit("_", 1)[1])
    order = await get_order(order_id)
    if (not order or order["user_id"] != call.from_user.id
            or order["status"] != "awaiting"):
        await call.answer("Этот запрос уже недоступен", show_alert=True)
        return
    await state.update_data(order_id=order_id)
    await state.set_state(UserStates.confirmation)
    await call.message.answer(
        "✍️ Напишите текстовое подтверждение результата проверки.\n"
        "Не отправляйте пароли, SMS-коды или коды авторизации."
    )
    await call.answer()


@dp.message(UserStates.confirmation)
async def receive_confirmation(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Отправьте текстовое сообщение.")
        return
    text_value = message.text.strip()
    if len(text_value) > 2000:
        await message.answer("Сообщение слишком длинное. Максимум 2000 символов.")
        return

    data = await state.get_data()
    order_id = data.get("order_id")
    order = await get_order(order_id) if order_id else None
    if (not order or order["user_id"] != message.from_user.id
            or order["status"] != "awaiting"):
        await state.clear()
        await message.answer("Запрос больше недоступен.")
        return

    async with await db_connect() as db:
        cur = await db.execute("""
            UPDATE orders SET confirmation=?, updated_at=?
            WHERE id=? AND user_id=? AND status='awaiting'
        """, (text_value, now(), order_id, message.from_user.id))
        await db.commit()
        saved = cur.rowcount == 1

    await state.clear()
    if not saved:
        await message.answer("Не удалось сохранить ответ: заявка уже изменилась.")
        return

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔁 Повторный запрос подтверждения",
                              callback_data=f"request_{order_id}")],
        [
            InlineKeyboardButton(text="✅ Номер встал",
                                 callback_data=f"success_{order_id}"),
            InlineKeyboardButton(text="❌ Ошибка",
                                 callback_data=f"error_{order_id}"),
        ],
    ])
    await bot.send_message(
        order["admin_id"],
        f"📩 <b>Ответ по заявке #{order_id}</b>\n\n"
        f"Пользователь: <code>{message.from_user.id}</code>\n"
        f"Сообщение:\n{text_value}",
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    await message.answer("✅ Ваше сообщение отправлено администратору.",
                         reply_markup=main_keyboard())


# ============================= RELEASE ORDER =============================

@dp.callback_query(F.data.startswith("release_"))
async def release_order(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    order_id = int(call.data.split("_", 1)[1])
    async with await db_connect() as db:
        cur = await db.execute("""
            UPDATE orders SET status='pending', admin_id=NULL,
                              confirmation=NULL, updated_at=?
            WHERE id=? AND admin_id=? AND status IN ('assigned','awaiting')
        """, (now(), order_id, call.from_user.id))
        await db.commit()
        released = cur.rowcount == 1
    if not released:
        await call.answer("Не удалось вернуть заявку", show_alert=True)
        return
    order = await get_order(order_id)
    await notify_user(order["user_id"],
                      f"ℹ️ Заявка #{order_id} возвращена в общую очередь.")
    await call.message.answer(f"↩️ Заявка #{order_id} возвращена в очередь.")
    await call.answer("Готово")


# ============================= SUCCESS / ERROR =============================

@dp.callback_query(F.data.startswith("success_"))
async def success_order(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    order_id = int(call.data.split("_", 1)[1])
    order = await get_order(order_id)
    if not order or order["admin_id"] != call.from_user.id:
        await call.answer("Заявка не назначена вам", show_alert=True)
        return
    if order["status"] not in ("assigned", "awaiting"):
        await call.answer("Заявка уже обработана", show_alert=True)
        return

    price_key = "price_kz" if order["country"] == "KZ" else "price_kg"
    price = float(await get_setting(price_key))

    async with await db_connect() as db:
        cur = await db.execute("""
            UPDATE orders SET status='confirmed', price=?, updated_at=?
            WHERE id=? AND admin_id=? AND status IN ('assigned','awaiting')
        """, (price, now(), order_id, call.from_user.id))
        if cur.rowcount != 1:
            await call.answer("Заявка уже обработана", show_alert=True)
            return
        await db.execute(
            "UPDATE users SET balance=balance+?, total_success=total_success+1 WHERE user_id=?",
            (price, order["user_id"])
        )
        await db.execute("""
            INSERT INTO transactions(user_id, amount, description, created_at)
            VALUES(?, ?, ?, ?)
        """, (order["user_id"], price, f"Успешная заявка #{order_id}", now()))

        # One-time referral reward when the referred user's first order succeeds.
        cur = await db.execute(
            "SELECT referred_by, referral_rewarded FROM users WHERE user_id=?",
            (order["user_id"],)
        )
        referral = await cur.fetchone()
        await cur.close()
        if referral and referral["referred_by"] and not referral["referral_rewarded"]:
            reward = float(await get_setting("referral_reward") or "10")
            await db.execute(
                "UPDATE users SET balance=balance+? WHERE user_id=?",
                (reward, referral["referred_by"])
            )
            await db.execute("""
                INSERT INTO transactions(user_id, amount, description, created_at)
                VALUES(?, ?, ?, ?)
            """, (referral["referred_by"], reward,
                  f"Реферальный бонус за пользователя {order['user_id']}", now()))
            await db.execute(
                "UPDATE users SET referral_rewarded=1 WHERE user_id=?",
                (order["user_id"],)
            )
        await db.commit()

    await notify_user(
        order["user_id"],
        f"🎉 <b>Заявка #{order_id} успешно завершена!</b>\n\n"
        f"Начислено: <b>{money(price)} {CURRENCY}</b>"
    )
    await call.message.answer(
        f"✅ Заявка #{order_id} закрыта. Начислено {money(price)} {CURRENCY}."
    )
    await call.answer("Баланс начислен")


@dp.callback_query(F.data.startswith("error_"))
async def error_order(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "operator"):
        await call.answer("Нет доступа", show_alert=True)
        return
    order_id = int(call.data.split("_", 1)[1])
    order = await get_order(order_id)
    if not order or order["admin_id"] != call.from_user.id:
        await call.answer("Заявка не назначена вам", show_alert=True)
        return
    async with await db_connect() as db:
        cur = await db.execute("""
            UPDATE orders SET status='rejected', updated_at=?
            WHERE id=? AND admin_id=? AND status IN ('assigned','awaiting')
        """, (now(), order_id, call.from_user.id))
        await db.commit()
        rejected = cur.rowcount == 1
    if not rejected:
        await call.answer("Заявка уже обработана", show_alert=True)
        return
    await notify_user(
        order["user_id"],
        f"❌ Заявка #{order_id} закрыта с ошибкой. Начисление не произведено."
    )
    await call.message.answer(f"❌ Заявка #{order_id} закрыта без начисления.")
    await call.answer("Заявка закрыта")


# ============================= ADMIN: PRICE SETTINGS =============================

@dp.callback_query(F.data == "prices")
async def prices(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        await call.answer("Нет доступа", show_alert=True)
        return
    kz = await get_setting("price_kz")
    kg = await get_setting("price_kg")
    minimum = await get_setting("min_withdraw")
    referral_reward = await get_setting("referral_reward")
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🇰🇿 Изменить цену KZ", callback_data="set_price_kz")],
        [InlineKeyboardButton(text="🇰🇬 Изменить цену KRG", callback_data="set_price_kg")],
        [InlineKeyboardButton(text="💸 Минимальный вывод", callback_data="set_min")],
        [InlineKeyboardButton(text="👥 Изменить бонус за реферала", callback_data="set_referral_reward")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin")],
    ])
    await call.message.answer(
        "💰 <b>НАСТРОЙКИ</b>\n\n"
        f"🇰🇿 KZ: {kz} {CURRENCY}\n"
        f"🇰🇬 KRG: {kg} {CURRENCY}\n"
        f"Минимальный вывод: {minimum} {CURRENCY}\n"
        f"Бонус за реферала: {referral_reward} {CURRENCY}",
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    await call.answer()


async def save_numeric(message: Message, state: FSMContext, key: str):
    try:
        value = float((message.text or "").replace(",", ".").strip())
        if value < 0 or value > 1_000_000_000:
            raise ValueError
    except ValueError:
        await message.answer("Введите корректное неотрицательное число.")
        return
    await set_setting(key, value)
    await state.clear()
    await message.answer("✅ Настройка сохранена.", reply_markup=admin_keyboard())


@dp.callback_query(F.data == "set_price_kz")
async def set_price_kz(call: CallbackQuery, state: FSMContext):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        return
    await state.set_state(AdminStates.price_kz)
    await call.message.answer("Введите новую фиксированную цену для KZ в USDT:")
    await call.answer()


@dp.message(AdminStates.price_kz)
async def save_price_kz(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        await save_numeric(message, state, "price_kz")


@dp.callback_query(F.data == "set_price_kg")
async def set_price_kg(call: CallbackQuery, state: FSMContext):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        return
    await state.set_state(AdminStates.price_kg)
    await call.message.answer("Введите новую фиксированную цену для KRG в USDT:")
    await call.answer()


@dp.message(AdminStates.price_kg)
async def save_price_kg(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        await save_numeric(message, state, "price_kg")


@dp.callback_query(F.data == "set_referral_reward")
async def set_referral_reward(call: CallbackQuery, state: FSMContext):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        await call.answer("Нет доступа", show_alert=True)
        return
    current = await get_setting("referral_reward")
    await state.set_state(AdminStates.referral_reward)
    await call.message.answer(
        f"Текущий бонус за реферала: {current} {CURRENCY}\n"
        "Введите новую сумму бонуса в USDT:"
    )
    await call.answer()


@dp.message(AdminStates.referral_reward)
async def save_referral_reward(message: Message, state: FSMContext):
    if not role_allowed(message.from_user.id, "owner", "admin", "finance"):
        await state.clear()
        return
    try:
        value = float((message.text or "").replace(",", ".").strip())
        if value < 0 or value > 1_000_000_000:
            raise ValueError
    except ValueError:
        await message.answer("Введите корректную неотрицательную сумму в USDT.")
        return
    await set_setting("referral_reward", value)
    await state.clear()
    await message.answer(
        f"✅ Бонус за реферала изменён: {money(value)} {CURRENCY}",
        reply_markup=admin_keyboard()
    )


@dp.callback_query(F.data == "set_min")
async def set_min(call: CallbackQuery, state: FSMContext):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        return
    await state.set_state(AdminStates.min_withdraw)
    await call.message.answer("Введите минимальную сумму вывода в USDT:")
    await call.answer()


@dp.message(AdminStates.min_withdraw)
async def save_min(message: Message, state: FSMContext):
    if is_admin(message.from_user.id):
        await save_numeric(message, state, "min_withdraw")



# ============================= USER: WITHDRAWALS =============================

@dp.callback_query(F.data == "withdraw")
async def withdraw_start(call: CallbackQuery, state: FSMContext):
    await register_user(call.from_user)
    user = await get_user(call.from_user.id)
    minimum = float(await get_setting("min_withdraw"))
    await state.set_state(UserStates.withdraw_amount)
    await call.message.answer(
        "💸 <b>ВЫВОД СРЕДСТВ</b>\n\n"
        f"Ваш баланс: <b>{money(user['balance'])} {CURRENCY}</b>\n"
        f"Минимальная сумма: <b>{money(minimum)} {CURRENCY}</b>\n\n"
        "Введите сумму вывода в USDT:",
        parse_mode="HTML"
    )
    await call.answer()


@dp.message(UserStates.withdraw_amount)
async def withdraw_amount(message: Message, state: FSMContext):
    try:
        amount = float((message.text or "").replace(",", ".").strip())
    except ValueError:
        await message.answer("Введите сумму числом.")
        return
    user = await get_user(message.from_user.id)
    minimum = float(await get_setting("min_withdraw"))
    if amount < minimum:
        await message.answer(f"Минимальная сумма вывода: {money(minimum)} USDT")
        return
    if amount <= 0 or not user or amount > user["balance"]:
        await message.answer("Недостаточно средств или неверная сумма.")
        return

    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT id FROM withdrawals
            WHERE user_id=? AND status='pending' LIMIT 1
        """, (message.from_user.id,))
        pending = await cur.fetchone()
        await cur.close()
    if pending:
        await state.clear()
        await message.answer(
            "⚠️ У вас уже есть незакрытая заявка на вывод.",
            reply_markup=main_keyboard()
        )
        return

    await state.update_data(amount=amount)
    await state.set_state(UserStates.withdraw_details)
    await message.answer("Введите реквизиты для получения выплаты в USDT:")


@dp.message(UserStates.withdraw_details)
async def withdraw_details(message: Message, state: FSMContext):
    details = (message.text or "").strip()
    if not details or len(details) > 1000:
        await message.answer("Введите корректные реквизиты (до 1000 символов).")
        return
    data = await state.get_data()
    amount = float(data["amount"])
    user_id = message.from_user.id

    # Re-check balance and pending requests immediately before inserting.
    async with await db_connect() as db:
        cur = await db.execute("SELECT balance FROM users WHERE user_id=?", (user_id,))
        user = await cur.fetchone()
        await cur.close()
        cur = await db.execute("""
            SELECT id FROM withdrawals WHERE user_id=? AND status='pending'
        """, (user_id,))
        pending = await cur.fetchone()
        await cur.close()
        if not user or amount > user["balance"] or pending:
            await state.clear()
            await message.answer(
                "Заявку создать не удалось: проверьте баланс или незакрытые заявки.",
                reply_markup=main_keyboard()
            )
            return
        cur = await db.execute("""
            INSERT INTO withdrawals(user_id, amount, details, status, created_at)
            VALUES(?, ?, ?, 'pending', ?)
        """, (user_id, amount, details, now()))
        withdrawal_id = cur.lastrowid
        await db.commit()

    await state.clear()
    await message.answer(
        f"✅ Заявка на вывод #{withdrawal_id} отправлена администратору.",
        reply_markup=main_keyboard()
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Выплачено", callback_data=f"paid_{withdrawal_id}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"decline_{withdrawal_id}"),
    ]])
    await notify_admins(
        f"💸 <b>ЗАЯВКА НА ВЫВОД #{withdrawal_id}</b>\n\n"
        f"Пользователь: <code>{user_id}</code>\n"
        f"Сумма: <b>{money(amount)} {CURRENCY}</b>\n"
        f"Реквизиты: {details}",
        keyboard
    )


@dp.callback_query(F.data == "withdrawals")
async def admin_withdrawals(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        await call.answer("Нет доступа", show_alert=True)
        return
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT id, user_id, amount, details FROM withdrawals
            WHERE status='pending' ORDER BY id ASC LIMIT 20
        """)
        items = await cur.fetchall()
        await cur.close()
    if not items:
        await call.message.answer("📭 Нет ожидающих заявок на вывод.")
        await call.answer()
        return
    for item in items:
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Выплачено",
                                 callback_data=f"paid_{item['id']}"),
            InlineKeyboardButton(text="❌ Отклонить",
                                 callback_data=f"decline_{item['id']}"),
        ]])
        await call.message.answer(
            f"💸 <b>Заявка #{item['id']}</b>\n"
            f"Пользователь: <code>{item['user_id']}</code>\n"
            f"Сумма: {money(item['amount'])} {CURRENCY}\n"
            f"Реквизиты: {item['details']}",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    await call.answer()


@dp.callback_query(F.data.startswith("paid_"))
async def mark_paid(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        await call.answer("Нет доступа", show_alert=True)
        return
    withdrawal_id = int(call.data.split("_", 1)[1])
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT user_id, amount FROM withdrawals
            WHERE id=? AND status='pending'
        """, (withdrawal_id,))
        item = await cur.fetchone()
        await cur.close()
        if not item:
            await call.answer("Заявка уже обработана", show_alert=True)
            return
        cur = await db.execute(
            "SELECT balance FROM users WHERE user_id=?", (item["user_id"],)
        )
        user = await cur.fetchone()
        await cur.close()
        if not user or user["balance"] < item["amount"]:
            await call.answer("Недостаточно средств на балансе пользователя", show_alert=True)
            return
        cur = await db.execute("""
            UPDATE withdrawals SET status='paid'
            WHERE id=? AND status='pending'
        """, (withdrawal_id,))
        if cur.rowcount != 1:
            await call.answer("Заявка уже обработана", show_alert=True)
            return
        await db.execute(
            "UPDATE users SET balance=balance-? WHERE user_id=?",
            (item["amount"], item["user_id"])
        )
        await db.execute("""
            INSERT INTO transactions(user_id, amount, description, created_at)
            VALUES(?, ?, ?, ?)
        """, (item["user_id"], -item["amount"],
              f"Выплата по заявке #{withdrawal_id}", now()))
        await db.commit()
    await call.message.answer(f"✅ Выплата по заявке #{withdrawal_id} отмечена.")
    await notify_user(
        item["user_id"],
        f"💸 Выплата по заявке #{withdrawal_id} подтверждена: "
        f"{money(item['amount'])} {CURRENCY}."
    )
    await call.answer("Выплата отмечена")


@dp.callback_query(F.data.startswith("decline_"))
async def decline_withdrawal(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        await call.answer("Нет доступа", show_alert=True)
        return
    withdrawal_id = int(call.data.split("_", 1)[1])
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT user_id FROM withdrawals
            WHERE id=? AND status='pending'
        """, (withdrawal_id,))
        item = await cur.fetchone()
        await cur.close()
        if not item:
            await call.answer("Заявка уже обработана", show_alert=True)
            return
        await db.execute("""
            UPDATE withdrawals SET status='declined'
            WHERE id=? AND status='pending'
        """, (withdrawal_id,))
        await db.commit()
    await call.message.answer(f"❌ Заявка на вывод #{withdrawal_id} отклонена.")
    await notify_user(item["user_id"],
                      f"❌ Заявка на вывод #{withdrawal_id} отклонена.")
    await call.answer("Отклонено")


# ============================= ADMIN: STATISTICS =============================

@dp.callback_query(F.data == "users")
async def statistics(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "finance"):
        await call.answer("Нет доступа", show_alert=True)
        return
    async with await db_connect() as db:
        cur = await db.execute("SELECT COUNT(*) AS n FROM users")
        users_count = (await cur.fetchone())["n"]
        await cur.close()
        cur = await db.execute("SELECT COUNT(*) AS n FROM orders")
        orders_count = (await cur.fetchone())["n"]
        await cur.close()
        cur = await db.execute("""
            SELECT COUNT(*) AS n FROM orders WHERE status='confirmed'
        """)
        success_count = (await cur.fetchone())["n"]
        await cur.close()
        cur = await db.execute("""
            SELECT COUNT(*) AS n FROM orders WHERE status='pending'
        """)
        pending_count = (await cur.fetchone())["n"]
        await cur.close()
        cur = await db.execute("SELECT COALESCE(SUM(price),0) AS n FROM orders WHERE status='confirmed'")
        accrued = (await cur.fetchone())["n"]
        await cur.close()
        cur = await db.execute("SELECT COALESCE(SUM(amount),0) AS n FROM withdrawals WHERE status='paid'")
        paid_total = (await cur.fetchone())["n"]
        await cur.close()
        cur = await db.execute("SELECT COUNT(*) AS n FROM blacklist")
        blacklisted = (await cur.fetchone())["n"]
        await cur.close()
    await call.message.answer(
        "📊 <b>РАСШИРЕННАЯ СТАТИСТИКА</b>\n\n"
        f"👥 Пользователей: {users_count}\n"
        f"📋 Всего заявок: {orders_count}\n"
        f"⏳ В очереди: {pending_count}\n"
        f"✅ Успешных: {success_count}\n"
        f"💰 Начислено: {money(accrued)} {CURRENCY}\n"
        f"💸 Выплачено: {money(paid_total)} {CURRENCY}\n"
        f"🚫 В чёрном списке: {blacklisted}",
        reply_markup=admin_keyboard(),
        parse_mode="HTML"
    )
    await call.answer()



# ============================= V2: HISTORY =============================

@dp.callback_query(F.data == "history")
async def user_history(call: CallbackQuery):
    uid = call.from_user.id
    if await is_blacklisted(uid):
        await call.answer("Доступ ограничен", show_alert=True)
        return
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT id, country, phone, status, price, created_at
            FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10
        """, (uid,))
        orders = await cur.fetchall()
        await cur.close()
        cur = await db.execute("""
            SELECT amount, description, created_at
            FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT 10
        """, (uid,))
        transactions = await cur.fetchall()
        await cur.close()

    lines = ["📜 <b>ИСТОРИЯ ЗАЯВОК</b>"]
    if not orders:
        lines.append("Заявок пока нет.")
    else:
        for item in orders:
            lines.append(
                f"#{item['id']} · {item['country']} · {item['phone']}\n"
                f"Статус: {item['status']} · Начисление: {money(item['price'])} USDT\n"
                f"<i>{item['created_at'][:16].replace('T', ' ')}</i>"
            )
    lines.append("\n💳 <b>ПОСЛЕДНИЕ ОПЕРАЦИИ</b>")
    if not transactions:
        lines.append("Операций пока нет.")
    else:
        for item in transactions:
            sign = "+" if item["amount"] >= 0 else ""
            lines.append(
                f"{sign}{money(item['amount'])} {CURRENCY} — {item['description']}\n"
                f"<i>{item['created_at'][:16].replace('T', ' ')}</i>"
            )
    await call.message.answer("\n\n".join(lines), parse_mode="HTML",
                              reply_markup=main_keyboard())
    await call.answer()


# ============================= V2: REFERRALS =============================

@dp.callback_query(F.data == "referrals")
async def referrals(call: CallbackQuery):
    await register_user(call.from_user)
    user = await get_user(call.from_user.id)
    code = user["referral_code"]
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={code}"
    async with await db_connect() as db:
        cur = await db.execute(
            "SELECT COUNT(*) AS n FROM users WHERE referred_by=?",
            (call.from_user.id,)
        )
        count = (await cur.fetchone())["n"]
        await cur.close()
    reward = await get_setting("referral_reward")
    await call.message.answer(
        "👥 <b>РЕФЕРАЛЬНАЯ ПРОГРАММА</b>\n\n"
        f"Ваша ссылка:\n<code>{link}</code>\n\n"
        f"Приглашено пользователей: <b>{count}</b>\n"
        f"Бонус за первую успешную заявку приглашённого: "
        f"<b>{reward} {CURRENCY}</b>\n\n"
        "Бонус начисляется один раз после первой успешно завершённой заявки.",
        parse_mode="HTML",
        reply_markup=main_keyboard()
    )
    await call.answer()


# ============================= V2: PROMO CODES =============================

@dp.callback_query(F.data == "promo")
async def promo_start(call: CallbackQuery, state: FSMContext):
    if await is_blacklisted(call.from_user.id):
        await call.answer("Доступ ограничен", show_alert=True)
        return
    await state.set_state(UserStates.promo_code)
    await call.message.answer("🎟 Введите промокод:")
    await call.answer()


@dp.message(UserStates.promo_code)
async def promo_apply(message: Message, state: FSMContext):
    code_value = (message.text or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{3,32}", code_value):
        await message.answer("Промокод должен содержать 3–32 символа: латинские буквы, цифры, _ или -.")
        return
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT amount, max_uses, uses, active
            FROM promo_codes WHERE code=?
        """, (code_value,))
        promo = await cur.fetchone()
        await cur.close()
        if not promo or not promo["active"] or promo["uses"] >= promo["max_uses"]:
            await state.clear()
            await message.answer("❌ Промокод недействителен или лимит использований исчерпан.",
                                 reply_markup=main_keyboard())
            return
        try:
            await db.execute(
                "INSERT INTO promo_uses(code, user_id, used_at) VALUES(?, ?, ?)",
                (code_value, message.from_user.id, now())
            )
        except Exception:
            await state.clear()
            await message.answer("⚠️ Вы уже использовали этот промокод.",
                                 reply_markup=main_keyboard())
            return
        await db.execute(
            "UPDATE promo_codes SET uses=uses+1 WHERE code=? AND active=1",
            (code_value,)
        )
        await db.execute(
            "UPDATE users SET balance=balance+? WHERE user_id=?",
            (promo["amount"], message.from_user.id)
        )
        await db.execute("""
            INSERT INTO transactions(user_id, amount, description, created_at)
            VALUES(?, ?, ?, ?)
        """, (message.from_user.id, promo["amount"],
              f"Промокод {code_value}", now()))
        await db.commit()
    await state.clear()
    await message.answer(
        f"🎉 Промокод активирован! Начислено {money(promo['amount'])} {CURRENCY}.",
        reply_markup=main_keyboard()
    )


@dp.callback_query(F.data == "promo_manage")
async def promo_manage(call: CallbackQuery, state: FSMContext):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        await call.answer("Недостаточно прав", show_alert=True)
        return
    await state.set_state(ExtraAdminStates.promo_create)
    await call.message.answer(
        "🎟 <b>Создание промокода</b>\n\n"
        "Отправьте одной строкой:\n<code>КОД СУММА ЛИМИТ</code>\n"
        "Пример: <code>WELCOME 50 100</code>\n\n"
        "Сумма — бонус на баланс в USDT, лимит — общее число активаций.",
        parse_mode="HTML"
    )
    await call.answer()


@dp.message(ExtraAdminStates.promo_create)
async def promo_create(message: Message, state: FSMContext):
    if not role_allowed(message.from_user.id, "owner", "admin", "finance"):
        await state.clear()
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Формат: КОД СУММА ЛИМИТ. Например: WELCOME 50 100")
        return
    code_value = parts[0].upper()
    try:
        amount = float(parts[1].replace(",", "."))
        limit = int(parts[2])
        if not re.fullmatch(r"[A-Z0-9_-]{3,32}", code_value) or amount <= 0 or limit < 1:
            raise ValueError
    except ValueError:
        await message.answer("Проверьте код, сумму и лимит. Все значения должны быть корректными.")
        return
    try:
        async with await db_connect() as db:
            await db.execute("""
                INSERT INTO promo_codes(code, amount, max_uses, created_by, created_at)
                VALUES(?, ?, ?, ?, ?)
            """, (code_value, amount, limit, message.from_user.id, now()))
            await db.commit()
    except Exception:
        await message.answer("Такой промокод уже существует.")
        return
    await state.clear()
    await message.answer(f"✅ Промокод {code_value} создан.", reply_markup=admin_keyboard())


# ============================= V2: BALANCE MANAGEMENT =============================

@dp.callback_query(F.data == "balance_manage")
async def balance_manage_start(call: CallbackQuery, state: FSMContext):
    if not role_allowed(call.from_user.id, "owner", "admin", "finance"):
        await call.answer("Недостаточно прав", show_alert=True)
        return
    await state.set_state(ExtraAdminStates.balance_user)
    await call.message.answer(
        "💳 Введите Telegram ID пользователя, которому нужно изменить баланс:"
    )
    await call.answer()


@dp.message(ExtraAdminStates.balance_user)
async def balance_get_user(message: Message, state: FSMContext):
    if not role_allowed(message.from_user.id, "owner", "admin", "finance"):
        await state.clear()
        return
    if not (message.text or "").strip().isdigit():
        await message.answer("ID должен быть числом.")
        return
    uid = int(message.text.strip())
    user = await get_user(uid)
    if not user:
        await message.answer("Пользователь не найден в базе бота.")
        return
    await state.update_data(target_uid=uid)
    await state.set_state(ExtraAdminStates.balance_amount)
    await message.answer(
        f"Текущий баланс: {money(user['balance'])} USDT\n"
        "Введите изменение баланса в USDT и причину.\n"
        "Положительное число — начислить, отрицательное — списать.\n"
        "Формат: <code>+1.5 Бонус</code> или <code>-0.5 Корректировка</code> (USDT)",
        parse_mode="HTML"
    )


@dp.message(ExtraAdminStates.balance_amount)
async def balance_adjust(message: Message, state: FSMContext):
    if not role_allowed(message.from_user.id, "owner", "admin", "finance"):
        await state.clear()
        return
    raw = (message.text or "").strip()
    parts = raw.split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Укажите сумму и причину. Например: +100 Бонус")
        return
    try:
        amount = float(parts[0].replace(",", "."))
        reason = parts[1].strip()
        if amount == 0 or abs(amount) > 1_000_000_000 or not reason:
            raise ValueError
    except ValueError:
        await message.answer("Некорректная сумма или причина.")
        return
    data = await state.get_data()
    uid = int(data["target_uid"])
    async with await db_connect() as db:
        cur = await db.execute("SELECT balance FROM users WHERE user_id=?", (uid,))
        row = await cur.fetchone()
        await cur.close()
        if not row or row["balance"] + amount < 0:
            await message.answer("Нельзя списать больше текущего баланса.")
            return
        await db.execute(
            "UPDATE users SET balance=balance+? WHERE user_id=?",
            (amount, uid)
        )
        await db.execute("""
            INSERT INTO transactions(user_id, amount, description, created_at)
            VALUES(?, ?, ?, ?)
        """, (uid, amount, f"Ручная корректировка: {reason} (админ {message.from_user.id})", now()))
        await db.commit()
    await state.clear()
    await notify_user(uid, f"💳 Баланс изменён на {money(amount)} {CURRENCY}.\nПричина: {reason}")
    await message.answer("✅ Баланс обновлён, операция записана в историю.",
                         reply_markup=admin_keyboard())


# ============================= V2: BLACKLIST =============================

@dp.callback_query(F.data == "blacklist_manage")
async def blacklist_manage(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager"):
        await call.answer("Недостаточно прав", show_alert=True)
        return
    await call.message.answer(
        "🚫 <b>ЧЁРНЫЙ СПИСОК</b>\n\n"
        "Добавить: <code>add ID причина</code>\n"
        "Удалить: <code>remove ID</code>\n"
        "Пример: <code>add 123456789 Нарушение правил</code>",
        parse_mode="HTML"
    )
    await call.answer()


@dp.message(F.text.startswith("add "))
async def blacklist_add(message: Message):
    if not role_allowed(message.from_user.id, "owner", "admin", "manager"):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer("Формат: add ID причина")
        return
    uid = int(parts[1])
    reason = parts[2][:500]
    if uid in ADMIN_IDS or uid in ADMIN_ROLES:
        await message.answer("Нельзя добавить администратора в чёрный список.")
        return
    async with await db_connect() as db:
        await db.execute("""
            INSERT INTO blacklist(user_id, reason, added_by, created_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                reason=excluded.reason, added_by=excluded.added_by,
                created_at=excluded.created_at
        """, (uid, reason, message.from_user.id, now()))
        await db.commit()
    await message.answer(f"🚫 Пользователь {uid} добавлен в чёрный список.")


@dp.message(F.text.startswith("remove "))
async def blacklist_remove(message: Message):
    if not role_allowed(message.from_user.id, "owner", "admin", "manager"):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: remove ID")
        return
    uid = int(parts[1])
    async with await db_connect() as db:
        cur = await db.execute("DELETE FROM blacklist WHERE user_id=?", (uid,))
        await db.commit()
        removed = cur.rowcount
    await message.answer("✅ Удалён из чёрного списка." if removed else "Пользователь не найден в списке.")


# ============================= V2: ADMIN ROLES =============================

@dp.callback_query(F.data == "admins_manage")
async def admins_manage(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner"):
        await call.answer("Только владелец может управлять администраторами.", show_alert=True)
        return
    async with await db_connect() as db:
        cur = await db.execute("SELECT user_id, role FROM admins ORDER BY user_id")
        rows = await cur.fetchall()
        await cur.close()
    lines = ["🛡 <b>АДМИНИСТРАТОРЫ</b>", "Владелец из ADMIN_IDS имеет роль owner."]
    if rows:
        lines.extend([f"<code>{r['user_id']}</code> — {r['role']}" for r in rows])
    else:
        lines.append("Дополнительных администраторов пока нет.")
    lines.extend([
        "",
        "Добавить: <code>grant ID ROLE</code>",
        "Роли: admin, manager, operator, finance, support",
        "Удалить: <code>revoke ID</code>",
    ])
    await call.message.answer("\n".join(lines), parse_mode="HTML")
    await call.answer()


@dp.message(F.text.startswith("grant "))
async def grant_admin(message: Message):
    if not role_allowed(message.from_user.id, "owner"):
        return
    parts = (message.text or "").split()
    allowed_roles = {"admin", "manager", "operator", "finance", "support"}
    if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in allowed_roles:
        await message.answer("Формат: grant ID ROLE\nРоли: admin, manager, operator, finance, support")
        return
    uid, role = int(parts[1]), parts[2]
    if uid in ADMIN_IDS:
        await message.answer("Этот пользователь уже является владельцем.")
        return
    async with await db_connect() as db:
        await db.execute("""
            INSERT INTO admins(user_id, role, added_by, created_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET role=excluded.role,
                added_by=excluded.added_by, created_at=excluded.created_at
        """, (uid, role, message.from_user.id, now()))
        await db.commit()
    ADMIN_ROLES[uid] = role
    await message.answer(f"✅ Пользователь {uid} добавлен с ролью {role}.")


@dp.message(F.text.startswith("revoke "))
async def revoke_admin(message: Message):
    if not role_allowed(message.from_user.id, "owner"):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: revoke ID")
        return
    uid = int(parts[1])
    if uid in ADMIN_IDS:
        await message.answer("Нельзя удалить владельца из переменной ADMIN_IDS.")
        return
    async with await db_connect() as db:
        cur = await db.execute("DELETE FROM admins WHERE user_id=?", (uid,))
        await db.commit()
        removed = cur.rowcount
    ADMIN_ROLES.pop(uid, None)
    await message.answer("✅ Доступ администратора удалён." if removed else "Администратор не найден.")


# ============================= V2: SUPPORT =============================

@dp.callback_query(F.data == "support")
async def support_start(call: CallbackQuery, state: FSMContext):
    if await is_blacklisted(call.from_user.id):
        await call.answer("Доступ ограничен", show_alert=True)
        return
    await state.set_state(UserStates.support_message)
    await call.message.answer(
        "🆘 <b>Техническая поддержка</b>\n\n"
        "Опишите проблему одним сообщением. Не отправляйте пароли, SMS-коды "
        "или другие секретные данные.",
        parse_mode="HTML"
    )
    await call.answer()


@dp.message(UserStates.support_message)
async def support_create(message: Message, state: FSMContext):
    text_value = (message.text or "").strip()
    if not text_value or len(text_value) > 3000:
        await message.answer("Сообщение должно содержать до 3000 символов.")
        return
    async with await db_connect() as db:
        cur = await db.execute("""
            INSERT INTO support_tickets(user_id, message, status, created_at, updated_at)
            VALUES(?, ?, 'open', ?, ?)
        """, (message.from_user.id, text_value, now(), now()))
        ticket_id = cur.lastrowid
        await db.commit()
    await state.clear()
    await message.answer(f"✅ Обращение #{ticket_id} отправлено в поддержку.",
                         reply_markup=main_keyboard())
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✉️ Ответить",
                             callback_data=f"support_reply_{ticket_id}")
    ], [
        InlineKeyboardButton(text="🔒 Закрыть",
                             callback_data=f"support_close_{ticket_id}")
    ]])
    await notify_admins(
        f"🆘 <b>ОБРАЩЕНИЕ #{ticket_id}</b>\n"
        f"Пользователь: <code>{message.from_user.id}</code>\n\n{text_value}",
        keyboard
    )


@dp.callback_query(F.data == "support_admin")
async def support_admin_list(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "support"):
        await call.answer("Нет доступа", show_alert=True)
        return
    async with await db_connect() as db:
        cur = await db.execute("""
            SELECT id, user_id, message FROM support_tickets
            WHERE status='open' ORDER BY id ASC LIMIT 20
        """)
        tickets = await cur.fetchall()
        await cur.close()
    if not tickets:
        await call.message.answer("📭 Открытых обращений нет.")
        await call.answer()
        return
    for ticket in tickets:
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✉️ Ответить",
                                 callback_data=f"support_reply_{ticket['id']}"),
            InlineKeyboardButton(text="🔒 Закрыть",
                                 callback_data=f"support_close_{ticket['id']}")
        ]])
        await call.message.answer(
            f"🆘 <b>Обращение #{ticket['id']}</b>\n"
            f"Пользователь: <code>{ticket['user_id']}</code>\n\n"
            f"{ticket['message']}",
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    await call.answer()


@dp.callback_query(F.data.startswith("support_reply_"))
async def support_reply_start(call: CallbackQuery, state: FSMContext):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "support"):
        await call.answer("Нет доступа", show_alert=True)
        return
    ticket_id = int(call.data.rsplit("_", 1)[1])
    async with await db_connect() as db:
        cur = await db.execute(
            "SELECT user_id, status FROM support_tickets WHERE id=?", (ticket_id,)
        )
        ticket = await cur.fetchone()
        await cur.close()
    if not ticket or ticket["status"] != "open":
        await call.answer("Обращение уже закрыто или не найдено", show_alert=True)
        return
    await state.update_data(ticket_id=ticket_id, ticket_user_id=ticket["user_id"])
    await state.set_state(ExtraAdminStates.support_reply)
    await call.message.answer(f"Введите ответ пользователю по обращению #{ticket_id}:")
    await call.answer()


@dp.message(ExtraAdminStates.support_reply)
async def support_reply_send(message: Message, state: FSMContext):
    if not role_allowed(message.from_user.id, "owner", "admin", "manager", "support"):
        await state.clear()
        return
    reply_text = (message.text or "").strip()
    if not reply_text or len(reply_text) > 3000:
        await message.answer("Ответ должен содержать до 3000 символов.")
        return
    data = await state.get_data()
    ticket_id = data["ticket_id"]
    user_id = data["ticket_user_id"]
    async with await db_connect() as db:
        await db.execute("""
            UPDATE support_tickets SET reply=?, admin_id=?, updated_at=?
            WHERE id=? AND status='open'
        """, (reply_text, message.from_user.id, now(), ticket_id))
        await db.commit()
    await state.clear()
    await notify_user(user_id, f"🆘 <b>Ответ поддержки по обращению #{ticket_id}</b>\n\n{reply_text}")
    await message.answer("✅ Ответ отправлен пользователю.")


@dp.callback_query(F.data.startswith("support_close_"))
async def support_close(call: CallbackQuery):
    if not role_allowed(call.from_user.id, "owner", "admin", "manager", "support"):
        await call.answer("Нет доступа", show_alert=True)
        return
    ticket_id = int(call.data.rsplit("_", 1)[1])
    async with await db_connect() as db:
        cur = await db.execute("""
            UPDATE support_tickets SET status='closed', admin_id=?, updated_at=?
            WHERE id=? AND status='open'
        """, (call.from_user.id, now(), ticket_id))
        await db.commit()
        closed = cur.rowcount == 1
    await call.answer("Обращение закрыто" if closed else "Уже закрыто", show_alert=True)


# ============================= FALLBACK / RUN =============================

@dp.message()
async def unknown_message(message: Message):
    await message.answer(
        "Используйте кнопки меню. Чтобы открыть меню, отправьте /start.",
        reply_markup=main_keyboard()
    )


async def main():
    await init_db()
    logger.info("Bot is starting...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        # Bot session is closed by aiogram polling shutdown.
        pass
