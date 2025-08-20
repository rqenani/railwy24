
import os
import time
import sqlite3
from typing import Dict, List, Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends, Request
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import jwt
import bcrypt

JWT_SECRET = os.getenv("JWT_SECRET", "super-secret-change-me")
DB_PATH = os.getenv("SQLITE_PATH", "chat.db")
STATIC_DIR = os.path.abspath("static")
os.makedirs(STATIC_DIR, exist_ok=True)

app = FastAPI(title="Qenani Chat - Railway v4")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        display_name TEXT,
        password_hash TEXT,
        created_at INTEGER
    )""")
    cur.execute("""CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender TEXT,
        receiver TEXT,
        body TEXT,
        ts INTEGER
    )""")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_recv_ts ON messages(receiver, ts)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_pair_ts ON messages(sender, receiver, ts)")
    conn.commit()
    conn.close()
init_db()

class SignupIn(BaseModel):
    username: str
    password: str
    display_name: Optional[str] = None

class LoginIn(BaseModel):
    username: str
    password: str

class MsgIn(BaseModel):
    to: Optional[str] = None
    text: str

class GlobalMsgIn(BaseModel):
    text: str

def create_token(username: str):
    payload = {"sub": username, "iat": int(time.time())}
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")

def decode_token(token: str):
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid token")

def get_current_username(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth.split(" ", 1)[1].strip()
        payload = decode_token(token)
        return payload["sub"]
    raise HTTPException(status_code=401, detail="Missing bearer token")

class Presence:
    def __init__(self):
        self.user_sockets: Dict[str, set] = {}
    def connect(self, username: str, ws: WebSocket):
        self.user_sockets.setdefault(username, set()).add(ws)
    def disconnect(self, username: str, ws: WebSocket):
        if username in self.user_sockets:
            self.user_sockets[username].discard(ws)
            if not self.user_sockets[username]:
                self.user_sockets.pop(username, None)
    def online_users(self) -> List[str]:
        return sorted(list(self.user_sockets.keys()))

presence = Presence()

class WSManager:
    def __init__(self):
        self.notify_clients: set = set()
        self.room_clients: Dict[str, set] = {}
        self.dm_clients: Dict[str, Dict[str, set]] = {}
    async def broadcast_notify(self, payload: dict):
        for ws in list(self.notify_clients):
            try: await ws.send_json(payload)
            except: pass
    async def broadcast_room(self, room: str, payload: dict):
        for ws in list(self.room_clients.get(room, set())):
            try: await ws.send_json(payload)
            except: pass
    async def broadcast_dm(self, a: str, b: str, payload: dict):
        for u, peer in [(a,b),(b,a)]:
            for ws in list(self.dm_clients.get(u, {}).get(peer, set())):
                try: await ws.send_json(payload)
                except: pass

ws_manager = WSManager()

def user_exists(username: str) -> bool:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM users WHERE username=?", (username,))
    r = cur.fetchone(); conn.close()
    return r is not None

def get_display_name(username: str) -> str:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT display_name FROM users WHERE username=?", (username,))
    r = cur.fetchone(); conn.close()
    return r["display_name"] if r and r["display_name"] else username

def save_message(sender: str, receiver: str, body: str) -> dict:
    ts = int(time.time())
    conn = get_db()
    cur = conn.cursor()
    cur.execute("INSERT INTO messages(sender,receiver,body,ts) VALUES(?,?,?,?)",
                (sender, receiver, body, ts))
    mid = cur.lastrowid; conn.commit(); conn.close()
    return {"id": mid, "sender": sender, "receiver": receiver, "body": body, "ts": ts}

def fetch_messages(peer: str, me: str, limit: int = 200) -> List[dict]:
    conn = get_db(); cur = conn.cursor()
    if peer == "global":
        cur.execute("SELECT * FROM messages WHERE receiver='global' ORDER BY ts ASC, id ASC LIMIT ?", (limit,))
    else:
        cur.execute("""SELECT * FROM messages
                       WHERE (sender=? AND receiver=?)
                          OR (sender=? AND receiver=?)
                       ORDER BY ts ASC, id ASC LIMIT ?""",
                    (me, peer, peer, me, limit))
    rows = [dict(r) for r in cur.fetchall()]; conn.close(); return rows

def fetch_last_messages_map(me: str) -> Dict[str, dict]:
    conn = get_db(); cur = conn.cursor(); out = {}
    cur.execute("SELECT * FROM messages WHERE receiver='global' ORDER BY ts DESC, id DESC LIMIT 1")
    rg = cur.fetchone();  out["global"] = dict(rg) if rg else None
    cur.execute("""SELECT DISTINCT CASE WHEN sender=? THEN receiver ELSE sender END AS peer
                   FROM messages WHERE sender=? OR receiver=?""", (me, me, me))
    for p in [r["peer"] for r in cur.fetchall()]:
        cur.execute("""SELECT * FROM messages
                       WHERE (sender=? AND receiver=?)
                          OR (sender=? AND receiver=?)
                       ORDER BY ts DESC, id DESC LIMIT 1""", (me, p, p, me))
        rp = cur.fetchone()
        if rp: out[p] = dict(rp)
    conn.close(); return {k:v for k,v in out.items() if v}

@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
        return f.read()

@app.get("/api/version")
def version():
    return {"name":"Qenani Chat","version":"4.0-railway","db":DB_PATH,"static":STATIC_DIR}

@app.post("/api/signup")
def api_signup(data: SignupIn):
    if user_exists(data.username):
        raise HTTPException(status_code=400, detail="Username already exists")
    pw_hash = bcrypt.hashpw(data.password.encode(), bcrypt.gensalt()).decode()
    conn = get_db(); cur = conn.cursor()
    cur.execute("INSERT INTO users(username,display_name,password_hash,created_at) VALUES(?,?,?,?)",
                (data.username, data.display_name or data.username, pw_hash, int(time.time())))
    conn.commit(); conn.close()
    return {"token": create_token(data.username), "username": data.username, "display_name": data.display_name or data.username}

@app.post("/api/login")
def api_login(data: LoginIn):
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT username,password_hash,display_name FROM users WHERE username=?", (data.username,))
    row = cur.fetchone(); conn.close()
    if not row: raise HTTPException(status_code=401, detail="Invalid credentials")
    if not bcrypt.checkpw(data.password.encode(), row["password_hash"].encode() if isinstance(row["password_hash"], str) else row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return {"token": create_token(row["username"]), "username": row["username"], "display_name": row["display_name"]}

@app.get("/api/me")
def api_me(username: str = Depends(get_current_username)):
    return {"username": username, "display_name": get_display_name(username)}

@app.get("/api/users")
def api_users(username: str = Depends(get_current_username)):
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT username, display_name FROM users ORDER BY username ASC")
    all_users = [{"username": r["username"], "display_name": r["display_name"] or r["username"]} for r in cur.fetchall()]
    conn.close()
    online = set(presence.online_users())
    all_users_sorted = sorted(all_users, key=lambda u: (0 if u["username"] in online else 1, u["username"]))
    return {"users": all_users_sorted, "online": list(online)}

@app.get("/users")
def users_alias(username: str = Depends(get_current_username)):
    return api_users(username)

@app.get("/api/users-online")
def users_online(username: str = Depends(get_current_username)):
    return {"users": presence.online_users()}

@app.post("/api/messages")
def send_dm(msg: MsgIn, username: str = Depends(get_current_username)):
    if not msg.to or msg.to == "global":
        raise HTTPException(status_code=400, detail="Use /api/messages/global for global room")
    if not user_exists(msg.to): raise HTTPException(status_code=404, detail="Receiver not found")
    saved = save_message(username, msg.to, msg.text)
    payload = {"type": "dm", "message": saved}
    import anyio
    anyio.from_thread.run(ws_manager.broadcast_dm, username, msg.to, payload)
    anyio.from_thread.run(ws_manager.broadcast_notify, {"type":"dm_new","message":saved})
    return {"ok": True, "message": saved}

@app.post("/api/messages/global")
def send_global(msg: GlobalMsgIn, username: str = Depends(get_current_username)):
    saved = save_message(username, "global", msg.text)
    payload = {"type": "room", "room": "global", "message": saved}
    import anyio
    anyio.from_thread.run(ws_manager.broadcast_room, "global", payload)
    anyio.from_thread.run(ws_manager.broadcast_notify, {"type":"room_new","room":"global","message":saved})
    return {"ok": True, "message": saved}

@app.post("/messages")
def send_dm_alias(msg: MsgIn, username: str = Depends(get_current_username)):
    return send_dm(msg, username)

@app.post("/messages/global")
def send_global_alias(msg: GlobalMsgIn, username: str = Depends(get_current_username)):
    return send_global(msg, username)

@app.get("/messages")
def get_messages(peer: str, username: str = Depends(get_current_username)):
    return {"peer": peer, "messages": fetch_messages(peer, username, limit=500)}

@app.get("/api/chat")
def get_chat_alias(peer: str, username: str = Depends(get_current_username)):
    return get_messages(peer, username)

@app.get("/api/last-map")
def last_map(username: str = Depends(get_current_username)):
    return fetch_last_messages_map(username)

@app.websocket("/ws/notify")
async def ws_notify(ws: WebSocket):
    await ws.accept()
    token = ws.query_params.get("token"); username = None
    if token:
        try:
            payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
            username = payload["sub"]
        except: pass
    try:
        if username:
            presence.connect(username, ws)
            await ws_manager.broadcast_notify({"type":"presence","online":presence.online_users()})
        ws_manager.notify_clients.add(ws)
        while True:
            _ = await ws.receive_text()
            await ws.send_json({"type":"pong"})
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.notify_clients.discard(ws)
        if username:
            presence.disconnect(username, ws)
            await ws_manager.broadcast_notify({"type":"presence","online":presence.online_users()})

@app.websocket("/ws/room/global")
async def ws_room_global(ws: WebSocket):
    await ws.accept()
    try:
        ws_manager.room_clients.setdefault("global", set()).add(ws)
        while True: _ = await ws.receive_text()
    except WebSocketDisconnect: pass
    finally: ws_manager.room_clients["global"].discard(ws)

@app.websocket("/ws/dm/{peer}")
async def ws_dm(ws: WebSocket, peer: str):
    await ws.accept()
    token = ws.query_params.get("token")
    if not token: return await ws.close()
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"]); me = payload["sub"]
    except: return await ws.close()
    try:
        ws_manager.dm_clients.setdefault(me, {}).setdefault(peer, set()).add(ws)
        while True: _ = await ws.receive_text()
    except WebSocketDisconnect: pass
    finally:
        if me in ws_manager.dm_clients and peer in ws_manager.dm_clients[me]:
            ws_manager.dm_clients[me][peer].discard(ws)
            if not ws_manager.dm_clients[me][peer]: del ws_manager.dm_clients[me][peer]

@app.get("/favicon.ico")
def favicon():
    return FileResponse(os.path.join(STATIC_DIR, "favicon.ico"))

@app.get("/healthz")
def healthz():
    return {"ok": True}
