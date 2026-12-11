# DDS-PA: auditable message handling for physical AI

DDS-PA is a research prototype for publish/subscribe systems that control physical devices. Two endpoints agree on one shared, versioned table of rules for how each message is treated. Any receiver can then check a sender's decision with a single table lookup, and a decision that breaks the rule becomes a visible event.

This repository holds the Rust library, its command-line tools, and the harness and result summaries of the main hardware campaign (H9) and of the cost campaign (H10). The earlier campaigns and the paper are not in this repository yet.

## What is here

| Path | Contents |
| --- | --- |
| `crates/paqos` | The library: message descriptor, table lookup, digest, and audit. It has no DDS dependency, and its core builds for `no_std` targets such as a Cortex-M4. |
| `crates/paqos-cli` | A tool that creates, checks, and signs a policy table, and runs the audit simulation. |
| `crates/paqos-bench` | A small lookup benchmark. |
| `policies/examples` | Notes on the example policy and the commands that generate it. |
| `docs/spec` | Draft wire and table specification. |
| `docs/testbed.md` | The hardware used in the test campaigns. |
| `formal/PROPERTIES.md` | The structural properties that the tests check for every table entry. |
| `testbed/h9` | Campaign H9: protocol, trial plan, endpoint source, runner, analysis scripts, and the tables that the endpoints loaded. |
| `results/h9` | Campaign H9: per-trial analyses, the summary, an independent recount, a streaming replay of the copy and gap tests, and an enumeration of single-bit table corruptions. |
| `testbed/h10` | Campaign H10: protocol, trial plan, endpoint source, runner, and analysis script. |
| `results/h10` | Campaign H10: per-trial analyses and the summary. |

## Quick start

```bash
# Build and run the tests. The tests check every property over all 32,768 table entries.
cargo test --workspace

# Create, check, and sign the example policy table
cargo run -p paqos-cli -- init -o policies/examples/physical-ai-default.json
cargo run -p paqos-cli -- lint
cargo run -p paqos-cli -- sign

# Export a built-in policy as a raw table and print its fingerprints
cargo run -p paqos-cli -- export --policy-version 1.1.0 -o policy-1.1.0.bin

# See every command
cargo run -p paqos-cli -- --help
```

## How it works

- A 16-bit descriptor travels with each message. Together with a link tier that the sender measures, it selects one entry in a 32,768-entry table. The entry says whether to admit the message, how reliably to send it, and how to queue it.
- The table is split into eight criticality bands. Endpoints exchange a 64-byte digest with one fingerprint for each band. A disagreement about bulk data therefore leaves the safety bands in agreement.
- A receiver repeats the sender's lookup. If the two decisions differ, it raises `AUDIT_FAIL`. If a safety message misses its validity window, it raises `SLA_BREACH`.

## Results so far

Ten hardware campaigns tested the design. Nine had a failure condition fixed before the data were taken, and the tenth measured a cost under a protocol fixed in the same way. The paper that reports them is in preparation.

Campaign H9 ran 330 trials on two embedded computers over unmodified Fast DDS 2.11.2, with eleven configurations of 30 trials each:

- With one fingerprint per band in DDS partition names, a consumer refused the one band whose rules differed between two policy versions and kept receiving the other three streams.
- The report check flagged all 8,550 samples that used an outdated or corrupted table entry behind matching fingerprints.
- The treatment check flagged all 55,890 instances of four injected execution faults.
- Neither check raised a false alarm on 274,260 received samples without a violation.

The link was unimpaired, and we injected the six fault configurations in our own publisher. See [testbed/h9](testbed/h9/README.md).

Campaign H10 ran the reference workload of H9 with and without the report and the checks, 30 trials each. They added 25,967 bytes per trial toward the consumer (1.1 %) and 248 ms of consumer processor time (12.1 %). See [testbed/h10](testbed/h10/README.md).

Results of the earlier campaigns:

- Over unmodified Fast DDS, the audit caught all 4,500 injected faults and raised no false alarm in 40,500 honest samples.
- A relay controller signalled every missed command deadline and released the relay within 7.3 ms.
- On a Cortex-M4, a coded lookup took 44 cycles, and the table for the safety bands used 3,176 bytes of flash.

The same campaigns set limits on what DDS-PA can claim:

- DDS-PA did not deliver commands more reliably than standard DDS. Its benefit is that a failure is visible and bounded.
- Stock Fast DDS already reports lost samples as a count. DDS-PA adds the reason and the identity of the sample.
- The signing step is a checksum. It protects against accidental corruption, not against a forged policy.

## Status

This is a research prototype, not production software. It has not been integrated into a DDS implementation.

## Citation

Ahmed N, Shakoor N. Auditable QoS adaptation for IoT publish/subscribe. Preprint, 2026.

## License

Apache-2.0. See [LICENSE](LICENSE).
