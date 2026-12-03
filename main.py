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
from aiogram.filters import Command, CommandStart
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
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
XROCKET_TOKEN = os.getenv("XROCKET_TOKEN", "").strip()
XROCKET_BASE = os.getenv("XROCKET_BASE", "https://pay.api.xrocket.exchange").rstrip("/")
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
            [KeyboardButton(text="📣 Мои объявления"), KeyboardButton(text="ℹ️ Помощь")]
        ], resize_keyboard=True
    )

def ikb(rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows
    ])

async def db():
    return await aiosqlite.connect(DB_PATH)

async def init_db():
    async with await db() as c:
        await c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users(
          uid INTEGER PRIMARY KEY, balance TEXT NOT NULL DEFAULT '0',
          crypto_uid INTEGER, xrocket_uid INTEGER, created TEXT NOT NULL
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
        """)
        defaults = {
            "fee_per_sale": "0.5",
            "min_withdraw": "1",
            "min_deposit": "1",
            "new_listing_notifications": "1",
            "market_enabled": "1",
        }
        for k, v in defaults.items():
            await c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        await c.commit()

async def setting(key, default="0"):
    async with await db() as c:
        cur = await c.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row[0] if row else default

async def set_setting(key, value):
    async with await db() as c:
        await c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        await c.commit()

async def ensure_user(uid):
    async with await db() as c:
        await c.execute("INSERT OR IGNORE INTO users(uid,created) VALUES(?,?)", (uid, now()))
        await c.commit()

async def get_balance(uid):
    await ensure_user(uid)
    async with await db() as c:
        cur = await c.execute("SELECT balance FROM users WHERE uid=?", (uid,))
        return money((await cur.fetchone())[0])

async def change_balance(uid, delta):
    # Вызывать только для уже проверенной операции. Для списания проверяем баланс в транзакции.
    async with await db() as c:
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
            "amount": fmt(amount), "currency": "USDT",
            "description": f"MAX MARKET deposit {pid[:8]}",
            "clientInvoiceId": pid
        })
        inv_id = str(result.get("invoiceId") or result.get("id") or "")
        url = result.get("payLink") or result.get("url") or result.get("invoiceUrl")
        if not inv_id or not url:
            raise RuntimeError(f"xRocket вернул неожиданный ответ: {result}")
    else:
        raise ValueError("Неизвестный платёжный сервис")
    async with await db() as c:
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
            async with await db() as c:
                cur = await c.execute("SELECT id,uid,provider,amount,provider_invoice FROM payments WHERE status='pending'")
                rows = await cur.fetchall()
            for pid, uid, provider, amount, invoice in rows:
                try:
                    paid = await (check_crypto_invoice(invoice) if provider == "cryptobot" else check_xrocket_invoice(invoice))
                    if paid:
                        async with await db() as c:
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

# --------- FSM ---------
class Sell(StatesGroup):
    title = State()
    description = State()
    price = State()
    secret = State()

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

# --------- UI handlers ---------
@dp.message(CommandStart())
async def start(m: Message):
    await ensure_user(m.from_user.id)
    await m.answer(
        "👋 Добро пожаловать в MAX MARKET!\n\n"
        "Площадка для размещения и покупки аккаунтов вашего сервиса. "
        "Оплата резервируется до подтверждения получения товара.",
        reply_markup=main_kb()
    )

@dp.message(F.text == "👤 Профиль")
async def profile(m: Message):
    await ensure_user(m.from_user.id)
    bal = await get_balance(m.from_user.id)
    kb = ikb([
        [("➕ Пополнить", "deposit"), ("💸 Вывести", "withdraw")],
        [("🧾 История операций", "history")]
    ])
    await m.answer(f"👤 Профиль\nID: <code>{m.from_user.id}</code>\nБаланс: <b>{fmt(bal)} USDT</b>",
                   reply_markup=kb, parse_mode="HTML")

@dp.message(F.text == "💰 Продать Макс")
async def sell_start(m: Message, state: FSMContext):
    if await setting("market_enabled", "1") != "1":
        return await m.answer("Размещение объявлений временно отключено.")
    await state.set_state(Sell.title)
    await m.answer("Напишите название объявления (без контактов и ссылок):")

@dp.message(Sell.title)
async def sell_title(m: Message, state: FSMContext):
    if not m.text or len(m.text) > 80 or violates(m.text):
        return await m.answer("Название слишком длинное или содержит запрещённые контакты. Попробуйте ещё раз.")
    await state.update_data(title=m.text.strip())
    await state.set_state(Sell.description)
    await m.answer("Кратко опишите товар. Не указывайте юзернеймы, телефоны и ссылки:")

@dp.message(Sell.description)
async def sell_description(m: Message, state: FSMContext):
    if not m.text or len(m.text) > 500 or violates(m.text):
        return await m.answer("Описание содержит контакты/ссылки или слишком длинное. Попробуйте ещё раз.")
    await state.update_data(description=m.text.strip())
    await state.set_state(Sell.price)
    await m.answer("Укажите цену в USDT (например 12.5):")

@dp.message(Sell.price)
async def sell_price(m: Message, state: FSMContext):
    try:
        amount = money(m.text.replace(",", "."))
        if amount <= 0 or amount > Decimal("100000"):
            raise ValueError()
    except Exception:
        return await m.answer("Введите корректную сумму, например 12.5")
    await state.update_data(price=fmt(amount))
    await state.set_state(Sell.secret)
    await m.answer(
        "Теперь отправьте данные товара для защищённой передачи покупателю.\n"
        "Не отправляйте пароли от почты/банка, коды 2FA или одноразовые коды входа. "
        "Размещайте только товары, передачу которых вы вправе осуществлять."
    )

@dp.message(Sell.secret)
async def sell_secret(m: Message, state: FSMContext):
    secret = (m.text or "").strip()
    if not secret or len(secret) > 4000:
        return await m.answer("Данные товара должны быть текстом до 4000 символов.")
    data = await state.get_data()
    async with await db() as c:
        cur = await c.execute(
            "INSERT INTO listings(seller,title,description,price,secret_enc,status,created) VALUES(?,?,?,?,?,'pending',?)",
            (m.from_user.id, data["title"], data["description"], data["price"], encrypt_secret(secret), now())
        )
        lid = cur.lastrowid
        await c.commit()
    await state.clear()
    await m.answer(f"✅ Объявление №{lid} отправлено на проверку модератору.")
    for aid in ADMIN_IDS:
        try:
            await bot.send_message(aid, f"Новое объявление №{lid}\nЦена: {data['price']} USDT\nНазвание: {data['title']}",
                reply_markup=ikb([[("Одобрить", f"approve:{lid}"), ("Отклонить", f"reject:{lid}")]]))
        except Exception:
            pass

@dp.callback_query(F.data.startswith("approve:"))
async def approve_listing(q: CallbackQuery):
    if not is_admin(q.from_user.id): return await q.answer("Нет доступа", show_alert=True)
    lid = int(q.data.split(":")[1])
    async with await db() as c:
        await c.execute("UPDATE listings SET status='active' WHERE id=? AND status='pending'", (lid,))
        cur = await c.execute("SELECT seller,title,price FROM listings WHERE id=?", (lid,))
        row = await cur.fetchone()
        await c.commit()
    if not row: return await q.answer("Объявление не найдено")
    seller,title,price = row
    await bot.send_message(seller, f"✅ Объявление №{lid} одобрено и опубликовано.")
    if await setting("new_listing_notifications", "1") == "1":
        async with await db() as c:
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
    async with await db() as c:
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
    async with await db() as c:
        cur = await c.execute("SELECT id,title,description,price FROM listings WHERE status='active' ORDER BY id DESC LIMIT 15")
        rows = await cur.fetchall()
    if not rows:
        return await m.answer("Пока нет доступных объявлений.")
    for lid,title,desc,price in rows:
        await m.answer(
            f"📦 <b>{title}</b>\n{desc}\nЦена: <b>{price} USDT</b>",
            parse_mode="HTML",
            reply_markup=ikb([[("Купить", f"buy:{lid}")]])
        )

@dp.callback_query(F.data.startswith("buy:"))
async def buy_listing(q: CallbackQuery):
    lid = int(q.data.split(":")[1])
    async with await db() as c:
        await c.execute("BEGIN IMMEDIATE")
        cur = await c.execute("SELECT seller,price,status,title FROM listings WHERE id=?", (lid,))
        row = await cur.fetchone()
        if not row or row[2] != "active":
            await c.rollback()
            return await q.answer("Объявление уже недоступно", show_alert=True)
        seller, price_s, _, title = row
        if seller == q.from_user.id:
            await c.rollback()
            return await q.answer("Нельзя купить собственное объявление", show_alert=True)
        price = money(price_s)
        fee = money(await setting("fee_per_sale", "0.5"))
        buyer_balance = await get_balance(q.from_user.id)
        if buyer_balance < price:
            await c.rollback()
            return await q.answer("Недостаточно средств. Пополните баланс.", show_alert=True)
        cur = await c.execute("SELECT balance FROM users WHERE uid=?", (q.from_user.id,))
        bal = money((await cur.fetchone())[0])
        await c.execute("UPDATE users SET balance=? WHERE uid=?", (fmt(bal-price), q.from_user.id))
        cur = await c.execute(
            "INSERT INTO orders(listing_id,buyer,seller,price,fee,status,created) VALUES(?,?,?,?,?,'paid',?)",
            (lid,q.from_user.id,seller,fmt(price),fmt(fee),now())
        )
        oid = cur.lastrowid
        await c.execute("UPDATE listings SET status='reserved' WHERE id=?", (lid,))
        await c.commit()
    await q.message.answer(f"✅ Сделка №{oid} создана. Средства {fmt(price)} USDT зарезервированы.\nПродавец должен передать товар.")
    await bot.send_message(seller, f"🛒 Ваш товар куплен. Сделка №{oid}. Подготовьте передачу товара.",
        reply_markup=ikb([[("Передать товар", f"deliver:{oid}")]]))
    await bot.send_message(q.from_user.id, f"Сделка №{oid}: ожидаем передачу товара.",
        reply_markup=order_kb(oid))
    await q.answer("Сделка создана")

def order_kb(oid):
    return ikb([
        [("💬 Написать продавцу", f"chat:{oid}")],
        [("✅ Подтвердить получение", f"confirm:{oid}"), ("⚠️ Спор", f"report:{oid}")]
    ])

@dp.callback_query(F.data.startswith("deliver:"))
async def deliver_start(q: CallbackQuery, state: FSMContext):
    oid = int(q.data.split(":")[1])
    async with await db() as c:
        cur = await c.execute("SELECT seller,status FROM orders WHERE id=?", (oid,))
        row = await cur.fetchone()
    if not row or row[0] != q.from_user.id or row[1] != "paid":
        return await q.answer("Недоступно", show_alert=True)
    await state.update_data(deliver_order=oid)
    await state.set_state(Chat.message)  # delivery prompt uses same FSM state
    await q.message.answer("Отправьте текст передачи товара. Не отправляйте одноразовые коды или данные доступа к сторонним аккаунтам.")
    await q.answer()

@dp.callback_query(F.data.startswith("confirm:"))
async def confirm_order(q: CallbackQuery):
    oid = int(q.data.split(":")[1])
    async with await db() as c:
        await c.execute("BEGIN IMMEDIATE")
        cur = await c.execute("SELECT buyer,seller,price,fee,status,listing_id FROM orders WHERE id=?", (oid,))
        row = await cur.fetchone()
        if not row or row[0] != q.from_user.id or row[4] != "delivered":
            await c.rollback()
            return await q.answer("Сначала продавец должен отметить передачу товара", show_alert=True)
        buyer,seller,price_s,fee_s,status,lid = row
        payout = max(Decimal("0"), money(price_s)-money(fee_s))
        cur = await c.execute("SELECT balance FROM users WHERE uid=?", (seller,))
        srow = await cur.fetchone()
        await c.execute("UPDATE users SET balance=? WHERE uid=?", (fmt(money(srow[0])+payout), seller))
        await c.execute("UPDATE orders SET status='completed' WHERE id=?", (oid,))
        await c.execute("UPDATE listings SET status='sold' WHERE id=?", (lid,))
        await c.commit()
    await q.message.answer("✅ Сделка завершена. Средства зачислены продавцу.")
    await bot.send_message(seller, f"✅ Сделка №{oid} завершена. Вам начислено {fmt(payout)} USDT (комиссия {fee_s} USDT).")
    await q.answer("Готово")

@dp.callback_query(F.data.startswith("chat:"))
async def chat_start(q: CallbackQuery, state: FSMContext):
    oid = int(q.data.split(":")[1])
    async with await db() as c:
        cur = await c.execute("SELECT buyer,seller,status FROM orders WHERE id=?", (oid,))
        row = await cur.fetchone()
    if not row or q.from_user.id not in (row[0],row[1]) or row[2] in ("completed","cancelled"):
        return await q.answer("Чат недоступен", show_alert=True)
    other = row[1] if q.from_user.id == row[0] else row[0]
    await state.update_data(chat_order=oid, chat_other=other)
    await state.set_state(Chat.message)
    await q.message.answer("Напишите сообщение собеседнику. Контакты, юзернеймы и ссылки запрещены.")
    await q.answer()

@dp.message(Chat.message)
async def chat_message(m: Message, state: FSMContext):
    data = await state.get_data()
    if "deliver_order" in data:
        oid = data["deliver_order"]
        body = (m.text or "").strip()
        if not body or len(body) > 4000:
            return await m.answer("Нужен текст до 4000 символов.")
        async with await db() as c:
            cur = await c.execute("SELECT buyer,seller,status,listing_id FROM orders WHERE id=?", (oid,))
            row = await cur.fetchone()
            if not row or row[1] != m.from_user.id or row[2] != "paid":
                await state.clear(); return await m.answer("Сделка недоступна.")
            await c.execute("INSERT INTO chats(order_id,sender,body,created) VALUES(?,?,?,?)", (oid,m.from_user.id,"[ПЕРЕДАЧА] "+body,now()))
            await c.execute("UPDATE orders SET status='delivered',delivered_at=? WHERE id=?", (now(),oid))
            await c.commit()
        await state.clear()
        await bot.send_message(row[0], f"📦 Продавец отметил передачу товара по сделке №{oid}.\nДанные товара:\n\n{body}",
            reply_markup=ikb([[("Подтвердить получение",f"confirm:{oid}")],[("Открыть чат",f"chat:{oid}"),("Открыть спор",f"report:{oid}")]]))
        return await m.answer("Передача отправлена покупателю.")
    oid = data.get("chat_order")
    other = data.get("chat_other")
    if not oid or not other:
        await state.clear()
        return await m.answer("Сессия чата завершена.")
    body = (m.text or "").strip()
    if not body or len(body) > 1500:
        return await m.answer("Сообщение должно быть до 1500 символов.")
    if violates(body):
        return await m.answer("⛔ Сообщение заблокировано: обнаружены контактные данные, username или ссылка. Общайтесь внутри бота.")
    async with await db() as c:
        await c.execute("INSERT INTO chats(order_id,sender,body,created) VALUES(?,?,?,?)", (oid,m.from_user.id,body,now()))
        await c.commit()
    try:
        await bot.send_message(other, f"💬 Анонимное сообщение по сделке №{oid}:\n\n{body}",
            reply_markup=ikb([[("Ответить",f"chat:{oid}")]]))
        await m.answer("Сообщение отправлено анонимно.")
    except Exception:
        await m.answer("Не удалось доставить сообщение. Собеседник должен открыть бота.")
    await state.clear()

@dp.callback_query(F.data.startswith("report:"))
async def report_start(q: CallbackQuery, state: FSMContext):
    oid = int(q.data.split(":")[1])
    async with await db() as c:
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
        async with await db() as c:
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
    async with await db() as c:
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
        async with await db() as c:
            await c.execute("UPDATE withdrawals SET status='paid',provider_ref=? WHERE id=?", (ref,wid))
            await c.commit()
        await m.answer(f"✅ Выплата отправлена: {fmt(amount)} USDT.\nID операции: {ref or wid}")
    except Exception as e:
        # При неопределённом сетевом результате не возвращаем баланс автоматически:
        # это предотвращает двойную выплату при таймауте после успешного API-запроса.
        log.exception("withdraw failed")
        async with await db() as c:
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
    async with await db() as c:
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
    async with await db() as c:
        cur = await c.execute("SELECT id,price,status FROM orders WHERE buyer=? OR seller=? ORDER BY id DESC LIMIT 20", (m.from_user.id,m.from_user.id))
        rows = await cur.fetchall()
    if not rows: return await m.answer("У вас пока нет сделок.")
    for oid,price,status in rows:
        await m.answer(f"Сделка №{oid} · {price} USDT · {status}",
            reply_markup=ikb([[("Чат",f"chat:{oid}"),("Спор",f"report:{oid}")]]))

@dp.message(F.text == "📣 Мои объявления")
async def my_listings(m: Message):
    async with await db() as c:
        cur = await c.execute("SELECT id,title,price,status FROM listings WHERE seller=? ORDER BY id DESC LIMIT 20", (m.from_user.id,))
        rows = await cur.fetchall()
    if not rows: return await m.answer("Объявлений пока нет.")
    await m.answer("\n".join([f"№{r[0]} · {r[1]} · {r[2]} USDT · {r[3]}" for r in rows]))

@dp.message(F.text == "ℹ️ Помощь")
async def help_cmd(m: Message):
    await m.answer("MAX MARKET — сделки, баланс, объявления и поддержка.\n"
                    "Покупайте только товары, передачу которых продавец вправе осуществлять. "
                    "Не отправляйте пароли, коды 2FA и одноразовые коды входа.")

# --------- Admin ---------
@dp.message(Command("admin"))
async def admin_panel(m: Message):
    if not is_admin(m.from_user.id): return
    await m.answer("⚙️ Админ-панель", reply_markup=ikb([
        [("Комиссия", "admin:fee"), ("Мин. вывод", "admin:minwd")],
        [("Вкл/выкл рынок", "admin:market"), ("Жалобы", "admin:reports")],
        [("Статистика", "admin:stats")]
    ]))

@dp.callback_query(F.data.startswith("admin:"))
async def admin_action(q: CallbackQuery, state: FSMContext):
    if not is_admin(q.from_user.id): return await q.answer("Нет доступа", show_alert=True)
    action = q.data.split(":")[1]
    if action in ("fee","minwd"):
        await state.update_data(admin_setting="fee_per_sale" if action=="fee" else "min_withdraw")
        await state.set_state(AdminSet.value)
        await q.message.answer("Введите новое значение в USDT:")
    elif action == "market":
        val = "0" if await setting("market_enabled","1") == "1" else "1"
        await set_setting("market_enabled",val)
        await q.message.answer("Размещение/покупка " + ("включены" if val=="1" else "отключены"))
    elif action == "reports":
        async with await db() as c:
            cur = await c.execute("SELECT id,order_id,reporter,reason FROM reports WHERE status='open' ORDER BY id DESC LIMIT 20")
            rows = await cur.fetchall()
        if not rows: await q.message.answer("Открытых жалоб нет.")
        for rid,oid,reporter,reason in rows:
            await q.message.answer(f"Жалоба #{rid}, сделка #{oid}, автор {reporter}\n{reason}",
                reply_markup=ikb([[("Закрыть жалобу",f"reportclose:{rid}")]]))
    elif action == "stats":
        async with await db() as c:
            users = (await (await c.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
            listings = (await (await c.execute("SELECT COUNT(*) FROM listings")).fetchone())[0]
            orders = (await (await c.execute("SELECT COUNT(*) FROM orders")).fetchone())[0]
        await q.message.answer(f"Пользователей: {users}\nОбъявлений: {listings}\nСделок: {orders}")
    await q.answer()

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
    async with await db() as c:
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
