"""Stands in for Windows PowerShell running `wiki_ocr.SCRIPT`: the same lines on stdin and stdout."""
import base64
import json
import os
import sys
import time

mode = os.environ.get("FAKE_OCR", "ok")
if mode == "blocked":
    sys.exit(1)
print(json.dumps({"ready": True, "korean": mode != "no_korean"}), flush=True)
paths = json.loads(sys.stdin.read())
if mode == "hang":
    time.sleep(30)
for i, path in enumerate(paths):
    if "bad" in os.path.basename(path):
        print(json.dumps({"i": i, "error": "COMException"}))
    else:
        text = base64.b64encode(f"읽음 {os.path.basename(path)}".encode()).decode()
        print(json.dumps({"i": i, "text": text}))
print("warning: not a reply")
