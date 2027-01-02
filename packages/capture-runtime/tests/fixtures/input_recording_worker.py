"""A worker that records the messages it reads after its run starts, and the end of its input.

With `options.reply` it answers the run and then keeps reading; with
`options.ignoreEnd` it keeps running after its input has ended.
"""

from __future__ import annotations

import json
import os
import sys
import time

request = json.loads(sys.stdin.buffer.readline())
options = request["payload"]["options"]


def record(event: str, message: dict[str, object] | None = None) -> None:
    line = {"event": event, "pid": os.getpid(), "message": message}
    with open(f"{options['record']}.{os.getpid()}", "a", encoding="utf-8") as file:
        file.write(json.dumps(line) + "\n")


def write(message: dict[str, object]) -> None:
    print(
        json.dumps({"protocolVersion": "1", "requestId": request["requestId"], **message}),
        flush=True,
    )


record("run", request)
if options.get("reply"):
    write({"ok": True, "result": {"pid": os.getpid()}, "error": None})
else:
    write({"kind": "progress", "payload": {"type": "page", "page": 1}})
while line := sys.stdin.buffer.readline():
    message = json.loads(line)
    record(message["operation"], message)
record("end-of-input")
if options.get("ignoreEnd"):
    time.sleep(60)
