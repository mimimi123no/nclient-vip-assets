import os
import sys
import json
import math
import hashlib
import sqlite3
import ssl
import ctypes
import asyncio
import concurrent.futures
import pathlib
import re
import datetime
import urllib.request
import ncl_demo

print(ncl_demo.greeting())
print("Python", sys.version.split()[0], "PID", os.getpid())
print("Imports OK: json math hashlib sqlite3 ssl ctypes asyncio futures pathlib re datetime urllib.request ncl_demo")
assert sqlite3.connect(":memory:").execute("select 6 * 7").fetchone()[0] == 42
assert json.loads('{"answer": 42}')["answer"] == 42
assert math.isqrt(1764) == 42
print("Python runtime checks passed")
