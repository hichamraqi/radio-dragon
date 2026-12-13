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
    policy = re_mod.BufferPolicy(12.0)
    check("الهدف يبدأ من القيمة المضبوطة", policy.target == 12.0, "%.1f" % policy.target)
    policy.on_underrun()
    grew_once = policy.target
    check("نفاد واحد يكبّر الهدف", grew_once > 12.0, "%.1f" % grew_once)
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
    old_pre, old_give = re_mod.PREBUFFER_SECONDS, re_mod.PREBUFFER_GIVE_UP
    old_min, old_max = re_mod.PREBUFFER_MIN, re_mod.PREBUFFER_MAX
    re_mod.PREBUFFER_SECONDS, re_mod.PREBUFFER_GIVE_UP = 2.0, 60.0
    re_mod.PREBUFFER_MIN, re_mod.PREBUFFER_MAX = 0.5, 60.0
    try:
        engine = make_engine()
        engine._bytes_per_second = lambda: 1000  # ثانية = 1000 بايت
        engine._ring = GrowingRing(10000)  # سريع: يصل الهدف فوراً
        t0 = time.time()
        started = engine._wait_prebuffer()
        elapsed = time.time() - t0
        check("يبدأ فوراً عندما يمتلئ الهدف", started and elapsed < 1.0, "%.2f ث" % elapsed)

        engine = make_engine()
        engine.prebuffer = 2
        engine._bytes_per_second = lambda: 1000
        engine._ring = GrowingRing(1000)  # ثانية لكل ثانية
        t0 = time.time()
        started = engine._wait_prebuffer()
        elapsed = time.time() - t0
        check("لا يبدأ قبل امتلاء الهدف", started and 1.6 <= elapsed <= 3.5, "%.2f ث" % elapsed)

        engine = make_engine()
        engine.prebuffer = 2
        engine._bytes_per_second = lambda: 1000
        engine._ring = GrowingRing(100)
        re_mod.PREBUFFER_GIVE_UP = 0.6
        raised = False
        try:
            engine._wait_prebuffer()
        except IOError:
            raised = True
        check("رابط بطيء: لا بدء بمخزن ناقص بل خطأ صريح", raised)
        re_mod.PREBUFFER_GIVE_UP = 60.0
    finally:
        re_mod.PREBUFFER_SECONDS, re_mod.PREBUFFER_GIVE_UP = old_pre, old_give
        re_mod.PREBUFFER_MIN, re_mod.PREBUFFER_MAX = old_min, old_max

    # الافتراضي تغيّر بقرار المستخدم: عشرون ثانية تخزين، وثلاثون سقفاً.
    check("الهدف الافتراضي عشرون ثانية", re_mod.PREBUFFER_SECONDS == 20.0,
          "%.0f" % re_mod.PREBUFFER_SECONDS)
    check("السقف الافتراضي ثلاثون ثانية", re_mod.PREBUFFER_CEILING_SECONDS == 30.0,
          "%.0f" % re_mod.PREBUFFER_CEILING_SECONDS)
    check("أرضية الهدف لا تنزل تحت عشر ثوان",
          re_mod.BufferPolicy.MIN >= 10.0, "%.0f" % re_mod.BufferPolicy.MIN)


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
          len(gaps) >= 3 and gaps[0] >= 0.7 and gaps[-1] >= 1.4,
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



def debounce_tests():
    """نوبة نفاد واحدة تكبّر الهدف مرة واحدة، لا ثلاث مرات في 80 مللي ثانية."""
    policy = re_mod.BufferPolicy(9.0)
    t = 1000.0
    grows = 0
    for step in range(3):
        if policy.on_underrun(now=t + step * 0.081):
            grows += 1
    check("نوبة نفاد واحدة تكبّر الهدف مرة واحدة", grows == 1 and policy.grows == 1,
          "توسيع %d، الهدف %.0f" % (grows, policy.target))
    expected = min(re_mod.BufferPolicy.MAX,
                   max(re_mod.BufferPolicy.MIN, policy.start_target * re_mod.BufferPolicy.STEP_UP + 1.0))
    check("الهدف بعد نوبة واحدة خطوة واحدة فقط",
          abs(policy.target - expected) < 0.05, "%.1f (المتوقع %.1f)" % (policy.target, expected))

    # نفاد جديد أثناء التعافي: لا توسيع
    before = policy.target
    grew = policy.on_underrun(now=t + 60.0)
    check("لا توسيع أثناء التعافي من التوسيع السابق", not grew and policy.target == before,
          "الهدف %.1f" % policy.target)

    # بعد التعافي وانقضاء المهلة: خطوة جديدة مسموحة
    policy.note_fill(policy.target, now=t + 61.0)
    grew = policy.on_underrun(now=t + 90.0)
    check("توسيع جديد بعد التعافي وانقضاء المهلة", grew and policy.target > before,
          "الهدف %.1f" % policy.target)

    # نداءات كثيرة في نوبة طويلة: خطوة واحدة لكل نوبة
    policy = re_mod.BufferPolicy(10.0)
    t = 500.0
    for step in range(50):
        policy.on_underrun(now=t + step * 0.05)
    check("خمسون نداءً في نوبة واحدة = توسيع واحد", policy.grows == 1,
          "توسيع %d، الهدف %.0f" % (policy.grows, policy.target))


def slow_fill_tests():
    """البطء المستمر يُنطق مرة، واللحاق لا يُنطق."""
    watch = re_mod.FillRateWatch(now=0.0)
    notes = []
    fill = 0.0
    for step in range(1, 30):
        now = step * 1.0
        fill += 0.3          # 30% من سرعة البث
        text = watch.feed(fill, now=now)
        if text:
            notes.append(text)
    check("البطء المستمر يُنطق مرة واحدة", len(notes) == 1, str(len(notes)))
    check("النص يقول إن الشبكة هي المشكلة",
          notes and "الشبكة" in notes[0] and "%" in notes[0], notes[0][:60] if notes else "")

    watch = re_mod.FillRateWatch(now=0.0)
    notes = []
    fill = 0.0
    for step in range(1, 30):
        now = step * 1.0
        fill += 1.0          # لحاق كامل بالبث
        if watch.feed(fill, now=now):
            notes.append("note")
    check("اللحاق بالبث لا يُنطق", not notes, str(len(notes)))



def ceiling_tests():
    """السقف: يبدأ بما وصل بدل الصمت الأبدي."""
    old_min = re_mod.PREBUFFER_CEILING_MIN
    re_mod.PREBUFFER_CEILING_MIN = 1.0
    try:
        engine = make_engine()
        engine.prebuffer = 30
        engine.ceiling = 1
        engine._bytes_per_second = lambda: 1000
        engine._ring = GrowingRing(200)   # 0.2 ثانية لكل ثانية: بطيء جداً
        notes = []
        engine.on_status = lambda t: notes.append(t)
        t0 = time.time()
        started = engine._wait_prebuffer()
        elapsed = time.time() - t0
        check("يبدأ عند السقف رغم أن المخزن لم يكتمل",
              started and 0.9 <= elapsed <= 2.5, "%.2f ث" % elapsed)
        said = [n for n in notes if n.startswith("بدأت")]
        check("يقول إنه بدأ بمخزن ناقص", bool(said), said[0][:60] if said else str(notes[-2:]))

        engine = make_engine()
        engine.prebuffer = 5
        engine.ceiling = 30
        engine._bytes_per_second = lambda: 1000
        engine._ring = GrowingRing(1000)
        notes = []
        engine.on_status = lambda t: notes.append(t)
        t0 = time.time()
        started = engine._wait_prebuffer()
        elapsed = time.time() - t0
        said = [n for n in notes if n.startswith("بدأت")]
        check("المخزن الكامل لا ينتظر السقف", started and elapsed < 6.5 and not said,
              "%.2f ث، رسائل البدء %d" % (elapsed, len(said)))
    finally:
        re_mod.PREBUFFER_CEILING_MIN = old_min


def main():
    policy_tests()
    prebuffer_tests()
    fill_tests()
    backoff_tests()
    retry_now_tests()
    stats_tests()
    debounce_tests()
    slow_fill_tests()
    ceiling_tests()
    failed = [name for name, ok_, _ in RESULTS if not ok_]
    print("")
    print("النتيجة: %d نجح، %d فشل" % (len(RESULTS) - len(failed), len(failed)))
    for name in failed:
        print("FAIL  %s" % name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
