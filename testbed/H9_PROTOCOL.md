# H9 protocol: agreement under a valid policy update, and two receiver checks

Status: frozen before the first final trial (2026-12-08, after commissioning
runs 01 to 11). Commissioning runs live in `results/h9/commissioning/` and
never count. Final trials are named `trial-<arm>-NNN` and follow
`h9/h9_trial_plan.json`.

## Why this campaign exists

Three questions were left open by H1 to H8.

1. H3 used a weakened table that the current linter rejects, and its
   request/offered (RxO) baseline was one participant-wide profile. H9 repeats
   the experiment with two policies that both pass P1 to P7 and with fair
   alternatives.
2. H1 injected wrong codewords into the report field. It did not show a fault
   that agreement misses and the report check catches. H9 injects such a
   fault: the advertised identifiers and the table in use differ.
3. No campaign compared a reported decision with what was done. H9 has the
   writer execute the observable part of each codeword and has the receiver
   compare what it observes with the report.

## Claims

- **A (scope of agreement).** When a consumer holds policy 1.1.0 and the
  publisher still holds 1.0.0, band fingerprints refuse band C5 only, with an
  operator-visible event, and bands C0, C1 and C3 keep their delivery.
- **B (report check).** When the publisher advertises the identifiers of
  1.1.0 but classifies with another table, agreement succeeds on every band
  and the report check flags exactly the delivered samples whose reported
  codeword differs from the consumer's entry.
- **C (treatment check).** When the publisher reports the policy's codeword
  but executes something else, the report check stays silent and the
  treatment check flags exactly the delivered samples whose observable
  treatment differs from the report.

## Apparatus

- Publisher: TS-7970 (`user@ts7970.example`, Ubuntu 24.04 armhf), native Fast DDS
  2.11.2, bound to `192.168.77.2`.
- Consumer: Jetson Nano (`iot@jetson.example`, Ubuntu 18.04 aarch64), one
  container of image `ddspa-h9-fastdds:2.11.2` (Fast DDS 2.11.2, arm64), host
  networking, bound to `192.168.77.1`, `DDSPA_CLONE3_ENOSYS=1`.
- Link: the isolated Ethernet experiment link `192.168.77.0/24`, no
  impairment. DDS domain 89. UDPv4 only, whitelisted to the experiment
  interface on each host.
- Rig access is serialised by `/tmp/ddspa-rig.lock` on the Jetson. The runner
  holds it for at most 40 minutes at a time.

Endpoint source: `testbed/h9/h9_dds_endpoint.cpp`, derived from the H3
endpoint (unchanged). Type support was generated from `H9Sample.idl` by Fast
DDS-Gen 2.3.0 on the TS-7970. The Jetson image is built by
`h9/build_jetson_h9_image.sh` on top of the pinned H6 image. The pins of the
source, both binaries, the image and the three tables are frozen in
`h9/h9_pins.json` and verified at every rig-lock acquisition.

## Policies

Both tables come from the Rust library (`paqos export`) and pass the linter.

- **1.0.0**: the reference policy `physical-ai-default`.
- **1.1.0**: 1.0.0 with one operator change. Bulk band C5 keeps one sample in
  two (downsampling exponent 1 in place of 2) on link tiers 5 to 7. Entries
  with coupling K >= 2 are unchanged. 768 entries differ, all in band 5.

| Band | 1.0.0 fingerprint (8 bytes) | 1.1.0 fingerprint (8 bytes) |
|---|---|---|
| C0 | `f6e64d44205761be` | same |
| C1 | `17f88227740711cd` | same |
| C2 | `4c529428b99acd94` | same |
| C3 | `60b59226a02f4031` | same |
| C4 | `9c7bfe92aeae064a` | same |
| **C5** | **`430947f513761887`** | **`65420db14415ea28`** |
| C6 | `9f3be70169924c31` | same |
| C7 | `c58f82e66c136596` | same |

A third table, `policy-1.1.0-corrupt.bin`, is 1.1.0 with two flipped bits
(`h9/policy/corrupt.json`): the C1 command entry at tier 5 loses its redundant
copy, and the C3 telemetry entry at tier 4 becomes reliable. It is always
advertised with the identifiers of 1.1.0.

The table and the advertised identifiers reach each endpoint as separate
artifacts. That separation is the fault surface of claim B.

## Workload

Four streams, fixed descriptors (c, t, n, k), source rates and payloads:

| Stream | Descriptor | Rate | Payload | Note |
|---|---|---|---|---|
| c0 | (0, 9, 7, 3) | 20 Hz | 0 B | permit |
| c1 | (1, 11, 7, 2) | 20 Hz | 0 B | command |
| c3 | (3, 12, 3, 0) | 50 Hz | 256 B | telemetry |
| c5 | (5, 15, 0, 0), novelty 3 on every fifth sample | 50 Hz | 8 192 B | bulk |

The publisher classifies with a scripted link tier: 7, 5, 4, 2, three seconds
each (12 s, 1 680 source samples). The tier is an input of the lookup. H9 does
not estimate link quality.

For each source sample the publisher looks up the codeword and executes its
observable part:

- **admission**: a shed sample is not sent;
- **downsampling**: with exponent d, only source samples whose sequence
  number is a multiple of 2^d are sent;
- **redundancy**: r extra copies are sent;
- **reliability**: the sample goes out on a reliable or a best-effort writer
  (two topics per stream).

Queue band and aggregation have no mapping in this harness and are not
executed. Every carried sample reports the descriptor, the tier, the
codeword, the copy index and the number of source samples withheld since the
previous carried sample. An end-of-stream record closes the last run.

## Arms

The consumer always holds 1.1.0 (table and identifiers).

| Arm | Publisher advertises | Publisher table | Carrier | Publisher fault |
|---|---|---|---|---|
| `identical` | 1.1.0 | 1.1.0 | partition | none |
| `rollout-partition` | 1.0.0 | 1.0.0 | partition | none |
| `rollout-userdata` | 1.0.0 | 1.0.0 | user data, band fingerprints | none |
| `rollout-root` | 1.0.0 | 1.0.0 | user data, whole-policy identifier | none |
| `rollout-none` | 1.0.0 | 1.0.0 | none (plain per-topic RxO) | none |
| `skew-stale-table` | 1.1.0 | 1.0.0 | partition | none |
| `skew-corrupt-entry` | 1.1.0 | 1.1.0 corrupt | partition | none |
| `exec-drop-copies` | 1.1.0 | 1.1.0 | partition | sends one copy whatever r is |
| `exec-wrong-reliability` | 1.1.0 | 1.1.0 | partition | sends reliable-reported samples on the best-effort writer |
| `exec-skip-decimation` | 1.1.0 | 1.1.0 | partition | ignores the downsampling exponent |
| `exec-silent-drop` | 1.1.0 | 1.1.0 | partition | drops every tenth carried sample without declaring it |

Carriers:

- **partition**: each band's publisher and subscriber carry the partition
  name `pa1-b<band>-<fingerprint>`. Stock endpoint matching then refuses a
  band whose fingerprint differs. The middleware gives no callback for a
  partition mismatch, so the consumer reads the peer's partition from
  endpoint discovery and raises the `band_refused` event itself.
- **user data, band fingerprints**: the H3 carrier. The 64-byte digest travels
  in participant USER_DATA and the consumer creates readers for agreed bands.
- **user data, whole-policy identifier**: the length-delimited root
  (`root_v2`). All bands or none.
- **none**: the consumer creates every reader and compares nothing. Both
  policies imply the same endpoint QoS, so RxO has nothing to refuse.

In every execution-fault arm the report still carries the table's codeword.

## Receiver checks

- **Report check** (stateless, every carried sample): one lookup in the local
  table with the carried descriptor and tier, and one comparison with the
  reported codeword. A difference raises `audit_fail`.
- **Treatment check**, per sample: the reliability kind that discovery
  reported for the sample's writer must equal the reported reliability bit
  (`reliability`), the sequence number must be a multiple of 2^d for the
  reported exponent (`decimation`), and a carried sample must not report a
  shed (`admission`).
- **Treatment check**, per stream, at the end of the stream: every gap in the
  source sequence must equal the withheld count declared by the next carried
  sample or the end record (`omission`), and each carried sample must have
  arrived in 1 + r copies (`redundancy`).

## Trial unit

One trial is one fresh consumer container and one fresh publisher process
with a distinct run id. The consumer starts first. The publisher waits for
the consumer participant, settles for 2 s, publishes for 12 s, waits for
acknowledgements and leaves. The consumer runs its end-of-stream checks one
second after it sees the publisher leave.

There are 30 final trials per arm (330 in total) in the order of
`h9_trial_plan.json`: 30 blocks, each a random permutation of the eleven arms
from seed 20261208.

## Ground truth

`h9/analyze_h9.py` rebuilds the violations of a trial without using the
consumer's checks. Report inconsistency is recomputed from the publisher's
log and the consumer's table file. Treatment violations are recomputed from
the action the publisher logged for each source sample and from the
consumer's raw receipt records. A carried sample that never arrived counts as
an undeclared omission at the next sample that did arrive.

## Integrity and exclusion

A trial is complete only if: publisher and consumer exit 0, both logs carry
their configuration and summary, the configuration equals the plan, the
publisher generated 240, 240, 600 and 600 source samples with no write
failure, the consumer saw the publisher leave, and no sample of another run
arrived. None of these depends on a measured outcome. A trial that fails
integrity or the transport (ssh, container start) is moved to `discarded/`
with its `RUNNER_FAILURE.json` and run again under the same name. No trial is
excluded for its measured outcome.

## Analysis and decision

Per arm, report the median over trials with a 95 % percentile-bootstrap
interval (10 000 resamples, seed 20261208). Trials are the unit. Counts of
violations present, detected, missed and falsely flagged are summed over the
trials of an arm.

The claims are **falsified** if any of the following holds.

- **F1 (claim A).** In any `rollout-partition` or `rollout-userdata` trial the
  consumer refuses band 0, 1 or 3, or receives a C5 sample, or raises no
  operator-visible refusal for band 5.
- **F2 (claim A).** For C0 or C1 in `rollout-partition` or `rollout-userdata`
  against `identical`: the median delivery ratio is lower, with the upper
  bound of the 95 % interval of the difference below -0.01, or the median p99
  gap between first receipts is higher, with the lower bound of the 95 %
  interval of the difference above +25 ms (half the 50 ms period).
- **F3 (claim B).** In any trial of any arm, a delivered sample whose reported
  codeword differs from the consumer's entry is not flagged, or a delivered
  sample whose report equals the entry is flagged. In addition, a
  `skew-stale-table` or `skew-corrupt-entry` trial in which any band is
  refused falsifies the premise that agreement cannot see the fault.
- **F4 (claim C).** In any trial of any arm, a delivered sample with a
  reliability, decimation or redundancy violation, or an undeclared omission,
  is not flagged, or a treatment flag is raised with no such violation. In
  addition, an execution-fault trial in which the report check raises any
  flag falsifies the premise that the report check cannot see the fault.

`rollout-root` and `rollout-none` are reported descriptively: which bands are
refused, what is delivered, and how many report-check failures a receiver
that skipped agreement would raise. The delay from participant discovery to
the first C0 match is reported descriptively for every arm.

## Limits fixed in advance

- One bench, one unimpaired link. The omission and redundancy parts of the
  treatment check cannot tell a path loss from a writer fault, so on a lossy
  best-effort stream they would flag losses.
- Queue band and aggregation are not observable at the receiver and are not
  checked.
- Withheld counts are declared by the writer. A writer that withholds more
  than the policy allows and declares it is not flagged.
- The faults are injected in our own publisher. A writer that forges its
  inputs or its declarations is outside these checks.
- The link tier is scripted.
- H9 does not measure resource isolation: a refused band sends nothing to the
  consumer.
