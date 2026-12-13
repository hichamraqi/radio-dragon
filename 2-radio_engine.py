# -*- coding: utf-8 -*-
"""محرك التشغيل والتسجيل لراديو التنين.

قواعد التصميم:
- اتصال شبكي واحد فقط لكل محطة، ولا اتصال ثانٍ للتخزين ولا للتسجيل.
- التسجيل يأخذ نفس البايتات من نفس الاتصال، فلا يزيد الاستهلاك.
- فك الترميز في خيط منفصل، والمخزن المؤقت للصوت (PCM) أمام الجهاز،
  فخيط الصوت لا ينتظر الشبكة ولا يشغّل أي كود بايثون ثقيل.
- إعادة الاتصال في مكانها: الجهاز والمخزن يبقيان، ويتصل المصدر من جديد فقط.
"""

import re
import socket
import ssl
import threading
import time
import urllib.parse

import miniaudio

UA = "RadioDragon/1.0"
CONNECT_TIMEOUT = 8.0
READ_TIMEOUT = 4.0
SAMPLE_RATE = 44100
CHANNELS = 2
SAMPLE_WIDTH = 2
FRAME_BYTES = CHANNELS * SAMPLE_WIDTH
MONITOR_INTERVAL = 0.25
REBUILD_COOLDOWN = 3.0
# المخزن: سعة كبيرة للبايتات المشفّرة، وهدف متغيّر يقرّره BufferPolicy.
RING_SECONDS = 120.0
PCM_BUFFER_SECONDS = 30.0
# أول صوت: ثلاثون ثانية في المخزن قبل أن يُسمع شيء، في كل مرة.
# القرار للمستخدم: يفضّل الانتظار على التقطيع، فلا سقف ولا بدء مبكر.
# القيمة قابلة للتغيير من البرنامج نفسه (Ctrl+T)، والحدّان 5 و60.
PREBUFFER_SECONDS = 20.0
PREBUFFER_MIN = 5.0
PREBUFFER_MAX = 60.0
# إن لم يصل شيء إطلاقاً بعد هذا، فالمحطة لا ترسل: خطأ صريح بدل انتظار أبدي.
# أقصى انتظار قبل أن يبدأ الصوت بما وصل: الصمت أسوأ من التقطيع.
# كان الانتظار بلا سقف، فخط ضعيف يعني ألا يُسمع شيء أبداً.
PREBUFFER_CEILING_SECONDS = 30.0
PREBUFFER_CEILING_MIN = 5.0
PREBUFFER_CEILING_MAX = 120.0
PREBUFFER_GIVE_UP = 180.0
# بعد هذا العدد من الإخفاقات المتتالية على الرابط نفسه، نجرّب رابطاً آخر للمحطة.
MIRROR_AFTER = 3
# حدود الجودة: 8 أقل ما يدعمه MP3، ولا صيغة صوت تعمل تحته في البث الإذاعي.
QUALITY_MIN = 8
QUALITY_MAX = 128


class StreamClosed(Exception):
    pass


class BufferPolicy:
    """هدف المخزن بالثواني، يتعلّم من الشبكة بدل رقم ثابت.

    كل نفاد للمخزن يعني أن الهدف أصغر من تقلّب الرابط، فيكبر.
    وكل فترة سليمة طويلة تعني أن الرابط يتحمّل، فيصغر الهدف حتى يبقى
    الانتقال بين المحطات سريعاً.
    """

    # الأرضية عالية عمداً: هدف صغير جداً يعود بالنفاد، وهو ما جاء المستخدم يشتكي منه.
    MIN = 10.0
    MAX = 30.0
    STEP_UP = 1.6
    STEP_DOWN = 0.85
    HEALTHY_SECONDS = 25.0
    # التوسيع لا يتكرر مع كل نداء: نفاد واحد يعني خطوة واحدة.
    # في سجل المستخدم كبّر الهدف ثلاث مرات في 80 مللي ثانية لأن كل نداء كان
    # يكبّره، والهدف وصل 30 بلا سبب. القاعدة الآن: خطوة واحدة لكل نوبة نفاد،
    # وبعدها لا توسيع حتى يمتلئ المخزن من جديد ويستقر.
    GROW_COOLDOWN = 25.0
    RECOVER_FRACTION = 0.9

    def __init__(self, start=5.0):
        try:
            start = float(start)
        except (TypeError, ValueError):
            start = 5.0
        self.target = min(self.MAX, max(self.MIN, start))
        self.start_target = self.target
        self.underruns = 0
        self.grows = 0
        self.shrinks = 0
        self.healthy_since = time.time()
        self.last_underrun = 0.0
        self.last_grow = 0.0
        self.recovering = False

    def on_underrun(self, now=None):
        """نفاد واحد = خطوة توسيع واحدة على الأكثر.

        النداءات المتكررة أثناء النوبة نفسها تُحسب نفاداً، لكنها لا تكبّر الهدف:
        إما لأننا ما زلنا نتعافى من التوسيع السابق، أو لأن المدة الدنيا بين
        خطوتين لم تنقضِ بعد.
        """
        now = time.time() if now is None else now
        self.underruns += 1
        self.last_underrun = now
        self.healthy_since = now
        if self.recovering:
            return False
        if now - self.last_grow < self.GROW_COOLDOWN:
            return False
        before = self.target
        self.target = min(self.MAX, max(self.MIN, self.target * self.STEP_UP + 1.0))
        if self.target > before:
            self.grows += 1
            self.last_grow = now
            self.recovering = True
            return True
        return False

    def note_fill(self, fill, now=None):
        """يُبلَّغ بمستوى المخزن كل دورة: التعافي انتهى حين يقترب من الهدف."""
        if self.recovering and fill >= self.target * self.RECOVER_FRACTION:
            self.recovering = False
            self.healthy_since = time.time() if now is None else now

    def on_healthy(self, now=None):
        now = time.time() if now is None else now
        if now - self.healthy_since < self.HEALTHY_SECONDS:
            return False
        before = self.target
        self.target = max(self.MIN, self.target * self.STEP_DOWN)
        self.healthy_since = now
        if self.target < before:
            self.shrinks += 1
            return True
        return False

    def describe(self):
        return "الهدف %.0f ث (نفاد %d، توسيع %d، تضييق %d)" % (
            self.target, self.underruns, self.grows, self.shrinks)


class RingBuffer:
    """بايتات البث المشفّرة، بسعة محدودة تمنع التحميل الزائد على الشبكة."""

    def __init__(self, capacity):
        self.capacity = max(1, int(capacity))
        self._data = bytearray()
        self._cv = threading.Condition()
        self.closed = False

    def push(self, chunk):
        if not chunk:
            return
        with self._cv:
            while len(self._data) >= self.capacity and not self.closed:
                self._cv.wait(0.25)
            if self.closed:
                return
            self._data += chunk
            self._cv.notify_all()

    def read(self, n, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        with self._cv:
            while not self._data:
                if self.closed:
                    raise StreamClosed()
                if deadline is None:
                    self._cv.wait(0.5)
                else:
                    left = deadline - time.time()
                    if left <= 0:
                        return b""
                    self._cv.wait(min(left, 0.5))
            take = bytes(self._data[:n])
            del self._data[:n]
            self._cv.notify_all()
            return take

    def size(self):
        with self._cv:
            return len(self._data)

    def close(self):
        with self._cv:
            self.closed = True
            self._cv.notify_all()


class IcyConnection:
    """اتصال HTTP واحد ببث ICY: يفصل بيانات التعريف ويعيد الصوت الصافي."""

    def __init__(self, url, meta_cb=None, connect_timeout=CONNECT_TIMEOUT,
                 read_timeout=READ_TIMEOUT):
        self.url = url
        self.meta_cb = meta_cb
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.sock = None
        self.f = None
        self.metaint = 0
        self.audio_left = 0
        self.meta_left = 0
        self.content_type = ""
        self.icy_name = ""
        self.icy_br = 0
        self.buf = b""

    def open(self):
        self._connect(self.url, 0)
        return self

    def _connect(self, url, redirects):
        if redirects > 5:
            raise IOError("تحويلات كثيرة جداً في الرابط")
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https"):
            raise IOError("رابط غير مدعوم: %s" % u.scheme)
        host = u.hostname
        port = u.port or (443 if u.scheme == "https" else 80)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        s = socket.create_connection((host, port), timeout=self.connect_timeout)
        if u.scheme == "https":
            s = ssl.create_default_context().wrap_socket(s, server_hostname=host)
        s.settimeout(self.read_timeout)
        req = ("GET %s HTTP/1.0\r\nHost: %s\r\nUser-Agent: %s\r\n"
               "Accept: */*\r\nIcy-MetaData: 1\r\nConnection: close\r\n\r\n"
               % (path, host, UA))
        s.sendall(req.encode("latin-1"))
        f = s.makefile("rb")
        status = f.readline().decode("latin-1", "replace").strip()
        m = re.match(r"HTTP/\d\.\d\s+(\d{3})", status)
        code = int(m.group(1)) if m else 0
        headers = {}
        while True:
            line = f.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
            k, _, v = line.decode("latin-1", "replace").partition(":")
            headers[k.strip().lower()] = v.strip()
        if code in (301, 302, 303, 307, 308) and "location" in headers:
            loc = headers["location"]
            if not loc.startswith("http"):
                loc = urllib.parse.urljoin(url, loc)
            self._shut(s)
            return self._connect(loc, redirects + 1)
        if code != 200:
            self._shut(s)
            raise IOError("الخادم رفض الاتصال (HTTP %s)" % code)
        ctype = headers.get("content-type", "").lower()
        low = url.lower()
        if (any(t in ctype for t in ("mpegurl", "x-scpls", "scpls"))
                or low.endswith((".m3u", ".pls", ".m3u8"))):
            body = f.read(4096).decode("utf-8", "replace")
            self._shut(s)
            inner = self._first_url(body)
            if inner:
                return self._connect(inner, redirects + 1)
            raise IOError("قائمة تشغيل بدون رابط داخلها")
        self.content_type = ctype
        self.icy_name = headers.get("icy-name", "")
        try:
            self.icy_br = int(headers.get("icy-br", "0") or 0)
        except ValueError:
            self.icy_br = 0
        try:
            self.metaint = int(headers.get("icy-metaint", "0") or 0)
        except ValueError:
            self.metaint = 0
        self.audio_left = self.metaint
        self.meta_left = 0
        self.sock = s
        self.f = f

    @staticmethod
    def _shut(sock):
        try:
            sock.close()
        except Exception:
            pass

    @staticmethod
    def _first_url(body):
        for line in body.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("file"):
                line = line.split("=", 1)[-1].strip()
            if line.startswith("http"):
                return line
        return ""

    def _fill(self, n):
        while len(self.buf) < n:
            chunk = self.f.read(8192)
            if not chunk:
                raise IOError("انتهى البث من الخادم")
            self.buf += chunk

    def read_audio(self, n):
        out = bytearray()
        while len(out) < n:
            if self.metaint:
                if self.meta_left:
                    need = self.meta_left
                    self._fill(need)
                    blk = self.buf[:need]
                    self.buf = self.buf[need:]
                    self.meta_left = 0
                    self._parse_meta(blk)
                    continue
                want = min(self.audio_left, n - len(out))
                self._fill(want)
                out += self.buf[:want]
                self.buf = self.buf[want:]
                self.audio_left -= want
                if self.audio_left == 0:
                    self._fill(1)
                    ln = self.buf[0] * 16
                    self.buf = self.buf[1:]
                    self.audio_left = self.metaint
                    self.meta_left = ln
            else:
                self._fill(1)
                take = min(8192, n - len(out), len(self.buf))
                out += self.buf[:take]
                self.buf = self.buf[take:]
        return bytes(out)

    def _parse_meta(self, blk):
        txt = blk.rstrip(b"\x00").decode("utf-8", "replace")
        m = re.search(r"StreamTitle='(.*?)';", txt, re.S)
        if m:
            title = m.group(1).strip()
            if title and self.meta_cb:
                self.meta_cb(title)

    def close(self):
        for obj in (self.f, self.sock):
            try:
                if obj:
                    obj.close()
            except Exception:
                pass
        self.f = None
        self.sock = None


def align_frame(data, codec):
    """يقصّ البايتات حتى أول إطار سليم، فلا يبدأ المفكك في منتصف إطار بعد إعادة الاتصال."""
    if not data:
        return data
    if codec == "ogg":
        idx = data.find(b"OggS")
        return data[idx:] if idx > 0 else data
    for i in range(min(len(data) - 1, 8192)):
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            return data[i:]
    return data



# ---------------- الجودة والروابط البديلة ----------------
# المحطة الواحدة قد تكون في الدليل بعدة نسخ: 128 و64 و32 كيلوبت، ولكل نسخة رابط.
# الجودة التي يختارها المستخدم تعني: شغّل النسخة المطابقة إن وُجدت، وإلا أقرب نسخة
# أقل منها. ولا نخفض ولا نرفع بلا إخبار: كل تغيير عن النسخة المختارة يُعلن.


def station_bitrate(station):
    try:
        return int((station or {}).get("bitrate") or 0)
    except (TypeError, ValueError):
        return 0


def station_group_key(station):
    """مفتاح يجمع نسخ المحطة نفسها: الاسم بلا سرعة، والدولة."""
    name = ((station or {}).get("name") or "").strip().lower()
    name = re.sub(r"\b\d{1,3}\s*(k|kbps|kb/s|kbit)\b", " ", name)
    name = re.sub(r"[\s\-_.]+", " ", name).strip()
    return (name, ((station or {}).get("countrycode") or "").upper())


def _pick_best(items):
    def key(s):
        codec = (s.get("codec") or "").lower()
        return (0 if codec == "mp3" else 1,
                0 if s.get("url_resolved") else 1,
                -int(s.get("votes") or 0))
    return sorted(items, key=key)[0]


def pick_quality(station, stations, quality):
    """(المحطة المختارة, ملاحظة عربية قصيرة). صفر يعني تلقائي: لا تغيير."""
    if not station:
        return station, ""
    try:
        want = int(quality or 0)
    except (TypeError, ValueError):
        want = 0
    if want <= 0:
        return station, ""
    want = max(QUALITY_MIN, min(QUALITY_MAX, want))
    key = station_group_key(station)
    same = [s for s in (stations or [])
            if station_group_key(s) == key and s.get("url_resolved")]
    mine = station_bitrate(station)
    if len(same) <= 1:
        if mine and mine != want:
            return station, "المحطة تبثّ %d كيلوبت فقط" % mine
        return station, ""
    exact = [s for s in same if station_bitrate(s) == want]
    if exact:
        chosen = _pick_best(exact)
        if chosen.get("url_resolved") == station.get("url_resolved"):
            return station, ""
        return chosen, "جودة %d كيلوبت" % want
    below = [s for s in same if 0 < station_bitrate(s) < want]
    if below:
        top = max(station_bitrate(s) for s in below)
        chosen = _pick_best([s for s in below if station_bitrate(s) == top])
        return chosen, "أقرب جودة متاحة %d كيلوبت" % top
    if mine and mine != want:
        return station, "المحطة تبثّ %d كيلوبت فقط" % mine
    return station, ""


def alternate_urls(station, stations, limit=3):
    """روابط بديلة للمحطة نفسها، الأقرب سرعةً أولاً، بلا تكرار."""
    if not station:
        return []
    key = station_group_key(station)
    base = station.get("url_resolved") or ""
    base_br = station_bitrate(station)
    seen = set([base])
    out = []
    for s in stations or []:
        if station_group_key(s) != key:
            continue
        url = s.get("url_resolved") or ""
        if not url or url in seen:
            continue
        seen.add(url)
        out.append((abs(station_bitrate(s) - base_br), url))
    out.sort()
    return [u for _, u in out[:limit]]



class FillRateWatch:
    """هل يمتلئ المخزن أسرع من استهلاكه؟ وإلا فالمشكلة في الشبكة، لا في الحجم.

    يقيس ثواني الصوت المكتسبة في كل ثانية وقت حقيقي: واحد يعني لحاق البث،
    وأقل من واحد يعني أن الصوت يستهلك أسرع مما يصل، فيطول الانتظار.
    """

    WINDOW = 12.0
    SLOW = 0.85
    REPEAT = 90.0

    def __init__(self, now=None):
        self.started = time.time() if now is None else now
        self.samples = [(self.started, 0.0)]
        self.last_note = None

    def feed(self, fill, now=None):
        now = time.time() if now is None else now
        self.samples.append((now, float(fill)))
        self.samples = [(t, f) for t, f in self.samples if now - t <= self.WINDOW]
        if len(self.samples) < 2:
            return ""
        t0, f0 = self.samples[0]
        span = now - t0
        if span < self.WINDOW * 0.8:
            return ""
        rate = (fill - f0) / span
        if rate >= self.SLOW:
            return ""
        if self.last_note is not None and now - self.last_note < self.REPEAT:
            return ""
        self.last_note = now
        return ("الشبكة أبطأ من البث: المخزن يمتلئ بنسبة %.0f%% من سرعة الصوت، "
                "فالانتظار يطول. جرّب محطة أخرى أو جودة أقل." % (max(0.0, rate) * 100))


class StreamReader(threading.Thread):
    """اتصال واحد، يعيد فتحه عند الانقطاع، ويكتب الصوت في المخزن بلا توقف."""

    def __init__(self, url, ring, codec, on_meta, on_state, recorder, on_bytes,
                 urls=None):
        super().__init__(daemon=True)
        self.urls = [url] + [u for u in (urls or []) if u and u != url]
        self.url_index = 0
        self.url_fails = 0
        self.url = url
        self.ring = ring
        self.codec = codec
        self.on_meta = on_meta
        self.on_state = on_state
        self.recorder = recorder
        self.on_bytes = on_bytes
        self.connected = False
        self.attempts = 0
        self.reconnects = 0
        self.stream_meta = {}
        self._halt = threading.Event()
        self._retry_now = threading.Event()
        self._need_align = False
        self.connected_at = 0.0

    def stop(self):
        self._halt.set()
        self._retry_now.set()

    def retry_now(self):
        """لا تنتظر التراجع: المستخدم ينتظر صوتاً الآن."""
        self._retry_now.set()

    def run(self):
        backoff = 1.0
        while not self._halt.is_set():
            conn = None
            try:
                conn = IcyConnection(self.url, meta_cb=self.on_meta).open()
                self.connected = True
                self.connected_at = time.time()
                self.stream_meta = {
                    "content_type": conn.content_type,
                    "icy_name": conn.icy_name,
                    "icy_br": conn.icy_br,
                    "metaint": conn.metaint,
                }
                if self.attempts:
                    self.reconnects += 1
                    self.on_state("عاد الاتصال بالمحطة")
                else:
                    self.on_state("متصل")
                self.attempts = 0
                self.url_fails = 0
                self._retry_now.clear()
                while not self._halt.is_set():
                    data = conn.read_audio(4096)
                    if not data:
                        raise IOError("لا بيانات من الخادم")
                    if self._need_align:
                        data = align_frame(data, self.codec)
                        self._need_align = False
                    self.ring.push(data)
                    if self.recorder is not None:
                        try:
                            self.recorder.write(data)
                        except Exception:
                            self.recorder = None
                    self.on_bytes(len(data))
            except Exception as exc:
                self.connected = False
                self._need_align = True
                if self._halt.is_set() or self.ring.closed:
                    break
                self.attempts += 1
                self.url_fails += 1
                lasted = time.time() - (self.connected_at or time.time())
                if self.attempts == 1:
                    self.on_state("انقطع الاتصال، إعادة المحاولة")
                if conn is not None:
                    conn.close()
                # اتصال عاش طويلاً يعني أن المشكلة عارضة: ابدأ التراجع من جديد.
                # اتصال يموت فوراً يعني خادماً مزدحماً: ضاعف المهلة.
                if lasted > 20.0:
                    backoff = 1.0
                # رابط واحد لا يستجيب: بدّل إلى نسخة أخرى من المحطة قبل أن نستمر
                # في طرقه إلى ما لا نهاية.
                if self.url_fails >= MIRROR_AFTER and len(self.urls) > 1:
                    self.url_index = (self.url_index + 1) % len(self.urls)
                    self.url = self.urls[self.url_index]
                    self.url_fails = 0
                    backoff = 1.0
                    self.on_state("بديل %d من %d" % (self.url_index + 1, len(self.urls)))
                wait = min(backoff, 20.0)
                wait = wait * (0.85 + 0.3 * ((time.time() * 1000) % 100) / 100.0)
                self.on_state("انقطع الاتصال، محاولة بعد %.0f ث" % wait)
                self._retry_now.wait(wait)
                self._retry_now.clear()
                if self.attempts > 1:
                    backoff = min(backoff * 2.0, 20.0)
            else:
                if conn is not None:
                    conn.close()
        if conn is not None:
            conn.close()


class _RingSource(miniaudio.StreamableSource):
    """المفكك يقرأ من المخزن؛ ينتظر عند الفراغ ولا يعلن نهاية الملف."""

    def __init__(self, ring):
        self.ring = ring

    def read(self, num_bytes):
        return self.ring.read(num_bytes, timeout=None)

    def seek(self, offset, origin):
        return False

    def close(self):
        pass


class PcmFifo:
    """صوت مفكوك جاهز للجهاز. القراءة منه لا تنتظر أبداً."""

    def __init__(self, capacity):
        self.capacity = max(FRAME_BYTES * 1024, int(capacity))
        self._buf = bytearray()
        self._lock = threading.Lock()
        self.dropped = 0

    def push(self, data):
        with self._lock:
            self._buf += data
            extra = len(self._buf) - self.capacity
            if extra > 0:
                del self._buf[:extra]
                self.dropped += extra

    def pop(self, nbytes):
        with self._lock:
            if len(self._buf) >= nbytes:
                out = bytes(self._buf[:nbytes])
                del self._buf[:nbytes]
                return out
            out = bytes(self._buf) + b"\x00" * (nbytes - len(self._buf))
            self._buf.clear()
            return out

    def level(self):
        with self._lock:
            return len(self._buf)

    def clear(self):
        with self._lock:
            self._buf.clear()


def callback_generator(fifo):
    """مولّد الجهاز: نسخة بايتات فقط، بلا شبكة وبلا فك ترميز وبلا انتظار."""
    n = yield b""
    while True:
        n = yield fifo.pop(n * FRAME_BYTES)


class RadioEngine:
    """يشغّل محطة ويوقفها ويسجلها، ويختار جهاز الإخراج."""

    FORMATS = {
        "mp3": miniaudio.FileFormat.MP3,
        "ogg": miniaudio.FileFormat.VORBIS,
        "vorbis": miniaudio.FileFormat.VORBIS,
    }

    def __init__(self, log, on_status, on_now_playing, on_stats, on_audio_started=None):
        self.log = log
        self.on_status = on_status
        self.on_now_playing = on_now_playing
        self.on_stats = on_stats
        self.on_audio_started = on_audio_started
        self.device_name = ""
        self.opened_device = ("", "")
        self.resolve_note = ""
        self.prebuffer = int(PREBUFFER_SECONDS)
        # سقف الانتظار: بعده يبدأ الصوت بما في المخزن ويُعلن ذلك.
        self.ceiling = int(PREBUFFER_CEILING_SECONDS)
        self.max_buffer = RING_SECONDS
        # هدف المخزن يتعلّم من الشبكة، ويبقى معه بين المحطات.
        self.policy = BufferPolicy(self.prebuffer)
        self._fill = 0.0
        self.station = None
        self.reconnects = 0
        self.rebuilds = 0
        self.mirror_switches = 0
        self._alternates = []
        self._station_url = ""
        self.recording_path = None
        self._recorder = None
        self._ring = None
        self._reader = None
        self._fifo = None
        self._device = None
        self._devices_ref = None
        self._decoder = None
        self._decode_alive = False
        self._worker = None
        self._teardown = None
        self._starting = False
        self._slow_watch = None
        # رقم الجولة: يمنع مراقباً قديماً من العمل بعد بدء تشغيل جديد.
        self._epoch = 0
        self._t_press = None
        self._stop_evt = threading.Event()
        self._bytes_window = []
        self._stats_ignore_until = 0.0
        self._acc_bytes = 0
        self._acc_start = 0.0
        self._rate = 0.0
        self._rate_reports = 0
        self._now_playing = ""

    # ---------------- أجهزة الإخراج ----------------

    def devices(self):
        try:
            devs = miniaudio.Devices()
            names = [d["name"] for d in devs.get_playbacks()]
            self._devices_ref = devs
            return names
        except Exception as exc:
            self.log("تعذر قراءة أجهزة الإخراج: %s" % exc)
            return []

    def _resolve_device(self):
        if not self.device_name:
            return None, None
        try:
            devs = miniaudio.Devices()
            for d in devs.get_playbacks():
                if d["name"] == self.device_name:
                    return d["id"], devs
        except Exception as exc:
            self.log("تعذر تحديد جهاز الإخراج: %s" % exc)
        self.resolve_note = self.device_name
        self.log("جهاز الإخراج المختار (%s) غير موجود في قائمة miniaudio، سيُستخدم الافتراضي"
                 % self.device_name)
        return None, None

    # ---------------- التشغيل ----------------

    def playing(self):
        return self._device is not None or self._starting

    def _codec(self):
        codec = (self.station.get("codec") or "").strip().lower()
        if codec in self.FORMATS:
            return codec
        url = (self.station.get("url_resolved") or "").lower()
        return "ogg" if ".ogg" in url else "mp3"

    def _source_format(self):
        return self.FORMATS.get(self._codec(), miniaudio.FileFormat.MP3)

    def _bytes_per_second(self):
        try:
            kbps = int(self.station.get("bitrate") or 0)
        except (TypeError, ValueError):
            kbps = 0
        if kbps <= 0:
            kbps = 128
        return kbps * 1000 // 8

    def play(self, station, alternates=None):
        """يبدأ محطة. alternates روابط بديلة تُجرَّب إذا فشل الرابط الأول."""
        url = (station or {}).get("url_resolved") or ""
        if alternates is None:
            alternates = self._alternates if url == self._station_url else []
        self._alternates = [u for u in alternates if u]
        self._station_url = url
        self._t_press = time.perf_counter()
        self._request_stop(announce=False)
        self.station = station
        self.reconnects = 0
        self.rebuilds = 0
        self._now_playing = ""
        self._bytes_window = []
        self._stats_ignore_until = time.time() + 4.0
        self._acc_bytes = 0
        self._acc_start = 0.0
        self._rate = 0.0
        self._rate_reports = 0
        self._stop_evt.clear()
        self._epoch += 1
        self._starting = True
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def _run(self):
        epoch = self._epoch
        teardown = self._teardown
        if teardown is not None and teardown.is_alive():
            teardown.join(5.0)
        try:
            self._open_source()
            if not self._wait_prebuffer():
                return
            self._open_output()
            self._monitor(epoch)
        except Exception as exc:
            self.log("فشل التشغيل: %s" % exc)
            self.on_status("تعذر تشغيل المحطة: %s" % exc)
            self.stop()

    def _open_source(self):
        bps = self._bytes_per_second()
        self._ring = RingBuffer(int(bps * RING_SECONDS))
        self._reader = StreamReader(
            self.station["url_resolved"],
            self._ring,
            self._codec(),
            on_meta=self._meta,
            on_state=self._on_reader_state,
            recorder=self._recorder,
            on_bytes=self._count_bytes,
            urls=self._alternates,
        )
        self._reader.start()

    def _on_reader_state(self, text):
        if text.startswith("عاد الاتصال"):
            self._stats_ignore_until = time.time() + 4.0
            self._acc_bytes = 0
            self._acc_start = 0.0
            self.reconnects += 1
            self.on_status("عاد الاتصال بالمحطة (%d)" % self.reconnects)
        elif text.startswith("بديل"):
            self.mirror_switches += 1
            self.on_status("أجرّب رابطاً بديلاً للمحطة (%s)" % text.split(" ", 1)[-1])
        elif text.startswith("انقطع"):
            self.on_status("انقطع البث، جاري إعادة الاتصال…")
        else:
            self.on_status("المحطة: %s" % text)

    def _fill_seconds(self):
        """كم ثانية صوت أمامنا الآن: بايتات مشفّرة + صوت مفكوك في المخزن."""
        seconds = 0.0
        if self._fifo is not None:
            seconds += self._fifo.level() / float(SAMPLE_RATE * FRAME_BYTES)
        if self._ring is not None:
            seconds += self._ring.size() / float(max(1, self._bytes_per_second()))
        return seconds

    def _wait_prebuffer(self):
        """لا يبدأ الصوت قبل ثلاثين ثانية في المخزن، في كل مرة.

        كان الهدف خمس ثوان (ثم هدفاً متغيّراً مع سقف خمس عشرة ثانية لأول صوت)،
        فإما انتظار قصير ينتهي بتقطيع، أو بدء مبكر بمخزن ينفد. القرار الآن
        ثابت: ثلاثون ثانية قبل أول صوت، ولا بدء مبكر.
        """
        bps = self._bytes_per_second()
        try:
            target = float(self.prebuffer)
        except (TypeError, ValueError):
            target = PREBUFFER_SECONDS
        target = max(PREBUFFER_MIN, min(PREBUFFER_MAX, target))
        try:
            ceiling = float(self.ceiling)
        except (TypeError, ValueError):
            ceiling = PREBUFFER_CEILING_SECONDS
        ceiling = max(PREBUFFER_CEILING_MIN, min(PREBUFFER_CEILING_MAX, ceiling))
        started = time.time()
        last_status = 0.0
        watch = FillRateWatch(now=started)
        while not self._stop_evt.is_set():
            have = (self._ring.size() if self._ring else 0) / float(bps)
            slow = watch.feed(have)
            if slow:
                self.log("تخزين بطيء: %.1f ثانية بعد %.0f ثانية من الانتظار (المطلوب %.0f)"
                         % (have, time.time() - started, target))
                self.on_status(slow)
            if have >= target:
                self.log("اكتمل التخزين: %.1f ثانية قبل التشغيل (المطلوب %.0f)"
                         % (have, target))
                return True
            waited = time.time() - started
            if waited >= ceiling:
                # السقف: نبدأ بما وصل. الصمت الكامل أسوأ من التقطيع، والمخزن
                # يكبر وحده بعد البدء إن كانت الشبكة تتحمل.
                self.log("انقضى أقصى انتظار %.0f ثانية: أبدأ بالمخزن %.1f من %.0f"
                         % (ceiling, have, target))
                if have >= 1.0:
                    self.on_status("بدأت والمخزن %.0f من %.0f ثانية، سيكبر وحده"
                                   % (have, target))
                else:
                    self.on_status("بدأت والمخزن شبه فارغ (%.1f من %.0f ثانية)، سيكبر وحده"
                                   % (have, target))
                return True
            if waited > PREBUFFER_GIVE_UP:
                raise IOError(
                    "لم يصل صوت كافٍ من المحطة خلال %.0f ثانية (وصل %.1f من %.0f)، جرّب محطة أخرى"
                    % (waited, have, target))
            now = time.time()
            if now - last_status >= 0.5:
                last_status = now
                self.on_status("جاري التخزين: %.0f من %.0f ثانية" % (have, target))
            time.sleep(0.15)
        return False

    def _open_output(self):
        fifo = PcmFifo(int(SAMPLE_RATE * FRAME_BYTES * PCM_BUFFER_SECONDS))
        self._fifo = fifo
        self._decode_alive = True
        self._decoder = threading.Thread(target=self._decode_loop, args=(self._ring, fifo), daemon=True)
        self._decoder.start()
        self._start_device(fifo)

    def _start_device(self, fifo):
        device_id, devices = self._resolve_device()
        dev = miniaudio.PlaybackDevice(
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=CHANNELS,
            sample_rate=SAMPLE_RATE,
            buffersize_msec=200,
            device_id=device_id,
        )
        gen = callback_generator(fifo)
        next(gen)
        dev.start(gen)
        self._device = dev
        self._starting = False
        self._devices_ref = devices
        if self._t_press is not None:
            self.log("من ضغط الزر إلى الصوت: %.0f مللي" % ((time.perf_counter() - self._t_press) * 1000))
            self._t_press = None
        # أي جهاز فُتح فعلاً؟ يُعرف قبل إبلاغ الواجهة، لأن ضبط الصوت
        # يعتمد عليه: لا يُضبط مستوى جهاز لم نتحقق أنه جهاز التشغيل.
        opened = ""
        try:
            opened = miniaudio.ffi.string(dev._device.playback.name).decode("utf-8", "replace")
        except Exception:
            opened = ""
        self.opened_device = (opened or (self.device_name or "الافتراضي"), str(device_id or ""))
        self.log(
            "جهاز الصوت المفتوح: %s | المعرّف: %s | الخلفية: %s | المطلوب: %s"
            % (self.opened_device[0] or "؟", self.opened_device[1] or "افتراضي",
               getattr(dev, "backend", "؟"), self.device_name or "الافتراضي"))
        if self.on_audio_started is not None:
            try:
                self.on_audio_started()
            except Exception as exc:
                self.log("خطأ بعد بدء الصوت: %s" % exc)
        if self.resolve_note:
            note, self.resolve_note = self.resolve_note, ""
            self.on_status("الجهاز المختار «%s» غير متاح، شغّلت على الافتراضي" % note)
        name = self.station.get("name") or "محطة"
        self.on_status("يعمل: %s" % name)
        self.log("بدأ التشغيل: %s (%s)" % (name, self.station.get("url_resolved")))

    def _decode_loop(self, ring, fifo):
        """يفكّ الترميز ما دام التشغيل قائماً.

        كان يخرج من الحلقة عند أول انقطاع قصير في البيانات، فيراه المراقب ميتاً
        ويعيد بناء الصوت: إغلاق الجهاز وفتحه كل ربع ثانية. هذا كان التقطيع
        نفسه. الآن الانقطاع القصير يعني انتظاراً قصيراً، لا موتاً ولا إعادة بناء.
        """
        while not self._stop_evt.is_set():
            source = _RingSource(ring)
            try:
                stream = miniaudio.stream_any(
                    source,
                    source_format=self._source_format(),
                    output_format=miniaudio.SampleFormat.SIGNED16,
                    nchannels=CHANNELS,
                    sample_rate=SAMPLE_RATE,
                    frames_to_read=1024,
                )
                for frames in stream:
                    if self._stop_evt.is_set():
                        break
                    fifo.push(frames.tobytes())
            except Exception as exc:
                if self._stop_evt.is_set():
                    break
                self.log("انقطاع مؤقت في فك الترميز (لا إعادة بناء): %s" % exc)
                time.sleep(0.05)
                continue
            if self._stop_evt.is_set():
                break
            time.sleep(0.02)
        self._decode_alive = False

    def _monitor(self, epoch=None):
        quiet_since = None
        self._slow_watch = FillRateWatch()
        underrun_logged = False
        last_rebuild = 0.0
        dry_since = None
        last_dry_nudge = 0.0
        while not self._stop_evt.is_set():
            time.sleep(MONITOR_INTERVAL)
            if self._stop_evt.is_set():
                return
            if epoch is not None and epoch != self._epoch:
                # تشغيل جديد بدأ: هذا المراقب قديم، ولا يحق له تعديل الهدف.
                return
            if not self._decode_alive:
                if self._device is None or self._starting:
                    # لا جهاز صوت بعد: أثناء التخزين المؤقت أو الانتقال لا شيء نعيد بناءه.
                    continue
                if time.time() - last_rebuild < REBUILD_COOLDOWN:
                    # إعادة بناء واحدة لكل انقطاع، لا عاصفة كل ربع ثانية.
                    continue
                last_rebuild = time.time()
                self._rebuild_decoder()
                quiet_since = None
                continue
            fill = self._fill_seconds()
            self._fill = fill
            self.policy.note_fill(fill)
            slow = self._slow_watch.feed(fill)
            if slow:
                self.log("المخزن ينقص أثناء التشغيل: %.1f ثانية (الهدف %.0f)"
                         % (fill, self.policy.target))
                self.on_status(slow)
            connected = bool(self._reader is not None and getattr(self._reader, "connected", False))
            if fill < 1.0 and not connected:
                # لا بيانات ولا اتصال: لا فائدة من انتظار التراجع الطويل.
                dry_since = dry_since or time.time()
                if time.time() - dry_since > 8.0 and self._reader is not None:
                    if time.time() - last_dry_nudge > 5.0:
                        last_dry_nudge = time.time()
                        self._reader.retry_now()
                        self.on_status("لا صوت من المحطة، أحاول الآن من جديد")
                        self.log("جفاف المخزن بلا اتصال منذ %.0f ثانية، طلبت محاولة فورية"
                                 % (time.time() - dry_since))
                    dry_since = None
            else:
                dry_since = None

            if fill < 1.0:
                quiet_since = quiet_since or time.time()
                if not underrun_logged:
                    underrun_logged = True
                    grew = self.policy.on_underrun()
                    self.log(
                        "نفد المخزن (fifo=%d بايت، ring=%d بايت)، الهدف صار %.0f ثانية%s"
                        % (self._fifo.level() if self._fifo else -1,
                           self._ring.size() if self._ring else -1,
                           self.policy.target,
                           " (كبّرته)" if grew else "")
                    )
                    if grew:
                        self.on_status("المخزن نفد، كبّرته إلى %.0f ثانية" % self.policy.target)
                if time.time() - quiet_since > 20:
                    self.on_status("المحطة لا ترسل صوتاً منذ 20 ثانية")
                    quiet_since = None
            else:
                if underrun_logged:
                    underrun_logged = False
                    self.log("عاد الصوت بعد نفاد المخزن (المخزن %.1f ثانية)" % fill)
                quiet_since = None
                if fill >= self.policy.target and self.policy.on_healthy():
                    self.log("الرابط مستقر، صغّرت الهدف إلى %.0f ثانية" % self.policy.target)

    def _rebuild_decoder(self):
        self.rebuilds += 1
        self.log("إعادة بناء فك الترميز (مرة %d)" % self.rebuilds)
        self.on_status("إعادة بناء الصوت بعد انقطاع (%d)" % self.rebuilds)
        closing = self._stop_device()
        if closing is not None and closing.is_alive():
            # فتح جهاز جديد قبل إغلاق القديم كان يخفق أو يقطع الصوت.
            closing.join(3.0)
        if self._stop_evt.is_set() or self._ring is None or self._fifo is None:
            return
        self._decode_alive = True
        self._decoder = threading.Thread(
            target=self._decode_loop, args=(self._ring, self._fifo), daemon=True)
        self._decoder.start()
        try:
            self._start_device(self._fifo)
        except Exception as exc:
            self.log("تعذر إعادة تشغيل جهاز الصوت: %s" % exc)
            self.on_status("تعذر إعادة تشغيل الصوت: %s" % exc)
            self.stop()

    def _stop_device(self):
        """إغلاق جهاز الصوت قد يحجز الخيط مئات المللي ثانية،
        فلا يُغلق على خيط الواجهة أبداً، بل على خيط قصير يُنتظر قبل الفتح التالي."""
        dev, self._device = self._device, None
        if dev is None:
            return None

        def _close():
            t0 = time.perf_counter()
            try:
                dev.stop()
            except Exception:
                pass
            try:
                dev.close()
            except Exception:
                pass
            self.log("إغلاق جهاز الصوت: %.0f مللي" % ((time.perf_counter() - t0) * 1000))

        thread = threading.Thread(target=_close, daemon=True)
        self._teardown = thread
        thread.start()
        return thread

    def _request_stop(self, announce=True):
        self._stop_evt.set()
        if self._reader is not None:
            self._reader.stop()
        if self._ring is not None:
            self._ring.close()
        self._stop_device()
        self._reader = None
        self._ring = None
        self._fifo = None
        self._decode_alive = False
        self._starting = False
        if self._recorder is not None:
            self.stop_recording()
        if announce:
            self.on_status("متوقف")
            self.on_now_playing("")

    def stop(self):
        self._request_stop(announce=True)

    # ---------------- التسجيل ----------------

    def recording(self):
        return self._recorder is not None

    def start_recording(self, path):
        if not self.playing() or self._reader is None:
            return False
        try:
            self._recorder = open(path, "wb")
        except Exception as exc:
            self.log("تعذر إنشاء ملف التسجيل: %s" % exc)
            return False
        self._recording_path = path
        self._reader.recorder = self._recorder
        self.log("بدأ التسجيل في: %s" % path)
        return True

    def stop_recording(self):
        rec, self._recorder = self._recorder, None
        if self._reader is not None:
            self._reader.recorder = None
        if rec is not None:
            try:
                rec.flush()
                rec.close()
            except Exception:
                pass
            self.log("أُغلق ملف التسجيل")
        return self._recording_path

    # ---------------- إحصاءات ----------------

    def _count_bytes(self, n):
        """متوسط سرعة الشبكة: بايتات حقيقية على زمن حقيقي، مع تجاهل دفعة بداية البث."""
        now = time.time()
        if now < self._stats_ignore_until:
            self._acc_bytes = 0
            self._acc_start = now
            return
        if self._acc_start <= 0.0:
            self._acc_start = now
        self._acc_bytes += n
        dt = now - self._acc_start
        if dt < 1.0:
            return
        rate = self._acc_bytes * 8.0 / dt / 1000.0
        self._rate = rate if self._rate <= 0 else (self._rate * 0.5 + rate * 0.5)
        self._acc_bytes = 0
        self._acc_start = now
        self._rate_reports += 1
        if self._rate_reports <= 2:
            return  # اترك الرقم يستقر قبل عرضه
        fill = self._fill_seconds()
        state = ""
        if fill < 1.0:
            state = "نفاد"
        elif fill < self.policy.target * 0.5:
            state = "قليل"
        self.on_stats(int(round(self._rate)), int(fill), int(round(self.policy.target)), state)

    def _meta(self, title):
        if title == self._now_playing:
            return
        self._now_playing = title
        self.on_now_playing(title)
