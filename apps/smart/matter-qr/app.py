#!/usr/bin/env python3
"""matter-qr: private Matter device + setup-code dashboard (https://qr.umhomelab.com).

- Lists every node of the Matter server (live: availability, model, firmware, serial) with area icon, name,
  product picture and the setup code (QR image + manual pairing code) that you record for it.
- Codes are pasted in the UI (QR text MT:... and/or the 11-digit code); they are validated (Matter base38 + Verhoeff
  check digit, vendor/product must match the device) and stored in /data/registry.json (mode 600, never in git).
- /metrics exposes the cross-check between the Matter server and this dashboard for alerting.
Single user, password login. Deps: aiohttp, segno. Not exposed through the ingress: /metrics.
"""
import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
from pathlib import Path

import aiohttp
import segno
from aiohttp import web

DATA = Path(os.environ.get("DATA_DIR", "/data"))
APP = Path(os.environ.get("APP_DIR", "/app"))
MATTER_WS = os.environ.get("MATTER_WS", "ws://matter-server.matter.svc.cluster.local:5580/ws")
PASSWORD = os.environ["QR_PASSWORD"]
KEY = os.environ["QR_SESSION_KEY"].encode()
SYNC_SECONDS = int(os.environ.get("SYNC_SECONDS", "60"))
SHARE_SECONDS = int(os.environ.get("SHARE_SECONDS", "300"))   # pairing window for a temporary code (Matter allows 180-900 s)
SESSION_SECONDS = 12 * 3600
B38 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-."
log = logging.getLogger("matter-qr")

# ------------------------------------------------------------------ Matter setup payloads

def b38_decode(text):
    out = bytearray()
    i = 0
    while i < len(text):
        chunk = text[i:i + 5]
        nbytes = {5: 3, 4: 2, 2: 1}.get(len(chunk))
        if nbytes is None:
            raise ValueError("bad length")
        out += sum(B38.index(c) * 38 ** k for k, c in enumerate(chunk)).to_bytes(nbytes, "little")
        i += len(chunk)
    return bytes(out)


def parse_qr(payload):
    payload = payload.strip()
    if not payload.startswith("MT:"):
        raise ValueError("The QR text must start with MT:")
    raw = b38_decode(payload[3:])
    if len(raw) < 11:
        raise ValueError("The QR text is too short")
    v = int.from_bytes(raw[:11], "little")
    return {"vid": (v >> 3) & 0xFFFF, "pid": (v >> 19) & 0xFFFF, "discriminator": (v >> 45) & 0xFFF, "passcode": (v >> 57) & 0x7FFFFFF}


_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
      [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1], [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
      [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
      [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1], [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_check(digits):
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return str(_INV[c])


def verhoeff_valid(digits):
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def manual_from_fields(passcode, discriminator):
    body = f"{discriminator >> 10}{((discriminator >> 8) & 0x3) << 14 | (passcode & 0x3FFF):05d}{passcode >> 14:04d}"
    return body + verhoeff_check(body)


def clean_manual(text):
    digits = "".join(ch for ch in str(text) if ch.isdigit())
    if len(digits) not in (11, 21):
        raise ValueError("A manual pairing code has 11 digits (or 21)")
    if not verhoeff_valid(digits):
        raise ValueError("The manual code's check digit is wrong (typo?)")
    return digits


def fmt_manual(code):
    return f"{code[:4]}-{code[4:7]}-{code[7:]}" if len(code) == 11 else f"{code[:4]}-{code[4:7]}-{code[7:11]}-{code[11:16]}-{code[16:]}"


assert parse_qr("MT:Y.K9042C00KA0648G00")["passcode"] == 20202021
assert manual_from_fields(20202021, 3840) == "34970112332"

# ------------------------------------------------------------------ state

ICONS = json.loads((APP / "icons.json").read_text())
IMAGE_URLS = json.loads((APP / "images.json").read_text())
SEED = json.loads((APP / "seed.json").read_text()) if (APP / "seed.json").exists() else {}


class State:
    registry = {}      # node(str) -> {name, area, qr, manual, note, acknowledged, first_seen}
    live = {}          # node(str) -> {vendor, model, vid, pid, serial, sw, available}
    last_sync = 0.0
    sync_error = ""
    sync_errors = 0
    missing_from_dashboard = 0
    image_failed = {}  # key -> time of last failed download


ST = State()
REG_FILE = DATA / "registry.json"


def save_registry():
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = REG_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"version": 1, "devices": ST.registry}, f, indent=1, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    if REG_FILE.exists():
        try:
            REG_FILE.replace(REG_FILE.with_suffix(".json.bak"))
        except OSError:
            pass
    os.replace(tmp, REG_FILE)


def load_registry():
    if REG_FILE.exists():
        ST.registry = json.loads(REG_FILE.read_text())["devices"]
    else:
        now = time.time()
        ST.registry = {n: {"name": s["name"], "area": s["area"], "qr": "", "manual": "", "note": "", "acknowledged": True, "first_seen": now}
                       for n, s in SEED.items()}
        save_registry()
    log.info("registry: %d devices", len(ST.registry))


def code_state(node):
    """-> (state, manual_digits, problem) with state ok | missing | invalid."""
    d, live = ST.registry[node], ST.live.get(node, {})
    qr, manual = (d.get("qr") or "").strip(), (d.get("manual") or "").strip()
    try:
        if qr:
            p = parse_qr(qr)
            if live.get("vid") is not None and (p["vid"], p["pid"]) != (live["vid"], live["pid"]):
                return "invalid", None, f"This QR is for another device model (vendor {p['vid']}, product {p['pid']})"
            return "ok", manual_from_fields(p["passcode"], p["discriminator"]), ""
        if manual:
            return "ok", clean_manual(manual), ""
    except ValueError as e:
        return "invalid", None, str(e)
    return "missing", None, ""


async def sync_once():
    timeout = aiohttp.ClientTimeout(total=45)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.ws_connect(MATTER_WS, max_msg_size=0) as ws:
            await ws.receive_json()
            await ws.send_json({"message_id": "n", "command": "get_nodes"})
            while True:
                m = await ws.receive_json()
                if m.get("message_id") == "n":
                    break
    if "result" not in m:
        raise RuntimeError(f"matter-server: {m.get('details')}")
    live, changed = {}, False
    for n in m["result"]:
        a, node = n["attributes"], str(n["node_id"])
        live[node] = {"vendor": a.get("0/40/1"), "model": a.get("0/40/3"), "vid": a.get("0/40/2"), "pid": a.get("0/40/4"),
                      "serial": a.get("0/40/15"), "sw": a.get("0/40/10"), "available": bool(n.get("available"))}
        if node not in ST.registry:
            ST.registry[node] = {"name": f"New device (node {node})", "area": "Unassigned", "qr": "", "manual": "", "note": "",
                                 "acknowledged": False, "first_seen": time.time()}
            changed = True
            log.warning("new Matter node %s (%s %s)", node, live[node]["vendor"], live[node]["model"])
    ST.live = live
    if changed:
        try:
            save_registry()
        except OSError as e:
            log.error("cannot save the registry: %s", e)
    # Cross-check against what is really persisted: a node that is on the Matter server but not in registry.json on disk
    # is "missing from the dashboard" (it would vanish on the next restart) -> alert.
    try:
        on_disk = set(json.loads(REG_FILE.read_text())["devices"])
    except (OSError, ValueError, KeyError):
        on_disk = set()
    ST.missing_from_dashboard = len(set(live) - on_disk)
    ST.last_sync, ST.sync_error = time.time(), ""


async def matter_call(command, args, timeout=60):
    """One command to the Matter server websocket API; raises RuntimeError with the server's message on an error reply."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout + 10)) as s:
        async with s.ws_connect(MATTER_WS, max_msg_size=0) as ws:
            await ws.receive_json()
            await ws.send_json({"message_id": "1", "command": command, "args": args})
            while True:
                m = await asyncio.wait_for(ws.receive_json(), timeout)
                if m.get("message_id") == "1":
                    if "error_code" in m:
                        raise RuntimeError(m.get("details") or f"error {m['error_code']}")
                    return m.get("result")


async def sync_loop():
    while True:
        try:
            await asyncio.wait_for(sync_once(), 90)
            await asyncio.wait_for(ensure_images(), 120)
        except Exception as e:  # noqa: BLE001
            ST.sync_error, ST.sync_errors = f"{type(e).__name__}: {e}", ST.sync_errors + 1
            log.error("sync failed: %s", ST.sync_error)
        await asyncio.sleep(SYNC_SECONDS)

# ------------------------------------------------------------------ product images

def image_path(key):
    for p in (DATA / "images").glob(f"{key}.*"):
        if p.suffix in (".png", ".jpg", ".webp", ".svg"):
            return p
    return None


def sniff(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


async def ensure_images():
    (DATA / "images").mkdir(parents=True, exist_ok=True)
    for key, url in IMAGE_URLS.items():
        if image_path(key) or time.time() - ST.image_failed.get(key, 0) < 3600:
            continue
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30), headers={"User-Agent": "Mozilla/5.0 matter-qr"}) as s:
                async with s.get(url) as r:
                    data = await r.read()
            ext = sniff(data)
            if r.status != 200 or not ext or len(data) > 3_000_000:
                raise RuntimeError(f"HTTP {r.status}, {len(data)} bytes, type {ext}")
            (DATA / "images" / f"{key}{ext}").write_bytes(data)
            log.info("cached product image %s", key)
        except Exception as e:  # noqa: BLE001
            ST.image_failed[key] = time.time()
            log.warning("product image %s not available: %s", key, e)

# ------------------------------------------------------------------ auth

_fail = {}


def make_session():
    exp, nonce = int(time.time()) + SESSION_SECONDS, secrets.token_hex(8)
    body = f"{exp}.{nonce}"
    return f"{body}.{hmac.new(KEY, body.encode(), hashlib.sha256).hexdigest()}"


def session_nonce(request):
    tok = request.cookies.get("mqr_session", "")
    try:
        exp, nonce, sig = tok.split(".")
        good = hmac.new(KEY, f"{exp}.{nonce}".encode(), hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, good) and int(exp) > time.time():
            return nonce
    except ValueError:
        pass
    return None


def csrf_for(nonce):
    return hmac.new(KEY, f"csrf:{nonce}".encode(), hashlib.sha256).hexdigest()[:32]


PUBLIC = {"/login", "/healthz", "/metrics"}


@web.middleware
async def guard(request, handler):
    if request.path not in PUBLIC and not session_nonce(request):
        raise web.HTTPFound("/login")
    resp = await handler(request)
    resp.headers.update({"X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", "X-Content-Type-Options": "nosniff"})
    if request.path not in ("/healthz", "/metrics") and not request.path.startswith("/img/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp

# ------------------------------------------------------------------ html

AREA_ICONS = [("shower", "shower-head"), ("bath", "bathtub"), ("kitchen", "countertop"), ("living", "sofa"), ("bed", "bed-double"),
              ("kid", "teddy-bear"), ("passage", "door-open"), ("corridor", "door-open"), ("hall", "door-open"), ("entr", "door"),
              ("studio", "desk"), ("office", "desk"), ("garden", "tree"), ("terrace", "flower"), ("reduit", "archive"), ("storage", "archive"),
              ("garage", "garage"), ("laundry", "washing-machine"), ("stair", "stairs")]


def icon(name, size=20, cls=""):
    d = ICONS.get(name) or ICONS["help-circle-outline"]
    return f'<svg class="ic {cls}" viewBox="0 0 24 24" width="{size}" height="{size}" aria-hidden="true"><path d="{d}" fill="currentColor"/></svg>'


def area_icon(area):
    a = (area or "").lower()
    return next((ic for k, ic in AREA_ICONS if k in a), "home" if area != "Unassigned" else "help-circle-outline")


def product_icon(model, vendor):
    m = f"{model} {vendor}".lower()
    for k, ic in (("thermostat", "thermostat"), ("wheel", "remote"), ("remote", "remote"), ("button", "remote"), ("bridge", "router-wireless"),
                  ("dimmer", "lightbulb"), ("shelly", "power-plug"), ("module", "chip"), ("relay", "toggle-switch")):
        if k in m:
            return ic
    return "chip"


def esc(x):
    return html.escape(str(x if x is not None else ""), quote=True)


def short_vendor(v):
    v = (v or "").strip()
    for suffix in (" GmbH Co KG", " GmbH", " s.r.o", " of Sweden", " iot", " AG", " Ltd", " Inc"):
        v = v.replace(suffix, "")
    return v.strip()


def product_name(vendor, model):
    """'Shelly' + 'Shelly 1PM Mini Gen4' -> 'Shelly 1PM Mini Gen4' (no repeated brand)."""
    v, m = short_vendor(vendor), (model or "").strip()
    return m if v and m.lower().startswith(v.lower()) else f"{v} {m}".strip()


def qr_svg(payload, px=132):
    qr = segno.make(payload, error="m")
    rows, q = qr.matrix, 2
    n = len(rows)
    d = "".join(f"M{x + q} {y + q}h1v1h-1z" for y, row in enumerate(rows) for x, bit in enumerate(row) if bit)
    return (f'<svg class="qr" viewBox="0 0 {n + 2 * q} {n + 2 * q}" width="{px}" height="{px}" role="img" aria-label="Matter setup QR code">'
            f'<rect width="100%" height="100%" fill="#fff"/><path d="{d}" fill="#000"/></svg>')


def card(node):
    d, live = ST.registry[node], ST.live.get(node)
    stale = live is None
    live = live or {}
    state, manual, problem = code_state(node)
    key = f"{live.get('vid')}-{live.get('pid')}"
    img = f'<img src="/img/{key}" alt="" loading="lazy">' if image_path(key) else \
        f'<div class="ph">{icon(product_icon(live.get("model"), live.get("vendor")), 44)}</div>'
    if stale:
        dot, dot_t = "gone", "Not on the Matter server any more"
    elif live.get("available"):
        dot, dot_t = "on", "Online"
    else:
        dot, dot_t = "off", "Offline"
    badges = ""
    if not d.get("acknowledged", True):
        badges += '<span class="b new">NEW</span>'
    if stale:
        badges += '<span class="b gone">REMOVED</span>'
    meta = "".join(f'<span>{esc(x)}</span>' for x in (f"Node {node}", f"SN {live['serial']}" if live.get("serial") else "", f"fw {live['sw']}" if live.get("sw") else "") if x)
    if state == "ok":
        qr = ""
        if (d.get("qr") or "").strip():
            qr = qr_svg(d["qr"].strip())
        code = (f'<div class="code">{qr}<div class="digits"><span class="lbl">Manual pairing code</span>'
                f'<code data-copy="{esc(manual)}">{esc(fmt_manual(manual))}</code>'
                f'<button class="lnk copy" type="button">Copy</button></div></div>')
    elif state == "invalid":
        code = f'<div class="code bad">{icon("alert-circle", 22)}<span>{esc(problem)}</span></div>'
    else:
        code = f'<div class="code none">{icon("qrcode", 22)}<span>No setup code recorded</span></div>'
    haystack = f"{d['name']} {d['area']} {live.get('vendor', '')} {live.get('model', '')} {node} {live.get('serial', '')}".lower()
    return (f'<article class="card st-{state}" id="n{node}" data-q="{esc(haystack)}" data-node="{node}" data-name="{esc(d["name"])}" '
            f'data-area="{esc(d["area"])}" data-qr="{esc(d.get("qr", ""))}" data-manual="{esc(d.get("manual", ""))}" data-note="{esc(d.get("note", ""))}" data-location="{esc(d.get("location", ""))}" '
            f'data-stale="{1 if stale else 0}">'
            f'<div class="top"><div class="pic">{img}</div><div class="info">'
            f'<h3><span class="dot {dot}" title="{dot_t}"></span>{esc(d["name"])}{badges}</h3>'
            f'<div class="area">{icon(area_icon(d["area"]), 16)}<span>{esc(d["area"])}</span></div>'
            f'<div class="model">{esc(product_name(live.get("vendor"), live.get("model")))}</div>'
            f'<div class="meta">{meta}</div></div>'
            f'<div class="acts"><button class="edit" type="button" title="Edit" aria-label="Edit">{icon("pencil", 18)}</button>'
            + (f'<button class="sharebtn" type="button" title="Temporary pairing code (like Share device in Home Assistant)" aria-label="Temporary pairing code">{icon("share-variant", 18)}</button>'
               if live.get("available") else "") + '</div></div>'
            f'<div class="codewrap">{code}</div>'
            + (f'<div class="loc">{icon("map-marker", 16)}<span>{esc(d["location"])}</span></div>' if d.get("location")
               else f'<div class="loc none">{icon("map-marker", 16)}<span>Location in the flat not set</span></div>')
            + (f'<div class="note">{esc(d["note"])}</div>' if d.get("note") else "") + "</article>")


CSS = """
:root{--bg:#f3f6f9;--card:#fff;--ink:#16212c;--mut:#5d6b79;--line:#dde4eb;--acc:#1f6feb;--ok:#1f7a4d;--warn:#b86e00;--bad:#b3261e;--tile:#eef2f6}
@media (prefers-color-scheme:dark){:root{--bg:#0f151b;--card:#18212a;--ink:#e8eef4;--mut:#93a3b3;--line:#2a3643;--acc:#5b9dff;--ok:#4cc38a;--warn:#e0a03a;--bad:#ff7b72;--tile:#222d38}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.ic{vertical-align:middle;flex:none}header{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.bar{max-width:1280px;margin:0 auto;padding:12px 16px;display:flex;gap:12px;align-items:center;flex-wrap:wrap}.bar h1{font-size:1.2rem;margin:0;display:flex;gap:10px;align-items:center;margin-right:auto}
input[type=search],input[type=text],input[type=password],textarea{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:9px 12px;font:inherit;width:100%}
input[type=search]{width:240px}button{font:inherit;cursor:pointer}.btn{background:var(--acc);color:#fff;border:0;border-radius:10px;padding:9px 14px;font-weight:600}.btn.sec{background:var(--tile);color:var(--ink)}
.stats{max-width:1280px;margin:16px auto 0;padding:0 16px;display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}.stat{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.stat b{font-size:1.7rem;display:block}.stat span{color:var(--mut)}.stat.warn b{color:var(--warn)}.stat.bad b{color:var(--bad)}.stat.ok b{color:var(--ok)}
main{max-width:1280px;margin:0 auto;padding:8px 16px 48px}section{margin-top:26px}section h2{display:flex;gap:10px;align-items:center;font-size:1.05rem;margin:0 0 12px;color:var(--mut);font-weight:600;letter-spacing:.02em}
section h2 .n{background:var(--tile);border-radius:99px;padding:1px 10px;font-size:.8rem}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-left:5px solid var(--line);border-radius:16px;padding:14px;display:flex;flex-direction:column;gap:12px}
.card.st-ok{border-left-color:var(--ok)}.card.st-missing{border-left-color:var(--warn)}.card.st-invalid{border-left-color:var(--bad)}
.top{display:flex;gap:14px;align-items:flex-start}.pic{width:92px;height:92px;flex:none;border-radius:14px;background:#fff;border:1px solid var(--line);display:grid;place-items:center;overflow:hidden}
.pic img{width:100%;height:100%;object-fit:contain}.pic .ph{color:#6b7c8d}.info{min-width:0;flex:1}h3{margin:0;font-size:1.1rem;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.dot{width:10px;height:10px;border-radius:50%;background:#8a97a4;display:inline-block}.dot.on{background:var(--ok)}.dot.off{background:var(--bad)}.dot.gone{background:var(--warn)}
.area{display:flex;gap:6px;align-items:center;color:var(--acc);font-weight:600;font-size:.9rem;margin-top:2px}.model{color:var(--mut);font-size:.88rem;margin-top:2px}.meta{color:var(--mut);font-size:.8rem;margin-top:2px;display:flex;flex-wrap:wrap;gap:2px 10px}.meta span{white-space:nowrap}
.b{font-size:.68rem;font-weight:700;border-radius:6px;padding:1px 7px}.b.new{background:var(--acc);color:#fff}.b.gone{background:var(--warn);color:#fff}
.acts{display:flex;flex-direction:column;gap:6px}.share{text-align:center}.share .qr{margin:14px auto;display:block}.share code{font-size:1.6rem}
.edit,.sharebtn{background:var(--tile);border:0;border-radius:10px;width:34px;height:34px;display:grid;place-items:center;color:var(--ink)}
.code{display:flex;gap:14px;align-items:center;background:var(--tile);border-radius:12px;padding:10px 12px;min-height:64px}.code.none,.code.bad{color:var(--warn);gap:10px}.code.bad{color:var(--bad)}
.qr{border-radius:8px;flex:none}.digits{display:flex;flex-direction:column;gap:3px}.lbl{font-size:.72rem;color:var(--mut)}code{font:700 1.2rem ui-monospace,Menlo,Consolas,monospace;letter-spacing:.03em}
.lnk{background:none;border:0;color:var(--acc);padding:0;text-align:left;font-size:.85rem}.note{color:var(--mut);font-size:.85rem}.loc{display:flex;gap:6px;align-items:center;color:var(--ink);font-size:.9rem}.loc.none{color:var(--mut);font-style:italic}
.hide .codewrap .qr,.hide .codewrap code{filter:blur(9px)}body.hide .codewrap{cursor:pointer}
dialog{border:1px solid var(--line);border-radius:16px;background:var(--card);color:var(--ink);padding:20px;width:min(520px,94vw)}dialog::backdrop{background:#0008}
dialog label{display:block;margin:12px 0 4px;font-weight:600;font-size:.9rem}dialog small{color:var(--mut)}.row{display:flex;gap:10px;justify-content:flex-end;margin-top:18px}
.toast{max-width:1280px;margin:12px auto 0;padding:0 16px}.toast div{border-radius:12px;padding:10px 14px}.toast .ok{background:color-mix(in srgb,var(--ok) 18%,var(--card))}.toast .err{background:color-mix(in srgb,var(--bad) 18%,var(--card))}
.login{max-width:380px;margin:12vh auto;background:var(--card);border:1px solid var(--line);border-radius:18px;padding:26px}.login h1{display:flex;gap:10px;align-items:center;font-size:1.25rem;margin:0 0 16px}
"""

JS = """
const KEY='mqr_hide';const body=document.body;
function hideState(){return localStorage.getItem(KEY)!=='0'}
function apply(){body.classList.toggle('hide',hideState());document.getElementById('tg').textContent=hideState()?'Show codes':'Hide codes'}
document.getElementById('tg').onclick=()=>{localStorage.setItem(KEY,hideState()?'0':'1');apply()};apply();
document.addEventListener('click',e=>{const w=e.target.closest('.codewrap');if(w&&body.classList.contains('hide')&&!e.target.closest('.copy')){w.querySelectorAll('.qr,code').forEach(x=>x.style.filter='none');return}
 const c=e.target.closest('.copy');if(c){navigator.clipboard.writeText(c.parentNode.querySelector('code').dataset.copy);c.textContent='Copied';setTimeout(()=>c.textContent='Copy',1200)}
 const sh=e.target.closest('.sharebtn');if(sh){const a=sh.closest('.card').dataset;if(confirm('Open a pairing window on "'+a.name+'" and show a temporary code? Nothing is removed from Home Assistant.')){const f=document.getElementById('sf');f.action='/device/'+a.node+'/share';f.submit()}return}
 const ed=e.target.closest('.edit');if(ed){const a=ed.closest('.card').dataset,f=document.getElementById('f');f.action='/device/'+a.node;
  for(const k of ['name','area','location','qr','manual','note'])f.elements[k].value=a[k]||'';document.getElementById('dt').textContent=a.name;
  document.getElementById('forget').style.display=a.stale==='1'?'inline-block':'none';document.getElementById('forget').formAction='/device/'+a.node+'/forget';document.getElementById('dlg').showModal()}});
document.getElementById('cancel').onclick=()=>document.getElementById('dlg').close();
document.getElementById('forget').onclick=e=>{if(!confirm('Remove this device from the list?'))e.preventDefault()};
document.getElementById('q').addEventListener('input',e=>{const v=e.target.value.toLowerCase();document.querySelectorAll('.card').forEach(c=>c.style.display=c.dataset.q.includes(v)?'':'none');
 document.querySelectorAll('section').forEach(s=>s.style.display=[...s.querySelectorAll('.card')].some(c=>c.style.display!=='none')?'':'none')});
"""


def page(title, inner, nonce, extra_head=""):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{esc(title)}</title><style>{CSS}</style>{extra_head}</head><body>{inner}</body></html>')


def respond(body, nonce):
    r = web.Response(text=body, content_type="text/html")
    r.headers["Content-Security-Policy"] = (f"default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; "
                                            f"script-src 'nonce-{nonce}'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    return r


async def index(request):
    nonce_s, nonce = session_nonce(request), secrets.token_hex(12)
    areas = {}
    for node in ST.registry:
        areas.setdefault(ST.registry[node]["area"] or "Unassigned", []).append(node)
    total = len(ST.registry)
    states = {n: code_state(n)[0] for n in ST.registry}
    ok, missing, invalid = (sum(1 for s in states.values() if s == k) for k in ("ok", "missing", "invalid"))
    new = sum(1 for d in ST.registry.values() if not d.get("acknowledged", True))
    offline = sum(1 for n in ST.registry if n in ST.live and not ST.live[n]["available"])
    sections = ""
    for area in sorted(areas, key=lambda a: (a == "Unassigned", a.lower())):
        nodes = sorted(areas[area], key=lambda n: (ST.registry[n]["name"].lower(), int(n)))
        sections += (f'<section><h2>{icon(area_icon(area), 22)}{esc(area)}<span class="n">{len(nodes)}</span></h2>'
                     f'<div class="grid">{"".join(card(n) for n in nodes)}</div></section>')
    q = request.query
    toast = (f'<div class="toast"><div class="ok">{esc(q["ok"])}</div></div>' if q.get("ok") else
             f'<div class="toast"><div class="err">{esc(q["err"])}</div></div>' if q.get("err") else "")
    stale_sync = time.time() - ST.last_sync > 600
    if stale_sync:
        toast += f'<div class="toast"><div class="err">The Matter server could not be reached for a while ({esc(ST.sync_error or "no sync yet")}). Showing the last known data.</div></div>'
    datalist = "".join(f'<option value="{esc(a)}">' for a in sorted(areas))
    inner = (f'<header><div class="bar"><h1>{icon("qrcode-scan", 26)} Matter devices</h1>'
             f'<input id="q" type="search" placeholder="Search devices…" autocomplete="off">'
             f'<button id="tg" class="btn sec" type="button">Show codes</button>'
             f'<form method="post" action="/logout"><input type="hidden" name="csrf" value="{csrf_for(nonce_s)}"><button class="btn sec" type="submit" title="Log out">{icon("logout", 18)}</button></form></div></header>'
             f'{toast}<div class="stats">'
             f'<div class="stat"><b>{total}</b><span>Matter devices</span></div>'
             f'<div class="stat {"ok" if ok == total else ""}"><b>{ok}</b><span>with a setup code</span></div>'
             f'<div class="stat {"warn" if missing else ""}"><b>{missing}</b><span>without a code</span></div>'
             f'<div class="stat {"bad" if invalid else ""}"><b>{invalid}</b><span>invalid code</span></div>'
             f'<div class="stat {"warn" if new else ""}"><b>{new}</b><span>new devices</span></div>'
             f'<div class="stat {"bad" if offline else ""}"><b>{offline}</b><span>offline now</span></div></div>'
             f'<main>{sections}</main>'
             f'<dialog id="dlg"><h2 style="margin:0">Edit <span id="dt"></span></h2>'
             f'<form id="f" method="post"><input type="hidden" name="csrf" value="{csrf_for(nonce_s)}">'
             f'<label>Name</label><input type="text" name="name" maxlength="60" required>'
             f'<label>Area</label><input type="text" name="area" maxlength="40" list="areas" required><datalist id="areas">{datalist}</datalist>'
             f'<label>QR code text</label><input type="text" name="qr" placeholder="MT:Y.K9042C00KA0648G00" autocomplete="off" spellcheck="false">'
             f'<small>Scan the sticker with any QR app and paste the text (it starts with MT:). The manual code is derived from it.</small>'
             f'<label>Manual pairing code</label><input type="text" name="manual" placeholder="3497-011-2332" autocomplete="off">'
             f'<small>Only needed if there is no QR text. 11 digits, dashes optional.</small>'
             f'<label>Location in the flat</label><input type="text" name="location" maxlength="120" placeholder="e.g. Kitchen, ceiling above the sink"><small>Where the device physically is, so it can be found when it needs a reset or a re-pair.</small>'
             f'<label>Note</label><textarea name="note" rows="2" maxlength="300"></textarea>'
             f'<div class="row"><button id="forget" class="btn sec" type="submit" style="display:none;margin-right:auto" formnovalidate>Remove from list</button>'
             f'<button id="cancel" class="btn sec" type="button">Cancel</button><button class="btn" type="submit">Save</button></div></form></dialog>'
             f'<form id="sf" method="post"><input type="hidden" name="csrf" value="{csrf_for(nonce_s)}"></form>'
             f'<script nonce="{nonce}">{JS}</script>')
    return respond(page("Matter devices", inner, nonce), nonce)


async def share_device(request):
    """Like 'Share device' in Home Assistant: open a commissioning window and show its temporary QR + manual code."""
    node, data = request.match_info["node"], await request.post()
    check_csrf(request, data)
    if node not in ST.registry or node not in ST.live:
        raise web.HTTPNotFound()
    try:
        r = await matter_call("open_commissioning_window", {"node_id": int(node), "timeout": SHARE_SECONDS}, 60)
        digits = "".join(ch for ch in str(r["setup_manual_code"]) if ch.isdigit())
        qr = r["setup_qr_code"]
    except Exception as e:  # noqa: BLE001
        err = f"Could not open a pairing window on this device: {e}"
    else:
        err = None
    if err:
        back(err, False, node)
    log.info("pairing window opened on node %s for %s s", node, SHARE_SECONDS)
    nonce, d = secrets.token_hex(12), ST.registry[node]
    until = time.strftime("%H:%M", time.localtime(time.time() + SHARE_SECONDS))
    inner = (f'<div class="login share"><h1>{icon("share-variant", 26)} {esc(d["name"])} <small style="color:var(--mut)">· {esc(d["area"])}</small></h1>'
             f'<p><b>Temporary pairing code</b>, valid until about {until} ({SHARE_SECONDS // 60} minutes). '
             f'Scan it with another Matter app or controller to add this device there as well.</p>'
             f'{qr_svg(qr, 240)}<code>{esc(fmt_manual(digits))}</code>'
             f'<p style="color:var(--mut);font-size:.88rem">The device stays in Home Assistant; nothing is removed. This is not the code printed on the device: '
             f'it is new every time and stops working when the window closes, so it cannot be used after a factory reset.</p>'
             f'<div class="row" style="justify-content:center"><a class="btn sec" style="text-decoration:none" href="/#n{node}">Back</a></div></div>')
    return respond(page(f"Pairing code: {d['name']}", inner, nonce), nonce)


async def login_get(request, err=""):
    nonce = secrets.token_hex(12)
    inner = (f'<form class="login" method="post" action="/login"><h1>{icon("lock", 26)} Matter setup codes</h1>'
             f'{f"<p style=color:var(--bad)>{esc(err)}</p>" if err else ""}'
             f'<input type="password" name="password" placeholder="Password" autofocus autocomplete="current-password" required>'
             f'<div class="row"><button class="btn" type="submit">Log in</button></div></form>')
    return respond(page("Log in", inner, nonce), nonce)


async def login_post(request):
    ip = request.headers.get("X-Forwarded-For", request.remote or "?").split(",")[0].strip()
    cnt, first = _fail.get(ip, (0, time.time()))
    if time.time() - first > 600:
        cnt, first = 0, time.time()
    if cnt >= 5:
        return await login_get(request, "Too many attempts. Try again in a few minutes.")
    data = await request.post()
    if hmac.compare_digest(str(data.get("password", "")).encode(), PASSWORD.encode()):
        _fail.pop(ip, None)
        r = web.HTTPFound("/")
        r.set_cookie("mqr_session", make_session(), max_age=SESSION_SECONDS, httponly=True, secure=True, samesite="Strict", path="/")
        raise r
    _fail[ip] = (cnt + 1, first)
    await asyncio.sleep(1.5)
    return await login_get(request, "Wrong password.")


async def logout(request):
    r = web.HTTPFound("/login")
    r.del_cookie("mqr_session", path="/")
    raise r


def check_csrf(request, data):
    nonce = session_nonce(request)
    if not nonce or not hmac.compare_digest(str(data.get("csrf", "")), csrf_for(nonce)):
        raise web.HTTPForbidden(text="bad CSRF token")


def back(msg, ok=True, node=None):
    from urllib.parse import quote
    raise web.HTTPFound(f"/?{'ok' if ok else 'err'}={quote(msg)}" + (f"#n{node}" if node else ""))


async def save_device(request):
    node, data = request.match_info["node"], await request.post()
    check_csrf(request, data)
    if node not in ST.registry:
        raise web.HTTPNotFound()
    name, area = data.get("name", "").strip()[:60], data.get("area", "").strip()[:40] or "Unassigned"
    qr, manual, note = data.get("qr", "").strip(), data.get("manual", "").strip(), data.get("note", "").strip()[:300]
    location = data.get("location", "").strip()[:120]
    if not name:
        back("The name cannot be empty.", False, node)
    live = ST.live.get(node, {})
    try:
        derived = None
        if qr:
            p = parse_qr(qr)
            if live.get("vid") is not None and (p["vid"], p["pid"]) != (live["vid"], live["pid"]):
                raise ValueError(f"That QR is for another device model (vendor {p['vid']}, product {p['pid']}), not for {live.get('model')}")
            derived = manual_from_fields(p["passcode"], p["discriminator"])
        if manual:
            m = clean_manual(manual)
            if derived and m != derived:
                raise ValueError("The manual code does not match the QR code")
            manual = m
        elif derived:
            manual = derived
    except ValueError as e:
        back(str(e), False, node)
    ST.registry[node].update({"name": name, "area": area, "location": location, "qr": qr, "manual": manual, "note": note, "acknowledged": True})
    save_registry()
    log.info("node %s saved", node)
    back(f"Saved {name}.", True, node)


async def forget_device(request):
    node, data = request.match_info["node"], await request.post()
    check_csrf(request, data)
    if node in ST.registry and node not in ST.live:
        del ST.registry[node]
        save_registry()
        back("Removed from the list.")
    back("Only devices that are gone from the Matter server can be removed.", False, node)


async def image(request):
    p = image_path(request.match_info["key"].replace("/", ""))
    if not p:
        raise web.HTTPNotFound()
    return web.Response(body=p.read_bytes(), content_type={".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}[p.suffix],
                        headers={"Cache-Control": "private, max-age=86400"})


async def healthz(request):
    return web.Response(text="ok")


def prom_escape(s):
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


async def metrics(request):
    states = {n: code_state(n)[0] for n in ST.registry}
    server, reg = set(ST.live), set(ST.registry)
    lines = [
        "# TYPE matterqr_server_nodes gauge", f"matterqr_server_nodes {len(server)}",
        "# TYPE matterqr_dashboard_devices gauge", f"matterqr_dashboard_devices {len(reg)}",
        "# HELP matterqr_devices_missing_from_dashboard Matter server nodes that are not in the dashboard registry on disk",
        "# TYPE matterqr_devices_missing_from_dashboard gauge", f"matterqr_devices_missing_from_dashboard {ST.missing_from_dashboard}",
        "# HELP matterqr_devices_stale Dashboard devices that are no longer on the Matter server",
        "# TYPE matterqr_devices_stale gauge", f"matterqr_devices_stale {len(reg - server)}",
        "# HELP matterqr_devices_new Devices that appeared on the Matter server and were not yet reviewed in the dashboard",
        "# TYPE matterqr_devices_new gauge", f"matterqr_devices_new {sum(1 for d in ST.registry.values() if not d.get('acknowledged', True))}",
        "# TYPE matterqr_devices_missing_code gauge", f"matterqr_devices_missing_code {sum(1 for s in states.values() if s == 'missing')}",
        "# TYPE matterqr_devices_invalid_code gauge", f"matterqr_devices_invalid_code {sum(1 for s in states.values() if s == 'invalid')}",
        "# TYPE matterqr_devices_offline gauge", f"matterqr_devices_offline {sum(1 for n in server if not ST.live[n]['available'])}",
        "# TYPE matterqr_last_sync_success_timestamp_seconds gauge", f"matterqr_last_sync_success_timestamp_seconds {ST.last_sync:.0f}",
        "# TYPE matterqr_sync_errors_total counter", f"matterqr_sync_errors_total {ST.sync_errors}",
        "# TYPE matterqr_device_info gauge"]
    for n in sorted(reg, key=int):
        d, live = ST.registry[n], ST.live.get(n, {})
        lines.append(f'matterqr_device_info{{node="{n}",name="{prom_escape(d["name"])}",area="{prom_escape(d["area"])}",model="{prom_escape(live.get("model", ""))}",'
                     f'code="{states[n]}",online="{1 if live.get("available") else 0}",on_server="{1 if n in server else 0}"}} 1')
    return web.Response(text="\n".join(lines) + "\n", content_type="text/plain")


async def on_start(app):
    DATA.mkdir(parents=True, exist_ok=True)
    load_registry()
    app["sync"] = asyncio.create_task(sync_loop())


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.add_routes([web.get("/", index), web.get("/login", login_get), web.post("/login", login_post), web.post("/logout", logout),
                    web.post("/device/{node}", save_device), web.post("/device/{node}/forget", forget_device), web.post("/device/{node}/share", share_device),
                    web.get("/img/{key}", image), web.get("/healthz", healthz), web.get("/metrics", metrics)])
    app.on_startup.append(on_start)
    web.run_app(app, port=int(os.environ.get("PORT", "8080")), access_log=None)


if __name__ == "__main__":
    main()
