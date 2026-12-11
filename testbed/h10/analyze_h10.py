#!/usr/bin/env python3
"""Analysis of campaign H10 (testbed/H10_PROTOCOL.md).

analyze(trial_dir)   metrics and validity problems of one trial
summarize(results)   arm medians and within-block differences with 95 %
                     percentile-bootstrap intervals

Run as a script to write results/h10/h10-summary.json.
"""

from __future__ import annotations

import json
import random
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE.parent / "results/h10"
PLAN = HERE / "h10_trial_plan.json"
SEED = 20261211
RESAMPLES = 10000
ARMS = ("ddspa", "plain")
STREAMS = ("c0", "c1", "c3", "c5")
CARRIED = {"c0": 240, "c1": 240, "c3": 487, "c5": 195}
COPIES = {"c0": 960, "c1": 420, "c3": 487, "c5": 195}
PAYLOAD = {"c0": 0, "c1": 0, "c3": 256, "c5": 8192}
COUNTERS = ("tx_bytes", "rx_bytes", "tx_packets", "rx_packets")
METRICS = ("tx_bytes", "rx_bytes", "tx_packets", "rx_packets", "publisher_cpu_ms",
           "consumer_cpu_ms", "publisher_maxrss_kb", "consumer_maxrss_kb")
# Serialized sizes before the payload, with a 15-character run identifier.
SERIALIZED_DIFFERENCE_BYTES = 48 - 36


def rows(path: Path) -> list:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def one(events: list, name: str):
    found = [e for e in events if e.get("event") == name]
    return found[0] if len(found) == 1 else None


def analyze(trial_dir: Path) -> dict:
    manifest = json.loads((trial_dir / "manifest.json").read_text())
    arm = manifest["arm"]
    pub = rows(trial_dir / "publisher.jsonl")
    con = rows(trial_dir / "consumer.jsonl")
    problems = []
    metrics = {}

    if manifest.get("publisher_exit") != 0:
        problems.append("publisher exit %r" % manifest.get("publisher_exit"))
    if manifest.get("consumer_exit") != 0:
        problems.append("consumer exit %r" % manifest.get("consumer_exit"))

    psum, csum = one(pub, "publisher_summary"), one(con, "consumer_summary")
    if psum is None or csum is None:
        problems.append("summary line missing")
    else:
        for s in STREAMS:
            p, c = psum[s], csum[s]
            if p["write_failures"] != 0:
                problems.append("%s: write failures" % s)
            if p["carried"] != CARRIED[s] or p["copies_written"] != COPIES[s]:
                problems.append("%s: carried %d in %d copies, expected %d in %d" % (
                    s, p["carried"], p["copies_written"], CARRIED[s], COPIES[s]))
            if c["copies_received"] != p["copies_written"]:
                problems.append("%s: %d of %d copies received" % (s, c["copies_received"], p["copies_written"]))
            if c["payload_bytes"] != COPIES[s] * PAYLOAD[s]:
                problems.append("%s: payload bytes %d" % (s, c["payload_bytes"]))
            if arm == "ddspa" and not c["end_record"]:
                problems.append("%s: end record missing" % s)
        if not csum["publisher_removed"]:
            problems.append("consumer did not see the publisher leave")

    for role, events in (("publisher", pub), ("consumer", con)):
        usage = one(events, "resource_usage")
        if usage is None:
            problems.append("%s: resource line missing" % role)
            continue
        if usage["build"] != arm or not usage["quiet"] or usage["role"] != role:
            problems.append("%s: resource line names build %r quiet %r" % (role, usage["build"], usage["quiet"]))
        metrics[role + "_cpu_ms"] = (usage["user_us"] + usage["system_us"]) / 1000.0
        metrics[role + "_user_ms"] = usage["user_us"] / 1000.0
        metrics[role + "_system_ms"] = usage["system_us"] / 1000.0
        metrics[role + "_maxrss_kb"] = usage["maxrss_kb"]

    counters = manifest.get("counters", {})
    for host in ("ts7970", "jetson"):
        before, after = counters.get(host, {}).get("before"), counters.get(host, {}).get("after")
        if not before or not after:
            problems.append("%s: counters missing" % host)
            continue
        for key in COUNTERS:
            delta = after[key] - before[key]
            if delta < 0:
                problems.append("%s: %s ran backwards" % (host, key))
            metrics[("" if host == "ts7970" else "jetson_") + key] = delta

    flags = sum(1 for e in con if e.get("event") in ("treatment_violation", "audit_fail", "band_refused"))
    return {"trial": manifest["trial"], "arm": arm, "block": manifest.get("block"),
            "complete": not problems, "problems": problems, "metrics": metrics,
            "check_flags_and_events": flags,
            "copies": sum(COPIES.values()) if psum is not None else None}


def interval(values: list, rng: random.Random) -> list:
    n = len(values)
    boots = sorted(statistics.median(values[rng.randrange(n)] for _ in range(n)) for _ in range(RESAMPLES))
    return [boots[int(0.025 * RESAMPLES)], boots[int(0.975 * RESAMPLES) - 1]]


def summarize(results: Path = RESULTS) -> dict:
    plan = json.loads(PLAN.read_text())["trials"]
    by_arm = {arm: {} for arm in ARMS}
    flags = 0
    for item in plan:
        path = results / "trials" / item["name"] / "analysis.json"
        if not path.exists():
            continue
        analysis = json.loads(path.read_text())
        if not analysis["complete"]:
            raise SystemExit("incomplete trial in the result set: %s" % item["name"])
        by_arm[item["arm"]][item["block"]] = analysis["metrics"]
        flags += analysis["check_flags_and_events"]
    blocks = sorted(set(by_arm["ddspa"]) & set(by_arm["plain"]))
    rng = random.Random(SEED)
    out = {"trials_per_arm": {arm: len(by_arm[arm]) for arm in ARMS}, "blocks_paired": len(blocks),
           "seed": SEED, "resamples": RESAMPLES, "check_flags_and_events_in_all_trials": flags,
           "discarded_attempts": len(list((results / "discarded").glob("*"))) if (results / "discarded").exists() else 0,
           "metrics": {}}
    for metric in METRICS + ("jetson_tx_bytes", "jetson_rx_bytes"):
        row = {}
        for arm in ARMS:
            values = [by_arm[arm][b][metric] for b in sorted(by_arm[arm])]
            row[arm] = {"median": statistics.median(values), "ci95": interval(values, rng),
                        "min": min(values), "max": max(values)}
        diffs = [by_arm["ddspa"][b][metric] - by_arm["plain"][b][metric] for b in blocks]
        median = statistics.median(diffs)
        ci = interval(diffs, rng)
        base = row["plain"]["median"]
        row["difference_ddspa_minus_plain"] = {
            "median": median, "ci95": ci, "min": min(diffs), "max": max(diffs),
            "percent_of_plain_median": 100.0 * median / base if base else None,
            "ci95_percent_of_plain_median": [100.0 * v / base for v in ci] if base else None}
        out["metrics"][metric] = row
    copies = sum(COPIES.values())
    tx = out["metrics"]["tx_bytes"]["difference_ddspa_minus_plain"]
    out["expectation"] = {"copies_per_trial": copies,
                          "serialized_difference_bytes_per_copy": SERIALIZED_DIFFERENCE_BYTES,
                          "expected_tx_difference_bytes_before_end_records": copies * SERIALIZED_DIFFERENCE_BYTES,
                          "measured_tx_difference_bytes": tx["median"],
                          "measured_tx_difference_per_copy": tx["median"] / copies}
    return out


def main() -> int:
    summary = summarize()
    (RESULTS / "h10-summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
