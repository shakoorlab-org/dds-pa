#!/usr/bin/env python3
"""Run H10 trials (testbed/H10_PROTOCOL.md).

One trial is one fresh Fast DDS publisher process on the TS-7970 and one fresh
consumer container on the Jetson, over the isolated 192.168.77.0/24 link on
DDS domain 89, as in H9. Two arms run the same workload: `ddspa` with the
report and the receiver checks, `plain` without them. The runner reads the
interface counters of the direct link on both hosts before and after a trial.

Subcommands:
  plan       write h10_trial_plan.json (30 blocks, each a random permutation)
  pins       print the pins of the deployed sources and binaries
             (--write freezes them in h10_pins.json)
  idle       read the link counters twice, 60 s apart, with nothing running
  trial      run one named trial of one arm (commissioning)
  campaign   run every planned trial that is not complete yet

Derived from h9/run_h9.py. Amendment 1 (H10_AMENDMENT_1.md) removed SSH
connection sharing after four counted trials. The runner holds the shared rig lock
(/tmp/ddspa-rig.lock on the Jetson), cleans up the container and process it
starts, and moves a trial that fails its validity conditions to discarded/
before running it again. No trial is excluded for a measured cost. Credentials
come from H10_SSH_PASSWORD or ~/.config/dds-h6/ssh_password and never reach a
command line or a log.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTBED = HERE.parent
sys.path.insert(0, str(HERE))
import analyze_h10  # noqa: E402

RESULTS = TESTBED / "results/h10"
POLICY_DIR = TESTBED / "h9/policy"
PLAN = HERE / "h10_trial_plan.json"
PINS = HERE / "h10_pins.json"
SOURCES = ["h10_dds_endpoint.cpp", "CMakeLists.txt", "H9Sample.idl", "H9Sample.cxx", "H9Sample.h",
           "H9SamplePubSubTypes.cxx", "H9SamplePubSubTypes.h", "H10Plain.idl", "H10Plain.cxx",
           "H10Plain.h", "H10PlainPubSubTypes.cxx", "H10PlainPubSubTypes.h"]
TABLE = "policy-1.1.0.bin"
POLICY = "1.1.0"

JETSON = "iot@jetson.example"
TS7970 = "user@ts7970.example"
JETSON_IFACE = "192.168.77.1"
TS_IFACE = "192.168.77.2"
JETSON_NIC = "eth0"
TS_NIC = "enp1s0"
TS_DIR = "/home/user/ddspa-h10"
TS_POLICY = "/home/user/ddspa-h9/policy"
JETSON_SRC = "/home/iot/dds-field/h10/src"
JETSON_POLICY = "/home/iot/dds-field/h9/policy"
JETSON_IMAGE = "ddspa-h10-fastdds:2.11.2"
RIG_LOCK = "/tmp/ddspa-rig.lock"
ARMS = ("ddspa", "plain")

SEGMENT_S = 3
TIERS = "7,5,4,2"
CONSUMER_CAP_S = 75
PUBLISHER_TIMEOUT_S = 90
LOCK_HOLD_MAX_S = 40 * 60
BLOCKS = 30
PLAN_SEED = 20261211
MAX_ATTEMPTS = 3
COUNTERS = ("tx_bytes", "rx_bytes", "tx_packets", "rx_packets")

SSH_OPTS = [
    "-o", "ConnectTimeout=10",
    "-o", "PreferredAuthentications=password",
    "-o", "PubkeyAuthentication=no",
    "-o", "ControlMaster=no",
    "-o", "ControlPath=none",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=4",
    "-o", "LogLevel=ERROR",
]


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def password() -> str:
    value = os.environ.get("H10_SSH_PASSWORD")
    if value:
        return value
    return Path(os.path.expanduser("~/.config/dds-h6/ssh_password")).read_text().strip()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ssh(host: str, command: str, pw: str, *, sudo: bool = False, check: bool = True,
        retry: bool = True, timeout: int = 180) -> subprocess.CompletedProcess:
    """Run a remote command. Exit 255 is a connection failure, never a remote
    status; only idempotent calls (retry=True) repeat it, except that a
    rejected login provably ran nothing and may always be repeated."""
    env = os.environ.copy()
    env["SSHPASS"] = pw
    if sudo:
        command = "sudo -S -p '' " + command
    argv = ["sshpass", "-e", "ssh", *SSH_OPTS, host, command]
    completed = None
    for attempt in range(1, 5):
        # Amendment 1: every call is its own connection in its own process
        # group, so a call that does not return is killed whole at its timeout.
        process = subprocess.Popen(argv, stdin=subprocess.PIPE if sudo else subprocess.DEVNULL,
                                   text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=env, start_new_session=True)
        try:
            out, err = process.communicate((pw + "\n") if sudo else None, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise RuntimeError("remote command did not return in %d s on %s" % (timeout, host))
        completed = subprocess.CompletedProcess(argv, process.returncode, out, err)
        if completed.returncode != 255:
            break
        rejected = "Permission denied (" in (completed.stderr or "")
        if not retry and not rejected:
            break
        time.sleep(2 * attempt)
    if check and completed.returncode != 0:
        raise RuntimeError("remote command failed (%d) on %s: %s" % (
            completed.returncode, host, (completed.stderr or "").strip()[-400:]))
    return completed


def manifest_of(version: str) -> dict:
    return json.loads((POLICY_DIR / ("policy-%s.json" % version)).read_text())


def read_counters(host: str, nic: str, pw: str) -> dict:
    out = ssh(host, "cat " + " ".join("/sys/class/net/%s/statistics/%s" % (nic, c) for c in COUNTERS),
              pw).stdout.split()
    if len(out) != len(COUNTERS):
        raise RuntimeError("counters unreadable on %s" % host)
    return dict(zip(COUNTERS, (int(v) for v in out)))


def cmd_plan(_args) -> int:
    rng = random.Random(PLAN_SEED)
    counters = {arm: 0 for arm in ARMS}
    trials = []
    for block in range(1, BLOCKS + 1):
        order = list(ARMS)
        rng.shuffle(order)
        for arm in order:
            counters[arm] += 1
            trials.append({"block": block, "arm": arm,
                           "name": "trial-%s-%03d" % (arm, counters[arm])})
    PLAN.write_text(json.dumps({"seed": PLAN_SEED, "blocks": BLOCKS, "segment_s": SEGMENT_S,
                                "tiers": TIERS, "trials": trials}, indent=1) + "\n")
    print("wrote %s (%d trials, sha256 %s)" % (PLAN.name, len(trials), sha256_file(PLAN)))
    return 0


# --------------------------------------------------------------------- pins

def collect_pins(pw: str) -> dict:
    pins = {"local_source_sha256": {name: sha256_file(HERE / name) for name in SOURCES},
            "local_table_sha256": {TABLE: sha256_file(POLICY_DIR / TABLE)}}
    ts = ssh(TS7970, "cd %s && sha256sum src/build/h10_endpoint_ddspa src/build/h10_endpoint_plain %s %s/%s" % (
        TS_DIR, " ".join("src/" + s for s in SOURCES), TS_POLICY, TABLE), pw).stdout
    pins["ts7970"] = {line.split()[1]: line.split()[0] for line in ts.splitlines() if line.strip()}
    jetson = ssh(JETSON, "sha256sum %s/%s" % (JETSON_POLICY, TABLE), pw).stdout
    pins["jetson"] = {line.split()[1]: line.split()[0] for line in jetson.splitlines() if line.strip()}
    image = ssh(JETSON, "sh -c " + shlex.quote(
        "docker image inspect %s --format '{{.Id}}'; "
        "docker run --rm --entrypoint sha256sum %s /build-h10/h10_endpoint_ddspa "
        "/build-h10/h10_endpoint_plain /src-h10/h10_dds_endpoint.cpp"
        % (JETSON_IMAGE, JETSON_IMAGE)), pw, sudo=True).stdout.split()
    pins["jetson_image_id"] = image[0]
    pins["jetson_binary_sha256"] = {"ddspa": image[1], "plain": image[3]}
    pins["jetson_image_source_sha256"] = image[5]
    return pins


def verify_pins(pw: str) -> dict:
    frozen = json.loads(PINS.read_text())
    current = collect_pins(pw)
    if current != frozen["pins"]:
        raise RuntimeError("deployed artifacts differ from h10_pins.json")
    source = current["local_source_sha256"]["h10_dds_endpoint.cpp"]
    if (current["ts7970"]["src/h10_dds_endpoint.cpp"] != source
            or current["jetson_image_source_sha256"] != source):
        raise RuntimeError("endpoint source differs between hosts")
    local = current["local_table_sha256"][TABLE]
    if (current["ts7970"]["%s/%s" % (TS_POLICY, TABLE)] != local
            or current["jetson"]["%s/%s" % (JETSON_POLICY, TABLE)] != local):
        raise RuntimeError("table differs between hosts")
    return current


def cmd_pins(args) -> int:
    pw = password()
    pins = collect_pins(pw)
    if args.write:
        PINS.write_text(json.dumps({"frozen_utc": utc_now(), "pins": pins}, indent=1) + "\n")
        print("wrote %s" % PINS.name)
    print(json.dumps(pins, indent=1))
    return 0


# --------------------------------------------------------------------- lock

def acquire_lock(pw: str) -> None:
    owner = "H10 %s pid %d" % (utc_now(), os.getpid())
    while True:
        out = ssh(JETSON, "mkdir %s 2>/dev/null && echo %s > %s/owner && echo ACQUIRED || cat %s/owner"
                  % (RIG_LOCK, shlex.quote(owner), RIG_LOCK, RIG_LOCK), pw, check=False).stdout
        if "ACQUIRED" in out:
            return
        print("rig lock held by: %s; retrying in 60 s" % out.strip(), flush=True)
        time.sleep(60)


def release_lock(pw: str) -> None:
    ssh(JETSON, "grep -q '^H10 ' %s/owner 2>/dev/null && rm -rf %s; true" % (RIG_LOCK, RIG_LOCK),
        pw, check=False)


def refuse_leftovers(pw: str) -> None:
    containers = ssh(JETSON, "sh -c " + shlex.quote(
        "docker ps -a --filter name=ddspa-h10-run- --format '{{.Names}}'"), pw, sudo=True).stdout.strip()
    running = ssh(TS7970, "pgrep -x 'h10_endpoint_dd|h10_endpoint_pl' || true", pw).stdout.strip()
    if containers or running:
        raise RuntimeError("leftover H10 container or publisher: %r %r" % (containers, running))


def cmd_idle(_args) -> int:
    pw = password()
    acquire_lock(pw)
    try:
        refuse_leftovers(pw)
        first = {"ts7970": read_counters(TS7970, TS_NIC, pw), "jetson": read_counters(JETSON, JETSON_NIC, pw)}
        time.sleep(60)
        second = {"ts7970": read_counters(TS7970, TS_NIC, pw), "jetson": read_counters(JETSON, JETSON_NIC, pw)}
    finally:
        release_lock(pw)
    record = {"utc": utc_now(), "seconds": 60,
              "delta": {h: {c: second[h][c] - first[h][c] for c in COUNTERS} for h in first}}
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "idle-link-counters.json").write_text(json.dumps(record, indent=1) + "\n")
    print(json.dumps(record, indent=1))
    return 0


# -------------------------------------------------------------------- trial

def policy_env(table_path: str) -> dict:
    manifest = manifest_of(POLICY)
    return {
        "H9_TABLE": table_path,
        "H9_FP8": ",".join(manifest["band_fingerprints_8"]),
        "H9_PDIGEST": manifest["pdigest64"],
        "H9_ROOT": manifest["root_v2"],
        "H10_QUIET": "1",
    }


def run_trial(arm: str, name: str, block, out_dir: Path, pw: str) -> dict:
    run_id = "h10" + secrets.token_hex(6)     # 15 characters, as in H9
    container = "ddspa-h10-run-" + run_id
    out_dir.mkdir(parents=True, exist_ok=False)
    manifest = {
        "trial": name, "arm": arm, "block": block, "run_id": run_id, "started_utc": utc_now(),
        "segment_s": SEGMENT_S, "tiers": TIERS, "policy": POLICY, "table_file": TABLE,
        "publisher": {"host": TS7970, "binary": "h10_endpoint_" + arm},
        "consumer": {"host": JETSON, "image": JETSON_IMAGE, "binary": "h10_endpoint_" + arm},
        "counters": {"ts7970": {}, "jetson": {}},
    }

    consumer_env = policy_env("/policy/" + TABLE)
    consumer_env.update({"H9_MATCH": "partition", "DDSPA_CLONE3_ENOSYS": "1"})
    start = ["docker", "run", "-d", "--name", container, "--network", "host",
             "-v", JETSON_POLICY + ":/policy:ro"]
    for key, value in consumer_env.items():
        start += ["-e", "%s=%s" % (key, value)]
    start += ["--entrypoint", "/build-h10/h10_endpoint_" + arm, JETSON_IMAGE,
              "consumer", JETSON_IFACE, "under-test", str(CONSUMER_CAP_S)]

    publisher_env = policy_env(TS_POLICY + "/" + TABLE)
    publisher_env.update({"H9_RUN_ID": run_id, "H9_CARRIER": "partition", "H9_FAULT": "none",
                          "H9_TIERS": TIERS})
    publisher = "cd %s && env %s timeout %d %s/src/build/h10_endpoint_%s publisher %s %d; echo H10_PUBLISHER_EXIT=$?" % (
        TS_DIR, " ".join("%s=%s" % (k, shlex.quote(v)) for k, v in publisher_env.items()),
        PUBLISHER_TIMEOUT_S, TS_DIR, arm, TS_IFACE, SEGMENT_S)

    try:
        manifest["counters"]["ts7970"]["before"] = read_counters(TS7970, TS_NIC, pw)
        manifest["counters"]["jetson"]["before"] = read_counters(JETSON, JETSON_NIC, pw)
        ssh(JETSON, "sh -c " + shlex.quote(" ".join(shlex.quote(a) for a in start)),
            pw, sudo=True, retry=False)
        pub = ssh(TS7970, publisher, pw, check=False, retry=False,
                  timeout=PUBLISHER_TIMEOUT_S + 30)
        lines = pub.stdout.splitlines()
        exit_line = next((l for l in reversed(lines) if l.startswith("H10_PUBLISHER_EXIT=")), None)
        manifest["publisher_exit"] = int(exit_line.split("=")[1]) if exit_line else None
        manifest["publisher_stderr"] = (pub.stderr or "").strip()[-600:]
        (out_dir / "publisher.jsonl").write_text(
            "\n".join(l for l in lines if not l.startswith("H10_PUBLISHER_EXIT=")) + "\n")
        waited = ssh(JETSON, "sh -c " + shlex.quote(
            "timeout 60 docker wait %s; echo H10_WAIT_DONE; docker logs %s 2>/dev/null" % (
                container, container)), pw, sudo=True, check=False, timeout=120)
        head, _, logs = waited.stdout.partition("H10_WAIT_DONE\n")
        code = head.strip().splitlines()[-1] if head.strip() else ""
        manifest["consumer_exit"] = int(code) if code.lstrip("-").isdigit() else None
        (out_dir / "consumer.jsonl").write_text(logs)
        manifest["counters"]["ts7970"]["after"] = read_counters(TS7970, TS_NIC, pw)
        manifest["counters"]["jetson"]["after"] = read_counters(JETSON, JETSON_NIC, pw)
    finally:
        ssh(JETSON, "sh -c " + shlex.quote("docker rm -f %s >/dev/null 2>&1; true" % container),
            pw, sudo=True, check=False)
        ssh(TS7970, "pkill -x 'h10_endpoint_dd|h10_endpoint_pl'; true", pw, check=False)
    manifest["finished_utc"] = utc_now()
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    analysis = analyze_h10.analyze(out_dir)
    (out_dir / "analysis.json").write_text(json.dumps(analysis, indent=1, sort_keys=True) + "\n")
    sums = {p.name: sha256_file(p) for p in sorted(out_dir.iterdir()) if p.is_file()}
    (out_dir / "SHA256SUMS.json").write_text(json.dumps(sums, indent=1) + "\n")
    return analysis


def one_line(analysis: dict) -> str:
    m = analysis["metrics"]
    return "%s complete=%s tx=%s rx=%s pub_cpu=%.0fms con_cpu=%.0fms pub_rss=%skB con_rss=%skB flags=%d %s" % (
        analysis["trial"], analysis["complete"], m.get("tx_bytes"), m.get("rx_bytes"),
        m.get("publisher_cpu_ms", -1), m.get("consumer_cpu_ms", -1), m.get("publisher_maxrss_kb"),
        m.get("consumer_maxrss_kb"), analysis["check_flags_and_events"], "; ".join(analysis["problems"]))


def cmd_trial(args) -> int:
    pw = password()
    out_dir = RESULTS / "commissioning" / args.name
    acquire_lock(pw)
    try:
        refuse_leftovers(pw)
        analysis = run_trial(args.arm, args.name, None, out_dir, pw)
    finally:
        release_lock(pw)
    print(one_line(analysis))
    if args.verbose:
        print(json.dumps(analysis, indent=1, sort_keys=True))
    return 0


def cmd_campaign(args) -> int:
    pw = password()
    plan = json.loads(PLAN.read_text())["trials"]
    RESULTS.mkdir(parents=True, exist_ok=True)
    log = (RESULTS / "campaign.log").open("a")

    def say(text: str) -> None:
        line = "%s %s" % (utc_now(), text)
        print(line, flush=True)
        log.write(line + "\n")
        log.flush()

    freeze = HERE / "protocol_freeze_amended.sha256"
    for line in freeze.read_text().splitlines():
        digest, name = line.split()
        if sha256_file(HERE / name) != digest:
            raise RuntimeError("frozen file changed: %s" % name)

    pending = [t for t in plan
               if not (RESULTS / "trials" / t["name"] / "analysis.json").exists()]
    if args.limit:
        pending = pending[:args.limit]
    say("campaign start: %d of %d planned trials pending" % (len(pending), len(plan)))
    acquire_lock(pw)
    held_since = time.time()
    try:
        pins = verify_pins(pw)
        say("pins verified, image %s" % pins["jetson_image_id"][:19])
        refuse_leftovers(pw)
        for trial in pending:
            if (RESULTS / "STOP_CAMPAIGN").exists():
                say("STOP_CAMPAIGN found, stopping before %s" % trial["name"])
                break
            if time.time() - held_since > LOCK_HOLD_MAX_S:
                release_lock(pw)
                time.sleep(5)
                acquire_lock(pw)
                held_since = time.time()
                verify_pins(pw)
            for attempt in range(1, MAX_ATTEMPTS + 1):
                out_dir = RESULTS / "trials" / trial["name"]
                try:
                    analysis = run_trial(trial["arm"], trial["name"], trial["block"], out_dir, pw)
                    failure = None if analysis["complete"] else "; ".join(analysis["problems"])
                except Exception as error:  # apparatus or orchestration failure
                    analysis = None
                    failure = "runner: %s" % error
                if failure is None:
                    say(one_line(analysis))
                    break
                discarded = RESULTS / "discarded" / ("%s-attempt%d-%s" % (
                    trial["name"], attempt, dt.datetime.now().strftime("%H%M%S")))
                discarded.parent.mkdir(parents=True, exist_ok=True)
                if out_dir.exists():
                    shutil.move(str(out_dir), str(discarded))
                else:
                    discarded.mkdir()
                (discarded / "RUNNER_FAILURE.json").write_text(json.dumps({
                    "trial": trial["name"], "attempt": attempt, "utc": utc_now(),
                    "reason": failure}, indent=1) + "\n")
                say("DISCARDED %s attempt %d: %s" % (trial["name"], attempt, failure))
                time.sleep(5)
                try:
                    refuse_leftovers(pw)
                except Exception as error:
                    say("leftover check: %s" % error)
            else:
                say("GIVING UP on %s after %d attempts" % (trial["name"], MAX_ATTEMPTS))
                (RESULTS / "CAMPAIGN_HALTED").write_text(trial["name"] + "\n")
                return 3
    finally:
        release_lock(pw)
    done = sum(1 for t in plan if (RESULTS / "trials" / t["name"] / "analysis.json").exists())
    say("campaign pass finished: %d of %d trials complete" % (done, len(plan)))
    if done == len(plan):
        (RESULTS / "CAMPAIGN_DONE").write_text(utc_now() + "\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan").set_defaults(func=cmd_plan)
    pins = sub.add_parser("pins")
    pins.add_argument("--write", action="store_true")
    pins.set_defaults(func=cmd_pins)
    sub.add_parser("idle").set_defaults(func=cmd_idle)
    trial = sub.add_parser("trial")
    trial.add_argument("arm", choices=sorted(ARMS))
    trial.add_argument("name")
    trial.add_argument("--verbose", action="store_true")
    trial.set_defaults(func=cmd_trial)
    campaign = sub.add_parser("campaign")
    campaign.add_argument("--limit", type=int, default=0)
    campaign.set_defaults(func=cmd_campaign)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
