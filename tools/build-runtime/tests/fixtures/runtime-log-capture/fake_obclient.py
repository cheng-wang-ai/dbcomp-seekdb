#!/usr/bin/env python3
import os
import sys
from pathlib import Path

sql = sys.stdin.read()
capture = os.environ.get("FAKE_SQL_CAPTURE")
if capture:
    with Path(capture).open("a", encoding="utf-8") as output:
        output.write(sql + "\n")
print("syslog_level WARN")
print("enable_async_syslog false")
