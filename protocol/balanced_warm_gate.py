#!/usr/bin/env python3
"""Offline protocol gate only. No CT, timing, downloads or installs."""
import argparse
import hashlib
import json
import math
import random
import re
import statistics
import sys
import time
from pathlib import Path

MANIFEST = "651edc11543185d06e7e6fee7a049657b12180eb12ae0b9199a9cec4ab4e7cba"
DIGESTS = {
    "primary": "55f68e83d5813732b677043f9107625bb0376005ab91734024be9df93301cc2b",
    "holdout": "58fb94e3ec3611dbfe8ca1c0f2201249da935f0b0111acf6fbab89d0702b1ed0",
}
ARMS = {"AB": ["official", "v4"], "BA": ["v4", "official"]}
N = 128 ** 3
THRESHOLDS = {"2x": 0.5, "3.5x": 2 / 7}


def require(ok, why):
    if not ok:
        raise ValueError(why)


def hexdigest(b):
    return hashlib.sha256(b).hexdigest()


def sha(s):
    return isinstance(s, str) and re.fullmatch(r"[a-f0-9]{64}", s) is not None


def strict(s):
    def obj(pairs):
        out = {}
        for k, v in pairs:
            require(k not in out, f"duplicate JSON key {k}")
            out[k] = v
        return out

    def constant(x):
        raise ValueError(f"invalid JSON number {x}")

    return json.loads(s, object_pairs_hook=obj, parse_constant=constant)


def pack(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def digits(v):
    return type(v) is int and v > 0


def plan(seed, runtime_sha, manifest_raw, preflight_raw, committed_ns):
    require(type(seed) is int and 0 <= seed < 2 ** 64, "seed must be uint64")
    require(sha(runtime_sha), "missing runtime SHA-256")
    require(digits(committed_ns), "invalid commit time")
    require(hexdigest(manifest_raw) == MANIFEST, "not the pinned 4/99 manifest")
    manifest = strict(manifest_raw)
    preflight = strict(preflight_raw)
    require(preflight["ready"] is True and preflight["bad_files"] == {}
            and type(preflight["network_attempts"]) is int and preflight["network_attempts"] == 0
            and preflight["missing_payloads"] == 0 and preflight["payload_count"] == 138,
            "local CT preflight not ready")
    payloads = [x for group in manifest["payload_by_job"].values() for x in group]
    needed = {f'{manifest["local_payload_dir"]}/{p["file"]}':
              {"sha256": p["sha256"], "bytes": p["bytes"]} for p in payloads}
    require(len(needed) == 138 and sum(p["bytes"] for p in needed.values()) == 9_585_442,
            "wrong total for the pinned payload set")
    verified = preflight["verified_files"]
    require(all(verified.get(p) == v for p, v in needed.items()), "a compressed input differs")
    for p, v in manifest["metadata"].items():
        require(verified.get(f"remote-workflow/{p}", {}).get("sha256") == v["sha256"],
                f"metadata differs: {p}")
    order = ["AB"] * 3 + ["BA"] * 3
    rng = random.Random(seed)
    # Use a fixed integer mapping on random() so this does not depend on _randbelow.
    for i in range(len(order) - 1, 0, -1):
        j = int(rng.random() * (i + 1))
        order[i], order[j] = order[j], order[i]
    return {"schema": "vesuvius-warm-4-99-balanced-v1", "seed": seed,
            "pinned_manifest": MANIFEST, "preflight_sha256": hexdigest(preflight_raw),
            "runtime_sha256": runtime_sha, "committed_ns": committed_ns, "order": order}


def check(plan_raw, anchor, manifest_raw, preflight_raw, runtime_sha, receipt):
    require(sha(anchor) and hexdigest(plan_raw) == anchor, "pre-run plan commitment mismatch")
    p = strict(plan_raw)
    expected = plan(p["seed"], runtime_sha, manifest_raw, preflight_raw, p["committed_ns"])
    require(pack(expected) == plan_raw, "wrong or altered preregistered plan")
    require(receipt["plan_sha256"] == anchor and receipt["mode"] == "warm_local",
            "receipt does not bind to this warm-local plan")
    require(type(receipt["network_attempts"]) is int and receipt["network_attempts"] == 0,
            "network during warm-local series")
    rows = receipt["pairs"]
    require(isinstance(rows, list) and len(rows) == 6, "need all six pairs")
    ended_ns = p["committed_ns"]
    ids, ratios = set(), []
    for i, (row, label) in enumerate(zip(rows, p["order"]), 1):
        require(type(row["pair"]) is int and row["pair"] == i, "missing, repeated or late pair")
        legs = row["legs"]
        require([leg["method"] for leg in legs] == ARMS[label], "recorded arm order differs")
        elapsed = {}
        for leg in legs:
            require(leg["preflight_sha256"] == p["preflight_sha256"]
                    and leg["pinned_manifest"] == MANIFEST
                    and leg["runtime_sha256"] == p["runtime_sha256"], "inputs or runtime changed")
            name = leg["method"]
            run_id, start, end = (leg[k] for k in ("run_id", "start_ns", "end_ns"))
            require(isinstance(run_id, str) and run_id and run_id not in ids, "invalid or repeated run ID")
            require(digits(start) and digits(end) and ended_ns < start < end,
                    "overlap, invalid timestamps or run preceding commitment")
            require(type(leg["exit_code"]) is int and leg["exit_code"] == 0, "failed run")
            ids.add(run_id)
            ended_ns = end
            case_rows = leg["independent_reopen"]
            require(set(case_rows) == set(DIGESTS), "both windows must independently reopen")
            for case, digest in DIGESTS.items():
                meta = case_rows[case]
                require(meta["sha256"] == digest and meta["dtype"] == "<f4"
                        and meta["shape"] == [128, 128, 128] and meta["values"] == N,
                        f"wrong reopened bytes, shape or dtype: pair {i}/{name}/{case}")
            wall = leg["wall_seconds"]
            require(type(wall) in (float, int) and math.isfinite(wall) and 0 < wall <= (end-start)/1e9,
                    "invalid full process wall time")
            elapsed[name] = wall
        ratio = elapsed["v4"] / elapsed["official"]
        require(math.isfinite(ratio) and ratio > 0, "invalid paired ratio")
        ratios.append(ratio)
    med = statistics.median(ratios)
    require(math.isfinite(med) and med > 0 and math.isfinite(1 / med), "invalid median ratio")
    return {"protocol_passed": True, "scope": "warm local 4/99; validates receipts only",
            "paired_elapsed_ratios_B_over_A": ratios, "p50_elapsed_ratio_B_over_A": med,
            "p50_throughput_factor": 1 / med, "pair_order": p["order"],
            "thresholds": {name: {"passed": med <= threshold,
                                  "pairs_at_or_below": sum(r <= threshold for r in ratios)}
                           for name, threshold in THRESHOLDS.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("plan", "check"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--manifest", type=Path, required=True)
        cmd.add_argument("--preflight", type=Path, required=True)
        cmd.add_argument("--runtime-pin", type=Path, required=True)
        if action == "plan":
            cmd.add_argument("--seed", type=int, required=True)
        else:
            cmd.add_argument("--plan", type=Path, required=True)
            cmd.add_argument("--anchor", required=True)
            cmd.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    try:
        mr, pr = args.manifest.read_bytes(), args.preflight.read_bytes()
        runtime = hexdigest(args.runtime_pin.read_bytes())
        if args.action == "plan":
            raw = pack(plan(args.seed, runtime, mr, pr, time.time_ns()))
            print("Save this SHA-256 in a separate pre-run record:", hexdigest(raw), file=sys.stderr)
            sys.stdout.buffer.write(raw)
        else:
            result = check(args.plan.read_bytes(), args.anchor, mr, pr, runtime,
                           strict(args.receipt.read_bytes()))
            print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as e:
        print(f"Protocol rejected: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
