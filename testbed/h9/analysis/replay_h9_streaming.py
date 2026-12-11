#!/usr/bin/env python3
"""Replay the H9 receipt records through a streaming form of two checks.

Post hoc analysis. The frozen protocol of H9 did not specify it, and the
endpoint that ran in the campaign did not contain this code.

In the campaign, the consumer kept one record for every carried sample of a
stream and ran the redundancy and omission parts of the treatment check when
the stream ended. This script asks what a form with bounded state would have
done with the same receipts. It reads, for each of the 330 trials, the raw
receipt records and end records that the consumer logged, in the order of the
consumer's own clock, and applies this rule to each stream:

    state    one open record: the newest sequence number seen, the number of
             copies of it, its reported codeword and its time of first arrival
    receipt  with the open sequence number: count one more copy
    receipt  with a higher sequence number: close the open record (flag a
             redundancy violation if its copies differ from the reported
             number), then compare the gap in sequence numbers with the count
             that the new record declares (flag an omission if they differ),
             and open the new record
    receipt  with a lower sequence number: a late copy of a closed record
             (counted, and never seen in these logs)
    end      close the open record and test the last gap in the same way

The script then compares its flags with the redundancy and omission flags that
the consumer raised at the end of each stream. The delay of a flag is the time
from the first arrival of the record that was open to the arrival that decided
it, on the consumer's clock. For an omission this is an upper bound, because
the omitted sample would have arrived after the open record.

The rule needs the receipts of a stream in the order sent, across its two
writers (reliable and best-effort), with the copies and the end record. The
script counts what would break that order: receipts below the open sequence
number, receipts after the end record, and streams without an end record. A
stream that stops without an end record would leave its open record undecided,
so the delays that the script reports are observations and no bound.

Output: evidence/h9-streaming-replay.json. Needs the raw logs (H9_ARCHIVE or
the dds-qa workspace next to this folder).
"""

from __future__ import annotations

import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = Path(os.environ.get("H9_ARCHIVE", ROOT.parent / "dds-qa/testbed"))
TRIALS = ARCHIVE / "results/h9/trials"
OUT = Path(os.environ.get("H9_REPLAY_OUT", ROOT / "evidence/h9-streaming-replay.json"))
STREAMS = ("c0", "c1", "c3", "c5")


def admitted(word: int) -> bool:
    return bool(word >> 15 & 1)


def extra_copies(word: int) -> int:
    return word >> 11 & 0x7


def rows(path: Path) -> list:
    out = []
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if line.startswith("{"):
            out.append(json.loads(line))
    return out


def percentile(values: list, share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(share * len(ordered) + 0.5)) - 1))]


def replay(events: list) -> tuple:
    """events: (time_ns, kind, seq, phb, withheld) of one stream, in time order."""
    flags, late = [], 0
    open_seq, open_copies, open_phb, open_first = None, 0, 0, None

    def close(now: int) -> None:
        if open_seq is not None and admitted(open_phb) and open_copies != 1 + extra_copies(open_phb):
            flags.append(("redundancy", open_seq, "sample", now - open_first))

    def gap_test(now: int, seq: int, declared: int, where: str) -> None:
        previous = -1 if open_seq is None else open_seq
        if seq - previous - 1 != declared:
            flags.append(("omission", seq, where, None if open_first is None else now - open_first))

    for now, kind, seq, phb, withheld in events:
        if kind == "end":
            close(now)
            gap_test(now, seq, withheld, "end")
            open_seq, open_first = None, None
            break
        if open_seq is not None and seq == open_seq:
            open_copies += 1
        elif open_seq is not None and seq < open_seq:
            late += 1
        else:
            close(now)
            gap_test(now, seq, withheld, "sample")
            open_seq, open_copies, open_phb, open_first = seq, 1, phb, now
    return flags, late


def main() -> int:
    if not TRIALS.is_dir():
        print("raw H9 logs not found at %s" % TRIALS, file=sys.stderr)
        return 2
    totals = Counter()
    delays = defaultdict(list)
    per_arm = defaultdict(Counter)
    records_held = []
    disagreements = []
    trials = 0
    for trial_dir in sorted(TRIALS.iterdir()):
        manifest = json.loads((trial_dir / "manifest.json").read_text())
        arm = manifest["arm"]
        log = rows(trial_dir / "consumer.jsonl")
        trials += 1
        by_stream = defaultdict(list)
        distinct = defaultdict(set)
        channels = defaultdict(set)
        end_time = {}
        for row in log:
            if row["event"] == "dds_receive":
                by_stream[row["stream"]].append((row["received_steady_ns"], "data", row["seq"], row["phb"],
                                                 row["withheld"]))
                distinct[row["stream"]].add(row["seq"])
                channels[row["stream"]].add(row["channel"])
            elif row["event"] == "end_record_received":
                by_stream[row["stream"]].append((row["steady_ns"], "end", row["seq"], 0, row["withheld"]))
                end_time[row["stream"]] = row["steady_ns"]
        raised = {(r["kind"], r["stream"], r["seq"], r.get("at", "sample")) for r in log
                  if r["event"] == "treatment_violation" and r["kind"] in ("redundancy", "omission")}
        replayed = set()
        for stream in STREAMS:
            events = sorted(by_stream.get(stream, []), key=lambda e: e[0])
            if not events:
                continue
            records_held.append(len(distinct[stream]))
            flags, late = replay(events)
            totals["late_receipts"] += late
            totals["streams"] += 1
            if len(channels[stream]) > 1:
                totals["streams_both_writers"] += 1
            if stream not in end_time:
                totals["streams_without_end_record"] += 1
            else:
                totals["receipts_after_end_record"] += sum(
                    1 for e in events if e[1] == "data" and e[0] >= end_time[stream])
            for kind, seq, where, delay in flags:
                replayed.add((kind, stream, seq, where))
                totals[kind] += 1
                totals["flags"] += 1
                per_arm[arm][kind] += 1
                if where == "end":
                    totals["flags_at_end_record"] += 1
                if delay is None:
                    totals["flags_on_first_record"] += 1
                else:
                    delays[kind].append(delay / 1e6)
                    delays["all"].append(delay / 1e6)
        if replayed != raised:
            disagreements.append({"trial": trial_dir.name, "only_replay": sorted(replayed - raised),
                                  "only_endpoint": sorted(raised - replayed)})
        totals["endpoint_flags"] += len(raised)

    def describe(values: list) -> dict:
        return {"flags": len(values), "median_ms": round(statistics.median(values), 2),
                "p99_ms": round(percentile(values, 0.99), 2), "max_ms": round(max(values), 2)}

    report = {
        "note": "Post hoc replay of the recorded receipts. Not specified by the frozen protocol and not the "
                "code that ran on the consumer.",
        "trials": trials,
        "streams_replayed": totals["streams"],
        "flags": {"replay": totals["flags"], "endpoint_at_end_of_stream": totals["endpoint_flags"],
                  "redundancy": totals["redundancy"], "omission": totals["omission"],
                  "omission_at_end_record": totals["flags_at_end_record"],
                  "on_first_record_of_a_stream": totals["flags_on_first_record"]},
        "same_flags_as_endpoint_in_every_trial": not disagreements,
        "disagreements": disagreements,
        "late_receipts": totals["late_receipts"],
        "order": {"streams_with_both_writers": totals["streams_both_writers"],
                  "receipts_below_the_open_record": totals["late_receipts"],
                  "receipts_after_end_record": totals["receipts_after_end_record"],
                  "streams_without_end_record": totals["streams_without_end_record"]},
        "records_held_at_once": {"replay_per_stream": 1,
                                 "endpoint_per_stream_max": max(records_held),
                                 "endpoint_per_stream_median": statistics.median(records_held)},
        "delay_to_flag_ms": {kind: describe(values) for kind, values in sorted(delays.items())},
        "flags_per_arm": {arm: dict(sorted(counts.items())) for arm, counts in sorted(per_arm.items())},
    }
    OUT.write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "disagreements"}, indent=1))
    if disagreements:
        print("%d trials disagree with the endpoint's flags" % len(disagreements), file=sys.stderr)
        return 1
    if trials != 330:
        print("expected 330 trials, found %d" % trials, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
