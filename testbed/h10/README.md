# Campaign H10: cost of the report and the checks

H10 measures what the report fields and the two receiver checks cost in a DDS session. It repeats the reference workload of H9 on the same bench (TS-7970 publisher, Jetson Nano consumer, isolated Ethernet link, unmodified Fast DDS 2.11.2, policy 1.1.0 on both sides, fingerprints in partition names, no fault) with two builds of one endpoint source.

- `ddspa` is the H9 endpoint. Every sample carries the report, the publisher sends an end record for each stream, and the consumer runs the report check and the treatment check.
- `plain` is the same source built with `-DH10_PLAIN`. The data type has no report fields, the publisher sends no end record, and the consumer holds no table and runs no check. The publisher still classifies every sample and applies the same treatment, so both builds send the same 2,062 copies per trial.

Per-sample log lines are off in both builds (`H10_QUIET=1`). The plan has 30 blocks with one trial of each build in random order, 60 trials in all.

## Files

| Path | Contents |
| --- | --- |
| `../H10_PROTOCOL.md` | The protocol: builds, measurements, conditions of a valid trial, and the analysis. Written before the first counted trial. |
| `../H10_AMENDMENT_1.md` | One amendment to the runner (how it opens its control connections), made after four counted trials. |
| `h10_trial_plan.json` | The randomized order of the 60 trials. |
| `h10_pins.json` | Hashes of the sources, binaries, and table on both hosts. |
| `protocol_freeze.sha256`, `protocol_freeze.time` | Hashes recorded before the first counted trial. |
| `protocol_freeze_amended.sha256` | The same list with the amended runner and the amendment. |
| `h10_dds_endpoint.cpp`, `H10Plain.idl`, `H9Sample.idl`, `CMakeLists.txt` | The endpoint and its two data types. The `H10Plain*` and `H9Sample*` C++ files are the output of `fastddsgen`. |
| `build_jetson_h10_image.sh` | Builds the consumer image on the Jetson. |
| `run_h10.py`, `run_h10_first_freeze.py` | The trial runner as amended, and as first frozen. |
| `analyze_h10.py` | The analysis script, frozen with the protocol. |
| `make_h10_results.py` | The script of the paper's source package that recomputes the summary from the per-trial analyses. It expects that package's layout. |
| `../../results/h10/` | Per-trial analyses and manifests, the summary, the idle-link reading, the campaign log, and the reasons for the discarded attempts. |

## Results

Medians of 30 trials per build, and the median of the 30 differences within blocks (`ddspa` minus `plain`) with a 95 % bootstrap interval.

| Per trial | `plain` | `ddspa` | Difference (95 % interval) |
| --- | ---: | ---: | ---: |
| Bytes to the consumer | 2,279,152 | 2,305,140 | 25,967 (25,946 to 25,988) |
| Bytes to the publisher | 73,026 | 73,358 | 330 (272 to 354) |
| Publisher processor time (ms) | 2,983 | 2,999 | 15 (-1 to 22) |
| Consumer processor time (ms) | 2,056 | 2,300 | 248 (220 to 264) |
| Publisher peak memory (kB) | 98,558 | 98,382 | -194 (-236 to -144) |
| Consumer peak memory (kB) | 40,498 | 40,784 | 292 (258 to 432) |

The serialized sample is 12 bytes longer in `ddspa` (alignment absorbs 3 of the 15 bytes of fields), which predicts 24,744 bytes per trial before the four end records. The measured difference is 25,967 bytes, or 12.6 bytes per copy. No check raised a flag in any trial.

Processor time and memory cover each whole process, with its start and its exit. The consumer's extra processor time covers everything the endpoint does for the mechanism: for each copy a lookup of the writer's kind in its discovery records and the report check, for each carried sample a stored record, and the copy and gap tests when a stream ends. The campaign does not divide the time among these steps. The endpoint is a research harness and is not optimized.

Two attempts were set aside and run again. In each, a control connection of the runner stalled and the publisher's output was lost, so the attempt failed the first validity condition. The amendment changed the runner's connection handling after that. The endpoints, the plan, the validity conditions, and the analysis did not change. No trial was set aside for its measured outcome.

## Limits

One workload, one unimpaired wired link, one publisher, one consumer, and 12 s of traffic per trial. Both builds carry the fingerprints in partition names, so H10 does not measure what those names cost at discovery.

## Build

The endpoint needs Fast DDS 2.11.2 and Fast CDR.

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
```

This builds `h10_endpoint_ddspa` and `h10_endpoint_plain`.

## What is not here

The raw logs of the 60 trials are not in this repository. `analyze_h10.py` computes the per-trial analyses from them, and the summary from those analyses. The authors share the logs on request.

Two files differ from the frozen originals. In `run_h10.py` and `run_h10_first_freeze.py`, the addresses of the two lab hosts are replaced by `jetson.example` and `ts7970.example`, so the hash of the runner in each freeze file is that of the original. The trial manifests in `results/h10` have the same replacement. Every other file matches its hash.
