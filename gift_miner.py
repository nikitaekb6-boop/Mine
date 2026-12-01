#!/usr/bin/env python3
"""
Gift Miner — single-file prototype.
Runs with Python 3.10+ and standard library only.
For production, add Telegram initData verification, PostgreSQL, payment verification,
admin authentication, rate limiting, and transactional gift delivery.
"""
import json
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

DB_PATH = os.environ.get("DB_PATH", "gift_miner.sqlite3")
HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", "8000"))
MAX_OFFLINE_SECONDS = 12 * 60 * 60
START_POWER = 10.0

HTML = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#09090f">
<title>Gift Miner</title>
<style>
:root{font-family:Inter,system-ui,-apple-system,sans-serif;color:#f4f1fb;background:#09090f}
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 50% 0%,#261a36 0%,#0d0b14 48%,#09090f 100%)}
button{font:inherit;cursor:pointer}.app{max-width:480px;min-height:100vh;margin:auto;padding:20px 17px 100px}
header{display:flex;align-items:center;gap:11px;border-bottom:1px solid #30263b;padding:0 0 17px}
.logo{height:40px;width:40px;border-radius:13px;background:linear-gradient(135deg,#c28cff,#7141a5);display:grid;place-items:center;font-size:22px}
.brand b{font-size:13px;letter-spacing:2px}.brand small{display:block;color:#8f829c;font-size:9px;letter-spacing:2px;margin-top:3px}
.level{margin-left:auto;border:1px solid #604675;border-radius:20px;padding:7px 12px;color:#d9baff;font-size:10px;font-weight:800}
main{text-align:center;padding-top:27px}.eyebrow{font-size:10px;letter-spacing:2px;color:#a295ad;font-weight:700}
.balance{font-size:43px;font-weight:850;letter-spacing:-2px;margin-top:6px}.balance span{font-size:15px;color:#d1a4ff;letter-spacing:0}
.currency{font-size:10px;letter-spacing:2px;color:#a995bd;margin-top:3px}
.rig{height:235px;margin-top:27px;border:1px solid #463153;border-radius:23px;background:linear-gradient(145deg,#21172d,#100e18 68%,#1a1224);display:flex;flex-direction:column;align-items:center;justify-content:center;position:relative;overflow:hidden}
.glow{position:absolute;width:190px;height:190px;background:#a24be0;filter:blur(75px);opacity:.22}
.gpu{font-size:76px;position:relative;filter:drop-shadow(0 0 18px #a45de2)}
.rigname{font-size:12px;letter-spacing:2px;font-weight:800;position:relative;margin-top:12px}
.status{font-size:9px;color:#a99bb2;letter-spacing:1px;margin-top:8px;position:relative}
.dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:#70e3a4;margin-right:5px;box-shadow:0 0 8px #70e3a4}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:11px;margin-top:15px}
.stat{text-align:left;padding:14px;border:1px solid #33283e;border-radius:15px;background:#15111d}
.stat label{font-size:9px;letter-spacing:1px;color:#95899f}.stat strong{display:block;font-size:19px;margin-top:8px}.stat small{font-size:10px;color:#9d91aa}
.collect{width:100%;margin-top:17px;padding:17px;border:0;border-radius:15px;background:linear-gradient(100deg,#a46bdc,#7143a9);color:white;font-weight:850;letter-spacing:1px;box-shadow:0 8px 28px #6d3c9b45}
.collect:disabled{opacity:.4;cursor:not-allowed}.note{font-size:10px;color:#81758b;margin-top:12px;min-height:15px}
nav{position:fixed;bottom:0;left:50%;transform:translateX(-50%);width:min(480px,100%);display:flex;justify-content:space-around;padding:12px 4px calc(12px + env(safe-area-inset-bottom));background:#100e17ed;border-top:1px solid #30263a;backdrop-filter:blur(16px)}
nav button{background:none;border:0;color:#877c91;display:flex;flex-direction:column;align-items:center;gap:5px;font-size:9px;min-width:55px}
nav button.active{color:#d4aaff}.panel{padding:85px 15px;text-align:center}.panel h2{font-size:22px}.panel p{font-size:13px;line-height:1.6;color:#95899f}
@media(max-width:360px){.balance{font-size:36px}.rig{height:210px}}
</style>
</head>
<body>
<div class="app">
<header><div class="logo">⛏</div><div class="brand"><b>GIFT MINER</b><small>MINING NETWORK</small></div><div class="level">LVL 1</div></header>
<main id="main">
<div class="eyebrow">ВАШ БАЛАНС</div>
<div class="balance" id="balance">0 <span>MC</span></div>
<div class="currency">◈ MINER COINS</div>
<div class="rig"><div class="glow"></div><div class="gpu">▦</div><div class="rigname">BASIC MINING RIG</div><div class="status"><i class="dot"></i>СИСТЕМА РАБОТАЕТ</div></div>
<div class="stats">
<div class="stat"><label>МОЩНОСТЬ</label><strong id="power">10 <small>MC/час</small></strong></div>
<div class="stat"><label>НАКОПЛЕНО</label><strong id="pending">0.0 <small>MC</small></strong></div>
</div>
<button class="collect" id="collect" onclick="collectCoins()">⚡ СОБРАТЬ МОНЕТЫ</button>
<div class="note" id="note">Офлайн-добыча ограничена 12 часами</div>
</main>
<nav>
<button class="active" onclick="showTab('farm',this)">⛏<span>Ферма</span></button>
<button onclick="showTab('shop',this)">▣<span>Магазин</span></button>
<button onclick="showTab('gifts',this)">🎁<span>Подарки</span></button>
<button onclick="showTab('rating',this)">🏆<span>Рейтинг</span></button>
<button onclick="showTab('profile',this)">♙<span>Профиль</span></button>
</nav>
</div>
<script>
const main = document.getElementById('main');
let currentTab = 'farm';
async function refresh(){
  try{
    const r=await fetch('/api/state'); if(!r.ok) throw new Error();
    const s=await r.json();
    document.getElementById('balance').innerHTML=Number(s.coins).toLocaleString('ru-RU',{maximumFractionDigits:2})+' <span>MC</span>';
    document.getElementById('power').innerHTML=Number(s.power_per_hour).toLocaleString('ru-RU')+' <small>MC/час</small>';
    document.getElementById('pending').innerHTML=Number(s.pending_coins).toLocaleString('ru-RU',{maximumFractionDigits:1})+' <small>MC</small>';
    document.getElementById('collect').disabled=s.pending_coins < 0.01;
  }catch(e){document.getElementById('note').textContent='Нет соединения с сервером';}
}
async function collectCoins(){
  const b=document.getElementById('collect'); b.disabled=true; b.textContent='СБОР...';
  try{
    const r=await fetch('/api/collect',{method:'POST'}); const d=await r.json();
    if(!r.ok) throw new Error(d.error||'Ошибка');
    document.getElementById('note').textContent='Собрано '+Number(d.collected).toLocaleString('ru-RU')+' MC';
    await refresh();
  }catch(e){document.getElementById('note').textContent=e.message;}
  finally{b.textContent='⚡ СОБРАТЬ МОНЕТЫ'; await refresh();}
}
function showTab(tab,button){
  currentTab=tab; document.querySelectorAll('nav button').forEach(x=>x.classList.remove('active')); button.classList.add('active');
  if(tab==='farm'){
    location.reload(); return;
  }
  const names={shop:'Магазин оборудования',gifts:'Telegram-подарки',rating:'Рейтинг игроков',profile:'Профиль игрока'};
  const descriptions={
    shop:'Здесь появятся видеокарты, серверы, уровни оборудования и ускорения за Telegram Stars.',
    gifts:'Здесь будет каталог обычных и редких подарков. Реальный обмен подключается после настройки безопасной выдачи подарков ботом.',
    rating:'Здесь появится рейтинг игроков по мощности фермы и достижениям.',
    profile:'Здесь будут статистика, достижения, реферальная ссылка и история операций.'
  };
  main.innerHTML='<div class="panel"><div style="font-size:38px">✦</div><h2>'+names[tab]+'</h2><p>'+descriptions[tab]+'</p><p style="color:#b88ce5">Раздел будет реализован следующим этапом.</p></div>';
}
refresh(); setInterval(refresh,15000);
</script>
</body>
</html>"""

def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with connect() as db:
        db.execute("""
        CREATE TABLE IF NOT EXISTS game_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            coins REAL NOT NULL DEFAULT 0,
            power REAL NOT NULL DEFAULT 10,
            last_collect REAL NOT NULL
        )
        """)
        db.execute(
            "INSERT OR IGNORE INTO game_state(id, coins, power, last_collect) VALUES(1, 0, ?, ?)",
            (START_POWER, time.time())
        )

def get_state():
    with connect() as db:
        row = db.execute("SELECT * FROM game_state WHERE id=1").fetchone()
    now = time.time()
    elapsed = min(max(now - row["last_collect"], 0), MAX_OFFLINE_SECONDS)
    pending = elapsed / 3600 * row["power"]
    return {
        "coins": row["coins"],
        "power_per_hour": row["power"],
        "pending_coins": round(pending, 4),
        "max_offline_hours": 12
    }

def collect():
    now = time.time()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM game_state WHERE id=1").fetchone()
        elapsed = min(max(now - row["last_collect"], 0), MAX_OFFLINE_SECONDS)
        amount = round(elapsed / 3600 * row["power"], 4)
        new_balance = row["coins"] + amount
        db.execute(
            "UPDATE game_state SET coins=?, last_collect=? WHERE id=1",
            (new_balance, now)
        )
        db.commit()
    return {"collected": amount, "balance": new_balance, "elapsed_seconds": int(elapsed)}

class Handler(BaseHTTPRequestHandler):
    def send_body(self, status, body, content_type="application/json; charset=utf-8"):
        raw = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            self.send_body(200, HTML, "text/html; charset=utf-8")
        elif path == "/api/state":
            self.send_body(200, json.dumps(get_state(), ensure_ascii=False))
        elif path == "/api/health":
            self.send_body(200, json.dumps({"status": "ok", "app": "Gift Miner"}))
        else:
            self.send_body(404, json.dumps({"error": "Not found"}))

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/collect":
            self.send_body(200, json.dumps(collect(), ensure_ascii=False))
        else:
            self.send_body(404, json.dumps({"error": "Not found"}))

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))

if __name__ == "__main__":
    init_db()
    print(f"Gift Miner running on http://{HOST}:{PORT}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
