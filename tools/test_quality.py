# -*- coding: utf-8 -*-
"""فحص اختيار الجودة والروابط البديلة: يعمل بلا شبكة وبلا جهاز صوت.

كل اختبار هنا يخص قراراً يراه المستخدم: أي نسخة من المحطة تُشغَّل، ومتى
نبدّل الرابط بعد فشل متكرر.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import radio_engine as re_mod

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), detail))
    print(("PASS  " if condition else "FAIL  ") + name + ("  " + detail if detail else ""))


def st(name, url, bitrate, codec="mp3", country="MA", votes=0):
    return {"name": name, "url_resolved": url, "bitrate": bitrate,
            "codec": codec, "countrycode": country, "votes": votes}


GROUP = [
    st("Radio Dragon 128k", "http://a/128", 128),
    st("Radio Dragon 64k", "http://a/64", 64),
    st("Radio Dragon 32k", "http://a/32", 32),
    st("Other Station", "http://b/128", 128),
]

# 1) مفتاح المجموعة يجمع النسخ ويتجاهل السرعة في الاسم
check("group key ignores bitrate suffix",
      re_mod.station_group_key(GROUP[0]) == re_mod.station_group_key(GROUP[2]) == ("radio dragon", "MA"),
      str(re_mod.station_group_key(GROUP[0])))
check("group key separates stations",
      re_mod.station_group_key(GROUP[3]) != re_mod.station_group_key(GROUP[0]))

# 2) مطابقة تامة للجودة المطلوبة
chosen, note = re_mod.pick_quality(GROUP[0], GROUP, 64)
check("exact quality picks the 64k variant", chosen["url_resolved"] == "http://a/64", chosen["url_resolved"])
check("exact quality is announced", note == "جودة 64 كيلوبت", note)

# 3) لا نسخة مطابقة: أقرب سرعة أقل
chosen, note = re_mod.pick_quality(GROUP[0], GROUP, 48)
check("missing quality falls to nearest below", chosen["url_resolved"] == "http://a/32", chosen["url_resolved"])
check("nearest-below is announced", note == "أقرب جودة متاحة 32 كيلوبت", note)

# 4) لا نسخة أقل: نُبقي المحطة ولا نخفض ولا نرفع بصمت
only_high = [st("Solo 128k", "http://c/128", 128)]
chosen, note = re_mod.pick_quality(only_high[0], only_high, 32)
check("no lower variant keeps the station", chosen["url_resolved"] == "http://c/128")
check("no lower variant is announced", "128" in note, note)

# 5) تلقائي: لا تغيير إطلاقاً
chosen, note = re_mod.pick_quality(GROUP[0], GROUP, 0)
check("auto keeps the station as listed", chosen is GROUP[0] and note == "")

# 6) عند تساوي السرعة يُفضَّل mp3
mixed = [st("X 64k", "http://x/ogg", 64, codec="OGG"), st("X 64k", "http://x/mp3", 64, codec="MP3")]
chosen, _ = re_mod.pick_quality(mixed[0], mixed, 64)
check("mp3 preferred at the same bitrate", chosen["url_resolved"] == "http://x/mp3", chosen["url_resolved"])

# 6ب) الحد الأدنى 8: لا شيء تحته، وما دونه يُقرأ كأنه 8
check("أقل جودة مسموحة 8 كيلوبت", re_mod.QUALITY_MIN == 8, str(re_mod.QUALITY_MIN))
low = [st("Low 8k", "http://l/8", 8), st("Low 16k", "http://l/16", 16)]
chosen, note = re_mod.pick_quality(low[1], low, 2)
check("طلب 2 كيلوبت يُقرأ 8 ولا ينزل تحت المتاح",
      chosen["url_resolved"] == "http://l/8", chosen["url_resolved"] + " | " + note)
chosen, note = re_mod.pick_quality(low[1], low, 8)
check("طلب 8 يختار نسخة 8", chosen["url_resolved"] == "http://l/8", chosen["url_resolved"])
high_only = [st("Only 128k", "http://h/128", 128)]
chosen, note = re_mod.pick_quality(high_only[0], high_only, 8)
check("طلب 8 على محطة 128 فقط يبقى عليها ويُعلن", chosen["url_resolved"] == "http://h/128" and "128" in note, note)

# 7) الروابط البديلة: بلا الرابط الحالي، الأقرب سرعةً أولاً، وبلا تكرار
alts = re_mod.alternate_urls(GROUP[0], GROUP + [st("Radio Dragon 128k", "http://a/128", 128)])
check("alternates exclude the current url", "http://a/128" not in alts, str(alts))
check("alternates start with the nearest bitrate", alts and alts[0] == "http://a/64", str(alts))
check("alternates have no duplicates", len(alts) == len(set(alts)), str(alts))
check("no alternates for a lone station", re_mod.alternate_urls(only_high[0], only_high) == [])

# 8) تبديل الرابط بعد فشل متكرر
class FakeRing:
    def __init__(self):
        self.closed = False
    def push(self, chunk):
        pass
    def close(self):
        self.closed = True


class DeadConn:
    opened = []
    def __init__(self, url, meta_cb=None):
        DeadConn.opened.append(url)
    def open(self):
        raise IOError("لا استجابة")
    def close(self):
        pass


states = []
old_conn = re_mod.IcyConnection
old_after = re_mod.MIRROR_AFTER
re_mod.IcyConnection = DeadConn
re_mod.MIRROR_AFTER = 1
try:
    reader = re_mod.StreamReader(
        "http://one", FakeRing(), "mp3",
        on_meta=lambda t: None,
        on_state=lambda t: states.append(t),
        recorder=None,
        on_bytes=lambda n: None,
        urls=["http://two", "http://three"],
    )
    check("reader keeps three urls", reader.urls == ["http://one", "http://two", "http://three"], str(reader.urls))
    reader.start()
    time.sleep(3.2)
    reader.stop()
    reader.join(2.0)
finally:
    re_mod.IcyConnection = old_conn
    re_mod.MIRROR_AFTER = old_after

switches = [t for t in states if t.startswith("بديل")]
check("reader rotates to another url after repeated failure", len(switches) >= 1, str(switches[:3]))
check("rotation reports the position", switches and switches[0] == "بديل 2 من 3", str(switches[:1]))
check("rotation actually changes the url used", "http://two" in DeadConn.opened, str(DeadConn.opened[:3]))

# 9) المحرك يحفظ الروابط البديلة عند إعادة الاتصال بالمحطة نفسها
def quiet(*a, **k):
    return None


engine = re_mod.RadioEngine(quiet, quiet, quiet, quiet)
engine._run = lambda: None
main = st("Radio Dragon 128k", "http://a/128", 128)
engine.play(main, ["http://a/64"])
check("engine stores alternates", engine._alternates == ["http://a/64"], str(engine._alternates))
engine.play(main)
check("reconnect keeps alternates", engine._alternates == ["http://a/64"], str(engine._alternates))
engine.play(st("Other Station", "http://b/128", 128))
check("new station drops old alternates", engine._alternates == [], str(engine._alternates))

failed = [name for name, ok, _detail in RESULTS if not ok]
print("\n%d/%d ناجح" % (len(RESULTS) - len(failed), len(RESULTS)))
if failed:
    print("فشل: " + " | ".join(failed))
sys.exit(1 if failed else 0)
