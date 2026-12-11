# H10 protocol: cost of the report and the receiver checks under a matched workload

Written on December 11, 2026, before the first counted trial. The hash of this
file, of the runner, of the analysis script and of the trial plan is recorded
in `h10/protocol_freeze.sha256` before that trial.

## Purpose

H9 showed what the three checks detect. It did not measure what the report
and the checks cost in a DDS session, because every arm carried the report.
H10 runs the H9 workload twice, once with the report and the checks and once
without them, and measures the difference in bytes on the link, in processor
time and in memory.

H10 estimates costs. It tests no claim of detection, and no outcome is
excluded or favoured. Every metric below is reported whatever its sign.

## Hosts and software

The H9 bench, unchanged. A TS-7970 publishes to an NVIDIA Jetson Nano over
the isolated direct Gigabit Ethernet link (192.168.77.0/24, unimpaired). Both
run unmodified Fast DDS 2.11.2 on DDS domain 89. The consumer runs in a
container with host networking, as in H9. Control traffic of the runner uses
the other interfaces of the two hosts.

## Arms

Both arms use policy version 1.1.0 on both sides, band fingerprints in
partition names, and no injected fault. This is the `identical` arm of H9.

- `ddspa`: the H9 endpoint. The data type `H9Sample` carries the report
  (sequence number, withheld count, descriptor, codeword, tier, copy index,
  flag byte, 15 bytes of fields). The publisher sends an end record for each
  stream. The consumer holds the table and runs the report check and the
  treatment check.
- `plain`: the same source built with `-DH10_PLAIN`. The data type
  `H10Plain` lacks the seven report fields. The publisher sends no end
  record. The consumer loads no table, keeps no record of the samples and
  runs no check. It counts the copies that arrive.

Held equal in both arms: the hosts, the link, the middleware, the four
streams and their payloads, the scripted link tiers 7, 5, 4 and 2 for three
seconds each, the policy table at the publisher, the publisher's
classification of every source sample and its treatment (admission,
downsampling, copies, choice of the reliable or best-effort writer), the
topic names, the partition names, the QoS of every endpoint, the length of
the run identifier and of the type name, and the harness. In both arms the
per-sample log lines are off (`H10_QUIET=1`), so the harness does not mask the
cost. Each process logs its configuration, its summary counters, and any flag
that a check raises.

## Measurements

Per trial:

1. Bytes and packets on the direct link, from the interface counters of the
   TS-7970 (`enp1s0`: `tx_bytes`, `rx_bytes`, `tx_packets`, `rx_packets`),
   read just before the consumer starts and just after it exits. Transmit is
   publisher to consumer. The same counters of the Jetson (`eth0`) are read
   as a cross-check.
2. Processor time of the publisher process and of the consumer process (user
   plus system time from `getrusage`, logged by each process before it exits).
3. Peak resident memory of each process (`ru_maxrss` from the same call).

## Trial, plan and validity

One trial is one fresh consumer container, one fresh publisher process and
1,680 source samples, as in H9. The plan has 30 blocks. Each block holds one
trial of each arm in random order (seed 20261211), 60 trials in all.

A trial counts if it meets all of these conditions. None depends on a
measured cost.

1. Both processes exit with status 0.
2. The publisher reports no write failure, and it carried 240, 240, 487 and
   195 samples on C0, C1, C3 and C5 in 960, 420, 487 and 195 copies.
3. The consumer saw the publisher leave, and it received every copy that the
   publisher wrote on every stream, with the same number of payload bytes.
   The two arms then carried the same load.
4. Each process logged one resource line that names the expected build and
   quiet logging.
5. The interface counters were read before and after on both hosts and did
   not run backwards.
6. In the `ddspa` arm, the consumer received the four end records.

A trial that fails a condition, or that the runner cannot complete, is moved
to `discarded/` with its reason and run again, at most three attempts. Flags
raised by the checks in the `ddspa` arm are an outcome. They are counted and
reported, and they never discard a trial.

Commissioning trials before the freeze check the harness. They are stored
apart and are not part of any result.

## Analysis (fixed)

For each metric and each arm: the median of the 30 trials with a 95 %
percentile-bootstrap interval (10,000 resamples, seed 20261211).

For each metric: the 30 differences `ddspa` minus `plain` within blocks, their
median, and a 95 % percentile-bootstrap interval from 10,000 resamples of the
blocks. The difference is also given as a share of the `plain` median.

Metrics: bytes and packets in each direction on the TS-7970, processor time
of each process in milliseconds, peak resident memory of each process in
kilobytes.

## One expectation that the data can contradict

With a 15-character run identifier, a serialized `H9Sample` is 48 bytes plus
its payload and a serialized `H10Plain` is 36 bytes plus its payload. CDR
alignment absorbs three of the 15 bytes of report fields. Each trial carries
2,062 copies, so we expect the publisher to send about 24,744 bytes more in
the `ddspa` arm, plus four end records and the traffic that acknowledges
them. The measured difference is reported beside this figure whatever it is.

## What H10 does not show

One workload, one unimpaired wired link, one publisher and one consumer, 12 s
of traffic per trial. Processor time and memory cover the whole process,
start and stop included. The endpoint is a research harness, and its checks
are not optimized. The consumer's checks kept one record per carried sample,
as in H9. The cost of partition names at discovery is the same in both arms
and is not measured here (H9 measured the delay to the first match with and
without them). No microcontroller takes part.
