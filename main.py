# -*- coding: utf-8 -*-
"""
MAX MARKET — одnofайловый Telegram-маркетплейс/гарант.
Python 3.11+
Установка: pip install aiogram==3.* aiohttp aiosqlite cryptography python-dotenv
Запуск: python main.py

ВАЖНО:
1) Это стартовая реализация. Перед реальными деньгами проверьте API на тестнете.
2) Никогда не публикуйте .env и не передавайте API-токены третьим лицам.
3) Для стабильного постоянного хранилища используйте диск/volume хостинга.
4) Вывод CryptoBot требует включённой функции Transfers; xRocket — Pay API Current
   и достаточный баланс приложения.
5) Для выдачи товара продавец вводит данные аккаунта в боте. Они шифруются Fernet
   (ключ шифрования создаётся автоматически в файле encryption.key). Покупатель видит их только после подтверждения оплаты/резерва.
"""

import asyncio
import os
import re
import uuid
import logging
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from datetime import datetime, timezone

import aiohttp
import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton
)
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("max_market")

BOT_TOKEN = os.getenv("BOT_TOKEN", "9163853407:AAEuma5E6D21xsbdoL8A2EBp9dOy5Emnv-k").strip()
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "9155739303").replace(" ", "").split(",") if x.isdigit()}
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "692490:AA4cjgPCsihW20Rv7TubCs7oZ2Id2XD02JD").strip()
XROCKET_TOKEN = os.getenv("XROCKET_TOKEN", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJhcHBJZCI6IjMxMjIwMyIsImp0aSI6ImFwcDozMTIyMDM6MTk3NGNjNzktY2VkYi00MmQyLWEwNjEtNzhmYjA3NGQ4NGIyIiwiaWF0IjoxNzk2MjkzOTc4fQ.6alJDYTWglm4xMVpxbDfTNf1iyM1fiQJ_RuSLaYy-k0").strip()
XROCKET_BASE = os.getenv("XROCKET_BASE", "https://pay.api.xrocket.exchange").rstrip("/")
# Канал для автоматических новостей: @username или числовой chat_id (-100...).
NEWS_CHANNEL = os.getenv("NEWS_CHANNEL", "@deko_max_chanel").strip()
NEWS_CHANNEL_URL = os.getenv("NEWS_CHANNEL_URL", "https://t.me/deko_max_chanel").strip()
DB_PATH = os.getenv("DB_PATH", "max_market.sqlite3")
POLL_SECONDS = int(os.getenv("PAYMENT_POLL_SECONDS", "20"))

if not BOT_TOKEN:
    raise SystemExit("Укажите BOT_TOKEN в .env")
# Ключ создаётся автоматически при первом запуске и сохраняется локально.
# Не удаляйте encryption.key: без него ранее сохранённые данные нельзя расшифровать.
KEY_FILE = os.getenv("KEY_FILE", "encryption.key")
try:
    if os.path.exists(KEY_FILE):
        with open(KEY_FILE, "rb") as f:
            _key = f.read().strip()
    else:
        _key = Fernet.generate_key()
        with open(KEY_FILE, "wb") as f:
            f.write(_key)
        try:
            os.chmod(KEY_FILE, 0o600)
        except OSError:
            pass
    cipher = Fernet(_key)
except Exception as e:
    raise SystemExit(f"Не удалось загрузить/создать ключ шифрования: {e}")

bot = Bot(BOT_TOKEN)
dp = Dispatcher()
http_timeout = aiohttp.ClientTimeout(total=25)

# Денежные значения храним строками/Decimal, не float.
def money(v) -> Decimal:
    return Decimal(str(v)).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)

def fmt(v) -> str:
    return f"{money(v):f}".rstrip("0").rstrip(".") or "0"

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS

def encrypt_secret(s: str) -> str:
    return cipher.encrypt(s.encode("utf-8")).decode()

def decrypt_secret(s: str) -> str:
    return cipher.decrypt(s.encode()).decode()

def main_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="🛒 Купить Макс")],
            [KeyboardButton(text="💰 Продать Макс"), KeyboardButton(text="📦 Мои сделки")],
            [KeyboardButton(text="📣 Мои объявления"), KeyboardButton(text="📢 Новостной канал")]
        ], resize_keyboard=True
    )

def ikb(rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows
    ])

def db():
    # Return the connection context manager; do not await it before async with.
    return aiosqlite.connect(DB_PATH)

async def init_db():
    async with db() as c:
        await c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users(
          uid INTEGER PRIMARY KEY, balance TEXT NOT NULL DEFAULT '0',
          username TEXT, crypto_uid INTEGER, xrocket_uid INTEGER, created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS listings(
          id INTEGER PRIMARY KEY AUTOINCREMENT, seller INTEGER NOT NULL,
          title TEXT NOT NULL, description TEXT NOT NULL, price TEXT NOT NULL,
          secret_enc TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT, listing_id INTEGER NOT NULL,
          buyer INTEGER NOT NULL, seller INTEGER NOT NULL, price TEXT NOT NULL,
          fee TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL,
          delivered_at TEXT
        );
        CREATE TABLE IF NOT EXISTS payments(
          id TEXT PRIMARY KEY, uid INTEGER NOT NULL, provider TEXT NOT NULL,
          amount TEXT NOT NULL, provider_invoice TEXT, pay_url TEXT,
          status TEXT NOT NULL DEFAULT 'pending', created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS withdrawals(
          id TEXT PRIMARY KEY, uid INTEGER NOT NULL, provider TEXT NOT NULL,
          target TEXT NOT NULL, amount TEXT NOT NULL, status TEXT NOT NULL,
          provider_ref TEXT, created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chats(
          id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
          sender INTEGER NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS reports(
          id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
          reporter INTEGER NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
          created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS user_state(uid INTEGER PRIMARY KEY, state TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS phone_numbers(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          seller INTEGER NOT NULL,
          phone_enc TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'available',
          created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS phone_orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          number_id INTEGER NOT NULL UNIQUE,
          buyer INTEGER NOT NULL,
          seller INTEGER NOT NULL,
          buy_price TEXT NOT NULL,
          sell_price TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'completed',
          created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deal_messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id INTEGER NOT NULL,
          uid INTEGER NOT NULL,
          message_id INTEGER NOT NULL,
          UNIQUE(uid, message_id)
        );
        CREATE TABLE IF NOT EXISTS ui_messages(
          uid INTEGER NOT NULL,
          message_id INTEGER NOT NULL,
          PRIMARY KEY(uid, message_id)
        );
        """)
        # Миграция существующих баз: добавляем username без потери старых данных.
        cur = await c.execute("PRAGMA table_info(users)")
        user_columns = {row[1] for row in await cur.fetchall()}
        if "username" not in user_columns:
            await c.execute("ALTER TABLE users ADD COLUMN username TEXT")
        order_columns = {row[1] for row in await (await c.execute("PRAGMA table_info(phone_orders)")).fetchall()}
        if "completed_at" not in order_columns:
            await c.execute("ALTER TABLE phone_orders ADD COLUMN completed_at TEXT")
        if "dispute_reason" not in order_columns:
            await c.execute("ALTER TABLE phone_orders ADD COLUMN dispute_reason TEXT")
        defaults = {
            "fee_per_sale": "0.5",
            "min_withdraw": "1",
            "min_deposit": "1",
            "new_listing_notifications": "1",
            "market_enabled": "1",
            "fixed_buy_price": "0",
            "fixed_sell_price": "0",
        }
        for k, v in defaults.items():
            await c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        await c.commit()

async def setting(key, default="0"):
    async with db() as c:
        cur = await c.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row[0] if row else default

async def set_setting(key, value):
    async with db() as c:
        await c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        await c.commit()

async def publish_news(text: str):
    """Публикует только реальные события системы; отсутствие канала не ломает сделку."""
    if not NEWS_CHANNEL:
        log.info("NEWS_CHANNEL не задан — новостная публикация пропущена")
        return False
    try:
        await bot.send_message(NEWS_CHANNEL, text, parse_mode="HTML", disable_web_page_preview=True)
        return True
    except Exception:
        log.exception("Не удалось опубликовать новость в NEWS_CHANNEL=%s", NEWS_CHANNEL)
        return False


def news_time():
    return datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def news_channel_url():
    if NEWS_CHANNEL_URL:
        return NEWS_CHANNEL_URL
    if NEWS_CHANNEL.startswith("@"):
        return "https://t.me/" + NEWS_CHANNEL[1:]
    return ""

async def ensure_user(uid, username=None):
    async with db() as c:
        await c.execute("INSERT OR IGNORE INTO users(uid,created,username) VALUES(?,?,?)", (uid, now(), username))
        if username:
            await c.execute("UPDATE users SET username=? WHERE uid=?", (username.lower(), uid))
        await c.commit()

async def get_balance(uid):
    await ensure_user(uid)
    async with db() as c:
        cur = await c.execute("SELECT balance FROM users WHERE uid=?", (uid,))
        return money((await cur.fetchone())[0])

async def change_balance(uid, delta):
    # Вызывать только для уже проверенной операции. Для списания проверяем баланс в транзакции.
    async with db() as c:
        await c.execute("BEGIN IMMEDIATE")
        cur = await c.execute("SELECT balance FROM users WHERE uid=?", (uid,))
        row = await cur.fetchone()
        bal = money(row[0] if row else "0")
        new = bal + money(delta)
        if new < 0:
            await c.rollback()
            return False
        await c.execute("INSERT OR IGNORE INTO users(uid,created) VALUES(?,?)", (uid, now()))
        await c.execute("UPDATE users SET balance=? WHERE uid=?", (fmt(new), uid))
        await c.commit()
        return True

# --------- API helpers ---------
async def crypto_call(method, payload=None):
    if not CRYPTO_PAY_TOKEN:
        raise RuntimeError("Crypto Pay API не настроен")
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    async with aiohttp.ClientSession(timeout=http_timeout) as s:
        async with s.post(f"https://pay.crypt.bot/api/{method}", json=payload or {}, headers=headers) as r:
            data = await r.json(content_type=None)
            if r.status >= 400 or not data.get("ok"):
                raise RuntimeError(f"CryptoBot: {data}")
            return data.get("result")

async def xrocket_call(method, payload=None, params=None):
    if not XROCKET_TOKEN:
        raise RuntimeError("xRocket Pay API не настроен")
    headers = {"Authorization": f"Bearer {XROCKET_TOKEN}", "Accept": "application/json"}
    async with aiohttp.ClientSession(timeout=http_timeout) as s:
        async with s.request(method, f"{XROCKET_BASE}/api/v1/" + (payload or {}).get("_endpoint", ""),
                             json={k:v for k,v in (payload or {}).items() if k != "_endpoint"},
                             params=params, headers=headers) as r:
            data = await r.json(content_type=None)
            if r.status >= 400:
                raise RuntimeError(f"xRocket: {data}")
            return data

async def create_deposit(uid, provider, amount):
    pid = uuid.uuid4().hex
    if provider == "cryptobot":
        result = await crypto_call("createInvoice", {
            "asset": "USDT", "amount": fmt(amount),
            "description": f"Пополнение MAX MARKET #{pid[:8]}",
            "payload": pid, "allow_comments": False, "allow_anonymous": False,
            "expires_in": 3600
        })
        inv_id = str(result["invoice_id"])
        url = result.get("bot_invoice_url") or result.get("pay_url")
    elif provider == "xrocket":
        result = await xrocket_call("POST", {
            "_endpoint": "invoices",
            "amount": fmt(amount), "priceCurrency": "USDT",
            "description": f"MAX MARKET deposit {pid[:8]}",
            "clientInvoiceId": pid
        })
        inv_id = str(result.get("invoiceId") or result.get("id") or "")
        url = result.get("payLink") or result.get("url") or result.get("invoiceUrl")
        if not inv_id or not url:
            raise RuntimeError(f"xRocket вернул неожиданный ответ: {result}")
    else:
        raise ValueError("Неизвестный платёжный сервис")
    async with db() as c:
        await c.execute("INSERT INTO payments(id,uid,provider,amount,provider_invoice,pay_url,created) VALUES(?,?,?,?,?,?,?)",
                        (pid, uid, provider, fmt(amount), inv_id, url, now()))
        await c.commit()
    return pid, url

async def check_crypto_invoice(invoice_id):
    result = await crypto_call("getInvoices", {"invoice_ids": str(invoice_id)})
    items = result.get("items", []) if isinstance(result, dict) else []
    return bool(items and items[0].get("status") == "paid")

async def check_xrocket_invoice(invoice_id):
    result = await xrocket_call("GET", {"_endpoint": "invoice"}, params={"invoiceId": invoice_id})
    status = str(result.get("status", "")).lower()
    return status in {"paid", "completed", "success", "finished"}

async def payment_watcher():
    while True:
        try:
            async with db() as c:
                cur = await c.execute("SELECT id,uid,provider,amount,provider_invoice FROM payments WHERE status='pending'")
                rows = await cur.fetchall()
            for pid, uid, provider, amount, invoice in rows:
                try:
                    paid = await (check_crypto_invoice(invoice) if provider == "cryptobot" else check_xrocket_invoice(invoice))
                    if paid:
                        async with db() as c:
                            await c.execute("BEGIN IMMEDIATE")
                            cur = await c.execute("SELECT status FROM payments WHERE id=?", (pid,))
                            row = await cur.fetchone()
                            if row and row[0] == "pending":
                                cur = await c.execute("SELECT balance FROM users WHERE uid=?", (uid,))
                                balrow = await cur.fetchone()
                                newbal = money(balrow[0] if balrow else "0") + money(amount)
                                await c.execute("UPDATE users SET balance=? WHERE uid=?", (fmt(newbal), uid))
                                await c.execute("UPDATE payments SET status='paid' WHERE id=?", (pid,))
                            await c.commit()
                        await bot.send_message(uid, f"✅ Пополнение {amount} USDT зачислено. Баланс: {fmt(await get_balance(uid))} USDT")
                except Exception as e:
                    log.warning("payment check %s: %s", pid, e)
        except Exception:
            log.exception("payment watcher")
        await asyncio.sleep(POLL_SECONDS)

async def send_screen(uid: int, text: str, **kwargs):
    """Обновляет последнее меню бота на месте; старые сообщения не удаляет."""
    async with db() as c:
        cur = await c.execute(
            "SELECT message_id FROM ui_messages WHERE uid=? ORDER BY message_id DESC LIMIT 1",
            (uid,),
        )
        row = await cur.fetchone()

    if row:
        message_id = row[0]
        try:
            # Для обычного текстового экрана меняем текст и клавиатуру в том же сообщении.
            edited = await bot.edit_message_text(
                chat_id=uid,
                message_id=message_id,
                text=text,
                **kwargs,
            )
            return edited
        except Exception as edit_error:
            # Если это медиа-сообщение, пробуем изменить подпись и кнопки.
            try:
                caption_kwargs = dict(kwargs)
                caption_kwargs.pop("parse_mode", None)
                edited = await bot.edit_message_caption(
                    chat_id=uid,
                    message_id=message_id,
                    caption=text,
                    **caption_kwargs,
                )
                return edited
            except Exception:
                log.debug("Не удалось обновить экран %s/%s: %s", uid, message_id, edit_error)

    # Если Telegram не позволяет редактировать исходное сообщение (например, оно
    # не принадлежит боту или прошло ограничение), отправляем новое. Ничего не удаляем.
    sent = await bot.send_message(uid, text, **kwargs)
    async with db() as c:
        await c.execute(
            "INSERT OR IGNORE INTO ui_messages(uid,message_id) VALUES(?,?)",
            (uid, sent.message_id),
        )
        await c.commit()
    return sent


async def remember_deal_message(order_id: int, uid: int, message):
    """Запоминает все сообщения сделки, чтобы при её закрытии обновить их кнопки."""
    if not message:
        return
    async with db() as c:
        await c.execute(
            "INSERT OR IGNORE INTO deal_messages(order_id,uid,message_id) VALUES(?,?,?)",
            (order_id, uid, message.message_id),
        )
        await c.commit()

async def lock_deal_messages(order_id: int):
    """Отключает все ранее отправленные кнопки связи/подтверждения по сделке."""
    async with db() as c:
        cur = await c.execute("SELECT uid,message_id FROM deal_messages WHERE order_id=?", (order_id,))
        messages = await cur.fetchall()
    closed_kb = ikb([[ ("🔒 Сделка закрыта", f"deal:closed:{order_id}") ]])
    for uid, message_id in messages:
        try:
            await bot.edit_message_reply_markup(uid, message_id, reply_markup=closed_kb)
        except Exception:
            # Сообщение могло быть удалено пользователем/Telegram — это не мешает закрытию сделки.
            pass

async def deal_keyboard(order_id: int, uid: int):
    async with db() as c:
        cur = await c.execute("SELECT buyer,seller,status FROM phone_orders WHERE id=?", (order_id,))
        row = await cur.fetchone()
    if not row:
        return None
    buyer, seller, status = row
    if status != "pending":
        return ikb([[ ("🔒 Сделка закрыта", f"deal:closed:{order_id}") ]])
    rows = [[("💬 Связаться", f"pchat:{order_id}")]]
    if uid == buyer:
        rows.append([("✅ Подтвердить сделку", f"deal:confirm:{order_id}")])
    elif uid == seller:
        rows.append([("🤝 Предложить завершить", f"deal:request:{order_id}")])
        rows.append([("⚠️ Открыть спор", f"deal:dispute:{order_id}")])
    return ikb(rows)

async def notify_deal_participants(order_id: int, text: str):
    async with db() as c:
        cur = await c.execute("SELECT buyer,seller,status FROM phone_orders WHERE id=?", (order_id,))
        row = await cur.fetchone()
    if not row:
        return
    for uid in (row[0], row[1]):
        try:
            sent = await bot.send_message(uid, text, reply_markup=await deal_keyboard(order_id, uid))
            await remember_deal_message(order_id, uid, sent)
        except Exception:
            log.warning("Could not notify deal participant %s", uid)

# --------- FSM ---------
class Sell(StatesGroup):
    phone = State()

class PrivateChat(StatesGroup):
    message = State()

class Deposit(StatesGroup):
    amount = State()

class Withdraw(StatesGroup):
    amount = State()
    provider = State()
    target = State()

class Chat(StatesGroup):
    message = State()

class AdminSet(StatesGroup):
    value = State()
    balance_username = State()
    balance_amount = State()

class AdminDemoPost(StatesGroup):
    price = State()

# --------- UI handlers ---------
@dp.message(CommandStart())
async def start(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    await send_screen(
        m.from_user.id,
        "👋 Добро пожаловать в MAX MARKET!\n\n"
        "Площадка для размещения и покупки аккаунтов вашего сервиса. "
        "Оплата резервируется до подтверждения получения товара.",
        reply_markup=main_kb()
    )

@dp.message(F.text == "👤 Профиль")
async def profile(m: Message):
    await ensure_user(m.from_user.id, m.from_user.username)
    bal = await get_balance(m.from_user.id)
    kb = ikb([
        [("➕ Пополнить", "deposit"), ("💸 Вывести", "withdraw")],
        [("🧾 История операций", "history")]
    ])
    await send_screen(m.from_user.id, f"👤 Профиль\nID: <code>{m.from_user.id}</code>\nБаланс: <b>{fmt(bal)} USDT</b>",
                       reply_markup=kb, parse_mode="HTML")

@dp.message(F.text == "💰 Продать Макс")
async def sell_start(m: Message, state: FSMContext):
    if await setting("market_enabled", "1") != "1":
        return await m.answer("Скупка временно отключена.")
    buy_price = money(await setting("fixed_buy_price", "0"))
    if buy_price <= 0:
        return await m.answer("Скупка пока не настроена. Обратитесь к администратору.")
    await state.set_state(Sell.phone)
    await send_screen(
        m.from_user.id,
        f"💰 Фиксированная цена скупки: {fmt(buy_price)} USDT\n\n"
        "Введите российский номер телефона вручную. Пример: +7 999 123-45-67\n"
        "После отправки номер автоматически попадёт в очередь. Больше ничего заполнять не нужно."
    )


def normalize_ru_phone(raw: str):
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    if len(digits) != 11 or digits[0] != "7" or digits[1] not in "345689":
        return None
    # РФ numbering plan: after +7, 10 digits; first national digit 3-9.
    return "+" + digits


@dp.message(Sell.phone)
async def sell_phone(m: Message, state: FSMContext):
    phone = normalize_ru_phone(m.text or "")
    if not phone:
        return await m.answer("❌ Неверный формат российского номера. Введите номер вида +7 999 123-45-67.")
    buy_price = money(await setting("fixed_buy_price", "0"))
    if buy_price <= 0:
        await state.clear()
        return await m.answer("Скупка сейчас недоступна. Обратитесь к администратору.")
    enc = encrypt_secret(phone)
    async with db() as c:
        cur = await c.execute("SELECT phone_enc FROM phone_numbers WHERE status IN ('available','reserved','sold')")
        existing_rows = await cur.fetchall()
        duplicate = False
        for (stored_enc,) in existing_rows:
            try:
                if decrypt_secret(stored_enc) == phone:
                    duplicate = True
                    break
            except Exception:
                continue
        if duplicate:
            return await m.answer("Этот номер уже добавляли. Проверьте номер или обратитесь в поддержку.")
        cur = await c.execute("INSERT INTO phone_numbers(seller,phone_enc,status,created) VALUES(?,?,'available',?)", (m.from_user.id, enc, now()))
        number_id = cur.lastrowid
        await c.commit()
    await state.clear()
    await publish_news(
        "🆕 <b>Добавлен новый номер</b>\n"
        f"Объявление №{number_id} добавлено в очередь MAX MARKET.\n"
        f"💰 Цена скупки: {fmt(buy_price)} USDT\n"
        f"🕒 {news_time()}"
    )
    await m.answer(f"✅ Номер принят и добавлен в очередь.\nФиксированная цена скупки: {fmt(buy_price)} USDT.\nКогда его купят, я пришлю уведомление и кнопку связи с покупателем.")


@dp.callback_query(F.data.startswith("approve:"))
async def approve_listing(q: CallbackQuery):
    if not is_admin(q.from_user.id): return await q.answer("Нет доступа", show_alert=True)
    lid = int(q.data.split(":")[1])
    async with db() as c:
        await c.execute("UPDATE listings SET status='active' WHERE id=? AND status='pending'", (lid,))
        cur = await c.execute("SELECT seller,title,price FROM listings WHERE id=?", (lid,))
        row = await cur.fetchone()
        await c.commit()
    if not row: return await q.answer("Объявление не найдено")
    seller,title,price = row
    await bot.send_message(seller, f"✅ Объявление №{lid} одобрено и опубликовано.")
    if await setting("new_listing_notifications", "1") == "1":
        async with db() as c:
            cur = await c.execute("SELECT uid FROM users WHERE uid!=?", (seller,))
            users = await cur.fetchall()
        for (uid,) in users:
            try:
                await bot.send_message(uid, f"🆕 Новое предложение: {title}\nЦена: {price} USDT\nОткройте «Купить Макс», чтобы посмотреть.")
            except Exception:
                pass
    await q.message.edit_text(f"Объявление №{lid} опубликовано.")
    await q.answer("Одобрено")

@dp.callback_query(F.data.startswith("reject:"))
async def reject_listing(q: CallbackQuery):
    if not is_admin(q.from_user.id): return await q.answer("Нет доступа", show_alert=True)
    lid = int(q.data.split(":")[1])
    async with db() as c:
        cur = await c.execute("SELECT seller FROM listings WHERE id=?", (lid,))
        row = await cur.fetchone()
        await c.execute("UPDATE listings SET status='rejected' WHERE id=?", (lid,))
        await c.commit()
    if row:
        await bot.send_message(row[0], f"❌ Объявление №{lid} отклонено модератором.")
    await q.message.edit_text(f"Объявление №{lid} отклонено.")
    await q.answer()

@dp.message(F.text == "🛒 Купить Макс")
async def buy(m: Message):
    if await setting("market_enabled", "1") != "1":
        return await m.answer("Продажа временно отключена.")
    sell_price = money(await setting("fixed_sell_price", "0"))
    if sell_price <= 0:
        return await m.answer("Продажа пока не настроена. Обратитесь к администратору.")
    await send_screen(
        m.from_user.id,
        f"🛒 Фиксированная цена: {fmt(sell_price)} USDT\n"
        "При нажатии кнопки вы получите первый свободный номер из очереди.",
        reply_markup=ikb([[ ("📲 Получить первый номер", "pbuy:next") ]])
    )


@dp.callback_query(F.data == "pbuy:next")
async def buy_first_number(q: CallbackQuery):
    buyer = q.from_user.id
    sell_price = money(await setting("fixed_sell_price", "0"))
    buy_price = money(await setting("fixed_buy_price", "0"))
    if sell_price <= 0 or buy_price <= 0:
        return await q.answer("Цены ещё не настроены", show_alert=True)
    async with db() as c:
        await c.execute("BEGIN IMMEDIATE")
        cur = await c.execute("SELECT id,seller,phone_enc FROM phone_numbers WHERE status='available' ORDER BY id ASC LIMIT 1")
        row = await cur.fetchone()
        if not row:
            await c.rollback()
            return await q.answer("Свободных номеров пока нет", show_alert=True)
        number_id, seller, phone_enc = row
        if seller == buyer:
            # Не выдаём пользователю его собственный номер; ищем следующий чужой.
            cur = await c.execute("SELECT id,seller,phone_enc FROM phone_numbers WHERE status='available' AND seller!=? ORDER BY id ASC LIMIT 1", (buyer,))
            row = await cur.fetchone()
            if not row:
                await c.rollback()
                return await q.answer("Пока нет номеров от других продавцов", show_alert=True)
            number_id, seller, phone_enc = row
        cur = await c.execute("SELECT balance FROM users WHERE uid=?", (buyer,))
        brow = await cur.fetchone()
        balance = money(brow[0] if brow else "0")
        if balance < sell_price:
            await c.rollback()
            return await q.answer("Недостаточно средств. Пополните баланс в профиле.", show_alert=True)
        await c.execute("INSERT OR IGNORE INTO users(uid,created) VALUES(?,?)", (buyer, now()))
        await c.execute("UPDATE users SET balance=? WHERE uid=?", (fmt(balance-sell_price), buyer))
        # Деньги покупателя удерживаются на балансе площадки до подтверждения сделки.
        await c.execute("INSERT OR IGNORE INTO users(uid,created) VALUES(?,?)", (seller, now()))
        await c.execute("UPDATE phone_numbers SET status='sold' WHERE id=? AND status='available'", (number_id,))
        cur = await c.execute("INSERT INTO phone_orders(number_id,buyer,seller,buy_price,sell_price,status,created) VALUES(?,?,?,?,?,'pending',?)",
                              (number_id,buyer,seller,fmt(buy_price),fmt(sell_price),now()))
        order_id = cur.lastrowid
        await c.commit()
    await publish_news(
        "🛒 <b>Номер куплен!</b>\n"
        f"Сделка №{order_id} создана в MAX MARKET.\n"
        "Статус: ожидает подтверждения получения покупателем.\n"
        f"💰 Цена покупки: {fmt(sell_price)} USDT\n"
        f"🕒 {news_time()}"
    )
    phone = decrypt_secret(phone_enc)
    buyer_card = await q.message.answer(
        f"🛒 Сделка №{order_id} создана\n\n📱 Номер: <code>{phone}</code>\n"
        f"Цена: <b>{fmt(sell_price)} USDT</b>\n\n"
        "Средства удерживаются до вашего подтверждения получения.",
        parse_mode="HTML", reply_markup=await deal_keyboard(order_id, buyer)
    )
    await remember_deal_message(order_id, buyer, buyer_card)
    try:
        seller_card = await bot.send_message(seller,
            f"🎉 Ваш номер купили! Сделка №{order_id}.\n"
            f"После подтверждения покупателем вам будет начислено {fmt(buy_price)} USDT.",
            reply_markup=await deal_keyboard(order_id, seller)
        )
        await remember_deal_message(order_id, seller, seller_card)
    except Exception:
        log.warning("Could not notify seller %s about order %s", seller, order_id)
    await q.answer("Номер выдан")


@dp.callback_query(F.data.startswith("pchat:"))
async def private_chat_start(q: CallbackQuery, state: FSMContext):
    try:
        order_id = int(q.data.split(":", 1)[1])
    except ValueError:
        return await q.answer("Некорректная сделка", show_alert=True)
    async with db() as c:
        cur = await c.execute("SELECT buyer,seller,status FROM phone_orders WHERE id=?", (order_id,))
        row = await cur.fetchone()
    if not row or q.from_user.id not in (row[0], row[1]):
        return await q.answer("Чат недоступен", show_alert=True)
    if row[2] != "pending":
        await state.clear()
        return await q.answer("Сделка завершена. Общение закрыто.", show_alert=True)
    other = row[1] if q.from_user.id == row[0] else row[0]
    await state.update_data(private_order=order_id, private_other=other)
    await state.set_state(PrivateChat.message)
    await q.message.answer("💬 Анонимный чат открыт. Отправляйте текст или фотографии. Username, телефоны и ссылки запрещены.")
    await q.answer()


@dp.message(PrivateChat.message)
async def private_chat_relay(m: Message, state: FSMContext):
    data = await state.get_data()
    if "phone_dispute_order" in data:
        oid = int(data["phone_dispute_order"])
        reason = (m.text or "").strip()
        if not reason or len(reason) > 1000:
            return await m.answer("Опишите спор текстом до 1000 символов.")
        async with db() as c:
            cur = await c.execute("SELECT buyer,seller,status FROM phone_orders WHERE id=?", (oid,))
            r = await cur.fetchone()
            if not r or r[1] != m.from_user.id or r[2] != "pending":
                await state.clear()
                return await m.answer("Эта сделка уже закрыта или недоступна.")
            cur = await c.execute("UPDATE phone_orders SET status='dispute',dispute_reason=? WHERE id=? AND status='pending'", (reason, oid))
            if cur.rowcount != 1:
                await c.rollback()
                await state.clear()
                return await m.answer("Спор уже открыт или сделка закрыта.")
            await c.execute("INSERT INTO reports(order_id,reporter,reason,created,status) VALUES(?,?,?,?,'open')", (oid,m.from_user.id,reason,now()))
            await c.commit()
        await state.clear()
        await lock_deal_messages(oid)
        for aid in ADMIN_IDS:
            try:
                await bot.send_message(aid, f"⚠️ СПОР ПО СДЕЛКЕ №{oid}\nПродавец: {r[1]}\nПокупатель: {r[0]}\nПричина: {reason}\n\nВыберите решение:", reply_markup=ikb([
                    [("✅ Завершить в пользу продавца", f"adminresolve:seller:{oid}")],
                    [("↩️ Вернуть деньги покупателю", f"adminresolve:buyer:{oid}")],
                ]))
            except Exception:
                log.exception("Cannot notify admin about dispute")
        await notify_deal_participants(oid, f"⚠️ По сделке №{oid} открыт спор. Средства остаются удержанными до решения администратора.")
        return await m.answer("Спор отправлен администратору. Средства пока удерживаются.")
    order_id = data.get("private_order")
    other = data.get("private_other")
    if not order_id or not other:
        await state.clear()
        return await m.answer("Чат завершён. Нажмите кнопку связи из сообщения о покупке.")
    # Проверяем, что пользователь по-прежнему участник этой сделки.
    async with db() as c:
        cur = await c.execute("SELECT buyer,seller,status FROM phone_orders WHERE id=?", (order_id,))
        participants = await cur.fetchone()
    if not participants or m.from_user.id not in participants[:2]:
        await state.clear()
        return await m.answer("Нет доступа к этому чату.")
    if participants[2] != "pending":
        await state.clear()
        return await m.answer("Сделка завершена. Общение закрыто.")
    text_body = m.text or m.caption or ""
    if text_body and violates(text_body):
        return await m.answer("⛔ Сообщение заблокировано: нельзя отправлять username, номера телефонов или ссылки. Общайтесь анонимно через бота.")
    try:
        if m.photo:
            sent = await bot.send_photo(other, m.photo[-1].file_id, caption=(m.caption or "📷 Фото от участника сделки"), reply_markup=await deal_keyboard(order_id, other))
        elif m.text:
            sent = await bot.send_message(other, m.text, reply_markup=await deal_keyboard(order_id, other))
        elif m.document:
            sent = await bot.send_document(other, m.document.file_id, caption=(m.caption or "📎 Файл от участника сделки"), reply_markup=await deal_keyboard(order_id, other))
        elif m.video:
            sent = await bot.send_video(other, m.video.file_id, caption=(m.caption or "🎥 Видео от участника сделки"), reply_markup=await deal_keyboard(order_id, other))
        elif m.voice:
            sent = await bot.send_voice(other, m.voice.file_id, caption=(m.caption or "🎤 Голосовое сообщение"), reply_markup=await deal_keyboard(order_id, other))
        else:
            return await m.answer("Пока поддерживаются текст, фото, документы, видео и голосовые сообщения.")
        await remember_deal_message(order_id, other, sent)
        own_notice = await m.answer("✅ Отправлено анонимно.", reply_markup=await deal_keyboard(order_id, m.from_user.id))
        await remember_deal_message(order_id, m.from_user.id, own_notice)
    except Exception:
        await m.answer("Не удалось отправить. Собеседник должен сначала открыть бота через /start.")


@dp.callback_query(F.data.startswith("deal:"))
async def deal_actions(q: CallbackQuery, state: FSMContext):
    parts = q.data.split(":")
    if len(parts) != 3:
        return await q.answer("Некорректная команда", show_alert=True)
    action, raw_id = parts[1], parts[2]
    try:
        oid = int(raw_id)
    except ValueError:
        return await q.answer("Некорректная сделка", show_alert=True)
    async with db() as c:
        cur = await c.execute("SELECT buyer,seller,buy_price,sell_price,status FROM phone_orders WHERE id=?", (oid,))
        order = await cur.fetchone()
    if not order or q.from_user.id not in (order[0], order[1]):
        return await q.answer("Нет доступа", show_alert=True)
    buyer, seller, buy_price, sell_price, status = order
    if action == "closed":
        return await q.answer("Сделка уже закрыта", show_alert=True)
    if status != "pending":
        return await q.answer("Сделка уже не активна", show_alert=True)
    if action == "request":
        if q.from_user.id != seller:
            return await q.answer("Предложить завершение может продавец", show_alert=True)
        try:
            request_msg = await bot.send_message(buyer, f"🤝 Продавец предлагает завершить сделку №{oid}. Если вы получили товар, подтвердите получение.", reply_markup=ikb([[ ("💬 Связаться", f"pchat:{oid}") ], [("✅ Подтвердить сделку", f"deal:confirm:{oid}")]]))
            await remember_deal_message(oid, buyer, request_msg)
        except Exception:
            return await q.answer("Не удалось уведомить покупателя", show_alert=True)
        return await q.answer("Запрос отправлен покупателю")
    if action == "confirm":
        if q.from_user.id != buyer:
            return await q.answer("Подтвердить получение может только покупатель", show_alert=True)
        async with db() as c:
            await c.execute("BEGIN IMMEDIATE")
            cur = await c.execute("SELECT status FROM phone_orders WHERE id=?", (oid,))
            current = await cur.fetchone()
            if not current or current[0] != "pending":
                await c.rollback()
                return await q.answer("Статус сделки уже изменён", show_alert=True)
            cur = await c.execute("SELECT balance FROM users WHERE uid=?", (seller,))
            row = await cur.fetchone()
            seller_balance = money(row[0] if row else "0")
            await c.execute("UPDATE users SET balance=? WHERE uid=?", (fmt(seller_balance + money(buy_price)), seller))
            await c.execute("UPDATE phone_orders SET status='completed',completed_at=? WHERE id=?", (now(), oid))
            await c.commit()
        await state.clear()
        await lock_deal_messages(oid)
        await q.message.edit_reply_markup(reply_markup=ikb([[ ("🔒 Сделка завершена", f"deal:closed:{oid}") ]]))
        await notify_deal_participants(oid, f"✅ Сделка №{oid} завершена покупателем. Продавцу начислено {fmt(buy_price)} USDT. Общение закрыто.")
        return await q.answer("Сделка подтверждена")
    if action == "dispute":
        if q.from_user.id != seller:
            return await q.answer("Открыть спор может продавец", show_alert=True)
        await state.update_data(phone_dispute_order=oid)
        await state.set_state(PrivateChat.message)
        await q.message.answer(f"⚠️ Опишите спор по сделке №{oid} одним сообщением (до 1000 символов).")
        return await q.answer("Ожидаю описание спора")

@dp.callback_query(F.data.startswith("adminresolve:"))
async def admin_resolve_dispute(q: CallbackQuery):
    if not is_admin(q.from_user.id):
        return await q.answer("Нет доступа", show_alert=True)
    parts = q.data.split(":")
    if len(parts) == 3:
        decision, raw_oid = parts[1], parts[2]
    else:
        # Совместимость со старыми кнопками adminresolve:<id>.
        decision, raw_oid = "seller", parts[1]
    if decision not in {"seller", "buyer"}:
        return await q.answer("Неизвестное решение", show_alert=True)
    try:
        oid = int(raw_oid)
    except ValueError:
        return await q.answer("Некорректная сделка", show_alert=True)

    async with db() as c:
        await c.execute("BEGIN IMMEDIATE")
        cur = await c.execute(
            "SELECT buyer,seller,buy_price,sell_price,status FROM phone_orders WHERE id=?", (oid,)
        )
        row = await cur.fetchone()
        if not row or row[4] != "dispute":
            await c.rollback()
            return await q.answer("Открытый спор не найден или уже решён", show_alert=True)
        buyer, seller, buy_price, sell_price, _ = row
        target_uid = seller if decision == "seller" else buyer
        amount = money(buy_price if decision == "seller" else sell_price)
        cur = await c.execute("SELECT balance FROM users WHERE uid=?", (target_uid,))
        balance_row = await cur.fetchone()
        new_balance = money(balance_row[0] if balance_row else "0") + amount
        await c.execute("INSERT OR IGNORE INTO users(uid,created) VALUES(?,?)", (target_uid, now()))
        await c.execute("UPDATE users SET balance=? WHERE uid=?", (fmt(new_balance), target_uid))
        final_status = "completed" if decision == "seller" else "refunded"
        await c.execute("UPDATE phone_orders SET status=?,completed_at=? WHERE id=? AND status='dispute'", (final_status, now(), oid))
        await c.execute("UPDATE reports SET status='resolved' WHERE order_id=? AND status='open'", (oid,))
        await c.commit()

    await lock_deal_messages(oid)
    if decision == "seller":
        result_text = f"⚖️ Спор по сделке №{oid} решён в пользу продавца. Начислено {fmt(amount)} USDT."
        participant_text = f"⚖️ Администратор завершил спор по сделке №{oid} в пользу продавца. Продавцу начислено {fmt(amount)} USDT. Общение закрыто."
    else:
        result_text = f"↩️ Спор по сделке №{oid} решён в пользу покупателя. Возвращено {fmt(amount)} USDT покупателю."
        participant_text = f"⚖️ Администратор решил спор по сделке №{oid} в пользу покупателя. Покупателю возвращено {fmt(amount)} USDT. Общение закрыто."
    try:
        await q.message.edit_text(result_text)
    except Exception:
        await q.message.answer(result_text)
    await notify_deal_participants(oid, participant_text)
    try:
        await bot.send_message(target_uid, f"💰 Баланс пополнен на {fmt(amount)} USDT. Текущий баланс: {fmt(await get_balance(target_uid))} USDT.")
    except Exception:
        pass
    await q.answer("Спор разрешён")

@dp.callback_query(F.data.startswith("report:"))
async def report_start(q: CallbackQuery, state: FSMContext):
    oid = int(q.data.split(":")[1])
    async with db() as c:
        cur = await c.execute("SELECT buyer,seller FROM orders WHERE id=?", (oid,))
        row = await cur.fetchone()
    if not row or q.from_user.id not in row:
        return await q.answer("Нет доступа", show_alert=True)
    await state.update_data(report_order=oid)
    await state.set_state(Withdraw.target)  # reused simple text state
    await q.message.answer("Опишите причину жалобы:")
    await q.answer()

# Withdrawal input state handler and report state share FSM: dispatch by stored data.
@dp.message(Withdraw.target)
async def target_or_report(m: Message, state: FSMContext):
    data = await state.get_data()
    if "report_order" in data:
        reason = (m.text or "").strip()
        if not reason or len(reason) > 1000:
            return await m.answer("Опишите проблему до 1000 символов.")
        oid = data["report_order"]
        async with db() as c:
            await c.execute("INSERT INTO reports(order_id,reporter,reason,created) VALUES(?,?,?,?)", (oid,m.from_user.id,reason,now()))
            await c.execute("UPDATE orders SET status='dispute' WHERE id=?", (oid,))
            await c.commit()
        for aid in ADMIN_IDS:
            await bot.send_message(aid, f"⚠️ Жалоба по сделке №{oid}\nОт: {m.from_user.id}\n{reason}")
        await state.clear()
        return await m.answer("Жалоба отправлена модераторам. Средства остаются в резерве.")

    if "withdraw_provider" not in data:
        await state.clear()
        return await m.answer("Сессия завершена.")
    try:
        target = int((m.text or "").strip())
        if target <= 0:
            raise ValueError()
    except Exception:
        return await m.answer("Введите числовой Telegram ID.")
    amount = money(data["withdraw_amount"])
    uid = m.from_user.id
    wid = uuid.uuid4().hex
    if not await change_balance(uid, -amount):
        await state.clear()
        return await m.answer("Недостаточно средств.")
    async with db() as c:
        await c.execute("INSERT INTO withdrawals(id,uid,provider,target,amount,status,created) VALUES(?,?,?,?,?,'processing',?)",
                        (wid,uid,data["withdraw_provider"],str(target),fmt(amount),now()))
        await c.commit()
    try:
        if data["withdraw_provider"] == "cryptobot":
            result = await crypto_call("transfer", {
                "user_id": target, "asset": "USDT", "amount": fmt(amount),
                "spend_id": wid, "comment": "MAX MARKET withdrawal"
            })
            ref = str(result.get("transfer_id", ""))
        else:
            result = await xrocket_call("POST", {
                "_endpoint": "payouts", "target": str(target),
                "targetType": "telegram_user_id", "asset": "USDT",
                "amount": fmt(amount), "description": "MAX MARKET withdrawal",
                "clientPayoutId": wid
            })
            ref = str(result.get("payoutId", ""))
        async with db() as c:
            await c.execute("UPDATE withdrawals SET status='paid',provider_ref=? WHERE id=?", (ref,wid))
            await c.commit()
        await m.answer(f"✅ Выплата отправлена: {fmt(amount)} USDT.\nID операции: {ref or wid}")
    except Exception as e:
        # При неопределённом сетевом результате не возвращаем баланс автоматически:
        # это предотвращает двойную выплату при таймауте после успешного API-запроса.
        log.exception("withdraw failed")
        async with db() as c:
            await c.execute("UPDATE withdrawals SET status='check_required' WHERE id=?", (wid,))
            await c.commit()
        await m.answer(f"⚠️ Статус выплаты требует проверки. Средства временно удержаны.\nID: {wid}\nОбратитесь к администратору.")
        for aid in ADMIN_IDS:
            await bot.send_message(aid, f"Проверьте выплату {wid}, пользователь {uid}, сумма {fmt(amount)} USDT. Ошибка: {e}")
    await state.clear()

@dp.callback_query(F.data == "deposit")
async def deposit_begin(q: CallbackQuery, state: FSMContext):
    await state.set_state(Deposit.amount)
    await q.message.answer("Введите сумму пополнения в USDT (минимум 1):")
    await q.answer()

@dp.message(Deposit.amount)
async def deposit_amount(m: Message, state: FSMContext):
    try:
        amount = money(m.text.replace(",", "."))
        if amount < money(await setting("min_deposit","1")) or amount > Decimal("100000"):
            raise ValueError()
    except Exception:
        return await m.answer("Некорректная сумма. Минимум 1 USDT.")
    await state.clear()
    await m.answer("Выберите платёжную систему:", reply_markup=ikb([
        [("CryptoBot", f"pay:cryptobot:{fmt(amount)}"), ("xRocket", f"pay:xrocket:{fmt(amount)}")]
    ]))

@dp.callback_query(F.data.startswith("pay:"))
async def make_payment(q: CallbackQuery):
    _,provider,amount_s = q.data.split(":")
    try:
        pid,url = await create_deposit(q.from_user.id,provider,money(amount_s))
        await q.message.answer(f"Счёт создан на {amount_s} USDT. После оплаты баланс пополнится автоматически.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Оплатить", url=url)]]))
    except Exception as e:
        log.exception("create payment")
        await q.message.answer(f"Не удалось создать счёт: {e}")
    await q.answer()

@dp.callback_query(F.data.startswith("openpay:"))
async def open_pay(q: CallbackQuery):
    # Ссылка показывается отдельным сообщением; здесь безопасно отвечаем.
    await q.answer("Откройте ссылку на оплату в сообщении выше.", show_alert=True)

@dp.callback_query(F.data == "withdraw")
async def withdraw_begin(q: CallbackQuery, state: FSMContext):
    await state.set_state(Withdraw.amount)
    await q.message.answer(f"Введите сумму вывода. Минимум {await setting('min_withdraw','1')} USDT.")
    await q.answer()

@dp.message(Withdraw.amount)
async def withdraw_amount(m: Message, state: FSMContext):
    try:
        amount = money(m.text.replace(",", "."))
        if amount < money(await setting("min_withdraw","1")):
            raise ValueError()
    except Exception:
        return await m.answer("Сумма меньше минимального вывода или некорректна.")
    if await get_balance(m.from_user.id) < amount:
        return await m.answer("Недостаточно средств.")
    await state.update_data(withdraw_amount=fmt(amount))
    await state.set_state(Withdraw.provider)
    await m.answer("Выберите способ вывода:", reply_markup=ikb([
        [("CryptoBot", "withdraw_provider:cryptobot"), ("xRocket", "withdraw_provider:xrocket")]
    ]))

@dp.callback_query(F.data.startswith("withdraw_provider:"))
async def withdraw_provider(q: CallbackQuery, state: FSMContext):
    provider = q.data.split(":")[1]
    await state.update_data(withdraw_provider=provider)
    await state.set_state(Withdraw.target)
    await q.message.answer("Введите ваш Telegram ID для выплаты. Получатель должен предварительно открыть соответствующий платёжный бот.")
    await q.answer()

@dp.callback_query(F.data == "history")
async def history(q: CallbackQuery):
    async with db() as c:
        cur = await c.execute("SELECT provider,amount,status,created FROM payments WHERE uid=? ORDER BY created DESC LIMIT 10", (q.from_user.id,))
        pays = await cur.fetchall()
        cur = await c.execute("SELECT provider,amount,status,created FROM withdrawals WHERE uid=? ORDER BY created DESC LIMIT 10", (q.from_user.id,))
        outs = await cur.fetchall()
    lines = ["🧾 История"]
    for p in pays: lines.append(f"Пополнение {p[1]} USDT · {p[0]} · {p[2]}")
    for p in outs: lines.append(f"Вывод {p[1]} USDT · {p[0]} · {p[2]}")
    await q.message.answer("\n".join(lines))
    await q.answer()

@dp.message(F.text == "📦 Мои сделки")
async def my_orders(m: Message):
    async with db() as c:
        cur = await c.execute("SELECT id,buy_price,sell_price,buyer,seller FROM phone_orders WHERE buyer=? OR seller=? ORDER BY id DESC LIMIT 20", (m.from_user.id,m.from_user.id))
        rows = await cur.fetchall()
    if not rows:
        return await send_screen(m.from_user.id, "У вас пока нет покупок или проданных номеров.")
    # Список сделок показываем одним экраном, чтобы старые экраны не накапливались.
    lines = ["📦 Ваши сделки"]
    buttons = []
    for oid,buy_price,sell_price,buyer,seller in rows:
        role = "Покупка" if m.from_user.id == buyer else "Продажа"
        lines.append(f"{role} №{oid} · продажа {sell_price} USDT · начисление продавцу {buy_price} USDT")
        async with db() as c:
            cur = await c.execute("SELECT status FROM phone_orders WHERE id=?", (oid,))
            status_row = await cur.fetchone()
        if status_row and status_row[0] == "pending":
            buttons.append([(f"💬 Связаться · №{oid}", f"pchat:{oid}")])
            if m.from_user.id == buyer:
                buttons.append([(f"✅ Подтвердить · №{oid}", f"deal:confirm:{oid}")])
            else:
                buttons.append([(f"🤝 Предложить завершить · №{oid}", f"deal:request:{oid}"), (f"⚠️ Спор · №{oid}", f"deal:dispute:{oid}")])
        else:
            lines[-1] += " · закрыта"
    await send_screen(m.from_user.id, "\n".join(lines), reply_markup=ikb(buttons) if buttons else None)

@dp.message(F.text == "📣 Мои объявления")
async def my_listings(m: Message):
    async with db() as c:
        cur = await c.execute("SELECT id,status,created FROM phone_numbers WHERE seller=? ORDER BY id DESC LIMIT 20", (m.from_user.id,))
        rows = await cur.fetchall()
    if not rows: return await send_screen(m.from_user.id, "Вы ещё не добавляли номера в очередь.")
    labels = {"available": "в очереди", "sold": "продан", "reserved": "зарезервирован"}
    await send_screen(m.from_user.id, "\n".join([f"Номер №{r[0]} · {labels.get(r[1], r[1])}" for r in rows]))

@dp.message(F.text == "📢 Новостной канал")
async def news_channel(m: Message):
    url = news_channel_url()
    if not url:
        return await send_screen(
            m.from_user.id,
            "📢 Новостной канал пока не настроен.\n"
            "Администратору нужно указать NEWS_CHANNEL и NEWS_CHANNEL_URL в .env, "
            "а затем добавить бота в канал с правом публикации."
        )
    await send_screen(
        m.from_user.id,
        "📢 <b>Новостной канал MAX MARKET</b>\n"
        "Здесь автоматически публикуются события: добавление новых номеров и создание покупок.",
        reply_markup=ikb([[ ("Открыть новостной канал", "news:open") ]])
    )

@dp.callback_query(F.data == "news:open")
async def open_news_channel(q: CallbackQuery):
    url = news_channel_url()
    if not url:
        return await q.answer("Канал ещё не настроен", show_alert=True)
    await q.message.answer("📢 Новостной канал MAX MARKET:", reply_markup=InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Перейти в канал", url=url)]]
    ))
    await q.answer()

# --------- Admin ---------
@dp.message(Command("admin"))
async def admin_panel(m: Message):
    if not is_admin(m.from_user.id): return
    await send_screen(m.from_user.id, "⚙️ Админ-панель", reply_markup=ikb([
        [("Цена скупки", "admin:buyprice"), ("Цена продажи", "admin:sellprice")],
        [("Мин. вывод", "admin:minwd"), ("Вкл/выкл рынок", "admin:market")],
        [("➕ Добавить баланс", "admin:addbalance")],
        [("📣 Реклама: продажа", "admin:demosale"), ("📣 Реклама: покупка", "admin:demobuy")],
        [("Жалобы", "admin:reports")],
        [("Статистика", "admin:stats")]
    ]))

@dp.callback_query(F.data.startswith("admin:"))
async def admin_action(q: CallbackQuery, state: FSMContext):
    if not is_admin(q.from_user.id): return await q.answer("Нет доступа", show_alert=True)
    action = q.data.split(":")[1]
    if action in ("buyprice", "sellprice", "fee", "minwd"):
        key_map = {"buyprice": "fixed_buy_price", "sellprice": "fixed_sell_price", "fee": "fee_per_sale", "minwd": "min_withdraw"}
        await state.update_data(admin_setting=key_map[action])
        await state.set_state(AdminSet.value)
        label = {"buyprice": "цену скупки", "sellprice": "цену продажи", "fee": "комиссию", "minwd": "минимальный вывод"}[action]
        await q.message.answer(f"Введите {label} в USDT:")
    elif action == "addbalance":
        await state.set_state(AdminSet.balance_username)
        await q.message.answer("Введите @username пользователя, которому нужно добавить баланс:")
    elif action in ("demosale", "demobuy"):
        await state.update_data(demo_post_type=action)
        await state.set_state(AdminDemoPost.price)
        label = "фиксированную цену продажи" if action == "demosale" else "фиксированную цену покупки"
        await q.message.answer(
            f"Введите {label} в USDT.\n"
            "Будет опубликована одна конкретная цена без диапазона и торга.\n\n"
            "Рекламная публикация будет оформлена в том же стиле, что и автоматические новости. "
            "Она не будет выдаваться за уже совершённую сделку.\n"
            "Для отмены отправьте /cancel."
        )
    elif action == "market":
        val = "0" if await setting("market_enabled","1") == "1" else "1"
        await set_setting("market_enabled",val)
        await q.message.answer("Размещение/покупка " + ("включены" if val=="1" else "отключены"))
    elif action == "reports":
        async with db() as c:
            cur = await c.execute("SELECT id,order_id,reporter,reason FROM reports WHERE status='open' ORDER BY id DESC LIMIT 20")
            rows = await cur.fetchall()
        if not rows: await q.message.answer("Открытых жалоб нет.")
        for rid,oid,reporter,reason in rows:
            await q.message.answer(f"Жалоба #{rid}, сделка #{oid}, автор {reporter}\n{reason}",
                reply_markup=ikb([[("Закрыть жалобу",f"reportclose:{rid}")]]))
    elif action == "stats":
        async with db() as c:
            users = (await (await c.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
            listings = (await (await c.execute("SELECT COUNT(*) FROM phone_numbers WHERE status='available'")).fetchone())[0]
            orders = (await (await c.execute("SELECT COUNT(*) FROM phone_orders")).fetchone())[0]
        await q.message.answer(f"Пользователей: {users}\nНомеров в очереди: {listings}\nПокупок: {orders}")
    await q.answer()

@dp.message(AdminDemoPost.price)
async def admin_demo_post_price(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        await state.clear()
        return
    try:
        amount = money((m.text or "").replace(",", "."))
        if amount <= 0 or amount > Decimal("1000000"):
            raise ValueError()
    except Exception:
        return await m.answer("Введите корректную сумму больше 0 и не более 1 000 000 USDT. Или /cancel.")

    data = await state.get_data()
    post_type = data.get("demo_post_type")
    if post_type == "demosale":
        post = (
            "📥 <b>Предложение по продаже</b>\n"
            "MAX MARKET · фиксированная цена.\n"
            f"💰 Цена: <b>{fmt(amount)} USDT</b>\n"
            f"🕒 {news_time()}"
        )
    elif post_type == "demobuy":
        post = (
            "📤 <b>Предложение по покупке</b>\n"
            "MAX MARKET · фиксированная цена.\n"
            f"💰 Цена: <b>{fmt(amount)} USDT</b>\n"
            f"🕒 {news_time()}"
        )
    else:
        await state.clear()
        return await m.answer("Не удалось определить тип публикации. Откройте админ-панель заново.")

    await state.clear()
    ok = await publish_news(post)
    if ok:
        await m.answer("✅ Рекламная публикация отправлена в новостной канал.")
    else:
        await m.answer("❌ Не удалось опубликовать пост. Проверьте, что бот добавлен в канал администратором с правом публикации.")

@dp.message(Command("cancel"), StateFilter(AdminDemoPost.price))
async def admin_demo_post_cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Создание рекламной публикации отменено.")

@dp.message(AdminSet.balance_username)
async def admin_balance_username(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        await state.clear()
        return
    username = (m.text or "").strip().lstrip("@").lower()
    if not re.fullmatch(r"[a-z0-9_]{5,32}", username):
        return await m.answer("Неверный username. Введите его в формате @username:")
    async with db() as c:
        cur = await c.execute("SELECT uid, username, balance FROM users WHERE lower(username)=?", (username,))
        row = await cur.fetchone()
    if not row:
        return await m.answer("Пользователь не найден. Он должен хотя бы один раз запустить бота (/start), чтобы бот сохранил его username. Введите другой @username или /cancel.")
    await state.update_data(balance_target_uid=row[0], balance_target_username=username)
    await state.set_state(AdminSet.balance_amount)
    await m.answer(f"Пользователь найден: @{username} (ID {row[0]}). Текущий баланс: {fmt(row[2])} USDT. Введите сумму для начисления:")

@dp.message(AdminSet.balance_amount)
async def admin_balance_amount(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id):
        await state.clear()
        return
    try:
        amount = money((m.text or "").replace(",", "."))
        if amount <= 0 or amount > Decimal("1000000"):
            raise ValueError()
    except Exception:
        return await m.answer("Введите положительную сумму в USDT, например 10 или 2.5:")
    data = await state.get_data()
    uid = int(data["balance_target_uid"])
    if not await change_balance(uid, amount):
        await state.clear()
        return await m.answer("Не удалось изменить баланс.")
    new_balance = await get_balance(uid)
    username = data["balance_target_username"]
    await state.clear()
    await m.answer(f"✅ Начислено {fmt(amount)} USDT пользователю @{username}. Новый баланс: {fmt(new_balance)} USDT.")
    try:
        await bot.send_message(uid, f"➕ Администратор начислил вам {fmt(amount)} USDT. Ваш баланс: {fmt(new_balance)} USDT.")
    except Exception:
        pass

@dp.message(Command("cancel"), StateFilter(AdminSet.balance_username, AdminSet.balance_amount))
async def admin_balance_cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Операция отменена.")

@dp.message(AdminSet.value)
async def admin_set_value(m: Message, state: FSMContext):
    if not is_admin(m.from_user.id): return
    data = await state.get_data()
    key = data.get("admin_setting")
    try:
        value = money(m.text.replace(",", "."))
        if value < 0 or value > Decimal("10000"): raise ValueError()
    except Exception:
        return await m.answer("Введите корректное положительное число.")
    await set_setting(key,fmt(value))
    await state.clear()
    await m.answer(f"Настройка обновлена: {key} = {fmt(value)} USDT")

@dp.callback_query(F.data.startswith("reportclose:"))
async def report_close(q: CallbackQuery):
    if not is_admin(q.from_user.id): return await q.answer("Нет доступа", show_alert=True)
    rid = int(q.data.split(":")[1])
    async with db() as c:
        await c.execute("UPDATE reports SET status='closed' WHERE id=?", (rid,))
        await c.commit()
    await q.message.edit_text("Жалоба закрыта.")
    await q.answer()

# --------- Contact filter ---------
CONTACT_PATTERNS = [
    r"(?i)@[\w\d_]{4,}", r"(?i)(https?://|www\.)\S+", r"(?i)t\.me/\S+",
    r"(?i)telegram\.me/\S+", r"(?i)@[a-z0-9_]{4,}",
    r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)",
    r"(?i)\b(?:телеграм|telegram|ватсап|whatsapp|номер телефона|пиши в лс|личку)\b"
]
def violates(text: str) -> bool:
    normalized = re.sub(r"[\u200b-\u200f\uFEFF]", "", text or "")
    compact = re.sub(r"\s+", "", normalized)
    return any(re.search(p, normalized) or re.search(p, compact) for p in CONTACT_PATTERNS)

async def main():
    await init_db()
    asyncio.create_task(payment_watcher())
    log.info("MAX MARKET bot started")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
