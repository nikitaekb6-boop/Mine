#!/usr/bin/env python3
"""Gift Miner multi-user Telegram Mini App. Python 3.10+, standard library only."""
import hashlib, hmac, json, os, sqlite3, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BOT_TOKEN=os.environ.get("BOT_TOKEN","9216791739:AAF-YVwC07ymWDAE41hAMwnrmnwEf1QTcpc").strip()
ADMIN_ID=int(os.environ.get("ADMIN_ID","9216791739") or 0)
DB_PATH=os.environ.get("DB_PATH","gift_miner.sqlite3")
PORT=int(os.environ.get("PORT","8000"))
UPGRADES=[(1,"Basic Mining Rig",10,0),(2,"Advanced GPU",35,500),(3,"Pro GPU",100,2500),(4,"Ultra Server",300,12000),(5,"Quantum Farm",900,60000)]

def connect():
    c=sqlite3.connect(DB_PATH,timeout=20); c.row_factory=sqlite3.Row; return c

def init_db():
    with connect() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(tg_id INTEGER PRIMARY KEY,username TEXT DEFAULT '',first_name TEXT DEFAULT '',coins REAL NOT NULL DEFAULT 0,level INTEGER NOT NULL DEFAULT 1,power REAL NOT NULL DEFAULT 10,last_collect REAL NOT NULL,created REAL NOT NULL,blocked INTEGER NOT NULL DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY AUTOINCREMENT,tg_id INTEGER NOT NULL,amount REAL NOT NULL,kind TEXT NOT NULL,note TEXT NOT NULL,created REAL NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL)""")
        for k,v in {"start_coins":"0","max_offline_hours":"12","upgrade_cost_multiplier":"1","collect_enabled":"1"}.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",(k,v))

def setting(k,d):
    with connect() as c: r=c.execute("SELECT value FROM settings WHERE key=?",(k,)).fetchone()
    return r["value"] if r else d

def auth(raw):
    if not BOT_TOKEN: raise ValueError("Добавьте BOT_TOKEN в Railway Variables.")
    if not raw: raise ValueError("Откройте приложение через кнопку бота в Telegram.")
    data={k:v[0] for k,v in parse_qs(raw,keep_blank_values=True).items()}
    got=data.pop("hash",""); stamp=int(data.get("auth_date","0"))
    if not got or abs(time.time()-stamp)>86400: raise ValueError("Сессия устарела. Перезапустите Mini App.")
    check="\\n".join(f"{k}={v}" for k,v in sorted(data.items()))
    secret=hmac.new(b"WebAppData",BOT_TOKEN.encode(),hashlib.sha256).digest()
    want=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want,got): raise ValueError("Ошибка авторизации Telegram.")
    u=json.loads(data.get("user","{}")); uid=int(u["id"]); now=time.time()
    with connect() as c:
        c.execute("""INSERT OR IGNORE INTO users(tg_id,username,first_name,coins,level,power,last_collect,created) VALUES(?,?,?,?,1,10,?,?)""",
                  (uid,u.get("username",""),u.get("first_name",""),float(setting("start_coins","0")),now,now))
        c.execute("UPDATE users SET username=?,first_name=? WHERE tg_id=?",(u.get("username",""),u.get("first_name",""),uid))
        row=c.execute("SELECT blocked FROM users WHERE tg_id=?",(uid,)).fetchone()
    if row["blocked"]: raise PermissionError("Аккаунт заблокирован администрацией.")
    return uid

def state(uid):
    with connect() as c: r=c.execute("SELECT * FROM users WHERE tg_id=?",(uid,)).fetchone()
    cap=min(24,max(1,int(float(setting("max_offline_hours","12")))))
    elapsed=min(max(time.time()-r["last_collect"],0),cap*3600)
    nxt=next((x for x in UPGRADES if x[0]==r["level"]+1),None)
    upgrade={"level":nxt[0],"name":nxt[1],"power":nxt[2],"cost":round(nxt[3]*float(setting("upgrade_cost_multiplier","1")))} if nxt else None
    return {"tg_id":uid,"username":r["username"],"first_name":r["first_name"],"coins":round(r["coins"],4),"level":r["level"],"power_per_hour":r["power"],"pending_coins":round(elapsed/3600*r["power"],4),"max_offline_hours":cap,"next_upgrade":upgrade,"is_admin":uid==ADMIN_ID}

def collect(uid):
    if setting("collect_enabled","1")!="1": raise ValueError("Сбор временно отключён.")
    now=time.time(); cap=min(24,max(1,int(float(setting("max_offline_hours","12")))))
    with connect() as c:
        c.execute("BEGIN IMMEDIATE"); r=c.execute("SELECT * FROM users WHERE tg_id=?",(uid,)).fetchone()
        elapsed=min(max(now-r["last_collect"],0),cap*3600); amount=round(elapsed/3600*r["power"],4)
        c.execute("UPDATE users SET coins=coins+?,last_collect=? WHERE tg_id=?",(amount,now,uid))
        c.execute("INSERT INTO ledger(tg_id,amount,kind,note,created) VALUES(?,?,?,?,?)",(uid,amount,"collect","Ручной сбор",now))
        balance=c.execute("SELECT coins FROM users WHERE tg_id=?",(uid,)).fetchone()["coins"]
    return {"collected":amount,"balance":round(balance,4)}

def upgrade(uid):
    with connect() as c:
        c.execute("BEGIN IMMEDIATE"); r=c.execute("SELECT * FROM users WHERE tg_id=?",(uid,)).fetchone()
        nxt=next((x for x in UPGRADES if x[0]==r["level"]+1),None)
        if not nxt: raise ValueError("Максимальный уровень достигнут.")
        cost=round(nxt[3]*float(setting("upgrade_cost_multiplier","1")))
        if r["coins"]<cost: raise ValueError(f"Недостаточно MC. Нужно {cost} MC.")
        c.execute("UPDATE users SET coins=coins-?,level=?,power=? WHERE tg_id=?",(cost,nxt[0],nxt[2],uid))
        c.execute("INSERT INTO ledger(tg_id,amount,kind,note,created) VALUES(?,?,?,?,?)",(uid,-cost,"upgrade","Улучшение: "+nxt[1],time.time()))
    return {"ok":True}

def admin_check(uid):
    if not ADMIN_ID or uid!=ADMIN_ID: raise PermissionError("Нет доступа к админ-панели.")

def admin_data(uid):
    admin_check(uid)
    with connect() as c:
        total=c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        coins=c.execute("SELECT COALESCE(SUM(coins),0) n FROM users").fetchone()["n"]
        rows=c.execute("SELECT tg_id,username,first_name,coins,level,power,blocked FROM users ORDER BY created DESC LIMIT 100").fetchall()
    keys=["start_coins","max_offline_hours","upgrade_cost_multiplier","collect_enabled"]
    return {"total_users":total,"total_coins":round(coins,2),"users":[dict(x) for x in rows],"settings":{k:setting(k,"") for k in keys}}

def admin_action(uid,b):
    admin_check(uid)
    with connect() as c:
        if b.get("action")=="adjust":
            target=int(b["tg_id"]); amount=float(b["amount"]); c.execute("BEGIN IMMEDIATE")
            r=c.execute("SELECT coins FROM users WHERE tg_id=?",(target,)).fetchone()
            if not r: raise ValueError("Игрок не найден")
            if r["coins"]+amount<0: raise ValueError("Баланс не может быть отрицательным")
            c.execute("UPDATE users SET coins=coins+? WHERE tg_id=?",(amount,target))
            c.execute("INSERT INTO ledger(tg_id,amount,kind,note,created) VALUES(?,?,?,?,?)",(target,amount,"admin","Изменение администратором",time.time()))
        elif b.get("action")=="block":
            c.execute("UPDATE users SET blocked=? WHERE tg_id=?",(int(bool(b["blocked"])),int(b["tg_id"])))
        elif b.get("action")=="settings":
            for k,v in b.get("settings",{}).items():
                if k in {"start_coins","max_offline_hours","upgrade_cost_multiplier","collect_enabled"}:
                    c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,str(v)))
        else: raise ValueError("Неизвестное действие")
    return {"ok":True}

HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><script src="https://telegram.org/js/telegram-web-app.js"></script><title>Gift Miner</title>
<style>
:root{font-family:Inter,system-ui,sans-serif;color:#f4f1fb;background:#09090f}*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 50% 0%,#261a36,#09090f 70%);min-height:100vh}.app{max-width:500px;margin:auto;padding:20px 17px 95px}header{display:flex;align-items:center;gap:12px;border-bottom:1px solid #30263b;padding-bottom:17px}.logo{background:linear-gradient(135deg,#c28cff,#7141a5);padding:12px;border-radius:13px;font-size:22px}.brand b{letter-spacing:2px}.brand small{display:block;color:#95899f;font-size:10px;letter-spacing:2px}.level{margin-left:auto;border:1px solid #604675;border-radius:20px;padding:8px 12px;color:#d9baff}main{text-align:center;padding-top:25px}.eyebrow{font-size:11px;letter-spacing:2px;color:#a295ad}.balance{font-size:43px;font-weight:850;margin:6px}.balance span{font-size:15px;color:#d1a4ff}.currency{font-size:10px;letter-spacing:2px;color:#a995bd}.rig{height:220px;margin-top:25px;border:1px solid #463153;border-radius:23px;background:linear-gradient(145deg,#21172d,#100e18,#1a1224);display:flex;flex-direction:column;align-items:center;justify-content:center}.gpu{font-size:70px}.rigname{font-size:12px;letter-spacing:2px;font-weight:800;margin-top:12px}.status{font-size:10px;color:#a99bb2;margin-top:8px}.stats{display:grid;grid-template-columns:1fr 1fr;gap:11px;margin-top:15px}.stat{text-align:left;padding:14px;border:1px solid #33283e;border-radius:15px;background:#15111d}.stat label{font-size:10px;color:#95899f}.stat strong{display:block;font-size:19px;margin-top:8px}.stat small{font-size:10px;color:#9d91aa}button{font:inherit;cursor:pointer}.primary,.secondary{width:100%;margin-top:14px;padding:15px;border:0;border-radius:14px;background:linear-gradient(100deg,#a46bdc,#7143a9);color:white;font-weight:800}.secondary{background:#21172d;border:1px solid #604675;color:#e4ceff}.note{font-size:11px;color:#a99bb2;margin-top:12px;min-height:18px}.panel{margin-top:22px;text-align:left;background:#15111d;border:1px solid #33283e;border-radius:16px;padding:15px}.row{display:flex;justify-content:space-between;gap:8px;align-items:center;margin:10px 0;font-size:12px}.row input{width:125px;background:#09090f;color:white;border:1px solid #604675;border-radius:8px;padding:9px}.user{border-top:1px solid #33283e;padding:10px 0;font-size:12px}nav{position:fixed;bottom:0;left:50%;transform:translateX(-50%);width:min(500px,100%);display:flex;justify-content:space-around;padding:12px 4px calc(12px + env(safe-area-inset-bottom));background:#100e17ed;border-top:1px solid #30263a}nav button{background:none;border:0;color:#a99bb2;font-size:11px}nav button.active{color:#d4aaff}.hidden{display:none}
</style></head><body><div class="app"><header><div class="logo">⛏</div><div class="brand"><b>GIFT MINER</b><small>MINING NETWORK</small></div><div class="level" id="level">LVL 1</div></header>
<main id="main"><div class="eyebrow">ВАШ БАЛАНС</div><div class="balance" id="balance">— <span>MC</span></div><div class="currency">◈ MINER COINS</div><div class="rig"><div class="gpu">▦</div><div class="rigname">MINING RIG</div><div class="status">● СИСТЕМА РАБОТАЕТ</div></div><div class="stats"><div class="stat"><label>МОЩНОСТЬ</label><strong id="power">—</strong></div><div class="stat"><label>НАКОПЛЕНО</label><strong id="pending">—</strong></div></div><button class="primary" id="collect" onclick="collectCoins()">⚡ СОБРАТЬ МОНЕТЫ</button><button class="secondary" id="upgrade" onclick="buyUpgrade()">УЛУЧШЕНИЕ</button><div class="note" id="note">Офлайн-добыча до 12 часов</div></main>
<section id="admin" class="panel hidden"><h3>Админ-панель</h3><div id="adminStats"></div><div class="row">Telegram ID игрока <input id="target" placeholder="ID"></div><div class="row">Изменить баланс MC <input id="amount" type="number" placeholder="+/-"></div><button class="secondary" onclick="adjust()">Изменить баланс</button><div class="row">Лимит офлайн-часов <input id="offline" type="number" value="12"></div><div class="row">Множитель цены <input id="mult" type="number" step="0.1" value="1"></div><button class="secondary" onclick="saveSettings()">Сохранить экономику</button><div id="users"></div></section></div>
<nav><button class="active" onclick="tab('farm',this)">⛏<br>Ферма</button><button onclick="tab('upgrade',this)">▣<br>Улучшения</button><button onclick="tab('profile',this)">♙<br>Профиль</button><button id="adminTab" class="hidden" onclick="tab('admin',this)">⚙<br>Админ</button></nav>
<script>
const tg=window.Telegram?.WebApp;if(tg){tg.ready();tg.expand()}const headers={'Content-Type':'application/json','X-Telegram-Init-Data':tg?.initData||''};let state=null;
async function api(path,method='GET',body){const r=await fetch(path,{method,headers,...(body?{body:JSON.stringify(body)}:{})});const d=await r.json();if(!r.ok)throw Error(d.error||'Ошибка');return d}
async function refresh(){try{state=await api('/api/state');balance.innerHTML=state.coins.toLocaleString('ru-RU',{maximumFractionDigits:2})+' <span>MC</span>';power.innerHTML=state.power_per_hour+' <small>MC/час</small>';pending.innerHTML=state.pending_coins.toLocaleString('ru-RU',{maximumFractionDigits:2})+' <small>MC</small>';level.textContent='LVL '+state.level;collect.disabled=state.pending_coins<.01;upgrade.textContent=state.next_upgrade?`УЛУЧШИТЬ: ${state.next_upgrade.name} — ${state.next_upgrade.cost} MC`:'МАКСИМАЛЬНЫЙ УРОВЕНЬ';upgrade.disabled=!state.next_upgrade;if(state.is_admin){adminTab.classList.remove('hidden');loadAdmin()}}catch(e){note.textContent=e.message}}
async function collectCoins(){try{let d=await api('/api/collect','POST',{});note.textContent='Собрано '+d.collected+' MC';await refresh()}catch(e){note.textContent=e.message}}
async function buyUpgrade(){try{await api('/api/upgrade','POST',{});note.textContent='Ферма улучшена';await refresh()}catch(e){note.textContent=e.message}}
function tab(t,b){document.querySelectorAll('nav button').forEach(x=>x.classList.remove('active'));b.classList.add('active');admin.classList.toggle('hidden',t!=='admin');main.classList.toggle('hidden',t==='admin');if(t==='admin')loadAdmin();if(t==='profile'&&state)note.textContent='Ваш Telegram ID: '+state.tg_id;if(t==='upgrade'&&state)note.textContent=state.next_upgrade?`Следующий уровень: ${state.next_upgrade.name}, цена ${state.next_upgrade.cost} MC`:'Максимальный уровень'}
async function loadAdmin(){try{let d=await api('/api/admin');adminStats.textContent=`Игроков: ${d.total_users} · MC в обращении: ${d.total_coins}`;offline.value=d.settings.max_offline_hours;mult.value=d.settings.upgrade_cost_multiplier;users.innerHTML='<h4>Последние игроки</h4>'+d.users.map(u=>`<div class="user">${u.first_name||''} @${u.username||'—'} · ID ${u.tg_id}<br>Баланс ${u.coins} MC · LVL ${u.level} · ${u.blocked?'Заблокирован':'Активен'} <button class="secondary" onclick="blockUser(${u.tg_id},${!u.blocked})">${u.blocked?'Разблокировать':'Заблокировать'}</button></div>`).join('')}catch(e){adminStats.textContent=e.message}}
async function adjust(){try{await api('/api/admin/action','POST',{action:'adjust',tg_id:target.value,amount:amount.value});note.textContent='Баланс изменён';loadAdmin()}catch(e){note.textContent=e.message}}
async function blockUser(id,v){try{await api('/api/admin/action','POST',{action:'block',tg_id:id,blocked:v});loadAdmin()}catch(e){note.textContent=e.message}}
async function saveSettings(){try{await api('/api/admin/action','POST',{action:'settings',settings:{max_offline_hours:offline.value,upgrade_cost_multiplier:mult.value}});note.textContent='Экономика сохранена';refresh()}catch(e){note.textContent=e.message}}
refresh();setInterval(refresh,15000);
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def respond(self,status,obj,ctype="application/json; charset=utf-8"):
        raw=obj.encode() if isinstance(obj,str) else json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(status);self.send_header("Content-Type",ctype);self.send_header("Content-Length",str(len(raw)));self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(raw)
    def body(self):
        n=int(self.headers.get("Content-Length","0"));return json.loads(self.rfile.read(n) or b"{}")
    def uid(self): return auth(self.headers.get("X-Telegram-Init-Data",""))
    def do_GET(self):
        p=urlparse(self.path).path
        try:
            if p=="/": self.respond(200,HTML,"text/html; charset=utf-8");return
            if p=="/api/health": self.respond(200,{"status":"ok"});return
            uid=self.uid()
            if p=="/api/state": out=state(uid)
            elif p=="/api/admin": out=admin_data(uid)
            else: self.respond(404,{"error":"Not found"});return
            self.respond(200,out)
        except PermissionError as e:self.respond(403,{"error":str(e)})
        except Exception as e:self.respond(400,{"error":str(e)})
    def do_POST(self):
        try:
            uid=self.uid();p=urlparse(self.path).path;b=self.body()
            if p=="/api/collect": out=collect(uid)
            elif p=="/api/upgrade": out=upgrade(uid)
            elif p=="/api/admin/action": out=admin_action(uid,b)
            else:self.respond(404,{"error":"Not found"});return
            self.respond(200,out)
        except PermissionError as e:self.respond(403,{"error":str(e)})
        except Exception as e:self.respond(400,{"error":str(e)})
    def log_message(self,fmt,*args): print(fmt%args)

if __name__=="__main__":
    init_db();print("Gift Miner listening on",PORT)
    ThreadingHTTPServer(("0.0.0.0",PORT),Handler).serve_forever()
