#!/usr/bin/env python3
"""Recount campaign H9 from its raw logs, without either analysis script.

This audit shares no code with dds-qa/testbed/h9/analyze_h9.py or with
scripts/analyze_h9_v2.py. It reads, for each of the 330 trials, only

    manifest.json     the planned configuration and the exit codes
    publisher.jsonl   the action that the publisher logged for every source sample
    consumer.jsonl    the raw receipt records and the flags that the consumer raised

together with the three table files, the trial plan and the pinned hashes. It
writes evidence/h9-count-audit.json, which scripts/make_h9_results.py compares
with the totals of the corrected analysis before it writes any number.

Counting units (the paper uses the same ones):

    source sample   one sample that the application generated
    carried sample  a source sample that the policy admitted and kept, so the
                    publisher sent it (one or more copies)
    copy            one transmission of a carried sample
    received sample a carried sample of which at least one copy arrived
    violation       one (stream, sequence number) at which a relation fails.
                    A report, reliability, downsampling or redundancy violation
                    sits on the received sample itself. An undeclared omission
                    sits on the next record that arrived after the gap, which is
                    a received sample or, for a gap at the end of a stream, the
                    end record. An end record is not a sample.

The second half adds two analyses that the frozen protocol did not specify.
They are marked post hoc here and in the supplement: differences in the p99
receipt gap paired by block, and a confidence bound on the share of trials with
a false alarm.
"""

from __future__ import annotations

import json
import os
import random
import statistics
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# H9_ARCHIVE names the folder that holds h9/ (tables, plan, pins) and
# results/h9/trials/ (raw logs). H9_AUDIT_OUT names the output file.
ARCHIVE = Path(os.environ.get("H9_ARCHIVE", ROOT.parent / "dds-qa/testbed"))
TRIALS = ARCHIVE / "results/h9/trials"
TABLES = ARCHIVE / "h9/policy"
PLAN = ARCHIVE / "h9/h9_trial_plan.json"
PINS = ARCHIVE / "h9/h9_pins.json"
OUT = Path(os.environ.get("H9_AUDIT_OUT", ROOT / "evidence/h9-count-audit.json"))
BAND = {"c0": 0, "c1": 1, "c3": 3, "c5": 5}
SEED = 20261208
RESAMPLES = 10000
PER_SAMPLE_KINDS = ("report", "reliability", "decimation", "redundancy", "admission", "descriptor")
# Arms whose treatment is tallied by stream and link tier: one policy on both
# sides (version 1.1.0), and the RxO-only arm, whose publisher held version 1.0.0.
TIER_ARMS = {"identical": "1.1.0", "rollout-none": "1.0.0"}
SEGMENT_S = 3


def load_table(name: str) -> tuple:
    raw = (TABLES / name).read_bytes()
    if len(raw) != 65536:
        raise SystemExit("%s is not a 32768-entry table" % name)
    return struct.unpack("<32768H", raw)


def entry_index(descriptor: int, tier: int) -> int:
    c, t = (descriptor >> 13) & 7, (descriptor >> 9) & 15
    n, k = (descriptor >> 6) & 7, descriptor & 3
    return 8 * ((c << 9) | (t << 5) | (n << 2) | k) + (tier & 7)


def codeword(word: int) -> dict:
    return {"admit": word >> 15 & 1, "reliable": word >> 14 & 1, "copies": 1 + (word >> 11 & 7),
            "exponent": word >> 3 & 15}


def read_rows(path: Path) -> list:
    rows = []
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if line.startswith("{"):
            rows.append(json.loads(line))
    return rows


def p99(values: list) -> float:
    ordered = sorted(values)
    pos = (len(ordered) - 1) * 0.99
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def main() -> int:
    if not TRIALS.is_dir():
        raise SystemExit("the H9 result archive is not at %s" % TRIALS)
    tables = {name: load_table(name) for name in
              ("policy-1.0.0.bin", "policy-1.1.0.bin", "policy-1.1.0-corrupt.bin")}
    plan = json.loads(PLAN.read_text())["trials"]
    block_of = {item["name"]: item["block"] for item in plan}

    per_arm: dict = defaultdict(Counter)
    by_kind: dict = defaultdict(Counter)
    entries_used: dict = defaultdict(set)
    entries_faulty: dict = defaultdict(set)
    reliability_source: Counter = Counter()
    ack_waits: Counter = Counter()
    omission_place: Counter = Counter()
    gap_p99: dict = defaultdict(lambda: defaultdict(dict))
    gaps_per_trial: dict = defaultdict(set)
    by_tier: dict = defaultdict(lambda: defaultdict(list))
    started = []

    for trial_dir in sorted(TRIALS.iterdir()):
        manifest = json.loads((trial_dir / "manifest.json").read_text())
        arm = manifest["arm"]
        started.append((manifest["started_utc"], trial_dir.name, manifest["finished_utc"]))
        publisher = read_rows(trial_dir / "publisher.jsonl")
        consumer = read_rows(trial_dir / "consumer.jsonl")
        table = tables[manifest["consumer"]["table_file"]]

        source: dict = defaultdict(list)
        end_records = {}
        for row in publisher:
            if row.get("event") == "src":
                source[row["stream"]].append(row)
            elif row.get("event") == "end_record":
                end_records[row["stream"]] = row
            elif row.get("event") == "publisher_ack_wait":
                ack_waits[bool(row["acknowledged"])] += 1

        copies: dict = defaultdict(Counter)
        first_receipt: dict = defaultdict(dict)
        flags: dict = defaultdict(set)
        for row in consumer:
            event = row.get("event")
            if event == "dds_receive":
                if row["run_id"] != manifest["run_id"]:
                    raise SystemExit("%s: a sample of another run arrived" % trial_dir.name)
                copies[row["stream"]][row["seq"]] += 1
                first_receipt[row["stream"]].setdefault(row["seq"], row["received_steady_ns"])
                reliability_source[row["reliability_source"]] += 1
            elif event == "audit_fail":
                flags["report"].add((row["stream"], row["seq"]))
            elif event == "treatment_violation":
                flags[row["kind"]].add((row["stream"], row["seq"]))
                if row["kind"] == "omission":
                    omission_place[row["at"]] += 1

        received = {(stream, seq) for stream in copies for seq in copies[stream]}
        if arm in TIER_ARMS:
            tally: dict = defaultdict(Counter)
            for stream, rows in source.items():
                for row in rows:
                    cell = tally[(stream, row["tier"])]
                    cell["source"] += 1
                    if row["action"] == "sent":
                        cell["carried"] += 1
                        cell["copies"] += row["copies"]
                        cell["reliable"] += row["channel"] == "rel"
                        cell["received"] += row["seq"] in copies[stream]
            for key, cell in tally.items():
                by_tier[arm][key].append(dict(cell))
        truth: dict = defaultdict(set)
        carried_received = set()
        for stream, rows in source.items():
            rows.sort(key=lambda r: r["seq"])
            per_arm[arm]["source_samples"] += len(rows)
            gap_open = False
            for row in rows:
                if row["action"] == "fault_dropped":
                    gap_open = True
                    continue
                if row["action"] != "sent":
                    continue
                per_arm[arm]["carried_samples"] += 1
                per_arm[arm]["copies_sent"] += row["copies"]
                if not copies[stream]:
                    continue                      # no reader was matched for this stream
                seq = row["seq"]
                if seq not in copies[stream]:
                    per_arm[arm]["sent_to_a_matched_reader_and_not_received"] += 1
                    gap_open = True
                    continue
                carried_received.add((stream, seq))
                index = entry_index(row["qcd"], row["tier"])
                entries_used[arm].add(index)
                report = codeword(row["phb"])
                if table[index] != row["phb"]:
                    truth["report"].add((stream, seq))
                    entries_faulty[arm].add(index)
                if not report["admit"]:
                    truth["admission"].add((stream, seq))
                else:
                    if (row["channel"] == "rel") != bool(report["reliable"]):
                        truth["reliability"].add((stream, seq))
                    if seq % (1 << report["exponent"]):
                        truth["decimation"].add((stream, seq))
                    if copies[stream][seq] != report["copies"]:
                        truth["redundancy"].add((stream, seq))
                if (row["qcd"] >> 13) & 7 != BAND[stream]:
                    truth["descriptor"].add((stream, seq))
                if gap_open:
                    truth["omission"].add((stream, seq))
                    gap_open = False
            if gap_open and copies[stream] and stream in end_records:
                truth["omission"].add((stream, end_records[stream]["seq"]))
        if received != carried_received:
            raise SystemExit("%s: a received sample has no carried source sample" % trial_dir.name)

        violating = set()
        flagged = set()
        kinds_at = Counter()
        for kind in set(truth) | set(flags):
            present, raised = truth[kind], flags[kind]
            by_kind[kind]["present"] += len(present)
            by_kind[kind]["detected"] += len(present & raised)
            by_kind[kind]["missed"] += len(present - raised)
            by_kind[kind]["false_alarms"] += len(raised - present)
            per_arm[arm]["%s_present" % kind] += len(present)
            per_arm[arm]["%s_detected" % kind] += len(present & raised)
            violating |= present
            flagged |= raised
            for where in present:
                kinds_at[where] += 1
        per_arm[arm]["trials"] += 1
        per_arm[arm]["received_samples"] += len(received)
        per_arm[arm]["received_copies"] += sum(sum(c.values()) for c in copies.values())
        per_arm[arm]["received_with_violation"] += len(received & violating)
        per_arm[arm]["violations_at_end_record"] += len(violating - received)
        per_arm[arm]["received_without_violation"] += len(received - violating)
        per_arm[arm]["flags_on_received_without_violation"] += len((flagged & received) - violating)
        per_arm[arm]["flags_without_violation"] += len(flagged - violating)
        per_arm[arm]["trials_with_false_alarm"] += int(bool(flagged - violating))
        per_arm[arm]["trials_with_miss"] += int(bool(violating - flagged))
        per_arm[arm]["trials_with_traffic"] += int(bool(received))
        per_arm[arm]["records_with_two_kinds_of_violation"] += sum(1 for n in kinds_at.values() if n > 1)

        for stream in ("c0", "c1"):
            arrivals = sorted(first_receipt[stream].values())
            gaps = [(b - a) / 1e6 for a, b in zip(arrivals, arrivals[1:])]
            if gaps:
                gap_p99[arm][stream][block_of[trial_dir.name]] = p99(gaps)
                gaps_per_trial[arm].add(len(gaps))

    total: Counter = Counter()
    for counts in per_arm.values():
        total.update(counts)

    # ------------------------------------------------ plan order and the freeze
    started.sort()
    names = [item["name"] for item in plan]
    blocks: dict = defaultdict(list)
    for item in plan:
        blocks[item["block"]].append(item["arm"])
    pins = json.loads(PINS.read_text())
    order = {
        "blocks": len(blocks),
        "arms_per_block": sorted({len(v) for v in blocks.values()}),
        "every_block_is_a_permutation_of_the_arms": all(len(set(v)) == len(v) == len(per_arm)
                                                         for v in blocks.values()),
        "executed_order_equals_plan": [name for _, name, _ in started] == names,
        "pins_frozen_utc": pins["frozen_utc"],
        "first_trial_started_utc": started[0][0],
        "last_trial_finished_utc": started[-1][2],
        "freeze_precedes_first_trial": pins["frozen_utc"] < started[0][0],
    }

    # --------------------------------- post hoc: p99 gap differences paired by block
    rng = random.Random(SEED)
    paired = {}
    for arm in ("rollout-partition", "rollout-userdata"):
        for stream in ("c0", "c1"):
            this, reference = gap_p99[arm][stream], gap_p99["identical"][stream]
            keys = sorted(this)
            if keys != sorted(reference):
                raise SystemExit("blocks differ between %s and identical" % arm)
            diffs = {k: this[k] - reference[k] for k in keys}
            boots = sorted(statistics.median(diffs[rng.choice(keys)] for _ in keys)
                           for _ in range(RESAMPLES))
            paired["%s/%s" % (arm, stream)] = {
                "blocks": len(keys),
                "median_paired_difference_ms": statistics.median(diffs.values()),
                "ci95_ms": [boots[int(0.025 * RESAMPLES)], boots[int(0.975 * RESAMPLES) - 1]],
                "largest_paired_increase_ms": max(diffs.values()),
                "largest_p99_gap_ms": max(this.values()),
            }
    traffic_trials = total["trials_with_traffic"]
    bound = 1.0 - 0.05 ** (1.0 / traffic_trials)

    treatment = {}
    for arm, version in TIER_ARMS.items():
        cells = []
        for (stream, tier), trials in sorted(by_tier[arm].items(), key=lambda kv: (kv[0][0], -kv[0][1])):
            cell = {"stream": stream, "tier": tier, "trials": len(trials), "segment_s": SEGMENT_S}
            for field in ("source", "carried", "copies", "reliable", "received"):
                values = [t.get(field, 0) for t in trials]
                cell[field] = statistics.median(values)
                cell[field + "_range"] = [min(values), max(values)]
            cells.append(cell)
        treatment[arm] = {"publisher_policy": version, "cells": cells}

    audit = {
        "schema": "dds-pa-h9-count-audit/v1",
        "inputs": "manifest.json, publisher.jsonl and consumer.jsonl of every trial in "
                  "dds-qa/testbed/results/h9/trials, the three tables, the trial plan and the pins",
        "shares_no_code_with": ["dds-qa/testbed/h9/analyze_h9.py", "scripts/analyze_h9_v2.py"],
        "treatment_by_stream_and_tier": treatment,
        "totals": {
            "trials": total["trials"],
            "trials_with_traffic": traffic_trials,
            "source_samples": total["source_samples"],
            "carried_samples": total["carried_samples"],
            "copies_sent": total["copies_sent"],
            "received_samples": total["received_samples"],
            "received_copies": total["received_copies"],
            "received_with_violation": total["received_with_violation"],
            "violations_at_end_record": total["violations_at_end_record"],
            "received_without_violation": total["received_without_violation"],
            "flags_on_received_without_violation": total["flags_on_received_without_violation"],
            "flags_without_violation": total["flags_without_violation"],
            "trials_with_false_alarm": total["trials_with_false_alarm"],
            "trials_with_miss": total["trials_with_miss"],
            "records_with_two_kinds_of_violation": total["records_with_two_kinds_of_violation"],
            "sent_to_a_matched_reader_and_not_received": total["sent_to_a_matched_reader_and_not_received"],
        },
        "by_kind": {kind: dict(by_kind[kind]) for kind in sorted(by_kind)},
        "omission_flags_by_place": dict(omission_place),
        "reliability_source_of_receipt_records": dict(reliability_source),
        "publisher_acknowledgment_waits": {"acknowledged": ack_waits[True], "timed_out": ack_waits[False]},
        "per_arm": {arm: dict(sorted(counts.items()), table_entries_used=len(entries_used[arm]),
                              faulty_entries_used=sorted(entries_faulty[arm]))
                    for arm, counts in sorted(per_arm.items())},
        "c0_gaps_per_trial": {arm: sorted(v) for arm, v in sorted(gaps_per_trial.items())},
        "order": order,
        "post_hoc": {
            "note": "Not specified by the frozen protocol. Reported in the supplement as post hoc.",
            "p99_gap_difference_paired_by_block": paired,
            "false_alarm_bound": {
                "trials_with_traffic": traffic_trials,
                "trials_with_false_alarm": total["trials_with_false_alarm"],
                "one_sided_95_upper_bound_on_share_of_trials": bound,
                "method": "exact binomial bound for zero events, 1 - 0.05**(1/n)",
            },
        },
    }
    OUT.write_text(json.dumps(audit, indent=1, sort_keys=True) + "\n")
    print(json.dumps({"totals": audit["totals"], "by_kind": audit["by_kind"], "order": order,
                      "omission_flags_by_place": audit["omission_flags_by_place"]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
