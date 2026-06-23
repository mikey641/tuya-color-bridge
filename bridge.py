#!/usr/bin/env python3
"""
Tuya colour bridge.
Keeps a Frida session attached to Smart Life on the emulator and exposes a tiny
HTTP API so Home Assistant can set bulb colour (DP 11), which the Tuya cloud
OpenAPI refuses. Auto-(re)launches the app, restarts frida-server, and re-attaches
on detach.

Run with the framework python that has the matching frida (16.x):
  /Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13 bridge.py
"""
import json
import os
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import frida

_HERE = os.path.dirname(os.path.abspath(__file__))


def _load_config():
    defaults = {
        "package": "com.tuya.smartlife",
        "frida_server": "frida-server16",   # on-device binary matching host frida (16.x)
        "host": "0.0.0.0",
        "port": 8765,
        "token": "",                        # shared secret; must match HA rest_command
        "avd": "tuyahook",                  # emulator to auto-start if no device present
        "emulator_bin": "/opt/homebrew/share/android-commandlinetools/emulator/emulator",
        "splash_activity": "com.smart.ThingSplashActivity",
    }
    try:
        with open(os.path.join(_HERE, "config.json")) as f:
            defaults.update(json.load(f))
    except FileNotFoundError:
        print("[bridge] WARNING: config.json not found — copy config.example.json")
    return defaults


CFG = _load_config()
PKG = CFG["package"]
AGENT = os.path.join(_HERE, "agent.js")
FRIDA_SERVER = CFG["frida_server"]
HOST, PORT = CFG["host"], int(CFG["port"])
TOKEN = CFG["token"]
ADB = shutil.which("adb") or "/opt/homebrew/bin/adb"
AVD = CFG["avd"]
EMULATOR = CFG["emulator_bin"]
SPLASH = CFG["splash_activity"]


def adb(*args, **kw):
    return subprocess.run([ADB, *args], capture_output=True, text=True, **kw)


class Bridge:
    def __init__(self):
        self.lock = threading.Lock()
        self.session = None
        self.script = None
        self.ensure_emulator()                       # boot via adb BEFORE touching frida
        self.device = frida.get_usb_device(timeout=20)
        self.attach()

    # --- device/app lifecycle ---
    def _pid(self):
        out = adb("shell", "pidof", PKG).stdout.strip()
        return int(out.split()[0]) if out else None

    def ensure_frida_server(self):
        adb("root")                       # frida-server must run as root to attach
        adb("wait-for-device")
        time.sleep(1)
        if not adb("shell", "pidof", FRIDA_SERVER).stdout.strip():
            adb("shell", "chmod", "755", "/data/local/tmp/%s" % FRIDA_SERVER)
            subprocess.Popen([ADB, "shell",
                              "nohup /data/local/tmp/%s >/dev/null 2>&1 &" % FRIDA_SERVER])
            time.sleep(2)

    def ensure_app(self):
        if not self._pid():
            adb("shell", "am", "start", "-n", "%s/%s" % (PKG, SPLASH))
            time.sleep(10)  # let the Tuya SDK log in / restore session

    def ensure_emulator(self):
        out = adb("devices").stdout
        if any(line.startswith("emulator-") and "\tdevice" in line
               for line in out.splitlines()):
            return
        print("[bridge] no emulator running, booting AVD '%s' (headless)" % AVD)
        subprocess.Popen([EMULATOR, "-avd", AVD, "-no-window", "-no-boot-anim",
                          "-no-audio"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            if adb("shell", "getprop", "sys.boot_completed").stdout.strip() == "1":
                break
            time.sleep(3)

    def attach(self):
        self.ensure_emulator()
        self.ensure_frida_server()
        self.ensure_app()
        pid = self._pid()
        if not pid:
            raise RuntimeError("Smart Life is not running and could not be launched")
        self.session = self.device.attach(pid)
        self.session.on("detached", self._on_detached)
        with open(AGENT) as f:
            self.script = self.session.create_script(f.read())
        self.script.load()
        print("[bridge] attached pid=%s ping=%s" % (pid, self.script.exports_sync.ping()))

    def _on_detached(self, reason, *a):
        print("[bridge] detached:", reason)
        self.script = None

    # --- RPC with one-shot reattach ---
    def call(self, method, *args):
        with self.lock:
            for attempt in (0, 1):
                try:
                    if self.script is None:
                        self.attach()
                    return getattr(self.script.exports_sync, method)(*args)
                except (frida.InvalidOperationError, frida.TransportError,
                        frida.ProcessNotFoundError) as e:
                    print("[bridge] call failed (%s), reattaching: %s" % (method, e))
                    self.script = None
                    if attempt == 1:
                        raise


bridge = None  # set in main


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quieter
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/ping":
            try:
                self._send(200, {"ok": True, "pong": bridge.call("ping")})
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if TOKEN and self.headers.get("X-Token") != TOKEN:
            return self._send(403, {"ok": False, "error": "forbidden"})
        ln = int(self.headers.get("Content-Length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(ln) or b"{}")
        except Exception as e:
            return self._send(400, {"ok": False, "error": "bad json: %s" % e})
        try:
            if self.path == "/color":
                r = bridge.call("color", body["device"], int(body["h"]),
                                int(body["s"]), int(body.get("v", 100)))
            elif self.path == "/power":
                r = bridge.call("power", body["device"], bool(body["on"]))
            elif self.path == "/raw":
                r = bridge.call("raw", body["device"], body["dps"])
            else:
                return self._send(404, {"ok": False, "error": "not found"})
            self._send(200, {"ok": True, "result": r})
        except Exception as e:
            self._send(500, {"ok": False, "error": str(e)})


def main():
    global bridge
    while True:
        try:
            bridge = Bridge()
            break
        except Exception as e:
            print("[bridge] init failed, retrying in 10s:", e)
            time.sleep(10)
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print("[bridge] HTTP listening on %s:%s" % (HOST, PORT))
    srv.serve_forever()


if __name__ == "__main__":
    main()
