# -*- coding: utf-8 -*-
"""محاكاة شبكة سيئة أمام المحرك الحقيقي، بلا جهاز صوت.

يخدم هذا الملف بثاً MP3 حقيقياً من قرص محلي بسرعة محدودة، ويستبدل جهاز
الصوت بمستهلك يسحب من المخزن بسرعة الزمن الحقيقي. ثم يقيس ما يشتكي منه
المستخدم: كم ثانية حتى أول صوت، وكم ثانية في المخزن أثناء التشغيل، وكم
مرة نفد المخزن، وكم مرة أعاد الاتصال.
"""

import http.server
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import radio_engine as re_mod  # noqa: E402

SAMPLE_RATE = 44100
FRAME_BYTES = 4
REALTIME_BYTES_PER_SECOND = SAMPLE_RATE * FRAME_BYTES


def make_mp3(path, seconds=40, kbps=64):
    if os.path.exists(path) and os.path.getsize(path) > 1000:
        return path
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
         "-t", str(seconds), "-b:a", "%dk" % kbps, "-f", "mp3", path],
        check=True)
    return path


class ThrottledServer:
    """خادم HTTP يرسل الملف بمعدل محدد، ويمكن أن يتوقف عن الإرسال فترات."""

    def __init__(self, path, rate_bytes_per_second, stall_every=0.0, stall_for=0.0):
        self.data = open(path, "rb").read()
        self.rate = rate_bytes_per_second
        self.stall_every = stall_every
        self.stall_for = stall_for
        self.sent = 0
        self.stalls = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("icy-name", "sim station")
                self.send_header("icy-br", "64")
                self.end_headers()
                chunk = max(512, int(outer.rate / 20.0))
                started = time.time()
                pos = 0
                last_stall = started
                try:
                    while True:
                        now = time.time()
                        if outer.stall_every and now - last_stall > outer.stall_every:
                            outer.stalls += 1
                            last_stall = now
                            time.sleep(outer.stall_for)
                            continue
                        due = int((now - started) * outer.rate) - pos
                        if due < chunk:
                            time.sleep(0.02)
                            continue
                        piece = outer.data[pos:pos + chunk]
                        if not piece:
                            pos = 0
                            continue
                        self.wfile.write(piece)
                        self.wfile.flush()
                        pos += len(piece)
                        outer.sent += len(piece)
                except Exception:
                    return

        self.httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class DeviceSim:
    """بديل جهاز الصوت: يسحب من المخزن بسرعة الزمن الحقيقي."""

    def __init__(self, fifo, chunk_seconds=0.1):
        self.fifo = fifo
        self.chunk = int(REALTIME_BYTES_PER_SECOND * chunk_seconds)
        self.stop = threading.Event()
        self.underruns = 0
        self.consumed = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        warm = time.time() + 1.0
        while not self.stop.is_set():
            if time.time() > warm and self.fifo.level() < self.chunk:
                self.underruns += 1
            self.fifo.pop(self.chunk)
            self.consumed += self.chunk
            time.sleep(0.1)

    def start(self):
        self.thread.start()


def run_case(name, rate_ratio, stall_every=0.0, stall_for=0.0, seconds=12.0, kbps=64,
             policy_start=5.0, frozen=False):
    mp3 = make_mp3(os.path.join("/tmp", "sim-%d.mp3" % kbps), 40, kbps)
    nominal = kbps * 1000 // 8
    statuses = []
    logs = []
    stats = []
    state = {"first_sound": None, "t0": None}

    engine = re_mod.RadioEngine(
        log=lambda m: logs.append(m),
        on_status=lambda t: statuses.append((time.time(), t)),
        on_now_playing=lambda t: None,
        on_stats=lambda *a: stats.append((time.time(),) + a),
    )
    engine.prebuffer = 5
    if os.environ.get("SIM_PREBUFFER"):
        re_mod.PREBUFFER_SECONDS = float(os.environ["SIM_PREBUFFER"])
    engine.policy = re_mod.BufferPolicy(policy_start)
    if frozen:
        engine.policy.STEP_UP = 1.0
        engine.policy.STEP_DOWN = 1.0

    def fake_start_device(fifo):
        # لا جهاز هنا: نبدأ المستهلك ونعلن أول صوت.
        sim = DeviceSim(fifo)
        sim.start()
        state["first_sound"] = time.time() - state["t0"]
        state["device"] = sim
        engine._device = object()
        engine._starting = False

    engine._start_device = fake_start_device

    with ThrottledServer(mp3, nominal * rate_ratio, stall_every, stall_for) as server:
        engine.station = {
            "name": "محاكاة",
            "url_resolved": "http://127.0.0.1:%d/stream.mp3" % server.port,
            "bitrate": kbps,
            "codec": "mp3",
        }
        state["t0"] = time.time()
        engine.play(engine.station)
        deadline = time.time() + seconds
        fills = []
        while time.time() < deadline:
            time.sleep(0.5)
            if state["first_sound"] is not None:
                fills.append(round(engine._fill_seconds(), 1))
        sim = state.get("device")
        engine.stop()
        if sim is not None:
            sim.stop.set()
        result = {
            "case": name,
            "first_sound_s": None if state["first_sound"] is None else round(state["first_sound"], 1),
            "fills": fills[:10],
            "min_fill": min(fills) if fills else None,
            "underruns": sim.underruns if sim else None,
            "target": round(engine.policy.target, 1),
            "target_start": round(engine.policy.start_target, 1),
            "grows": engine.policy.grows,
            "reconnects": engine.reconnects,
            "statuses": [t for _, t in statuses][-4:],
        }
    return result


def main():
    if not shutil_which("ffmpeg"):
        print("ffmpeg غير موجود: لا يمكن توليد البث")
        return 1
    cases = [
        ("رابط سليم 1.3x", dict(rate_ratio=1.3)),
        ("رابط بطيء 0.7x", dict(rate_ratio=0.7)),
        ("متقطع 5 ث كل 6 ث، هدف ثابت 5 ث (سلوك قديم)",
         dict(rate_ratio=1.5, stall_every=6.0, stall_for=5.0, frozen=True)),
        ("متقطع 5 ث كل 6 ث، هدف متعلَّم 9 ث (بعد التكيّف)",
         dict(rate_ratio=1.5, stall_every=6.0, stall_for=5.0, policy_start=9.0)),
    ]
    out = []
    for name, kwargs in cases:
        out.append(run_case(name, **kwargs))
    print("")
    for r in out:
        print("=== %s ===" % r["case"])
        print("  أول صوت: %s ث | أقل مخزن: %s ث | نفاد: %s | الهدف %s من %s | توسيع %s | إعادة اتصال %s"
              % (r["first_sound_s"], r["min_fill"], r["underruns"], r["target"],
                 r["target_start"], r["grows"], r["reconnects"]))
        print("  المخزن عبر الزمن: %s" % r["fills"])
        print("  آخر الحالات: %s" % " | ".join(r["statuses"]))
    return 0


def shutil_which(name):
    for path in os.environ.get("PATH", "").split(os.pathsep):
        candidate = os.path.join(path, name)
        if os.path.exists(candidate):
            return candidate
    return None


if __name__ == "__main__":
    sys.exit(main())
