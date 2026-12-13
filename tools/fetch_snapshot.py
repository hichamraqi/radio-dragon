#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""يبني لقطة من دليل radio-browser ويحفظها في المستودع ليقرأها البرنامج من GitHub.

السبب: خط المستخدم لا يصل إلى مضيفات radio-browser (مهلة مصافحة SSL)، بينما
GitHub يصل. فاللقطة هنا مصدر أول، ومضايف الدليل تبقى بديلاً لاحقاً.

الاستخدام:
    python tools/fetch_snapshot.py <مجلد الإخراج>

المخرجات:
    <مجلد>/index.json          قائمة الدول وأعداد محطاتها ووقت التوليد
    <مجلد>/<CC>.json           محطات كل دولة بنفس حقول البرنامج
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = "https://de1.api.radio-browser.info"
UA = "RadioDragon-snapshot/1.0"
LIMIT = 200
MIN_STATIONS = 3
SLEEP = 0.15
SUPPORTED = ("mp3", "ogg", "vorbis")


def get(path, params=None, timeout=30, attempts=3):
    query = ("?" + urllib.parse.urlencode(params)) if params else ""
    last = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(BASE + path + query, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            last = exc
            time.sleep(2.0 * (attempt + 1))
    raise IOError(str(last))


def normalize(item):
    return {
        "name": (item.get("name") or "").strip() or "بدون اسم",
        "url_resolved": item.get("url_resolved") or item.get("url") or "",
        "codec": (item.get("codec") or "").strip(),
        "bitrate": item.get("bitrate") or 0,
        "country": item.get("country") or "",
        "countrycode": item.get("countrycode") or "",
        "tags": item.get("tags") or "",
        "homepage": item.get("homepage") or "",
        "votes": item.get("votes") or 0,
        "language": item.get("language") or "",
        "stationuuid": item.get("stationuuid") or "",
    }


def usable(station):
    if not station["url_resolved"].lower().startswith("http"):
        return False
    codec = station["codec"].lower()
    if codec:
        return codec in SUPPORTED
    url = station["url_resolved"].lower()
    return url.endswith(".mp3") or url.endswith(".ogg")


def main():
    args = [a for a in sys.argv[1:]]
    only = ""
    if "--only" in args:
        i = args.index("--only")
        only = (args[i + 1] if i + 1 < len(args) else "").upper()
        del args[i:i + 2]
    out_dir = args[0] if args else "stations"
    os.makedirs(out_dir, exist_ok=True)
    countries = get("/json/countries")
    index = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "source": "radio-browser.info", "countries": {}}
    written = 0
    total = 0
    for entry in sorted(countries, key=lambda c: c.get("stationcount") or 0, reverse=True):
        code = (entry.get("iso_3166_1") or "").upper()
        count = int(entry.get("stationcount") or 0)
        if not code or count < MIN_STATIONS:
            continue
        if only and code != only:
            continue
        try:
            raw = get("/json/stations/search", {
                "countrycode": code, "hidebroken": "true",
                "order": "clickcount", "reverse": "true", "limit": str(LIMIT),
            })
        except Exception as exc:
            print("تخطّي %s: %s" % (code, exc), flush=True)
            continue
        stations = [normalize(item) for item in raw if item.get("hls") in (0, None, False)]
        stations = [s for s in stations if usable(s)]
        # ترتيب ثابت حتى لا يتغيّر الملف بلا سبب بين تشغيلين
        stations.sort(key=lambda s: (-int(s.get("votes") or 0), s.get("stationuuid") or ""))
        if not stations:
            continue
        path = os.path.join(out_dir, "%s.json" % code)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(stations, fh, ensure_ascii=False, separators=(",", ":"))
        index["countries"][code] = {"count": len(stations), "name": entry.get("name") or code}
        written += 1
        total += len(stations)
        if written % 25 == 0:
            print("حتى الآن: %d دولة، %d محطة" % (written, total), flush=True)
        time.sleep(SLEEP)
    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, separators=(",", ":"))
    print("تمّت اللقطة: %d دولة، %d محطة، %s" % (written, total, index["generated_at"]))


if __name__ == "__main__":
    main()
