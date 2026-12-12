# -*- coding: utf-8 -*-
"""فحص منطق المخزن والتكيّف: يعمل على لينكس بلا جهاز صوت.

كل اختبار هنا يقيس سلوكاً كان معطوباً في سجل المستخدم:
انتظار طويل لأول صوت، مخزن ينفد كل ثانية، وإعادة اتصال كل ثانية.
"""

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import radio_engine as re_mod

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), detail))
    print(("PASS  " if condition else "FAIL  ") + name + ("  " + detail if detail else ""))


class GrowingRing:
    def __init__(self, rate_bytes_per_second):
        self.rate = rate_bytes_per_second
        self.started = time.time()
        self.closed = False
        self.capacity = 10 ** 9

    def size(self):
        return int(self.rate * (time.time() - self.started))

    def push(self, chunk):
        pass

    def close(self):
        self.closed = True

    def read(self, n, timeout=None):
        return b"\x00" * n


def make_engine():
    engine = re_mod.RadioEngine(
        log=lambda m: None,
        on_status=lambda t: None,
        on_now_playing=lambda t: None,
        on_stats=lambda *a: None,
    )
    engine.station = {"bitrate": 128, "name": "اختبار", "url_resolved": "http://x/y.mp3"}
    return engine


def policy_tests():
    policy = re_mod.BufferPolicy(5.0)
    check("الهدف يبدأ من القيمة المضبوطة", policy.target == 5.0, "%.1f" % policy.target)
    policy.on_underrun()
    grew_once = policy.target
    check("نفاد واحد يكبّر الهدف", grew_once > 5.0, "%.1f" % grew_once)
    for _ in range(20):
        policy.on_underrun()
    check("الهدف لا يتجاوز الحد الأقصى", policy.target <= re_mod.BufferPolicy.MAX,
          "%.1f <= %.1f" % (policy.target, re_mod.BufferPolicy.MAX))

    policy = re_mod.BufferPolicy(20.0)
    policy.healthy_since = time.time() - (re_mod.BufferPolicy.HEALTHY_SECONDS + 1)
    shrank = policy.on_healthy()
    check("استقرار طويل يصغّر الهدف", shrank and policy.target < 20.0, "%.1f" % policy.target)
    for _ in range(30):
        policy.healthy_since = time.time() - (re_mod.BufferPolicy.HEALTHY_SECONDS + 1)
        policy.on_healthy()
    check("الهدف لا ينزل تحت الحد الأدنى", policy.target >= re_mod.BufferPolicy.MIN,
          "%.1f >= %.1f" % (policy.target, re_mod.BufferPolicy.MIN))


def prebuffer_tests():
    engine = make_engine()
    engine._bytes_per_second = lambda: 1000  # ثانية = 1000 بايت، تسهيلاً للحساب
    engine.policy.target = 6.0
    engine._ring = GrowingRing(10000)  # سريع: يصل الهدف فوراً
    t0 = time.time()
    started = engine._wait_prebuffer()
    elapsed = time.time() - t0
    check("يبدأ فوراً عندما يمتلئ الهدف", started and elapsed < 1.0, "%.2f ث" % elapsed)

    engine = make_engine()
    engine._bytes_per_second = lambda: 1000
    engine.policy.target = 6.0
    engine._ring = GrowingRing(2000)  # يحتاج 3 ثوان ليجمع 6 ثوان
    t0 = time.time()
    started = engine._wait_prebuffer()
    elapsed = time.time() - t0
    check("لا يبدأ قبل امتلاء الهدف", started and 2.0 <= elapsed <= 5.0, "%.2f ث" % elapsed)

    # رابط بطيء جداً: لا يصل الهدف أبداً، فيجب أن يبدأ عند مهلة أول صوت
    old_min, old_deadline = re_mod.FIRST_SOUND_MINIMUM, re_mod.FIRST_SOUND_DEADLINE
    re_mod.FIRST_SOUND_MINIMUM, re_mod.FIRST_SOUND_DEADLINE = 0.2, 0.5
    try:
        engine = make_engine()
        engine._bytes_per_second = lambda: 1000
        engine.policy.target = 30.0
        engine._ring = GrowingRing(400)  # 0.4 ثانية في الثانية
        t0 = time.time()
        started = engine._wait_prebuffer()
        elapsed = time.time() - t0
        check("رابط بطيء: يبدأ عند مهلة أول صوت لا بعد 30 ثانية",
              started and elapsed < 2.0, "%.2f ث" % elapsed)
    finally:
        re_mod.FIRST_SOUND_MINIMUM, re_mod.FIRST_SOUND_DEADLINE = old_min, old_deadline

    # لا صوت إطلاقاً: يفشل بخطأ واضح بعد 90 ثانية (نقصّرها هنا)
    engine = make_engine()
    engine._bytes_per_second = lambda: 1000
    engine.policy.target = 6.0
    engine._ring = GrowingRing(0)
    original = time.time
    fake = [original()]
    try:
        def fast_time():
            fake[0] += 5.0
            return fake[0]

        re_mod.time.time = fast_time
        try:
            engine._wait_prebuffer()
            raised = False
        except IOError:
            raised = True
        check("لا صوت: خطأ واضح لا انتظار أبدي", raised)
    finally:
        re_mod.time.time = original


def fill_tests():
    engine = make_engine()
    engine._bytes_per_second = lambda: 1000
    engine._ring = GrowingRing(1000)
    engine._ring.started = time.time() - 3.0  # ثلاث ثوان في المخزن المشفّر
    engine._fifo = type("F", (), {"level": lambda self: 44100 * 4 * 2})()  # ثانيتان PCM
    fill = engine._fill_seconds()
    check("حساب المخزن يجمع المشفّر والمفكوك", 4.5 <= fill <= 5.5, "%.1f ث" % fill)


def backoff_tests():
    calls = []

    class Flaky:
        def __init__(self, url, meta_cb=None, **kw):
            calls.append(time.time())
            raise IOError("خادم مزدحم")

    original = re_mod.IcyConnection
    re_mod.IcyConnection = Flaky
    try:
        ring = GrowingRing(0)
        reader = re_mod.StreamReader("http://x/y.mp3", ring, "mp3",
                                     on_meta=lambda t: None, on_state=lambda t: None,
                                     recorder=None, on_bytes=lambda n: None)
        reader.start()
        time.sleep(4.5)
        reader.stop()
        reader.join(3.0)
    finally:
        re_mod.IcyConnection = original

    gaps = [round(b - a, 2) for a, b in zip(calls, calls[1:])]
    check("إعادة الاتصال تتراجع لا كل نصف ثانية",
          len(gaps) >= 3 and gaps[0] >= 0.7 and max(gaps) >= 1.8,
          "الفجوات: %s" % gaps)
    check("لا محاولات كثيرة في خمس ثوان", len(calls) <= 4, "%d محاولة" % len(calls))


def retry_now_tests():
    calls = []
    gate = threading.Event()

    class Slow:
        def __init__(self, url, meta_cb=None, **kw):
            calls.append(time.time())
            if len(calls) >= 2:
                gate.set()
            raise IOError("مغلق")

    original = re_mod.IcyConnection
    re_mod.IcyConnection = Slow
    try:
        reader = re_mod.StreamReader("http://x/y.mp3", GrowingRing(0), "mp3",
                                     on_meta=lambda t: None, on_state=lambda t: None,
                                     recorder=None, on_bytes=lambda n: None)
        reader.start()
        time.sleep(1.2)
        before = len(calls)
        reader.retry_now()
        deadline = time.time() + 0.8
        while len(calls) <= before and time.time() < deadline:
            time.sleep(0.02)
        waited = 0.8 - (deadline - time.time())
        reader.stop()
        reader.join(3.0)
    finally:
        re_mod.IcyConnection = original
    check("retry_now يقطع الانتظار", len(calls) > before and waited < 0.5,
          "محاولات %d ← %d بعد %.2f ث" % (before, len(calls), waited))


def stats_tests():
    seen = []
    engine = re_mod.RadioEngine(
        log=lambda m: None,
        on_status=lambda t: None,
        on_now_playing=lambda t: None,
        on_stats=lambda *a: seen.append(a),
    )
    engine.station = {"bitrate": 128, "name": "اختبار", "url_resolved": "http://x/y.mp3"}
    engine._ring = GrowingRing(0)
    engine._fifo = type("F", (), {"level": lambda self: 0})()
    engine.policy.target = 8.0
    engine._acc_start = time.time() - 2.0
    engine._acc_bytes = 32000  # 128 كيلوبت/ث
    engine._rate_reports = 5
    engine._count_bytes(0)
    check("الإحصاءات تحمل السرعة والمخزن والهدف والحالة",
          bool(seen) and len(seen[-1]) == 4 and seen[-1][3] == "نفاد",
          str(seen[-1]) if seen else "لا شيء")


def main():
    policy_tests()
    prebuffer_tests()
    fill_tests()
    backoff_tests()
    retry_now_tests()
    stats_tests()
    failed = [name for name, ok_, _ in RESULTS if not ok_]
    print("")
    print("النتيجة: %d نجح، %d فشل" % (len(RESULTS) - len(failed), len(failed)))
    for name in failed:
        print("FAIL  %s" % name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
