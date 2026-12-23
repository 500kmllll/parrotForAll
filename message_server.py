"""Serve the parrot and relay ephemeral messages to one other connected visitor."""
import json
import mimetypes
import os
import queue
import random
import secrets
import socket
import threading
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
LOCK = threading.Lock()
PENDING = {}
CLIENTS = {}
LAST_SENT = {}
USERS = {}                 # token -> {"uid","colors","pattern","updated"}
UID_POOL = []
UID_NEXT = [0]
MAX_CLIENTS = 200
MAX_TEXT = 120
LONG_TEXT = 18   # 超过这个长度的句子，复述时只挑一小段，保证比原句短
PUNCT = "，。！？、；：,.!?;:…—-~～ \n\t"
PART_KEYS = ("head", "body", "wing", "tail", "cheek")
for ext, mime in {".mjs": "text/javascript", ".wasm": "application/wasm",
                  ".glb": "model/gltf-binary"}.items():
    mimetypes.add_type(mime, ext)


def _units(text):
    """切出可重组的短句，返回 (片段, 是否本来就有多个短句)。"""
    parts, buf = [], ""
    for ch in text:
        buf += ch
        if ch in PUNCT:
            parts.append(buf)
            buf = ""
    if buf:
        parts.append(buf)
    if len(parts) > 1:
        return parts, True
    body = parts[0] if parts else text
    if len(body) < 6:
        return [body], False
    count = 3 if len(body) >= 12 and random.random() < 0.5 else 2
    cuts = sorted(random.sample(range(2, len(body) - 1), count - 1))
    edges = [0] + cuts + [len(body)]
    return [body[a:b] for a, b in zip(edges, edges[1:]) if b > a], False


def _swap_chars(text, times=1):
    """只把相邻的一两个字对调，且不跨标点和空格。"""
    out = text
    for _ in range(times):
        spots = [i for i in range(len(out) - 1)
                 if out[i] not in PUNCT and out[i + 1] not in PUNCT]
        if not spots:
            break
        i = random.choice(spots)
        out = out[:i] + out[i + 1] + out[i] + out[i + 2:]
    return out


def _compose(units):
    """把短句重新拼成一句：多数保持原顺序，偶尔换位或重复，始终保留首尾句。"""
    picks = list(units)
    roll = random.random()
    if roll < 0.45:
        last = len(units) - 1
        picks = [u for i, u in enumerate(units)
                 if i in (0, last) or random.random() < 0.75] or list(units)
        if random.random() < 0.6:
            picks.insert(random.randint(0, len(picks)), random.choice(units))
    elif roll < 0.85:
        for _ in range(random.randint(1, 2)):
            if len(picks) < 2:
                break
            i = random.randrange(len(picks) - 1)
            picks[i], picks[i + 1] = picks[i + 1], picks[i]
    else:
        random.shuffle(picks)
    return picks


def _join(parts):
    """拼接片段；前一片没以标点收尾时补一个逗号，读起来像连着往下念。"""
    out = ""
    for part in parts:
        if not part:
            continue
        if out and out[-1] not in PUNCT:
            out += "，"
        out += part
    return out


def _shorten(units, real_clauses):
    """长句只说其中一小段，保证复述出来比原句短。"""
    if len(units) >= 2:
        keep = random.randint(1, len(units) - 1)
        start = random.randint(0, len(units) - keep)
        picked = units[start:start + keep]
        return _join(picked) if real_clauses else "".join(picked)
    body = units[0]
    return body[:max(3, len(body) // 2)]


def _nudge(text):
    """长句内部轻微调序：对调一两处相邻字符，两处之间至少隔开两个字。"""
    out = text
    used = []
    for _ in range(random.randint(1, 2)):
        spots = [i for i in range(len(out) - 1)
                 if out[i] not in PUNCT and out[i + 1] not in PUNCT
                 and all(abs(i - u) > 2 for u in used)]
        if not spots:
            break
        i = random.choice(spots)
        out = out[:i] + out[i + 1] + out[i] + out[i + 2:]
        used.append(i)
    return out


def mutate(text):
    """鹦鹉学舌式改写：以短句重组为主，偶尔只念半句、偶尔对调一两个字。"""
    result = _mutate(text)
    if len(result) >= LONG_TEXT and random.random() < 0.55:
        # 复述出来仍是长句时，让句内字序轻微错位，听起来像记不太准
        result = _nudge(result)
    return result


def _mutate(text):
    if len(text) < 2:
        return text
    units, real_clauses = _units(text)

    if len(text) >= LONG_TEXT:
        # 长句只说其中一小段，听起来像鹦鹉只记住了片段
        result = _shorten(units, real_clauses)
        if len(result) >= 4 and random.random() < 0.12:
            result = _swap_chars(result, 1)
        return result[:MAX_TEXT]

    if len(units) == 1:
        body = units[0]
        if len(body) < 2:
            return text
        if len(body) >= 4 and random.random() < 0.3:
            return body[:max(3, len(body) // 2)]       # 只念半句
        return _join([body, body])[:MAX_TEXT]

    if not real_clauses:
        # 整段只有一句：按原顺序重复片段，不调换先后，避免读起来像倒装
        if random.random() < 0.3:
            half = random.choice(units)
            if len(half) >= 3:
                return half[:MAX_TEXT]                # 只念半句
        out = units[0]
        for unit in units[1:]:
            out += unit
            if random.random() < 0.55:
                # 重复整段时前面补逗号，读起来像念了两遍
                out += ("" if out[-1] in PUNCT else "，") + unit
        result = out[:MAX_TEXT]
        if len(result) >= 4 and random.random() < 0.12:
            result = _swap_chars(result, 1)
        return result if result != text else _join([text, units[0]])[:MAX_TEXT]

    result = text
    for _ in range(3):
        picks = _compose(units)
        if len(picks) >= 2 and random.random() < 0.18:
            picks = picks[:-1]                        # 半句：把最后一句吞掉
        result = _join(picks)[:MAX_TEXT]
        # 偶尔把相邻一两个字对调，控制在一两处
        if len(result) >= 4 and random.random() < 0.12:
            result = _swap_chars(result, random.randint(1, 2))
        if result != text:
            break
    else:
        result = _join([text, units[0]])[:MAX_TEXT]
    return result[:MAX_TEXT]


def enqueue(outbox, event, data):
    try:
        outbox.put_nowait((event, data))
        return True
    except queue.Full:
        return False


def _alloc_uid():
    """给新访客分配一个短代号（P1、P2…），离线后号码可复用。"""
    if UID_POOL:
        return UID_POOL.pop(0)
    UID_NEXT[0] += 1
    return "P%d" % UID_NEXT[0]


_last_presence = [None]


def presence():
    """把在线名单（含各自鹦鹉的颜色）广播给所有连接；内容没变就不重复广播。"""
    users = []
    for t, u in list(USERS.items()):
        if t in CLIENTS:
            users.append({"uid": u["uid"], "token": t,
                          "colors": u["colors"], "pattern": u["pattern"]})
    data = {"count": len(CLIENTS), "users": users}
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
    if payload == _last_presence[0]:
        return
    _last_presence[0] = payload
    for outbox in CLIENTS.values():
        enqueue(outbox, "presence", data)


STASH = []                 # 收到过的原句，供长时间无人输入时鹦鹉自己念叨
STASH_MAX = 60
LAST_INPUT = time.monotonic()
DELAY_MIN, DELAY_MAX = 1.5, 4.0   # 听到之后隔多久才复述
IDLE_GAP = float(os.environ.get("PARROT_IDLE_GAP", "25"))  # 安静这么久之后鹦鹉会自己挑一句


def _announce(uid, text, exclude_token):
    """广播“某只鹦鹉开口了”：让其他访客在那只鹦鹉旁边也看到这块小字。"""
    data = {"uid": uid, "text": text}
    for tok, q in list(CLIENTS.items()):
        if tok != exclude_token:
            enqueue(q, "speak", data)


def deliver(text, sender=None, chatter=False, target=None):
    """把改写后的话投给一个在线连接；没有别人时回给发送者自己。
    target 给定时（拜访模式下的定向留言）只投给那一个用户。"""
    with LOCK:
        if not CLIENTS:
            return False
        from_uid = USERS.get(sender, {}).get("uid") if sender else None
        if target is not None:
            if target not in CLIENTS or CLIENTS[target].full():
                return False
            spoken = mutate(text)
            payload = {"text": spoken, "echo": target == sender}
            if chatter:
                payload["chatter"] = True
            to_uid = USERS.get(target, {}).get("uid")
            if from_uid and to_uid and from_uid != to_uid:
                payload["from"] = from_uid
            ok = enqueue(CLIENTS[target], "message", payload)
            if ok and to_uid:
                _announce(to_uid, spoken, target)
            return ok
        others = [(key, q) for key, q in CLIENTS.items() if key != sender and not q.full()]
        if others:
            target_token, target = random.choice(others)
            echo = False
        elif sender in CLIENTS and not CLIENTS[sender].full():
            target_token, target, echo = sender, CLIENTS[sender], True
        else:
            pool = [(key, q) for key, q in CLIENTS.items() if not q.full()]
            if not pool:
                return False
            target_token, target = random.choice(pool)
            echo = False
        spoken = mutate(text)
        payload = {"text": spoken, "echo": echo}
        if chatter:
            payload["chatter"] = True
        to_uid = USERS.get(target_token, {}).get("uid")
        if from_uid and to_uid and from_uid != to_uid:
            payload["from"] = from_uid
        ok = enqueue(target, "message", payload)
        if ok and to_uid:
            _announce(to_uid, spoken, target_token)
        return ok


def _speak_later(text, sender, target=None):
    """鹦鹉先“听”，隔一小会儿再“学”出来。"""
    delay = random.uniform(DELAY_MIN, DELAY_MAX)
    timer = threading.Timer(delay, deliver, args=(text, sender), kwargs={"target": target})
    timer.daemon = True
    timer.start()
    return delay


def _idle_loop():
    """长时间没有新输入时，从已有句子里挑一句说出来。"""
    global LAST_INPUT
    while True:
        time.sleep(2.0)
        if not STASH or time.monotonic() - LAST_INPUT < IDLE_GAP:
            continue
        with LOCK:
            if not CLIENTS:
                continue
            text = random.choice(STASH)
        deliver(text, chatter=True)
        LAST_INPUT = time.monotonic()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        # 静态页面（含 index.html）一律禁缓存，改版后浏览器不会再拿到旧文件
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        # Event URLs contain a temporary session token.
        pass

    def do_HEAD(self):
        self.send_error(405)

    def reply(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        global LAST_INPUT
        path = urlsplit(self.path).path
        origin = self.headers.get("Origin")
        allowed_host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host")
        if origin and urlsplit(origin).netloc != allowed_host:
            return self.reply(403, {"error": "请求来源无效"})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "请求格式无效"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return self.reply(400, {"error": "请求格式无效"})
        now = time.monotonic()
        if path == "/api/join":
            with LOCK:
                for key, created in list(PENDING.items()):
                    if now - created > 60:
                        del PENDING[key]
                if len(CLIENTS) + len(PENDING) >= MAX_CLIENTS:
                    return self.reply(503, {"error": "在线人数已满"})
                token = secrets.token_urlsafe(32)
                PENDING[token] = now
            return self.reply(200, {"token": token})
        if path == "/api/color":
            token = data.get("token")
            if not isinstance(token, str) or token not in CLIENTS:
                return self.reply(401, {"error": "连接已断开，请重新连接"})
            colors = data.get("colors")
            clean = {}
            if isinstance(colors, dict):
                for k in PART_KEYS:
                    v = colors.get(k)
                    if isinstance(v, str) and len(v) == 7 and v[0] == "#":
                        clean[k] = v.lower()
            with LOCK:
                if token in USERS:
                    USERS[token]["colors"] = clean or None
                    USERS[token]["pattern"] = bool(data.get("pattern"))
                    USERS[token]["updated"] = now
            presence()
            return self.reply(200, {"ok": True})
        if path != "/api/send":
            return self.reply(404, {"error": "接口不存在"})
        token, raw = data.get("token"), data.get("text")
        if not isinstance(token, str) or not isinstance(raw, str):
            return self.reply(400, {"error": "留言格式无效"})
        text = "".join(c for c in raw.strip() if c.isprintable())
        if not text or len(text) > MAX_TEXT:
            return self.reply(400, {"error": f"请输入 1 至 {MAX_TEXT} 个字符"})
        target_uid = data.get("target")
        target_token = None
        if target_uid is not None:
            if not isinstance(target_uid, str):
                return self.reply(400, {"error": "留言格式无效"})
            with LOCK:
                for t, u in USERS.items():
                    if t in CLIENTS and u["uid"] == target_uid:
                        target_token = t
                        break
            if target_token is None:
                return self.reply(404, {"error": "对方已离线，鹦鹉找不到它"})
        with LOCK:
            if token not in CLIENTS:
                return self.reply(401, {"error": "连接已断开，请重新连接"})
            if now - LAST_SENT.get(token, -100) < 5:
                return self.reply(429, {"error": "请间隔 5 秒再发送"})
            LAST_SENT[token] = now
            STASH.append(text)
            del STASH[:-STASH_MAX]
            LAST_INPUT = now
        delay = _speak_later(text, token, target_token)
        reply = {"delivered": True, "delay": round(delay, 1)}
        if target_uid is not None:
            reply["target"] = target_uid
        return self.reply(200, reply)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/api/events":
            token = parse_qs(url.query).get("token", [""])[0]
            outbox = queue.Queue(maxsize=100)
            with LOCK:
                created = PENDING.pop(token, None)
                if created is None or time.monotonic() - created > 60:
                    return self.reply(401, {"error": "连接无效"})
                CLIENTS[token] = outbox
                USERS[token] = {"uid": _alloc_uid(), "colors": None,
                                "pattern": False, "updated": time.monotonic()}
                enqueue(outbox, "ready", {})
                presence()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-transform")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                while True:
                    try:
                        event, data = outbox.get(timeout=10)
                        payload = "event: " + event + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"
                    except queue.Empty:
                        payload = ": heartbeat\n\n"
                    self.wfile.write(payload.encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with LOCK:
                    CLIENTS.pop(token, None)
                    LAST_SENT.pop(token, None)
                    u = USERS.pop(token, None)
                    if u:
                        UID_POOL.append(u["uid"])
                    presence()
            return
        path = unquote(url.path)
        target = (ROOT / path.lstrip("/")).resolve()
        allowed = {ROOT / "index.html", ROOT / "messages.js", ROOT / "messages.css", ROOT / "parrot.glb"}
        if path == "/":
            self.path = "/index.html"
        elif target not in allowed and ROOT / "vendor" not in target.parents:
            return self.send_error(404)
        if target.is_dir() and path != "/":
            return self.send_error(404)
        return super().do_GET()


def _port_busy(port):
    sock = socket.socket()
    sock.settimeout(0.2)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 允许两个进程绑同一端口并静默分摊连接，必须关掉
    allow_reuse_address = os.name != "nt"


def _bind_server(host, preferred):
    """优先用指定端口，被占用时依次退到 8010-8019、8000。"""
    candidates = ([preferred] if preferred else []) + list(range(8010, 8020)) + [8000]
    for port in dict.fromkeys(candidates):
        if _port_busy(port):
            continue
        try:
            return Server((host, port), Handler), port
        except OSError:
            continue
    return None, None


if __name__ == "__main__":
    preferred = os.environ.get("PORT")
    host = os.environ.get("HOST", "0.0.0.0")
    server, port = _bind_server(host, int(preferred) if preferred else None)
    if server is None:
        raise SystemExit("没有可用端口（8000-8019 全被占用），请关掉旧的服务窗口后重试。")
    url = f"http://127.0.0.1:{port}/"
    print(f"Parrot message server: {url}", flush=True)
    print("关闭这个窗口即可停止服务器。", flush=True)
    if not os.environ.get("PARROT_NO_OPEN"):
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    threading.Thread(target=_idle_loop, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
