#!/usr/bin/env python3
"""Replay recorded timing arithmetic; does not execute registration or verify physical array bytes."""
import json
from pathlib import Path
from statistics import median
r=json.loads((Path(__file__).parent/"timing-records-sanitized.json").read_text())["rows"]
assert len(r)==12
ratios=[]
for i in range(1,7):
    pair={x["method"]:x for x in r if x["pair"]==i}
    a,b=pair["official"],pair["v4"]
    assert a["exit_code"]==b["exit_code"]==a["network_attempts"]==b["network_attempts"]==0
    assert a["recorded_independent_reopen"]==b["recorded_independent_reopen"]
    ratios.append(b["process_wall_s"]/a["process_wall_s"])
m=median(ratios)
assert abs(1/m-3.2942868582916613)<1e-12
rss={method:median(x["peak_rss_kib"]/1024 for x in r if x["method"]==method) for method in ("official","v4")}
print(f"Historical receipt replay: {1/m:.9f}x; {(1-m)*100:.8f}% less wall; {(1/m-1)*100:.8f}% throughput increase")
print(f"Historical median peak RSS: {rss}; {100*(1-rss['v4']/rss['official']):.8f}% less")
print("No new benchmark, physical reopen, or public provenance attestation.")
