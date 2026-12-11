# H10 amendment 1: the runner's control connections (orchestration only)

Written on December 11, 2026 at about 18:02 UTC, after four counted trials and before
the fifth. No summary of the campaign had been computed. The per-trial log
lines of the four counted trials and of four commissioning trials had been
seen.

## What happened

The runner shared one SSH connection per host among its remote commands. Three
times a command on a shared connection did not return after the remote program
had ended. Twice it was the command that runs the publisher, and its output was
lost. The two attempts failed validity condition 1 (no exit status of the
publisher) and were discarded and run again under the rule of the protocol
(`trial-ddspa-001` attempt 1, `trial-plain-002` attempt 1). The third time, in
`trial-ddspa-002`, the stall came after both programs had ended and their
output had been collected. That trial meets every validity condition and
counts. The direct link carries no traffic when idle (0 bytes in 60 s on both
hosts, `results/h10/idle-link-counters.json`), so a late reading of the
interface counters does not change them.

## What changed

Only `h10/run_h10.py`. Every remote command now opens its own SSH connection
(no connection sharing) and runs in its own process group, which the runner
kills whole if the command does not return within its time limit. A command
that hits the limit fails the attempt, and the attempt is discarded and run
again as before.

## What did not change

The endpoint source and binaries, the pins, the trial plan, the validity
conditions, the measurements, the analysis script and the protocol text. The
four counted trials stay. `h10/protocol_freeze.sha256` remains as the record of
the first freeze. `h10/protocol_freeze_amended.sha256` lists the same files
with the amended runner and this note, and the runner checks it before it
continues.
