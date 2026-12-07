"""Reads the receiver's debug output (stdin) and checks the token metrics."""

import re
import sys

text = sys.stdin.read()
TOKENS, INPUT = "travel_agent.llm.tokens", "travel_agent.llm.input_tokens"
expected = {
    (TOKENS, "travel-agent-langgraph", "input"): 128, (TOKENS, "travel-agent-langgraph", "output"): 7,
    (TOKENS, "travel-agent-parlant", "input"): 4013, (TOKENS, "travel-agent-parlant", "output"): 88,
    (TOKENS, "travel-agent-inkeep", "input"): 10311, (TOKENS, "travel-agent-inkeep", "output"): 118,
    # 11 + 10 (the span without cache attributes) uncached.
    (INPUT, "travel-agent-langgraph", "uncached"): 21, (INPUT, "travel-agent-langgraph", "cache_read"): 100,
    (INPUT, "travel-agent-langgraph", "cache_write"): 7,
    (INPUT, "travel-agent-parlant", "uncached"): 1013, (INPUT, "travel-agent-parlant", "cache_read"): 0,
    (INPUT, "travel-agent-parlant", "cache_write"): 3000,
    (INPUT, "travel-agent-inkeep", "uncached"): 26, (INPUT, "travel-agent-inkeep", "cache_read"): 10085,
    (INPUT, "travel-agent-inkeep", "cache_write"): 200,
}
got = {}
providers = {}
# Series checked by model too, where max() over a service would hide a smaller one.
by_model = {(TOKENS, "travel-agent-parlant", "input", "amazon.titan-embed-text-v2:0"): 42}
got_by_model = {}
# The debug exporter prints each ResourceMetrics block, its metrics, then their data points.
for block in text.split("ResourceMetrics #")[1:]:
    svc = re.search(r"service\.name: Str\(([^)]+)\)", block)
    if not svc:
        continue
    for metric in block.split("Metric #")[1:]:
        name = re.search(r"-> Name: ([\w.]+)", metric)
        if not name or name.group(1) not in (TOKENS, INPUT):
            continue
        for dp in metric.split("NumberDataPoints #")[1:]:
            t = re.search(r"gen_ai\.token\.type: Str\((\w+)\)", dp)
            v = re.search(r"Value: (\d+)", dp)
            p = re.search(r"gen_ai\.provider\.name: Str\(([\w.]+)\)", dp)
            m = re.search(r"gen_ai\.response\.model: Str\(([^)]+)\)", dp)
            if t and v:
                key = (name.group(1), svc.group(1), t.group(1))
                got[key] = max(got.get(key, 0), int(v.group(1)))
                providers[key] = p.group(1) if p else None
                if m:
                    mkey = key + (m.group(1),)
                    got_by_model[mkey] = max(got_by_model.get(mkey, 0), int(v.group(1)))
bad = {k: (got.get(k), want) for k, want in expected.items() if got.get(k) != want}
# Every series is labelled with its provider, Inkeep's included (filled in by the transform).
provider = {"travel-agent-parlant": "aws.bedrock"}
bad.update({
    ("provider",) + k: (providers.get(k), provider.get(k[1], "anthropic"))
    for k in expected
    if providers.get(k) != provider.get(k[1], "anthropic")
})
bad.update({k: (got_by_model.get(k), want) for k, want in by_model.items() if got_by_model.get(k) != want})
extra = sorted(set(got) - set(expected))
if bad or extra:
    print("FAIL", {"mismatched": bad, "unexpected": extra, "got": got})
    sys.exit(1)
print("PASS", got)
