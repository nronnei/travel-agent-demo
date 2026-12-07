"""Runs questions.jsonl through the API's Parlant chat, one fresh conversation each.

Usage: python3 kb_eval.py QUESTIONS_JSONL OUT_JSONL [ID ...]
Writes one JSON line per question: the reply, timing, and the KB query hash
(so retrieval can be matched against the API's `kb search` log lines).
"""

import hashlib
import json
import sys
import time
import urllib.request
import uuid

API = "http://localhost:3800/api"
TIMEOUT_S = 180


def call(method, path, body=None, key=None):
    req = urllib.request.Request(API + path, method=method)
    req.add_header("content-type", "application/json")
    if key:
        req.add_header("x-conversation-key", key)
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(req, data, timeout=30) as res:
        raw = res.read()
        return json.loads(raw) if raw else None


def reply_after(conv, key, offset):
    """Reads the session's SSE events until the agent is ready after a message."""
    req = urllib.request.Request(f"{API}/parlant/{conv}/events?min_offset={offset}")
    req.add_header("x-conversation-key", key)
    req.add_header("accept", "text/event-stream")
    messages, seen_message, deadline = {}, False, time.time() + TIMEOUT_S
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as res:
        for line in res:
            if time.time() > deadline:
                break
            line = line.decode().strip()
            if not line.startswith("data:"):
                continue
            try:
                ev = json.loads(line[5:])
            except json.JSONDecodeError:
                continue
            kind, data = ev.get("kind"), ev.get("data") or {}
            if kind == "message" and ev.get("source") != "customer":
                text = data.get("message") or "".join(c for c in data.get("chunks") or [] if c)
                messages[ev["id"]] = text
                seen_message = True
            if kind == "status" and data.get("status") == "ready" and seen_message:
                break
    return "\n\n".join(messages.values())


def main():
    src, out, *ids = sys.argv[1:]
    questions = [json.loads(line) for line in open(src)]
    if ids:
        questions = [q for q in questions if q["id"] in ids]
    with open(out, "a") as f:
        for q in questions:
            conv = "eval-" + uuid.uuid4().hex[:12]
            key = call("PUT", f"/intake/{conv}/identity", {"givenName": "Sam", "prefix": "none"})[
                "conversationKey"
            ]
            started = time.time()
            offset = call("POST", f"/parlant/{conv}/messages", {"text": q["question"]}, key)[
                "offset"
            ]
            try:
                reply = reply_after(conv, key, offset)
            except Exception as err:  # noqa: BLE001
                reply = f"<error {type(err).__name__}: {err}>"
            row = {
                "id": q["id"],
                "conversation": conv,
                "query_hash": hashlib.sha256(q["question"].strip().encode()).hexdigest()[:8],
                "seconds": round(time.time() - started, 1),
                "reply": reply,
            }
            f.write(json.dumps(row) + "\n")
            f.flush()
            print(q["id"], row["seconds"], reply[:100].replace("\n", " "), flush=True)


if __name__ == "__main__":
    main()
