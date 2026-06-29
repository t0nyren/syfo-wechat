# syfo-wechat

A lightweight **direct bridge** between the official WeChat (ilink) Bot API and a
local AI agent — no OpenClaw runtime required. WeChat messages are received via
long-poll, answered by a local `claude` brain (running in your agent workspace
with full tools), and media is downloaded/decrypted and routed into [syfo](https://syfo.ai).

This talks to the same official endpoint the Tencent OpenClaw WeChat plugin uses
(`https://ilinkai.weixin.qq.com`), but speaks the protocol directly in ~1 file.

## What it does

- **QR login** → obtains and stores a `bot_token` (`qr` + `poll`).
- **Continuous long-poll** of `getupdates`; calls `notifystart`/`notifystop` so
  WeChat shows the bot as connected.
- **Text** → routed to a `claude -p` brain (per-user session via `--resume`),
  which executes and replies. Execution is gated to an allow-list of users.
- **Files / images / voice / video** → downloaded, AES-128-ECB decrypted, saved
  locally, and handed to the brain to act on (e.g. forward to a syfo channel).
- **Proactive push** (`dm`) → send a WeChat message to a user from your side.

## Setup

```bash
pip install -r requirements.txt          # pycryptodome, qrcode, pillow
cp config.example.json config.json       # then edit config.json (gitignored)
python3 wxbot.py qr                       # generates qr.png — scan it in WeChat
python3 wxbot.py poll                     # confirm scan -> saves creds.json
python3 wxbot.py loop                     # run the daemon
```

State lives under `~/.wxbridge/` (or the script's dir): `creds.json`,
`state.json`, `sessions.json`, `last_ctx.json` — all gitignored.

## Commands

| command | purpose |
|---------|---------|
| `qr` | fetch a login QR (`get_bot_qrcode`), write `qr.png` |
| `poll` | poll scan status, save `bot_token` + `baseurl` |
| `recv` | one `getupdates` long-poll (debug) |
| `listen [N]` | loop `getupdates` until a message arrives (debug) |
| `loop` | the daemon: long-poll → brain → reply, with media routing |
| `send '<to>' '<context_token>' '<text>'` | low-level reply |
| `dm '<user|label>' '<text>'` | proactive message (no context_token) |

## Config (`config.json`)

| key | meaning |
|-----|---------|
| `model` | claude model id for the brain |
| `agent_workspace` | cwd the brain runs in (give it your workspace for memory/skills) |
| `allowed_executors` | WeChat user ids allowed to drive the tool-capable brain |
| `user_labels` | `wx_user_id` → friendly name for captions |
| `syfo_route` | default syfo channel for forwarding/captions |
| `guest_reply` | static reply for non-allowed senders |
| `persona` | system prompt for the brain |

## Protocol notes (gotchas)

- **`context_token` is single-use / window-bound.** Reply with the *fresh* token
  from the inbound message; reusing a stale/used one returns `ret=0` but is
  **silently not delivered**. Proactive messages must be sent **without** a
  `context_token` (and include a unique `client_id`).
- The QR login ticket is short-lived (~30–60s) — scan promptly.
- Connection status is driven by `notifystart`/`notifystop` + a continuous
  long-poll carrying the `iLink-App-Id` / `bot_agent` identifiers.
- Inbound media is AES-128-ECB (PKCS7); the key arrives base64 (16 raw bytes) or
  base64-of-hex (files/voice/video).

## Security

`config.json`, `creds.json`, all runtime state, logs, captures, and downloaded
media are **gitignored** — they contain the bot token and private content.
Execution is restricted to `allowed_executors`; everyone else gets `guest_reply`.

> Built for personal/authorized use. Respect WeChat's terms and applicable law.
