#!/usr/bin/env python3
"""Result macros of campaign H10 (cost under a matched workload).

    python3 scripts/make_h10_results.py --collect   copy the per-trial analyses,
                                                    the plan, the protocol and the
                                                    freeze files from the archive
    python3 scripts/make_h10_results.py             summarize and write the macros

The summary is computed here from the per-trial analyses in evidence/h10/ with
the analysis script of the campaign (scripts/analyze_h10.py, an unmodified
copy whose hash the freeze file lists). If the archive's own summary is
present, both must agree. Outputs: evidence/h10-summary.json and
figures/h10_results.tex. No hardware runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence/h10"
ARCHIVE = Path(os.environ.get("H10_ARCHIVE", ROOT.parent / "dds-qa/testbed"))
OUT_TEX = ROOT / "figures/h10_results.tex"
OUT_JSON = ROOT / "evidence/h10-summary.json"
sys.path.insert(0, str(ROOT / "scripts"))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def num(value, digits=0) -> str:
    """Thin space as thousands separator, as the other result macros."""
    text = ("%.*f" % (digits, value)) if digits else ("%d" % round(value))
    whole, _, frac = text.partition(".")
    negative = whole.startswith("-")
    whole = whole.lstrip("-")
    if negative and float(text) == 0:
        negative = False
    groups = []
    while len(whole) > 3:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    groups.insert(0, whole)
    return ("$-$" if negative else "") + "\\,".join(groups) + (("." + frac) if frac else "")


def collect() -> int:
    source = ARCHIVE / "results/h10"
    harness = ARCHIVE / "h10"
    if not (source / "CAMPAIGN_DONE").exists():
        print("the campaign is not complete at %s" % source, file=sys.stderr)
        return 2
    if EVIDENCE.exists():
        shutil.rmtree(EVIDENCE)
    (EVIDENCE / "trials").mkdir(parents=True)
    plan = json.loads((harness / "h10_trial_plan.json").read_text())
    for item in plan["trials"]:
        target = EVIDENCE / "trials" / item["name"]
        target.mkdir()
        for name in ("analysis.json", "manifest.json"):
            shutil.copy2(source / "trials" / item["name"] / name, target / name)
    for attempt in sorted((source / "discarded").glob("*")) if (source / "discarded").exists() else []:
        target = EVIDENCE / "discarded" / attempt.name
        target.mkdir(parents=True)
        shutil.copy2(attempt / "RUNNER_FAILURE.json", target / "RUNNER_FAILURE.json")
    for path in (harness / "h10_trial_plan.json", harness / "h10_pins.json",
                 harness / "protocol_freeze.sha256", harness / "protocol_freeze_amended.sha256",
                 harness / "protocol_freeze.time", ARCHIVE / "H10_PROTOCOL.md",
                 ARCHIVE / "H10_AMENDMENT_1.md", source / "idle-link-counters.json",
                 source / "campaign.log"):
        if path.exists():
            shutil.copy2(path, EVIDENCE / path.name)
    if (source / "h10-summary.json").exists():
        shutil.copy2(source / "h10-summary.json", EVIDENCE / "h10-summary-archive.json")
    shutil.copy2(harness / "analyze_h10.py", ROOT / "scripts/analyze_h10.py")
    # The lab addresses of the two hosts do not belong in the package. The
    # archive's runner names them, so this script does not have to.
    runner = (harness / "run_h10.py").read_text()
    hosts = dict(re.findall(r'^(JETSON|TS7970) = "[^@"]*@([^"]+)"', runner, flags=re.M))
    swaps = ((hosts["JETSON"], "jetson.example"), (hosts["TS7970"], "ts7970.example"))
    for path in list(EVIDENCE.rglob("manifest.json")) + [EVIDENCE / "campaign.log", EVIDENCE / "h10_pins.json"]:
        if path.exists():
            text = path.read_text()
            for old, new in swaps:
                text = text.replace(old, new)
            path.write_text(text)
    print("collected %d trials into %s" % (len(plan["trials"]), EVIDENCE))
    return 0


def main() -> int:
    if "--collect" in sys.argv:
        code = collect()
        if code:
            return code
    import analyze_h10  # the campaign's analysis script, copied by --collect
    analyze_h10.PLAN = EVIDENCE / "h10_trial_plan.json"
    summary = analyze_h10.summarize(EVIDENCE)
    archive = EVIDENCE / "h10-summary-archive.json"
    if archive.exists():
        assert json.loads(archive.read_text()) == json.loads(json.dumps(summary)), \
            "this summary differs from the one computed in the archive"
    # The analysis script is the one that was frozen before the first counted trial.
    frozen = dict(line.split()[::-1] for line in (EVIDENCE / "protocol_freeze.sha256").read_text().splitlines())
    amended = dict(line.split()[::-1] for line in
                   (EVIDENCE / "protocol_freeze_amended.sha256").read_text().splitlines())
    assert sha(ROOT / "scripts/analyze_h10.py") == frozen["analyze_h10.py"] == amended["analyze_h10.py"]
    assert sha(EVIDENCE / "h10_trial_plan.json") == frozen["h10_trial_plan.json"] == amended["h10_trial_plan.json"]
    assert sha(EVIDENCE / "H10_PROTOCOL.md") == frozen["../H10_PROTOCOL.md"] == amended["../H10_PROTOCOL.md"]
    assert sha(EVIDENCE / "H10_AMENDMENT_1.md") == amended["../H10_AMENDMENT_1.md"]
    changed = sorted(k for k in frozen if frozen[k] != amended.get(k))
    assert changed == ["run_h10.py"], changed
    assert frozen["h10_dds_endpoint.cpp"] == amended["h10_dds_endpoint.cpp"]

    per_arm = summary["trials_per_arm"]
    assert per_arm == {"ddspa": 30, "plain": 30} and summary["blocks_paired"] == 30, per_arm
    idle = json.loads((EVIDENCE / "idle-link-counters.json").read_text())
    summary["idle_link_bytes_in_60_s"] = sum(v for host in idle["delta"].values() for k, v in host.items()
                                             if k.endswith("bytes"))
    reasons = [json.loads(p.read_text())["reason"] for p in sorted(EVIDENCE.glob("discarded/*/RUNNER_FAILURE.json"))]
    summary["discarded_reasons"] = reasons
    OUT_JSON.write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")

    m = summary["metrics"]
    macros = {}

    # Facts that the prose states in words. Stop if one of them fails.
    assert summary["check_flags_and_events_in_all_trials"] == 0, "the text says that no check raised a flag"
    low, high = m["publisher_cpu_ms"]["difference_ddspa_minus_plain"]["ci95"]
    assert low <= 0 <= high, "the text says that the publisher's interval includes zero"
    for metric in ("rx_bytes", "publisher_cpu_ms", "publisher_maxrss_kb", "consumer_maxrss_kb"):
        share = m[metric]["difference_ddspa_minus_plain"]["percent_of_plain_median"]
        assert abs(share) < 1.0, "the text says that %s changed by less than 1 %%: %.2f" % (metric, share)
    assert summary["discarded_attempts"] == 2, "the supplement describes two discarded attempts"

    def put(name: str, value: str) -> None:
        macros[name] = value

    put("HtenTrials", num(sum(per_arm.values())))
    put("HtenPerArm", num(per_arm["ddspa"]))
    put("HtenDiscarded", num(summary["discarded_attempts"]))
    put("HtenFlags", num(summary["check_flags_and_events_in_all_trials"]))
    put("HtenCopies", num(summary["expectation"]["copies_per_trial"]))
    put("HtenExpectedTx", num(summary["expectation"]["expected_tx_difference_bytes_before_end_records"]))
    put("HtenIdleBytes", num(summary["idle_link_bytes_in_60_s"]))

    def diff(metric: str) -> dict:
        return m[metric]["difference_ddspa_minus_plain"]

    tx, rx = diff("tx_bytes"), diff("rx_bytes")
    put("HtenTxDiff", num(tx["median"]))
    put("HtenTxDiffLow", num(tx["ci95"][0]))
    put("HtenTxDiffHigh", num(tx["ci95"][1]))
    put("HtenTxDiffPct", num(tx["percent_of_plain_median"], 1))
    put("HtenTxPerCopy", num(tx["median"] / summary["expectation"]["copies_per_trial"], 1))
    put("HtenTxPlain", num(m["tx_bytes"]["plain"]["median"]))
    put("HtenTxDdspa", num(m["tx_bytes"]["ddspa"]["median"]))
    put("HtenTxExtra", num(tx["median"] - summary["expectation"]["expected_tx_difference_bytes_before_end_records"]))
    put("HtenRxDiff", num(rx["median"]))
    put("HtenRxDiffLow", num(rx["ci95"][0]))
    put("HtenRxDiffHigh", num(rx["ci95"][1]))
    put("HtenRxPlain", num(m["rx_bytes"]["plain"]["median"]))
    put("HtenRxDiffPct", num(rx["percent_of_plain_median"], 1))
    for metric, tag in (("tx_packets", "TxPackets"), ("rx_packets", "RxPackets"),
                        ("jetson_rx_bytes", "JetsonRx"), ("jetson_tx_bytes", "JetsonTx")):
        d = diff(metric)
        put("Hten%sDiff" % tag, num(d["median"]))
        put("Hten%sDiffLow" % tag, num(d["ci95"][0]))
        put("Hten%sDiffHigh" % tag, num(d["ci95"][1]))
        put("Hten%sPlain" % tag, num(m[metric]["plain"]["median"]))
    for metric, tag, digits in (("publisher_cpu_ms", "PubCpu", 0), ("consumer_cpu_ms", "ConCpu", 0),
                                ("publisher_maxrss_kb", "PubRss", 0), ("consumer_maxrss_kb", "ConRss", 0)):
        d = diff(metric)
        put("Hten%sDiff" % tag, num(d["median"], digits))
        put("Hten%sDiffLow" % tag, num(d["ci95"][0], digits))
        put("Hten%sDiffHigh" % tag, num(d["ci95"][1], digits))
        put("Hten%sPct" % tag, num(d["percent_of_plain_median"], 1))
        put("Hten%sPlain" % tag, num(m[metric]["plain"]["median"], digits))
        put("Hten%sDdspa" % tag, num(m[metric]["ddspa"]["median"], digits))

    # Not in the frozen analysis: where the processor time went (user or system).
    import statistics
    trials = {}
    for path in sorted((EVIDENCE / "trials").glob("*/analysis.json")):
        one = json.loads(path.read_text())
        trials.setdefault(one["arm"], {})[one["block"]] = one["metrics"]
    split = {}
    for role, tag in (("consumer", "Con"), ("publisher", "Pub")):
        for part, name in (("user", "User"), ("system", "Sys")):
            key = "%s_%s_ms" % (role, part)
            diffs = [trials["ddspa"][b][key] - trials["plain"][b][key] for b in sorted(trials["ddspa"])]
            split[key] = {"median_difference": statistics.median(diffs),
                          "plain_median": statistics.median(v[key] for v in trials["plain"].values())}
            put("Hten%s%sDiff" % (tag, name), num(split[key]["median_difference"]))
            put("Hten%s%sPlain" % (tag, name), num(split[key]["plain_median"]))
    summary["post_hoc_user_system_split_ms"] = split
    OUT_JSON.write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")

    def row(label: str, metric: str, scale: float, digits: int) -> str:
        d = diff(metric)
        return "%s & %s & %s & %s (%s to %s)\\\\" % (
            label, num(m[metric]["plain"]["median"] / scale, digits),
            num(m[metric]["ddspa"]["median"] / scale, digits), num(d["median"] / scale, digits),
            num(d["ci95"][0] / scale, digits), num(d["ci95"][1] / scale, digits))

    put("HtenTableRows", "\n".join([
        row("Bytes to the consumer (kB)", "tx_bytes", 1000.0, 1),
        row("Bytes to the publisher (kB)", "rx_bytes", 1000.0, 1),
        row("Publisher processor time (ms)", "publisher_cpu_ms", 1.0, 0),
        row("Consumer processor time (ms)", "consumer_cpu_ms", 1.0, 0),
        row("Publisher peak memory (kB)", "publisher_maxrss_kb", 1.0, 0),
        row("Consumer peak memory (kB)", "consumer_maxrss_kb", 1.0, 0)]))

    lines = ["% Generated by scripts/make_h10_results.py from evidence/h10/. Do not edit."]
    for name, value in macros.items():
        lines.append("\\newcommand{\\%s}{%s}" % (name, value))
    OUT_TEX.write_text("\n".join(lines) + "\n")
    print("wrote %s (%d macros) and %s" % (OUT_TEX.name, len(macros), OUT_JSON.name))
    for name in ("HtenTxDiff", "HtenTxDiffPct", "HtenTxPerCopy", "HtenRxDiff", "HtenPubCpuDiff", "HtenConCpuDiff",
                 "HtenConCpuPct", "HtenPubRssDiff", "HtenConRssDiff", "HtenDiscarded", "HtenFlags"):
        print("  %-16s %s" % (name, macros[name]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
