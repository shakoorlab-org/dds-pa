#!/usr/bin/env python3
"""Every single-bit corruption of the sender's table under the H9 workload.

The table-fault arms of H9 injected two faults on the bench. This script
extends them by enumeration, with no hardware and no logs. It repeats the
publisher's classify-and-send logic (h9_dds_endpoint.cpp: one lookup per
source sample, shed if the entry does not admit, withhold by the downsampling
exponent, else carry) for the frozen stream catalogue and tier script of H9,
and it applies the reader's report check with the correct table.

Before it enumerates, it must reproduce the bench: the carried samples and
copies of the reference arm, and the report failures per trial of the two
table-fault arms, as the per-trial analyses of H9 record them. It stops if any
of these differ.

The script runs in two layouts and finds its files in either.

In the paper's source package (scripts/):
  Inputs:  evidence/policy/policy-1.1.0.bin, policy-1.0.0.bin,
           policy-1.1.0-corrupt.bin (the tables that H9 used), and the
           per-trial analyses in evidence/h9-analysis-v2/trials
  Output:  evidence/table-flip-enumeration.json

In the source repository (testbed/h9/analysis/):
  Inputs:  testbed/h9/policy (the same three tables) and
           results/h9/analysis-v2/trials
  Output:  results/h9/table-flip-enumeration.json
"""
from __future__ import annotations

import collections
import hashlib
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
if (ROOT / "evidence/policy").is_dir():      # the paper's source package
    POLICY = ROOT / "evidence/policy"
    ANALYSES = ROOT / "evidence/h9-analysis-v2/trials"
    OUT = ROOT / "evidence/table-flip-enumeration.json"
else:                                        # the source repository
    REPO = HERE.parents[3]
    POLICY = REPO / "testbed/h9/policy"
    ANALYSES = REPO / "results/h9/analysis-v2/trials"
    OUT = REPO / "results/h9/table-flip-enumeration.json"

ENTRIES = 32768
# Stream catalogue of H9: key, criticality, validity, coupling, novelty of
# most samples, novelty of every alt_every-th sample, alt_every, rate in Hz.
STREAMS = [("c0", 0, 9, 3, 7, 7, 0, 20), ("c1", 1, 11, 2, 7, 7, 0, 20),
           ("c3", 3, 12, 0, 3, 3, 0, 50), ("c5", 5, 15, 0, 0, 3, 5, 50)]
TIERS, SEGMENT_S, DURATION_S = [7, 5, 4, 2], 3, 12


def load(name: str) -> list[int]:
    raw = (POLICY / name).read_bytes()
    assert len(raw) == 2 * ENTRIES, name
    return list(struct.unpack("<%dH" % ENTRIES, raw))


def index(c: int, t: int, n: int, k: int, tier: int) -> int:
    return ((c << 9) | (t << 5) | (n << 2) | k) * 8 + (tier & 7)


def run(sender: list[int]):
    """One trial. Returns carried and copies per stream, the lookups per entry,
    and the delivered samples per entry as (stream, sequence number, report)."""
    per_stream, lookups, delivered = {}, collections.Counter(), collections.defaultdict(list)
    for key, c, t, k, base_n, alt_n, alt_every, rate in STREAMS:
        carried = copies = 0
        for seq in range(DURATION_S * rate):
            tier = TIERS[min(seq // (SEGMENT_S * rate), len(TIERS) - 1)]
            n = alt_n if (alt_every and seq % alt_every == 0) else base_n
            entry = index(c, t, n, k, tier)
            lookups[entry] += 1
            word = sender[entry]
            admit, redundancy, downsample = (word >> 15) & 1, (word >> 11) & 7, (word >> 3) & 0xF
            if not admit or (seq & ((1 << downsample) - 1)) != 0:
                continue                      # shed or withheld, and declared as such
            carried += 1
            copies += 1 + redundancy
            delivered[entry].append((key, seq, word))
        per_stream[key] = {"carried": carried, "copies": copies}
    return per_stream, lookups, delivered


def report_failures(sender: list[int], reader: list[int]) -> int:
    _, _, delivered = run(sender)
    return sum(1 for entry, items in delivered.items() for _, _, word in items if word != reader[entry])


def bench(arm: str) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(ANALYSES.glob("trial-%s-*/analysis.json" % arm))]


def main() -> int:
    good, old, bad = load("policy-1.1.0.bin"), load("policy-1.0.0.bin"), load("policy-1.1.0-corrupt.bin")
    per_stream, lookups, delivered = run(good)

    # The enumeration counts only if this logic reproduces the bench.
    reference = bench("identical")
    assert len(reference) == 30
    for trial in reference:
        for key, got in per_stream.items():
            assert trial["streams"][key]["carried"] == got["carried"], (trial["trial"], key)
            assert trial["streams"][key]["copies_sent"] == got["copies"], (trial["trial"], key)
    predicted = {"skew-stale-table": report_failures(old, good), "skew-corrupt-entry": report_failures(bad, good)}
    for arm, value in predicted.items():
        trials = bench(arm)
        assert len(trials) == 30
        for trial in trials:
            check = trial["checks"]["audit_fail"]
            assert check["present"] == check["flagged"] == check["detected"] == value, (trial["trial"], value)

    looked_up = sorted(lookups)
    flagged = 0
    silent = collections.Counter()
    for entry in looked_up:
        before = good[entry]
        for bit in range(16):
            corrupted = list(good)
            corrupted[entry] = before ^ (1 << bit)
            _, _, after = run(corrupted)
            if any(word != before for _, _, word in after.get(entry, [])):
                flagged += 1                  # a delivered sample reports the corrupted word
            elif not (before >> 15) & 1:
                silent["entry_that_the_policy_sheds"] += 1
            elif not (corrupted[entry] >> 15) & 1:
                silent["admit_bit_cleared"] += 1
            else:
                silent["downsampling_leaves_no_sample"] += 1

    flips_in_use = 16 * len(looked_up)
    result = {
        "note": "Enumeration with the sending logic of the H9 endpoint. No bench run.",
        "tables": {name: hashlib.sha256((POLICY / name).read_bytes()).hexdigest()
                   for name in ("policy-1.1.0.bin", "policy-1.0.0.bin", "policy-1.1.0-corrupt.bin")},
        "reproduces_the_bench": {
            "reference_arm_carried_and_copies": per_stream,
            "report_failures_per_trial": predicted,
            "trials_compared": 90,
        },
        "entries": ENTRIES,
        "single_bit_corruptions": 16 * ENTRIES,
        "entries_looked_up": len(looked_up),
        "entries_used_by_a_delivered_sample": len(delivered),
        "corruptions_in_an_entry_looked_up": flips_in_use,
        "percent_of_all_corruptions": round(100.0 * flips_in_use / (16 * ENTRIES), 3),
        "flagged_by_the_report_check": flagged,
        "no_sample_of_the_entry_delivered": flips_in_use - flagged,
        "no_sample_delivered_by_cause": dict(sorted(silent.items())),
        "withheld_against_the_policy_and_declared": silent["admit_bit_cleared"] + silent["downsampling_leaves_no_sample"],
    }
    assert sum(silent.values()) == flips_in_use - flagged
    OUT.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: result[k] for k in (
        "single_bit_corruptions", "entries_looked_up", "entries_used_by_a_delivered_sample",
        "corruptions_in_an_entry_looked_up", "percent_of_all_corruptions", "flagged_by_the_report_check",
        "no_sample_of_the_entry_delivered", "no_sample_delivered_by_cause",
        "withheld_against_the_policy_and_declared")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
