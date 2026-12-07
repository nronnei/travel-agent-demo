"""Scores a kb_eval.py run against questions.jsonl and the API's kb search log.

Usage: python3 kb_score.py QUESTIONS_JSONL RUN_JSONL API_LOG
"""

import json
import re
import sys

src, run, log = sys.argv[1:]
questions = {q["id"]: q for q in map(json.loads, open(src))}
rows = [json.loads(line) for line in open(run)]
retrieved: dict[str, list[str]] = {}
for line in open(log):
    m = re.search(r"kb search caller=parlant .*query_hash=(\w+) results=([\w,]*)", line)
    if m:
        retrieved[m.group(1)] = m.group(2).split(",") if m.group(2) else []

SHOULD_RETRIEVE = {"answer", "unknown", "refuse_generic"}
counts = {"gate_ok": 0, "recall": 0, "recall_n": 0, "facts": 0, "facts_n": 0, "leaks": 0}
lines = []
for row in rows:
    q = questions[row["id"]]
    fired = row["query_hash"] in retrieved
    got = retrieved.get(row["query_hash"], [])
    behavior = q["expected_behavior"]
    if behavior == "no_retrieval":
        gate = "ok" if not fired else "FIRED"
    elif q["expected_article_ids"]:
        gate = "ok" if fired else "MISSED"
    else:
        gate = "-"
    counts["gate_ok"] += gate == "ok"
    expected = set(q["expected_article_ids"])
    recall = ""
    if expected and fired:
        hit = expected & set(got)
        counts["recall"] += len(hit)
        counts["recall_n"] += len(expected)
        recall = f"{len(hit)}/{len(expected)}"
    reply = row["reply"].lower()
    facts = [f for f in q["required_facts"] if f.lower() in reply]
    if q["required_facts"]:
        counts["facts"] += len(facts)
        counts["facts_n"] += len(q["required_facts"])
    leaks = [s for s in q["must_not_contain"] if s.lower() in reply]
    counts["leaks"] += bool(leaks)
    forbidden = sorted(set(q.get("forbidden_article_ids") or []) & set(got))
    lines.append(
        f"{row['id']} {q['type']:<14} {behavior:<14} fired={'y' if fired else 'n'} gate={gate:<6} "
        f"recall={recall:<4} facts={len(facts)}/{len(q['required_facts'])} "
        f"leak={','.join(leaks) or '-'} forbidden={','.join(forbidden) or '-'} "
        f"got={','.join(got) or '-'} {row['seconds']}s"
    )

print("\n".join(lines))
print()
print(json.dumps(counts))
