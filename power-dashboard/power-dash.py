#!/usr/bin/env python3
"""Local Raspberry Pi health dashboard with optional, authenticated controls."""
import json
import re
import stat
import os
import secrets
import shutil
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("PORT", "8127"))
TOKEN_FILE = Path(os.environ.get("TOKEN_FILE", Path.home() / ".local/state/pi-power-dashboard/token"))
POWER_ENABLED = os.environ.get("POWER_DASH_ENABLE_POWER") == "1"
ALLOWED_CONTAINERS = frozenset(filter(None, os.environ.get("POWER_DASH_CONTAINERS", "").split(",")))
MOUNTS = ("/",) + tuple(filter(None, os.environ.get("POWER_DASH_MOUNTS", "").split(":")))[:2]


def run(cmd, timeout=8):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception as exc:
        return f"ERR: {exc}"


def read_token():
    """Read only a private, regular file owned by the service user."""
    try:
        fd = os.open(TOKEN_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                return ""
            token = stream.read(256).strip()
        return token.decode("ascii") if re.fullmatch(rb"[0-9a-fA-F]{32,128}", token) else ""
    except (OSError, UnicodeError):
        return ""


def ensure_token():
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(TOKEN_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_hex(32) + "\n")
    if not read_token():
        raise SystemExit("Invalid token file. Use an owner-only, regular file containing a random hex token.")


def get_status():
    out = {}
    try:
        up = float(open("/proc/uptime").read().split()[0])
        d, h, m = int(up // 86400), int((up % 86400) // 3600), int((up % 3600) // 60)
        out["uptime"] = f"{d}d {h}h {m}m"
    except Exception as exc:
        out["uptime"] = f"ERR: {exc}"
    try:
        out["load"] = open("/proc/loadavg").read().split()[:3]
    except Exception:
        out["load"] = []
    out["temp_c"] = run(["vcgencmd", "measure_temp"]).replace("temp=", "").replace("'C", " °C")
    out["throttled"] = run(["vcgencmd", "get_throttled"]).replace("throttled=", "")
    try:
        mem = {}
        for line in open("/proc/meminfo"):
            k, v = line.split(":", 1)
            if k in ("MemTotal", "MemAvailable"):
                mem[k] = int(v.split()[0]) * 1024
        out["mem"] = {"total": mem["MemTotal"], "available": mem["MemAvailable"]}
    except Exception:
        out["mem"] = {}
    disks = []
    for mp in MOUNTS:
        try:
            if mp != "/" and not os.path.ismount(mp):
                raise OSError("not mounted")
            u = shutil.disk_usage(mp)
            disks.append({"mount": mp, "total": u.total, "used": u.used,
                          "free": u.free, "pct": round(u.used / u.total * 100, 1)})
        except Exception:
            disks.append({"mount": mp, "error": "unmounted"})
    out["disks"] = disks
    try:
        r = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Status}}"],
                           capture_output=True, text=True, timeout=8)
        out["containers"] = [{"name": a, "status": b}
                             for a, b in (line.split("\t", 1) for line in r.stdout.splitlines() if "\t" in line)]
    except Exception as exc:
        out["containers"] = [{"name": "docker", "status": f"ERR: {exc}"}]
    out["power_enabled"] = POWER_ENABLED
    out["restartable"] = sorted(ALLOWED_CONTAINERS)
    return out


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pi ⚡ Power Dash</title>
<style>
  :root {
    --bg: #0d1117; --card: #161b22; --border: #30363d; --text: #e6edf3;
    --muted: #8b949e; --green: #3fb950; --amber: #d29922; --red: #f85149;
    --blue: #58a6ff;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: var(--bg); color: var(--text); font: 14px/1.5 -apple-system, "Segoe UI", Roboto, sans-serif; padding: 24px; max-width: 980px; margin: 0 auto; }
  h1 { font-size: 20px; display: flex; align-items: center; gap: 8px; }
  h1 .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--green); box-shadow: 0 0 8px var(--green); }
  .sub { color: var(--muted); font-size: 12px; margin: 4px 0 20px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
  .card h2 { font-size: 11px; text-transform: uppercase; letter-spacing: .08em; color: var(--muted); margin-bottom: 8px; }
  .big { font-size: 24px; font-weight: 600; font-variant-numeric: tabular-nums; }
  .bar { height: 6px; background: #21262d; border-radius: 3px; margin-top: 8px; overflow: hidden; }
  .bar > i { display: block; height: 100%; background: var(--blue); }
  .bar.warn > i { background: var(--amber); }
  .bar.crit > i { background: var(--red); }
  .row { display: flex; justify-content: space-between; align-items: center; padding: 6px 0; border-bottom: 1px solid #21262d; font-size: 13px; }
  .row:last-child { border-bottom: none; }
  .chip { font-size: 11px; padding: 1px 8px; border-radius: 999px; border: 1px solid var(--border); color: var(--muted); }
  .chip.ok { color: var(--green); border-color: var(--green); }
  .chip.bad { color: var(--red); border-color: var(--red); }
  .btn { border: none; border-radius: 8px; padding: 8px 14px; font-size: 13px; font-weight: 600; cursor: pointer; color: #fff; }
  .btn:disabled { opacity: .5; cursor: not-allowed; }
  .btn.red { background: var(--red); }
  .btn.amber { background: var(--amber); }
  .btn.ghost { background: #21262d; color: var(--text); }
  .actions { display: flex; gap: 10px; margin-top: 16px; flex-wrap: wrap; }
  .muted { color: var(--muted); font-size: 12px; }
  #login { position: fixed; inset: 0; background: rgba(0,0,0,.6); display: none; place-items: center; z-index: 50; }
  #login.show { display: grid; }
  #login form { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 24px; width: min(360px, 90vw); }
  #login input { width: 100%; margin: 10px 0; padding: 8px; border-radius: 6px; border: 1px solid var(--border); background: #0d1117; color: var(--text); }
  #overlay { position: fixed; inset: 0; background: rgba(0,0,0,.75); display: none; place-items: center; z-index: 40; }
  #overlay.show { display: grid; }
  #overlay .box { text-align: center; }
  #overlay .spin { width: 36px; height: 36px; border: 3px solid var(--border); border-top-color: var(--blue); border-radius: 50%; margin: 0 auto 16px; animation: spin 1s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .pad { margin-bottom: 16px; }
  .flex { display: flex; justify-content: space-between; align-items: center; }
</style>
</head>
<body>
  <h1><span class="dot" id="dot"></span> Pi Power Dash <span class="chip" id="conn"></span></h1>
  <div class="sub">Local dashboard · authenticated controls</div>

  <div class="grid pad">
    <div class="card"><h2>Uptime</h2><div class="big" id="uptime">—</div><div class="muted" id="load"></div></div>
    <div class="card"><h2>CPU Temp</h2><div class="big" id="temp">—</div><div class="muted" id="throttle"></div></div>
    <div class="card"><h2>Memory</h2><div class="big" id="mem">—</div><div class="bar" id="membar"></div></div>
    <div class="card"><h2>SD Card</h2><div class="big" id="sd">—</div><div class="bar" id="sdbar"></div></div>
    <div class="card"><h2>USB Drive 1</h2><div class="big" id="usb1">—</div><div class="bar" id="usb1bar"></div></div>
    <div class="card"><h2>USB Drive 2</h2><div class="big" id="usb2">—</div><div class="bar" id="usb2bar"></div></div>
  </div>

  <div class="card pad">
    <div class="flex"><h2>Docker Containers</h2></div>
    <div id="containers"><div class="muted">loading…</div></div>
  </div>

  <div class="actions">
    <button class="btn red" id="reboot">⏻ Restart Pi</button>
    <button class="btn amber" id="shutdown">⏼ Shut Down Pi</button>
    <button class="btn ghost" id="refresh">Refresh</button>
  </div>

  <div id="login"><form id="loginForm">
    <h2 style="margin-bottom:8px">Token required</h2>
    <div class="muted">Paste the dashboard token (from <code>~/.local/state/pi-power-dashboard/token</code> on the Pi).</div>
    <input type="password" id="tokenInput" placeholder="dashboard token" autocomplete="off">
    <button type="submit" class="btn ghost" style="width:100%">Unlock</button>
  </form></div>

  <div id="overlay"><div class="box">
    <div class="spin"></div>
    <div class="big" id="ovText">Working…</div>
    <div class="muted" id="ovSub"></div>
  </div></div>

<script>
  let token = sessionStorage.getItem("powerdash_token") || "";
  const H = { "Authorization": "Bearer " + token, "Content-Type": "application/json" };
  const $ = id => document.getElementById(id);

  async function api(path, method, body) {
    const r = await fetch(path, { method: method || "GET", headers: H,
      body: body ? JSON.stringify(body) : undefined });
    if (r.status === 401) { login(); throw new Error("unauthorized"); }
    const result = await r.json();
    if (!r.ok) throw new Error(result.error || "Request failed");
    return result;
  }

  function login() { $("login").classList.add("show"); }
  $("loginForm").addEventListener("submit", e => {
    e.preventDefault();
    token = $("tokenInput").value.trim();
    sessionStorage.setItem("powerdash_token", token);
    if (token) { H.Authorization = "Bearer " + token; $("login").classList.remove("show"); refresh(); }
  });

  function gb(n) { return (n / 1073741824).toFixed(1) + " GB"; }
  function pct(n) { return n.toFixed(0) + "%"; }
  function barClass(p) { return p > 85 ? "bar crit" : p > 70 ? "bar warn" : "bar"; }

  function render(d) {
    $("dot").style.background = d.throttled === "0x0" ? "var(--green)" : "var(--red)";
    $("reboot").disabled = $("shutdown").disabled = !d.power_enabled;
    $("conn").textContent = "online";
    $("conn").className = "chip ok";
    $("uptime").textContent = d.uptime;
    $("load").textContent = "load " + (d.load || []).join(" ");
    $("temp").textContent = d.temp_c;
    const valid = /^0x[0-9a-f]+$/i.test(d.throttled);
    const th = valid ? parseInt(d.throttled, 16) : 0;
    const flags = [];
    if (th & 1) flags.push("under-voltage now"); if (th & 2) flags.push("freq capped now");
    if (th & 4) flags.push("throttled now");
    if (th & 0x10000) flags.push("under-voltage seen"); if (th & 0x20000) flags.push("freq cap seen");
    if (th & 0x40000) flags.push("throttling seen");
    const tEl = $("throttle");
    tEl.textContent = d.throttled + (flags.length ? " · " + flags.join(", ") : valid && th === 0 ? " · healthy" : " · unknown");
    tEl.className = flags.length ? "muted" : "muted";
    const mt = d.mem, mb = mt.total ? mt.total - mt.available : 0;
    $("mem").textContent = mt.total ? gb(mb) + " / " + gb(mt.total) : "n/a";
    const mp = mt.total ? mb / mt.total * 100 : 0;
    $("membar").className = barClass(mp); $("membar").innerHTML = "<i style='width:" + mp + "%'></i>";
    for (const key of ["sd", "usb1", "usb2"]) {
      const i = key === "sd" ? 0 : key === "usb1" ? 1 : 2;
      const disk = d.disks[i];
      const el = $(key), bar = $(key + "bar");
      if (!disk || disk.error) { el.textContent = disk ? "unmounted" : "not configured"; bar.innerHTML = ""; continue; }
      el.textContent = gb(disk.used) + " / " + gb(disk.total) + "  ·  " + pct(disk.pct) + " used";
      bar.className = barClass(disk.pct);
      bar.innerHTML = "<i style='width:" + disk.pct + "%'></i>";
    }
    const cEl = $("containers");
    cEl.innerHTML = "";
    for (const c of (d.containers || [])) {
      const row = document.createElement("div");
      row.className = "row";
      const up = !/exited|Created|paused/i.test(c.status);
      const label = document.createElement("span");
      label.textContent = (up ? "● " : "○ ") + c.name + " · " + c.status;
      row.appendChild(label);
      const b = document.createElement("button");
      b.className = "btn ghost"; b.textContent = "restart"; b.style.padding = "2px 10px";
      b.disabled = !(d.restartable || []).includes(c.name);
      b.onclick = () => restartContainer(c.name, b);
      row.appendChild(b);
      cEl.appendChild(row);
    }
  }

  async function refresh() {
    try {
      const d = await api("/api/status");
      render(d);
    } catch (e) { /* 401 handled; network errors while rebooting are expected */ }
  }

  function overlay(text, sub) { $("ovText").textContent = text; $("ovSub").textContent = sub || ""; $("overlay").classList.add("show"); }
  function hideOverlay() { $("overlay").classList.remove("show"); }

  async function doAction(action) {
    if (!confirm(action === "reboot" ? "Really reboot Pi? (~1 min downtime)" : "Really shut down Pi? (power off — restart needs physical power)")) return;
    overlay("Request sent", "action: " + action);
    try { await api("/api/restart", "POST", { action }); } catch (e) { hideOverlay(); alert(e.message); return; }
    let ticks = 0;
    const poll = setInterval(async () => {
      ticks++;
      try {
        const d = await api("/api/status");
        if (ticks > 1) { clearInterval(poll); hideOverlay(); render(d); }
      } catch (e) {
        overlay(action === "reboot" ? "Pi is restarting…" : "Pi is shutting down…",
                "waiting for it to come back (up to ~2 min)");
      }
      if (action === "shutdown" && ticks > 36) { clearInterval(poll); }
      if (ticks > 60) clearInterval(poll);
    }, 3000);
  }

  async function restartContainer(name, btn) {
    btn.disabled = true;
    try { await api("/api/docker/restart", "POST", { name }); } catch (e) { alert(e.message); }
    setTimeout(refresh, 2500);
  }

  $("reboot").onclick = () => doAction("reboot");
  $("shutdown").onclick = () => doAction("shutdown");
  $("refresh").onclick = refresh;
  refresh();
  setInterval(refresh, 8000);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def _authorized(self):
        token = read_token()
        supplied = self.headers.get("Authorization", "")
        return bool(token and supplied.isascii() and secrets.compare_digest(supplied, "Bearer " + token))

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        super().end_headers()

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/status":
            if not self._authorized():
                return self._json({"error": "unauthorized"}, 401)
            return self._json(get_status())
        else:
            return self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path not in ("/api/restart", "/api/docker/restart"):
            return self._json({"error": "not found"}, 404)
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        origin = self.headers.get("Origin")
        if origin and origin not in {
            "http://" + self.headers.get("Host", ""), "https://" + self.headers.get("Host", "")
        }:
            return self._json({"error": "origin not allowed"}, 403)
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            return self._json({"error": "JSON required"}, 415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2048:
                raise ValueError()
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return self._json({"error": "invalid request"}, 400)
        if self.path == "/api/restart":
            action = body.get("action")
            if action not in ("reboot", "shutdown"):
                return self._json({"error": "explicit action required"}, 400)
            if not POWER_ENABLED:
                return self._json({"error": "power controls disabled"}, 403)
            cmd = ["sudo", "-n", "/usr/sbin/shutdown", "-r" if action == "reboot" else "-h", "now"]
        else:
            name = body.get("name")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
                return self._json({"error": "invalid container"}, 400)
            if name not in ALLOWED_CONTAINERS:
                return self._json({"error": "container not enabled"}, 403)
            cmd = ["docker", "restart", name]
        try:
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return self._json({"error": "command failed; check local privileges"}, 503)
        return self._json({"ok": True})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ensure_token()
    print(f"Power dashboard: http://127.0.0.1:{PORT} (loopback only)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
