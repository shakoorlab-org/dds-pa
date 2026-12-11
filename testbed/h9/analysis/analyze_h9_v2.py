#!/usr/bin/env python3
"""Corrected H9 analysis v2, derived from the frozen campaign analyzer.

Only the received-sample denominator is corrected. End-record violation IDs
remain in the event counts but are excluded from the received-sample population.
The original analyzer and archived per-trial analyses are preserved unchanged.

Reads the publisher log (what the writer did to every source sample) and the
consumer log (what the receiver got and flagged), rebuilds the set of
violations that exist in the trial from the publisher's actions and the
consumer's table, and compares that set with the consumer's flags.

The ground truth never uses the consumer's own checks: report inconsistency is
recomputed from the two table files, and treatment violations are recomputed
from the action the publisher logged for each source sample.
"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

STREAMS = {
    "c0": {"band": 0, "rate_hz": 20},
    "c1": {"band": 1, "rate_hz": 20},
    "c3": {"band": 3, "rate_hz": 50},
    "c5": {"band": 5, "rate_hz": 50},
}
KINDS = ("audit_fail", "reliability", "decimation", "redundancy", "omission",
         "admission", "descriptor")


def load_table(path: Path) -> tuple:
    raw = path.read_bytes()
    if len(raw) != 65536:
        raise ValueError("%s is not a 32768-entry table" % path)
    return struct.unpack("<32768H", raw)


def lut_index(qcd: int, tier: int) -> int:
    c = (qcd >> 13) & 0x7
    t = (qcd >> 9) & 0xF
    n = (qcd >> 6) & 0x7
    k = qcd & 0x3
    return (((c << 9) | (t << 5) | (n << 2) | k) << 3) | (tier & 0x7)


def decode(phb: int) -> dict:
    return {
        "admit": (phb >> 15) & 1,
        "reliable": (phb >> 14) & 1,
        "redundancy": (phb >> 11) & 0x7,
        "queue_band": (phb >> 8) & 0x7,
        "aggregation": (phb >> 7) & 1,
        "downsample": (phb >> 3) & 0xF,
    }


def read_jsonl(path: Path) -> list:
    rows = []
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            rows.append({"event": "unparsed", "raw": line[:200]})
    return rows


def percentile(values: list, q: float):
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def ground_truth(pub: list, consumer_table: tuple, received_copies: dict) -> dict:
    """Violations that exist in the trial, by kind, as sets of (stream, seq).

    `received_copies[stream][seq]` is the number of copies in the consumer's raw
    receipt records. A carried sample that never arrived cannot be checked; it
    counts as an undeclared omission at the next sample that did arrive, whether
    the writer or the path lost it.
    """
    truth = {kind: set() for kind in KINDS}
    by_stream: dict = {key: [] for key in STREAMS}
    ends = {}
    for row in pub:
        if row.get("event") == "src":
            by_stream[row["stream"]].append(row)
        elif row.get("event") == "end_record":
            ends[row["stream"]] = row
    for key, rows in by_stream.items():
        if not received_copies.get(key):
            continue
        rows.sort(key=lambda r: r["seq"])
        pending_drop = False
        for row in rows:
            action = row["action"]
            if action == "fault_dropped":
                pending_drop = True
                continue
            if action != "sent":
                continue
            seq = row["seq"]
            if seq not in received_copies[key]:
                pending_drop = True
                continue
            claim = decode(row["phb"])
            if consumer_table[lut_index(row["qcd"], row["tier"])] != row["phb"]:
                truth["audit_fail"].add((key, seq))
            if not claim["admit"]:
                truth["admission"].add((key, seq))
            else:
                if (row["channel"] == "rel") != bool(claim["reliable"]):
                    truth["reliability"].add((key, seq))
                if seq % (1 << claim["downsample"]) != 0:
                    truth["decimation"].add((key, seq))
                if received_copies[key][seq] != 1 + claim["redundancy"]:
                    truth["redundancy"].add((key, seq))
            if ((row["qcd"] >> 13) & 0x7) != STREAMS[key]["band"]:
                truth["descriptor"].add((key, seq))
            if pending_drop:
                truth["omission"].add((key, seq))
                pending_drop = False
        if pending_drop and key in ends:
            truth["omission"].add((key, ends[key]["seq"]))
    return truth


def analyze(trial_dir: Path, tables_dir: Path) -> dict:
    manifest = json.loads((trial_dir / "manifest.json").read_text())
    arm = manifest["arm"]
    pub = read_jsonl(trial_dir / "publisher.jsonl")
    con = read_jsonl(trial_dir / "consumer.jsonl")
    consumer_table = load_table(tables_dir / manifest["consumer"]["table_file"])

    def first(rows, event):
        return next((r for r in rows if r.get("event") == event), None)

    pub_config = first(pub, "publisher_config")
    pub_summary = first(pub, "publisher_summary")
    con_config = first(con, "consumer_config")
    con_summary = first(con, "consumer_summary")

    # ------------------------------------------------------------ integrity
    problems = []
    if manifest.get("publisher_exit") != 0:
        problems.append("publisher exit %r" % manifest.get("publisher_exit"))
    if manifest.get("consumer_exit") != 0:
        problems.append("consumer exit %r" % manifest.get("consumer_exit"))
    if pub_config is None or pub_summary is None:
        problems.append("publisher log incomplete")
    if con_config is None or con_summary is None:
        problems.append("consumer log incomplete")
    if pub_config and (pub_config.get("fault") != manifest["publisher"]["fault"]
                       or pub_config.get("carrier") != manifest["publisher"]["carrier"]
                       or pub_config.get("run_id") != manifest["run_id"]):
        problems.append("publisher configuration differs from the plan")
    if con_config and con_config.get("mode") != manifest["consumer"]["match"]:
        problems.append("consumer configuration differs from the plan")
    if con_summary and not con_summary.get("publisher_removed"):
        problems.append("consumer did not observe the publisher leave")
    if any(r.get("event") in ("publisher_abort", "consumer_abort", "unparsed") for r in pub + con):
        problems.append("abort or unparsed line in a log")
    duration = pub_config["duration_s"] if pub_config else 0
    src_counts = {key: 0 for key in STREAMS}
    write_failures = 0
    for row in pub:
        if row.get("event") == "src":
            src_counts[row["stream"]] += 1
            if not row.get("write_ok", True):
                write_failures += 1
    for key, spec in STREAMS.items():
        if src_counts[key] != duration * spec["rate_hz"]:
            problems.append("stream %s has %d source samples" % (key, src_counts[key]))
    if write_failures:
        problems.append("%d write failures" % write_failures)
    foreign = sum(1 for r in con if r.get("event") == "dds_receive"
                  and r.get("run_id") != manifest["run_id"])
    if foreign:
        problems.append("%d samples of another run" % foreign)

    # --------------------------------------------------------- what arrived
    received: dict = {key: {} for key in STREAMS}
    received_copies: dict = {key: {} for key in STREAMS}
    copies_received = {key: 0 for key in STREAMS}
    for row in con:
        if row.get("event") != "dds_receive":
            continue
        key = row["stream"]
        copies_received[key] += 1
        received[key].setdefault(row["seq"], row["received_steady_ns"])
        received_copies[key][row["seq"]] = received_copies[key].get(row["seq"], 0) + 1
    sent: dict = {key: {} for key in STREAMS}
    copies_sent = {key: 0 for key in STREAMS}
    for row in pub:
        if row.get("event") == "src" and row["action"] == "sent":
            sent[row["stream"]][row["seq"]] = row
            copies_sent[row["stream"]] += row["copies"]

    refused_bands = sorted({r["band"] for r in con if r.get("event") == "band_refused"})
    readers = {r["stream"] for r in con if r.get("event") == "readers_created"}
    matched = {}
    for row in con:
        if row.get("event") == "subscription_matched" and row.get("current_count", 0) >= 1:
            matched.setdefault((row["stream"], row["channel"]), row["steady_ns"])

    streams = {}
    for key in STREAMS:
        arrivals = sorted(received[key].values())
        gaps_ms = [(b - a) / 1e6 for a, b in zip(arrivals, arrivals[1:])]
        streams[key] = {
            "source_samples": src_counts[key],
            "carried": len(sent[key]),
            "delivered": len(received[key]),
            "delivery_ratio": (len(set(received[key]) & set(sent[key])) / len(sent[key]))
                              if sent[key] else None,
            "copies_sent": copies_sent[key],
            "copies_received": copies_received[key],
            "gap_ms_p99": percentile(gaps_ms, 0.99),
            "gap_ms_max": max(gaps_ms) if gaps_ms else None,
            "readers_created": key in readers,
            "matched": (key, "rel") in matched or (key, "be") in matched,
        }

    discovered = next((r["steady_ns"] for r in con if r.get("event") == "participant_discovered"
                       and r.get("peer_name") == "ddspa-h9-publisher"), None)
    c0_match = matched.get(("c0", "rel"))
    match_delay_ms = ((c0_match - discovered) / 1e6
                      if discovered is not None and c0_match is not None else None)
    all_matched_delay_ms = ((max(matched.values()) - discovered) / 1e6
                            if discovered is not None and matched else None)

    # ------------------------------------------- violations: truth vs flags
    truth = ground_truth(pub, consumer_table, received_copies)
    flags = {kind: set() for kind in KINDS}
    for row in con:
        if row.get("event") == "audit_fail":
            flags["audit_fail"].add((row["stream"], row["seq"]))
        elif row.get("event") == "treatment_violation":
            flags[row["kind"]].add((row["stream"], row["seq"]))
    checks = {}
    for kind in KINDS:
        checks[kind] = {
            "present": len(truth[kind]),
            "flagged": len(flags[kind]),
            "detected": len(truth[kind] & flags[kind]),
            "missed": len(truth[kind] - flags[kind]),
            "false_alarms": len(flags[kind] - truth[kind]),
        }
    checked_samples = sum(len(received[key]) for key in STREAMS)
    violating = set()
    for kind in KINDS:
        violating |= truth[kind]
    received_ids = {(key, seq) for key in STREAMS for seq in received[key]}

    return {
        "trial": trial_dir.name,
        "arm": arm,
        "run_id": manifest["run_id"],
        "complete": not problems,
        "problems": problems,
        "streams": streams,
        "refused_bands": refused_bands,
        "operator_events": {
            "band_refused": len(refused_bands),
            "audit_fail": len(flags["audit_fail"]),
            "treatment_violation": sum(len(flags[k]) for k in KINDS if k != "audit_fail"),
        },
        "match_delay_ms": match_delay_ms,
        "all_matched_delay_ms": all_matched_delay_ms,
        "matched_endpoints": len(matched),
        "checks": checks,
        "checked_samples": checked_samples,
        "consistent_samples": len(received_ids - violating),
        "analysis_schema": "dds-pa-h9-analysis/v2",
        "end_record_violation_ids": len(violating - received_ids),
        "carried_not_delivered": sum(
            len(set(sent[key]) - set(received[key])) for key in STREAMS if received[key]),
        "missed_total": sum(c["missed"] for c in checks.values()),
        "false_alarm_total": sum(c["false_alarms"] for c in checks.values()),
    }


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: analyze_h9.py TRIAL_DIR TABLES_DIR", file=sys.stderr)
        return 2
    result = analyze(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps(result, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
