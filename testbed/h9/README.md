# Campaign H9: harness and records

H9 is the main hardware campaign of the paper. A TS-7970 published four streams to a Jetson Nano over an isolated Gigabit Ethernet link, with unmodified Fast DDS 2.11.2 on both hosts. Eleven configurations ran 30 trials each, in 30 randomized blocks, for 330 trials.

## Files

| Path | Contents |
| --- | --- |
| `../H9_PROTOCOL.md` | The protocol: configurations, counting rules, and the outcomes that would refute each claim. Written before the first counted trial. |
| `h9_trial_plan.json` | The randomized order of the 330 trials. |
| `h9_pins.json` | Hashes of the sources, binaries, and tables on both hosts, with the time they were recorded. |
| `protocol_freeze.sha256` | Hashes of the protocol, the runner, and the analysis script, recorded before the first counted trial. |
| `h9_dds_endpoint.cpp`, `H9Sample.idl`, `CMakeLists.txt` | The publisher and consumer (one program, two roles) and its data type. The `H9Sample*` C++ files are the output of `fastddsgen` for the IDL file. |
| `build_jetson_h9_image.sh` | Builds the consumer image on the Jetson. |
| `run_h9.py` | The trial runner. |
| `analyze_h9.py` | The analysis script that was frozen with the protocol. |
| `policy/` | The tables that the endpoints loaded: policy 1.0.0, policy 1.1.0, and a copy of 1.1.0 with two flipped bits. Each JSON file lists the fingerprints of its table. `cargo run -p paqos-cli -- export` writes the first two. |
| `analysis/analyze_h9_v2.py`, `analysis/reanalyze_h9.py` | The corrected analysis (see below). |
| `analysis/audit_h9_counts.py` | A recount from the raw logs that shares no code with either analysis script. |
| `analysis/replay_h9_streaming.py` | A replay of the recorded receipts through a streaming form of the copy and gap tests (one open record per stream). Added after the campaign. It writes `results/h9/h9-streaming-replay.json`. |
| `analysis/enumerate_table_flips.py` | An enumeration of every single-bit corruption of the publisher's table under the H9 workload. It repeats the sending logic of the endpoint and runs no hardware. It first has to reproduce the carried samples, the copies, and the report failures that the per-trial analyses record. Added after the campaign. It writes `results/h9/table-flip-enumeration.json`. |
| `../../results/h9/` | Per-trial analyses, the campaign summary, the correction record, the recount, the streaming replay, and the enumeration of table corruptions. |

## Build

The endpoint needs Fast DDS 2.11.2 and Fast CDR.

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
```

## One correction after the campaign

The frozen script counted the received samples without a violation as 274,200. It subtracted every violation identifier from the number of received samples, and 60 of those identifiers belong to end records, which are not samples. The correct count is 274,260. `analysis/analyze_h9_v2.py` differs from the frozen script in that one computation. `results/h9/h9-analysis-correction.json` records both counts for every trial. No detection count, no false-alarm count, and no decision on a refuting outcome changed.

## What is not here

The raw logs of the 330 trials (about 290 MB) are not in this repository. `analysis/reanalyze_h9.py`, `analysis/audit_h9_counts.py`, and `analysis/replay_h9_streaming.py` need them. The authors share them on request.

Two files differ from the frozen originals. In `run_h9.py` and `../H9_PROTOCOL.md`, the addresses of the two lab hosts are replaced by `jetson.example` and `ts7970.example`. Their hashes in `protocol_freeze.sha256` are those of the originals. `analyze_h9.py` is unchanged, and its hash matches.

To run the recount on a copy of the logs:

```bash
H9_ARCHIVE=/path/to/testbed H9_AUDIT_OUT=h9-count-audit.json python3 analysis/audit_h9_counts.py
```

`H9_ARCHIVE` names a folder that holds `h9/` (this folder) and `results/h9/trials/` (the logs).

The enumeration of table corruptions needs no logs. It reads the three tables in `policy/` and the per-trial analyses in `results/h9/analysis-v2/`.

```bash
python3 analysis/enumerate_table_flips.py
```

Of the 524,288 single-bit corruptions of the table, 320 touch one of the 20 entries that the workload looks up. The report check flags 270 of them. Under the other 50, no sample of the corrupted entry is delivered, so no report shows the corruption.
