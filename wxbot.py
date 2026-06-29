#!/usr/bin/env python3
"""Minimal WeChat (ilink) Bot API bridge — Plan B, syfo-direct.

Subcommands:
  qr        fetch a fresh login QR, save qr.png + qrcode ticket to state
  poll      poll qrcode status until confirmed, save bot_token+baseurl to creds.json
  recv      one getupdates long-poll, print msgs[], advance + persist cursor
  send '<to_user_id>' '<context_token>' '<text>'   send a text reply

State dir: ~/.wxbridge/
  state.json   { qrcode, get_updates_buf }
  creds.json   { bot_token, baseurl }
"""
import sys, os, json, base64, random, urllib.request, urllib.parse, time, subprocess, datetime

BASE = "https://ilinkai.weixin.qq.com"
DIR = os.path.expanduser("~/.wxbridge")
STATE = os.path.join(DIR, "state.json")
CREDS = os.path.join(DIR, "creds.json")
# Match the official @tencent-weixin/openclaw-weixin client wire format so
# WeChat recognizes us as a connected OpenClaw runtime (clears the
# "暂无法连接 OpenClaw" banner). Values mirror plugin v2.4.6.
CHANNEL_VERSION = "2.4.6"
ILINK_APP_ID = "bot"
ILINK_APP_CLIENT_VERSION = (2 << 16) | (4 << 8) | 6  # buildClientVersion("2.4.6") = 132102
BOT_AGENT = "OpenClaw"  # base_info.bot_agent; default the official client uses

# --- user config (instance-specific; kept out of git, see config.example.json) ---
CONFIG = os.path.join(DIR, "config.json")


def _config():
    defaults = {
        "model": "claude-sonnet-4-6",
        # cwd the executor brain runs in (give it your agent workspace for memory/skills)
        "agent_workspace": os.getcwd(),
        # WeChat user ids allowed to drive the tool-capable executor brain
        "allowed_executors": [],
        # wx_user_id -> friendly label used in syfo captions
        "user_labels": {},
        # default syfo channel for forwarding/captions
        "syfo_route": "#general",
        # reply sent to non-allowed senders
        "guest_reply": "你好，我是一个 AI 助手机器人。",
        # system prompt / persona for the executor brain
        "persona": "你是一个通过微信接入的 AI 助手，用简洁、自然、友好的中文回复消息。",
    }
    try:
        with open(CONFIG) as f:
            defaults.update(json.load(f))
    except Exception:
        pass
    return defaults


CFG = _config()


def _load(p, default):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return dict(default)


def _save(p, obj):
    with open(p, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def _uin():
    return base64.b64encode(str(random.getrandbits(32)).encode()).decode()


def _base_info():
    return {"channel_version": CHANNEL_VERSION, "bot_agent": BOT_AGENT}


def _headers(auth=False):
    h = {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "X-WECHAT-UIN": _uin(),
        "iLink-App-Id": ILINK_APP_ID,
        "iLink-App-ClientVersion": str(ILINK_APP_CLIENT_VERSION),
    }
    if auth:
        creds = _load(CREDS, {})
        tok = creds.get("bot_token")
        if not tok:
            sys.exit("no bot_token — run `qr` then `poll` first")
        h["Authorization"] = "Bearer " + tok
    return h


def _post(path, payload, auth=True, timeout=60):
    creds = _load(CREDS, {})
    base = creds.get("baseurl") or BASE
    url = base.rstrip("/") + path
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers=_headers(auth), method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _get(path, params=None, auth=False, timeout=30):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=_headers(auth), method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


class _Timeout(Exception):
    pass


def _get_lp(path, params, timeout):
    """GET tolerant of long-poll read-timeouts (raise _Timeout to retry)."""
    import socket
    try:
        return _get(path, params, timeout=timeout)
    except socket.timeout:
        raise _Timeout()
    except urllib.error.URLError as e:
        if isinstance(e.reason, socket.timeout):
            raise _Timeout()
        raise


def cmd_qr():
    import qrcode
    resp = _get("/ilink/bot/get_bot_qrcode", {"bot_type": 3})
    ticket = resp["qrcode"]
    scan_url = resp["qrcode_img_content"]
    st = _load(STATE, {})
    st["qrcode"] = ticket
    _save(STATE, st)
    img = qrcode.make(scan_url)
    out = os.path.join(DIR, "qr.png")
    img.save(out)
    print(json.dumps({"ticket": ticket, "scan_url": scan_url, "png": out}, ensure_ascii=False))


def cmd_poll():
    st = _load(STATE, {})
    ticket = st.get("qrcode")
    if not ticket:
        sys.exit("no qrcode ticket — run `qr` first")
    deadline = time.time() + 600
    while time.time() < deadline:
        try:
            resp = _get_lp("/ilink/bot/get_qrcode_status", {"qrcode": ticket}, timeout=8)
        except _Timeout:
            print(json.dumps({"status": "waiting (long-poll timeout, retrying)"}), flush=True)
            continue
        status = resp.get("status")
        print(json.dumps({"status": status, "raw": resp}, ensure_ascii=False), flush=True)
        if status == "confirmed":
            creds = _load(CREDS, {})
            creds["bot_token"] = resp.get("bot_token")
            creds["baseurl"] = resp.get("baseurl") or BASE
            _save(CREDS, creds)
            print("SAVED creds.json", flush=True)
            return
        if status in ("expired", "cancelled", "canceled"):
            sys.exit("qr " + status)
        time.sleep(2)
    sys.exit("poll timeout")


def cmd_recv():
    st = _load(STATE, {})
    payload = {
        "get_updates_buf": st.get("get_updates_buf", ""),
        "base_info": _base_info(),
    }
    resp = _post("/ilink/bot/getupdates", payload, timeout=45)
    buf = resp.get("get_updates_buf")
    if buf is not None:
        st["get_updates_buf"] = buf
        _save(STATE, st)
    print(json.dumps(resp, ensure_ascii=False, indent=2))


def cmd_listen(max_loops=20):
    """Loop getupdates until at least one msg arrives; print it and exit."""
    import socket
    st = _load(STATE, {})
    for i in range(int(max_loops)):
        payload = {
            "get_updates_buf": st.get("get_updates_buf", ""),
            "base_info": _base_info(),
        }
        try:
            resp = _post("/ilink/bot/getupdates", payload, timeout=45)
        except (socket.timeout, urllib.error.URLError):
            continue
        buf = resp.get("get_updates_buf")
        if buf is not None:
            st["get_updates_buf"] = buf
            _save(STATE, st)
        msgs = resp.get("msgs") or []
        if msgs:
            print(json.dumps(resp, ensure_ascii=False, indent=2))
            return
    print(json.dumps({"info": "no messages after %d loops" % max_loops}))


def notify_start():
    """Tell WeChat this client is online (drives the connection banner)."""
    return _post("/ilink/bot/msg/notifystart", {"base_info": _base_info()}, timeout=15)


def notify_stop():
    return _post("/ilink/bot/msg/notifystop", {"base_info": _base_info()}, timeout=15)


def cmd_dm(target, text):
    """Proactively send a WeChat text to a user. `target` may be a wx user id or
    a known label (e.g. 'tony'). Sent WITHOUT context_token (proactive): a
    context_token is single-use / window-bound, so reusing a stored one gets
    silently dropped. The official client also sends proactively without one."""
    uid = target
    if "@" not in target:
        for k, v in USER_LABELS.items():
            if v.lower() == target.lower():
                uid = k
                break
    cmd_send(uid, None, text)


def cmd_send(to_user_id, context_token, text):
    msg = {
        "from_user_id": "",
        "to_user_id": to_user_id,
        "client_id": "openclaw-weixin-%d-%d" % (int(time.time() * 1000), random.getrandbits(32)),
        "message_type": 2,
        "message_state": 2,
        "item_list": [{"type": 1, "text_item": {"text": text}}],
    }
    if context_token:
        msg["context_token"] = context_token
    resp = _post("/ilink/bot/sendmessage", {"msg": msg})
    print(json.dumps(resp, ensure_ascii=False, indent=2))
    return resp


SESSIONS = os.path.join(DIR, "sessions.json")
CONV = os.path.join(DIR, "conversations.jsonl")
LOG = os.path.join(DIR, "daemon.log")
LAST_CTX = os.path.join(DIR, "last_ctx.json")  # {wx_user_id: latest context_token}
AGENT_WORKSPACE = CFG["agent_workspace"]
# Only these WeChat users get the full tool-capable executor brain.
ALLOWED_EXECUTORS = set(CFG.get("allowed_executors") or [])
GUEST_REPLY = CFG["guest_reply"]
PERSONA = CFG["persona"]
MODEL = CFG["model"]

# --- media (inbound) ---
CDN_BASE = "https://novac2c.cdn.weixin.qq.com/c2c"
SYFO_ROUTE = CFG["syfo_route"]  # where inbound WeChat files get forwarded
MEDIA_CAPTURE = os.path.join(DIR, "media_capture.jsonl")
MEDIA_TMP = os.path.join(DIR, "media")
ITEM_KEYS = {1: "text_item", 2: "image_item", 3: "voice_item", 4: "file_item", 5: "video_item"}
DEFAULT_NAME = {2: "image.jpg", 3: "voice.silk", 4: "file.bin", 5: "video.mp4"}
# map known WeChat user ids -> friendly label for syfo captions
USER_LABELS = CFG.get("user_labels") or {}


def _is_hex(s):
    try:
        int(s, 16)
        return True
    except Exception:
        return False


def _parse_aes_key(b64):
    raw = base64.b64decode(b64)
    if len(raw) == 16:
        return raw
    if len(raw) == 32 and _is_hex(raw.decode("ascii", "ignore")):
        return bytes.fromhex(raw.decode("ascii"))
    raise ValueError("aes_key decodes to %d bytes (want 16 raw or 32 hex)" % len(raw))


def _pkcs7_unpad(b):
    if b:
        n = b[-1]
        if 1 <= n <= 16 and b[-n:] == bytes([n]) * n:
            return b[:-n]
    return b


def _download_decrypt(media, key):
    from Crypto.Cipher import AES
    full = media.get("full_url")
    if full:
        url = full
    else:
        eqp = media.get("encrypt_query_param", "")
        url = CDN_BASE + "/download?encrypted_query_param=" + urllib.parse.quote(eqp, safe="")
    enc = urllib.request.urlopen(url, timeout=90).read()
    return _pkcs7_unpad(AES.new(key, AES.MODE_ECB).decrypt(enc))


def _syfo(args, inp=None):
    return subprocess.run(["syfo"] + args, capture_output=True, text=True,
                          input=inp, timeout=90)


def _route_file_to_syfo(path, caption):
    up = _syfo(["attachment", "upload", "--channel", SYFO_ROUTE, "--path", path, "--json"])
    try:
        aid = json.loads(up.stdout).get("attachmentId")
    except Exception:
        _log("syfo upload parse fail: %s %s" % (up.stdout[:200], up.stderr[:200]))
        return False
    if not aid:
        return False
    snd = _syfo(["message", "send", "--target", SYFO_ROUTE, "--attachment-id", aid], inp=caption)
    return snd.returncode == 0


def _route_text_to_syfo(caption):
    return _syfo(["message", "send", "--target", SYFO_ROUTE], inp=caption).returncode == 0


def _handle_media(frm, ctx, item, t, caption=None):
    sub = item.get(ITEM_KEYS.get(t)) or {}
    # voice: transcription is already text -> hand to brain as instruction
    if t == 3:
        txt = sub.get("text")
        note = "【系统】用户发来一条语音，转写内容：%s" % (txt or "(无转写)")
        reply = claude_reply(frm, note)
        if ctx and frm:
            cmd_send(frm, ctx, reply)
        return
    media = sub.get("media") or {}
    aeskey_hex = sub.get("aeskey")
    if aeskey_hex and len(aeskey_hex) == 32 and _is_hex(aeskey_hex):
        key = bytes.fromhex(aeskey_hex)
    elif media.get("aes_key"):
        key = _parse_aes_key(media["aes_key"])
    else:
        raise ValueError("no aes key in media item")
    data = _download_decrypt(media, key)
    fname = sub.get("file_name") or DEFAULT_NAME.get(t, "file.bin")
    os.makedirs(MEDIA_TMP, exist_ok=True)
    path = os.path.join(MEDIA_TMP, fname)
    with open(path, "wb") as f:
        f.write(data)
    kb = len(data) // 1024
    kind = {2: "图片", 3: "语音", 4: "文件", 5: "视频"}.get(t, "文件")
    _log("MEDIA %s saved %s %dKB -> %s" % (frm, fname, kb, path))
    # Hand the file off to the brain (with local path) so it can act on the
    # user's instruction — e.g. forward to a specific syfo channel.
    note = (
        "【系统】用户通过微信发来一个%s，已下载解密并保存到本地：\n"
        "  本地路径: %s\n  文件名: %s\n  大小: %d KB\n" % (kind, path, fname, kb)
    )
    if caption:
        note += "用户随文件的附言：%s\n" % caption
    note += (
        "请根据用户意图处理这个文件。若要转发到某个 syfo 频道，用："
        "`syfo attachment upload --channel \"#频道名\" --path \"%s\" --json` 拿到 attachmentId，"
        "再 `syfo message send --target \"#频道名\" --attachment-id <id>`。"
        "（可用 `syfo server info --json` 查频道名。）"
        "若用户没说要做什么，就简短告诉他你收到了该文件并问要怎么处理。" % path
    )
    reply = claude_reply(frm, note)
    if ctx and frm:
        cmd_send(frm, ctx, reply)


def _log(msg):
    line = "[%s] %s" % (datetime.datetime.now().strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _run_claude(text, resume=None):
    cmd = ["claude", "-p", "--output-format", "json", "--model", MODEL,
           "--permission-mode", "bypassPermissions",
           "--append-system-prompt", PERSONA]
    if resume:
        cmd += ["--resume", resume]
    cmd += [text]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=AGENT_WORKSPACE)


def claude_reply(user_id, text):
    sessions = _load(SESSIONS, {})
    sess = sessions.get(user_id)
    # Try resuming the user's session first; on any failure (e.g. stale/missing
    # session id after a restart) retry once with a fresh session.
    attempts = [sess, None] if sess else [None]
    for resume in attempts:
        try:
            out = _run_claude(text, resume=resume)
            if out.returncode != 0 or not out.stdout.strip():
                _log("claude rc=%s stderr=%s" % (out.returncode, (out.stderr or "")[:200]))
                continue
            data = json.loads(out.stdout)
            sid = data.get("session_id")
            if sid:
                sessions[user_id] = sid
                _save(SESSIONS, sessions)
            reply = (data.get("result") or "").strip()
            if reply:
                return reply
        except Exception as e:
            _log("claude_reply attempt error: %r" % e)
            continue
    return "（我这边处理出了点问题，稍后再聊~）"


def cmd_loop():
    import socket, signal, atexit
    _log("wxbot loop started; model=%s" % MODEL)
    try:
        r = notify_start()
        _log("notifystart ret=%s errmsg=%s" % (r.get("ret"), r.get("errmsg", "")))
    except Exception as e:
        _log("notifystart error: %r" % e)

    def _bye(*a):
        try:
            notify_stop()
            _log("notifystop sent")
        except Exception:
            pass
        os._exit(0)
    signal.signal(signal.SIGTERM, _bye)
    atexit.register(lambda: None)
    st = _load(STATE, {})
    while True:
        payload = {
            "get_updates_buf": st.get("get_updates_buf", ""),
            "base_info": _base_info(),
        }
        try:
            resp = _post("/ilink/bot/getupdates", payload, timeout=45)
        except (socket.timeout, urllib.error.URLError) as e:
            time.sleep(1)
            continue
        except Exception as e:
            _log("getupdates error: %r" % e)
            time.sleep(3)
            continue
        buf = resp.get("get_updates_buf")
        if buf is not None:
            st["get_updates_buf"] = buf
            _save(STATE, st)
        for m in (resp.get("msgs") or []):
            try:
                _handle_msg(m)
            except Exception as e:
                _log("handle error: %r" % e)


def _handle_msg(m):
    frm = m.get("from_user_id")
    ctx = m.get("context_token")
    if frm and ctx:
        lc = _load(LAST_CTX, {})
        lc[frm] = ctx
        _save(LAST_CTX, lc)
    items = m.get("item_list") or []
    text = None
    for it in items:
        if it.get("type") == 1 and it.get("text_item"):
            text = it["text_item"].get("text")
            break
    media_items = [it for it in items if it.get("type") in (2, 3, 4, 5)]

    if media_items:
        _log("media msg from %s (types=%s, caption=%r)" % (frm, [it.get("type") for it in media_items], text))
        try:
            with open(MEDIA_CAPTURE, "a") as f:
                f.write(json.dumps(m, ensure_ascii=False) + "\n")
        except Exception:
            pass
        if frm not in ALLOWED_EXECUTORS:
            if ctx and frm:
                cmd_send(frm, ctx, GUEST_REPLY)
            return
        for it in media_items:
            try:
                _handle_media(frm, ctx, it, it.get("type"), caption=text)
            except Exception as e:
                _log("media error: %r" % e)
                if ctx and frm:
                    cmd_send(frm, ctx, "（文件处理失败：%s）" % e)
        return

    if not text:
        _log("unsupported msg from %s (types=%s)" % (frm, [it.get("type") for it in items]))
        if ctx and frm:
            cmd_send(frm, ctx, "（这种消息类型我暂时还不支持~）")
        return

    _log("IN  %s: %s" % (frm, text))
    if frm not in ALLOWED_EXECUTORS:
        _log("guest sender %s -> static reply" % frm)
        if ctx and frm:
            cmd_send(frm, ctx, GUEST_REPLY)
        return
    reply = claude_reply(frm, text)
    _log("OUT %s: %s" % (frm, reply[:80]))
    if ctx and frm:
        cmd_send(frm, ctx, reply)
    try:
        with open(CONV, "a") as f:
            f.write(json.dumps({"t": datetime.datetime.now().isoformat(),
                                "from": frm, "in": text, "out": reply}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    c = sys.argv[1]
    if c == "qr":
        cmd_qr()
    elif c == "poll":
        cmd_poll()
    elif c == "recv":
        cmd_recv()
    elif c == "listen":
        cmd_listen(sys.argv[2] if len(sys.argv) > 2 else 20)
    elif c == "loop":
        cmd_loop()
    elif c == "dm":
        cmd_dm(sys.argv[2], sys.argv[3])
    elif c == "send":
        cmd_send(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        sys.exit("unknown: " + c)


if __name__ == "__main__":
    main()
