#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""يطبع إصدار التطبيق من app/appinfo.py، ويكتبه في base_version.txt مع --write."""

import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(os.path.dirname(__file__)))


def main():
    with open(os.path.join(ROOT, "app", "appinfo.py"), "r", encoding="utf-8") as fh:
        text = fh.read()
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
    if not match:
        print("APP_VERSION not found in app/appinfo.py", file=sys.stderr)
        return 1
    version = match.group(1)
    if "--write" in sys.argv:
        with open(os.path.join(ROOT, "base_version.txt"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(version + "\n")
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
