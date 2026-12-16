#!/usr/bin/env python3
"""Loopback-only V1 regression against stock Chrome and Firefox (websocket-client)."""
import argparse
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import urlopen

import websocket

ROOT = Path(__file__).resolve().parents[1]
BASE = "e6e38925641cb7799573f17b596f53bec3841169"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FIREFOX = "/Applications/Firefox.app/Contents/MacOS/firefox"
CUT = {"sickomode": 8_460_229, "euphoria": 8_046_217}
MUSIC = {name: (ROOT / "audio" / (name + ".mp3")).read_bytes() for name in (*CUT, "sad", "notlikeus")}
PREFIX = "/radio/"
FIXTURE = """
<script>
sessionStorage.setItem("appOpened", "true");
localStorage.setItem("appEverOpened", "true");
localStorage.setItem("appVersion", "1.4.16");
window.fixtureCounts = {};
window.fixtureErrors = [];
window.addEventListener('error', e => fixtureErrors.push(e.message));
window.addEventListener('unhandledrejection', e => fixtureErrors.push(String(e.reason)));
const counts = window.fixtureCounts;
const snapshot = value => ({val: () => value, exists: () => value != null, forEach: () => {}});
const value = path => path === "playCounts"
  ? Object.fromEntries(Object.entries(counts).filter(([k]) => k.startsWith("playCounts/")))
  : counts[path] ?? null;
const ref = path => ({
    once: () => Promise.resolve(snapshot(value(path))),
    get: () => Promise.resolve(snapshot(value(path))),
    on: () => {}, off: () => {},
    onDisconnect: () => ({remove: () => Promise.resolve()}),
    set: () => Promise.resolve(), update: () => Promise.resolve(), remove: () => Promise.resolve(),
    child: name => ref(path + "/" + name),
    transaction: f => {
        counts[path] = f(counts[path]);
        return Promise.resolve({committed: true, snapshot: snapshot(counts[path])});
    }
});
window.database = {ref};
window.firebase = {database: () => window.database, ServerValue: {TIMESTAMP: 0}};
</script>
"""
POLICY = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
          "img-src 'self' data:; media-src 'self'; connect-src 'self'; worker-src 'self'; "
          "font-src 'self' data:; object-src 'none'; base-uri 'self'; frame-src 'none'")


def wait_for(fn, seconds=12, what="condition"):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(.125)
    raise AssertionError("timed out: " + what)


def source(variant, path):
    if variant == "old":
        return subprocess.check_output(["git", "show", f"{BASE}:{path}"], cwd=ROOT)
    return (ROOT / path).read_bytes()


def fixture_html(variant):
    html = source(variant, "index.html").decode()
    html, sdk = re.subn(r'    <script src="https://www\.gstatic\.com/firebasejs/[^"]+"></script>\n', "", html)
    html, secret = re.subn(r'    <script>\n      window\.obfuscatedFirebaseConfig = [^\n]+\n    </script>\n',
                          lambda _: FIXTURE, html)
    html, init = re.subn(r"(?s)\(function initializeFirebase\(\) \{.*?\n\}\)\(\);", "", html)
    assert (sdk, secret, init) == (2, 1, 1), "fixture sanitization drift"
    assert "decodeAppConfig(" not in html and "window.obfuscatedFirebaseConfig =" not in html
    return html.encode()


class Fixture:
    def __init__(self, variant, track):
        self.variant, self.track = variant, track
        self.mode, self.heal, self.gate = "plain", threading.Event(), threading.Event()
        self.requests, self.blocked, self.held = [], [], 0
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def handle(self):
                with suppress(BrokenPipeError, ConnectionResetError):
                    super().handle()

            def send(self, status, data, kind="text/plain", extra=()):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for key, value in extra:
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            def do_CONNECT(self):
                fixture.blocked.append("CONNECT")
                self.send(403, b"")

            def do_GET(self):
                u = urlsplit(self.path)
                if u.netloc or u.scheme:
                    fixture.blocked.append("proxy GET")
                    self.send(403, b"")
                    return
                if u.path == "/bootstrap.html":
                    self.send(200, b"<!doctype html><title>Loopback bootstrap</title>", "text/html")
                    return
                if not u.path.startswith(PREFIX):
                    self.send(404, b"")
                    return
                rel = u.path[len(PREFIX):] or "index.html"
                if rel == "index.html":
                    self.send(200, fixture.html, "text/html", (("Content-Security-Policy", POLICY),))
                    return
                if rel == "service-worker.js":
                    self.send(200, fixture.worker, "text/javascript", (("Content-Security-Policy", POLICY),))
                    return
                audio = re.fullmatch(r"audio/([a-z]+)\.mp3", rel)
                if audio and audio[1] in MUSIC:
                    with suppress(BrokenPipeError, ConnectionResetError):
                        self.audio(audio[1], u.query)
                    return
                f = ROOT / rel
                if (rel.startswith(("images/", "lyrics/")) or
                    rel in {"manifest.json", "icon-192x192.png", "icon-512x512.png", "utils.js",
                            "version.json", "stream-recovery.js"}) and f.resolve().is_relative_to(ROOT) and f.is_file():
                    kind = mimetypes.guess_type(rel)[0] or "application/octet-stream"
                    self.send(200, f.read_bytes(), kind)
                    return
                self.send(404, b"")

            def audio(self, name, query):
                args = self.headers.get("Range")
                mode = fixture.mode if name == fixture.track else "plain"
                fixture.requests.append((name, query, args, mode))
                if mode == "offline":
                    self.close_connection = True
                    return  # transport loss, not an app/API error
                data = MUSIC[name]
                first, last = 0, len(data) - 1
                if args:
                    match = re.fullmatch(r"bytes=(\d+)-(\d*)", args)
                    if not match or int(match[1]) >= len(data):
                        self.send(416, b"", extra=(("Content-Range", f"bytes */{len(data)}"),))
                        return
                    first = int(match[1])
                    if match[2]:
                        last = min(int(match[2]), last)
                self.send_response(206 if args else 200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Content-Length", str(last - first + 1))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", f'"fixture-{name}-1"')
                self.send_header("Cache-Control", "public, max-age=600")
                if args:
                    self.send_header("Content-Range", f"bytes {first}-{last}/{len(data)}")
                self.end_headers()
                limit = CUT[name] if mode == "stall" else first if mode == "hold" else last + 1
                sent = max(first, min(limit, last + 1))
                if first < sent:
                    self.wfile.write(data[first:sent])
                if sent <= last:
                    fixture.held += 1
                    # "plain" affects NEW requests only. The original connection stays open.
                    gate = fixture.gate if mode == "hold" else fixture.heal
                    if gate.wait(100):
                        self.wfile.write(data[sent:last+1])
                    else:
                        self.close_connection = True

        self.html, self.worker = fixture_html(variant), source(variant, "service-worker.js")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.host = "127.0.0.1"
        self.port = self.server.server_port
        self.url = f"http://{self.host}:{self.port}"

    def close(self):
        self.heal.set()
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def retry_requests(self):
        return [r for r in self.requests if "__fwmc_retry=" in r[1]]


class Browser:
    def __init__(self, engine, fixture):
        self.engine, self.fixture, self.next_id = engine, fixture, 0
        self.temp = TemporaryDirectory(prefix="fwmc-v1-media-")
        root = Path(self.temp.name)
        profile = root / "profile"
        profile.mkdir()
        terminal = root / "browser.log"
        self.log = terminal.open("w")
        if engine == "firefox":
            prefs = {
                "network.proxy.type": 1,
                "network.proxy.http": fixture.host,
                "network.proxy.http_port": fixture.port,
                "network.proxy.ssl": fixture.host,
                "network.proxy.ssl_port": fixture.port,
                "network.proxy.no_proxies_on": "localhost, 127.0.0.1",
                "network.proxy.failover_direct": False,
                "network.trr.mode": 5,
                "network.dns.disablePrefetch": True,
                "network.prefetch-next": False,
                "network.http.speculative-parallel-limit": 0,
                "media.autoplay.default": 0,
                "app.update.enabled": False,
                "network.captive-portal-service.enabled": False,
                "network.connectivity-service.enabled": False,
                "toolkit.telemetry.enabled": False,
                "browser.startup.page": 0,
            }
            (profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n" for k, v in prefs.items()))
            args = [FIREFOX, "--headless", "--no-remote", "--profile", str(profile),
                    "--remote-debugging-port", "0", "about:blank"]
        else:
            args = [CHROME, "--headless", f"--user-data-dir={profile}", "--no-first-run",
                    "--remote-debugging-port=0", "--disable-background-networking", "--disable-component-update",
                    "--disable-features=OptimizationHints", "--autoplay-policy=no-user-gesture-required",
                    f"--proxy-server={fixture.host}:{fixture.port}", "--proxy-bypass-list=127.0.0.1;localhost",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"]
        self.proc = subprocess.Popen(args, stdout=self.log, stderr=self.log, start_new_session=True)
        try:
            if engine == "firefox":
                started = wait_for(lambda: re.search(r"WebDriver BiDi listening on (ws://[^\s]+)",
                                                      terminal.read_text(errors="replace")), what="Firefox BiDi")
                endpoint = started[1].rstrip("/") + "/session"
            else:
                port_file = profile / "DevToolsActivePort"
                port = wait_for(lambda: port_file.read_text().splitlines()[0] if port_file.is_file() else None,
                                what="Chrome debugging port")
                targets = json.load(urlopen(f"http://127.0.0.1:{port}/json/list", timeout=4))
                endpoint = next(t["webSocketDebuggerUrl"] for t in targets if t["type"] == "page")
            self.ws = websocket.create_connection(endpoint, timeout=16, suppress_origin=True,
                                                  http_proxy_host=None)
            if engine == "firefox":
                self.rpc("session.new", {"capabilities": {"alwaysMatch": {}}})
                self.context = self.rpc("browsingContext.getTree", {})["contexts"][0]["context"]
            self.ws.settimeout(10)
            self.navigate(fixture.url + "/bootstrap.html")
            self.js("""navigator.serviceWorker.register('/radio/service-worker.js').then(() => {
                return new Promise((resolve, reject) => {
                    const stop = setTimeout(() => reject(Error('worker did not activate')), 8000);
                    const check = async () => {
                        const reg = await navigator.serviceWorker.getRegistration('/radio/');
                        if (reg?.active?.state === 'activated') { clearTimeout(stop); resolve(true); }
                        else setTimeout(check, 50);
                    };
                    check();
                });
            })""")
            self.navigate(fixture.url + "/radio/")
            wait_for(lambda: self.js("""Boolean(navigator.serviceWorker.controller &&
                navigator.serviceWorker.controller.scriptURL.endsWith('/radio/service-worker.js') &&
                typeof audioPlayer !== 'undefined' && document.querySelector('.song'))"""), what="controlled V1")
            self.js("""audioPlayer.muted = true; audioPlayer.volume = 0.37;
                window.mediaWitness = [];
                for (const type of ['durationchange','ended','error','waiting','stalled','seeked']) {
                    audioPlayer.addEventListener(type, () => mediaWitness.push(
                        [type, audioPlayer.currentTime, audioPlayer.duration, audioPlayer.playbackRate]));
                } void 0""")
        except BaseException:
            self.close()
            raise

    def rpc(self, method, params):
        self.next_id += 1
        self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("id") != self.next_id:
                continue
            if "error" in r:
                raise RuntimeError(f"{method}: {r['error']}: {r.get('message', '')}")
            return r["result"]

    def navigate(self, url):
        if self.engine == "firefox":
            self.rpc("browsingContext.navigate", {"context": self.context, "url": url, "wait": "complete"})
        else:
            self.rpc("Page.navigate", {"url": url})

    def js(self, code):
        if self.engine == "firefox":
            r = self.rpc("script.evaluate", {"expression": code, "target": {"context": self.context},
                                            "awaitPromise": True})
            if r["type"] != "success":
                raise RuntimeError(r["exceptionDetails"])
            return r["result"].get("value")
        r = self.rpc("Runtime.evaluate", {"expression": code, "returnByValue": True, "awaitPromise": True,
                                         "userGesture": True})
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"]["text"] + " " + str(r["result"].get("description")))
        return r["result"].get("value")

    def record(self):
        return json.loads(self.js("""JSON.stringify({t: audioPlayer.currentTime, paused: audioPlayer.paused,
            seeking: audioPlayer.seeking, track: new URL(audioPlayer.src, location.href).pathname.split('/').pop(),
            retryURL: new URL(audioPlayer.src, location.href).search, volume: audioPlayer.volume,
            repeat: isRepeatOn, shuffle: isShuffled, index: currentSongIndex, rate: audioPlayer.playbackRate,
            queue: (isShuffled ? shuffledPlaylist : currentPlaylist).map(s => s.id).join(','),
            counts: Object.fromEntries(Object.entries(fixtureCounts).filter(([k]) => k.startsWith('playCounts/'))),
            mediaError: audioPlayer.error?.code, mediaState: audioPlayer.readyState,
            errors: fixtureErrors,
            recovery: document.querySelector('#streamRecoveryStatus')?.textContent || ''})"""))

    def click(self, selector):
        # Trusted mouse input on the actual player controls in both engines.
        data = self.js(f"""JSON.stringify((() => {{ const el = document.querySelector({json.dumps(selector)});
            el.scrollIntoView({{block:'center'}}); const r = el.getBoundingClientRect();
            return [Math.round(r.x + r.width/2), Math.round(r.y + r.height/2)];
        }})())""")
        x, y = json.loads(data)
        if self.engine == "firefox":
            self.rpc("input.performActions", {"context": self.context, "actions": [{
                "type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"},
                "actions": [{"type": "pointerMove", "x": x, "y": y, "duration": 0},
                            {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}],
            }]})
        else:
            for event in ("mousePressed", "mouseReleased"):
                self.rpc("Input.dispatchMouseEvent", {"type": event, "x": x, "y": y, "button": "left",
                                                      "clickCount": 1})

    def play(self, name):
        # Same V1 function the song row dispatches, with the full real queue.
        self.js(f"playSong(currentPlaylist.findIndex(s => s.id === {json.dumps(name)})); void 0")
        wait_for(lambda: self.record()["counts"].get("playCounts/" + name) == 1,
                 what=f"fixture first start {name}")
        wait_for(lambda: self.record()["t"] > .25, what="media advancing")

    def close(self):
        if getattr(self, "ws", None):
            with suppress(Exception):
                self.ws.close(timeout=.25)
        if self.proc.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=3)
        self.log.close()
        self.temp.cleanup()


def observe_stall(b, minimum, timeout=78):
    start = time.monotonic()
    last = -1
    flat = None
    while time.monotonic() - start < timeout:
        t = b.record()["t"]
        if t >= minimum:
            if abs(t - last) > .05:
                flat, last = time.monotonic(), t
            elif flat is not None and time.monotonic() - flat >= 5.7:
                return t
        time.sleep(.2)
    raise AssertionError(f"no sustained flat clock above {minimum}; last={b.record()['t']}")


def preserved(before, after):
    for key in ("track", "volume", "repeat", "shuffle", "index", "queue", "counts", "rate"):
        assert before[key] == after[key], (key, before[key], after[key])


def run(engine, variant, case):
    name = "sickomode" if case in {"210", "brief", "healthy"} else "euphoria"
    f = Fixture(variant, name)
    b = None
    try:
        if case not in {"healthy", "cache"}:
            f.mode = "stall"
        b = Browser(engine, f)
        if case == "cache":
            spec = """(async () => {
                for (let i = 0; i < 3; i++) {
                    const r = await fetch('/radio/audio/euphoria.mp3?__fwmc_retry=cache-test-' + i);
                    if (!r.ok || r.status !== 200) throw Error('expected 200 cache control');
                    await r.arrayBuffer();
                }
                const keys = (await Promise.all((await caches.keys()).map(async n =>
                    (await (await caches.open(n)).keys()).map(r => r.url)))).flat();
                return !keys.some(x => new URL(x).searchParams.has('__fwmc_retry'));
            })()"""
            assert b.js(spec), "retry responses entered CacheStorage"
            assert len(f.retry_requests()) == 3
            return {"requests": 3, "cached": False}
        b.play(name)
        if name == "sickomode":
            b.js("audioPlayer.currentTime = 203; void 0")
        elif case == "240":
            b.js("audioPlayer.playbackRate = 2; audioPlayer.currentTime = 232; void 0")
        else:
            b.js("audioPlayer.currentTime = 232; void 0")
        if case == "healthy":
            wait_for(lambda: b.record()["t"] > 211, what="healthy crossing cutoff")
            b.click("#playPauseBtn")
            point = b.record()["t"]
            time.sleep(.5)
            assert b.record()["paused"] and abs(b.record()["t"] - point) < .1
            b.click("#playPauseBtn")
            wait_for(lambda: b.record()["t"] > point + .5, what="healthy resume")
            assert not f.retry_requests()
            assert not b.record()["recovery"]
            return {"time": b.record()["t"], "counts": b.record()["counts"]}
        if case == "brief":
            wait_for(lambda: b.record()["t"] > 209, what="brief stall near cutoff")
            time.sleep(1.4)
            assert f.held and not b.record()["recovery"]
            f.heal.set()
            wait_for(lambda: b.record()["t"] > 211, what="brief stall heals on same response")
            assert not f.retry_requests()
            assert b.record()["counts"] == {"playCounts/sickomode": 1}
            return {"time": b.record()["t"], "held": f.held}
        t = observe_stall(b, 207 if name == "sickomode" else 236)
        assert f.held
        before = b.record()
        if variant == "old":
            f.mode = "plain" if case == "240" else "stall"
            b.click("#playPauseBtn")
            b.click("#playPauseBtn")
            time.sleep(3.2)
            stuck = b.record()
            assert abs(t - stuck["t"]) < .5 and not stuck["paused"] and not f.retry_requests(), (t, stuck)
            b.click("#nextBtn")
            wait_for(lambda: b.record()["track"] != before["track"] and b.record()["t"] > .6,
                     what="baseline Next escapes")
            return {"stuck": stuck["t"], "next": b.record()["track"], "next_time": b.record()["t"]}
        assert "stall" in before["recovery"].lower(), before
        if case in {"210", "240"}:
            f.mode = "plain"
            if case == "240":
                # Exercise selected queue, repeat and rate preservation.
                b.js("shuffledPlaylist = [...currentPlaylist]; isShuffled = true; isRepeatOn = true; void 0")
            before = b.record()
            if case == "210":
                b.click("#playPauseBtn")
                assert b.record()["paused"]
                b.click("#playPauseBtn")
            else:
                b.click("#retryStreamBtn")
            advanced = wait_for(lambda: (r if (r := b.record())["t"] > t + 1 and
                                          "recover" not in r["recovery"].lower() else None),
                                seconds=17, what="same-song sustained advance")
            assert advanced["t"] < t + 12 and any(r[2] for r in f.retry_requests())
            preserved(before, advanced)
            wait_for(lambda: b.record()["t"] > (260 if case == "240" else t + 3),
                     seconds=18, what="keeps advancing after recovery")
            return {"stuck": t, "advanced": b.record()["t"], "counts": advanced["counts"],
                    "ranges": len(f.retry_requests())}
        if case in {"offline", "timeout"}:
            f.mode = "offline" if case == "offline" else "hold"
            b.click("#retryStreamBtn")
            wait_for(lambda: "connection" in b.record()["recovery"].lower(), seconds=17, what="offline retry notice")
            failed = b.record()
            assert failed["index"] == before["index"] and failed["paused"] and not failed["track"]
            queries = {r[1] for r in f.retry_requests()}
            assert len(queries) == 1, queries
            held = len(f.retry_requests())
            time.sleep(1.25)
            assert len(f.retry_requests()) == held, "automatic retry"
            f.mode = "plain"
            b.click("#playPauseBtn")
            advanced = wait_for(lambda: (r if (r := b.record())["t"] > t + 1 and not r["recovery"] else None),
                                seconds=17, what="explicit retry after offline")
            preserved(before, advanced)
            assert len({r[1] for r in f.retry_requests()}) == 2
            return {"stuck": t, "advanced": advanced["t"], "queries": 2}
        f.mode = "hold"
        b.click("#retryStreamBtn")
        wait_for(f.retry_requests, what="pending retry")
        if case == "skip":
            b.click("#nextBtn")
            wait_for(lambda: b.record()["track"] != before["track"] and b.record()["t"] > .6,
                     what="skip during retry")
            next_track = b.record()["track"]
            f.gate.set()
            time.sleep(1.1)
            after = b.record()
            assert after["track"] == next_track and not after["recovery"]
            assert after["counts"].get("playCounts/" + name) == 1
            return {"next": next_track, "time": after["t"]}
        if case == "pause":
            b.click("#playPauseBtn")
            f.gate.set()
            time.sleep(1.3)
            assert b.record()["paused"] and b.record()["counts"] == before["counts"]
            return {"paused": True}
        if case == "seek":
            b.click("#skip10BackBtn")
            f.gate.set()
            time.sleep(1.3)
            assert b.record()["paused"] and b.record()["counts"] == before["counts"]
            assert b.record()["t"] < t - 8, "stale restoration overwrote manual seek"
            return {"time": b.record()["t"]}
        raise AssertionError(case)
    except Exception:
        if b:
            with suppress(Exception):
                last = b.record()
                del last["queue"]
                print(json.dumps({"fixture": engine, "case": case, "last": last,
                                  "events": json.loads(b.js("JSON.stringify(mediaWitness.slice(-16))")),
                                  "requests": f.requests, "denied_browser_requests": len(f.blocked)}), flush=True)
        raise
    finally:
        if b:
            b.close()
        f.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--engine", required=True, choices=("chrome", "firefox"))
    p.add_argument("--variant", default="new", choices=("old", "new"))
    p.add_argument("cases", nargs="+", choices=("210", "240", "brief", "healthy", "offline",
                                               "timeout", "skip", "pause", "seek", "cache"))
    args = p.parse_args()
    for case in args.cases:
        print(json.dumps(dict(engine=args.engine, variant=args.variant, case=case,
                              result=run(args.engine, args.variant, case))), flush=True)
