#!/usr/bin/env python3
"""Run H9 trials (testbed/H9_PROTOCOL.md).

One trial is one fresh Fast DDS publisher process on the TS-7970 and one fresh
consumer container on the Jetson, over the isolated 192.168.77.0/24 link on
DDS domain 89. Eleven arms differ only in the policy artifacts each side
holds, the carrier of agreement, and one injected fault at the publisher.

Subcommands:
  prepare    build the corrupted table and write policy/corrupt.json
  plan       write h9_trial_plan.json (30 blocks, each a random permutation)
  pins       print the pins of the deployed sources, binaries and tables
             (--write freezes them in h9_pins.json)
  trial      run one named trial of one arm (commissioning)
  campaign   run every planned trial that is not complete yet

The runner holds the shared rig lock (/tmp/ddspa-rig.lock on the Jetson),
cleans up the container and process it starts, and moves a trial that fails
its integrity checks to discarded/ before running it again. No trial is
excluded for its measured outcome. Credentials come from H9_SSH_PASSWORD or
~/.config/dds-h6/ssh_password and never reach a command line or a log.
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
import struct
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTBED = HERE.parent
sys.path.insert(0, str(HERE))
import analyze_h9  # noqa: E402

RESULTS = TESTBED / "results/h9"
POLICY_DIR = HERE / "policy"
PLAN = HERE / "h9_trial_plan.json"
PINS = HERE / "h9_pins.json"
SOURCES = ["h9_dds_endpoint.cpp", "H9Sample.idl", "H9Sample.cxx", "H9Sample.h",
           "H9SamplePubSubTypes.cxx", "H9SamplePubSubTypes.h", "CMakeLists.txt"]
TABLES = ["policy-1.0.0.bin", "policy-1.1.0.bin", "policy-1.1.0-corrupt.bin"]

JETSON = "iot@jetson.example"
TS7970 = "user@ts7970.example"
JETSON_IFACE = "192.168.77.1"
TS_IFACE = "192.168.77.2"
TS_DIR = "/home/user/ddspa-h9"
TS_ENDPOINT = TS_DIR + "/src/build/h9_dds_endpoint"
JETSON_DIR = "/home/iot/dds-field/h9"
JETSON_IMAGE = "ddspa-h9-fastdds:2.11.2"
RIG_LOCK = "/tmp/ddspa-rig.lock"

SEGMENT_S = 3
TIERS = "7,5,4,2"
CONSUMER_CAP_S = 75
PUBLISHER_TIMEOUT_S = 90
LOCK_HOLD_MAX_S = 40 * 60
TRIALS_PER_ARM = 30
PLAN_SEED = 20261208
MAX_ATTEMPTS = 3

# Corrupted entries of the 1.1.0 table: one flipped bit each, in entries that
# the workload visits. (stream, c, t, n, k, tier, bit)
CORRUPT = [
    ("c1", 1, 11, 7, 2, 5, 11),   # redundancy 1 -> 0
    ("c3", 3, 12, 3, 0, 4, 14),   # best effort -> reliable
]

# arm -> publisher (advertised policy, table file, carrier, fault) and
#        consumer (policy, carrier of agreement)
ARMS = {
    "identical":             ("1.1.0", "policy-1.1.0.bin", "partition", "none", "partition"),
    "rollout-partition":     ("1.0.0", "policy-1.0.0.bin", "partition", "none", "partition"),
    "rollout-userdata":      ("1.0.0", "policy-1.0.0.bin", "plain", "none", "userdata"),
    "rollout-root":          ("1.0.0", "policy-1.0.0.bin", "plain", "none", "root"),
    "rollout-none":          ("1.0.0", "policy-1.0.0.bin", "plain", "none", "none"),
    "skew-stale-table":      ("1.1.0", "policy-1.0.0.bin", "partition", "none", "partition"),
    "skew-corrupt-entry":    ("1.1.0", "policy-1.1.0-corrupt.bin", "partition", "none", "partition"),
    "exec-drop-copies":      ("1.1.0", "policy-1.1.0.bin", "partition", "drop-copies", "partition"),
    "exec-wrong-reliability": ("1.1.0", "policy-1.1.0.bin", "partition", "wrong-reliability", "partition"),
    "exec-skip-decimation":  ("1.1.0", "policy-1.1.0.bin", "partition", "skip-decimation", "partition"),
    "exec-silent-drop":      ("1.1.0", "policy-1.1.0.bin", "partition", "silent-drop", "partition"),
}
CONSUMER_POLICY = "1.1.0"
CONSUMER_TABLE = "policy-1.1.0.bin"

SSH_OPTS = [
    "-o", "ConnectTimeout=10",
    "-o", "PreferredAuthentications=password",
    "-o", "PubkeyAuthentication=no",
    "-o", "ControlMaster=auto",
    "-o", "ControlPath=/tmp/h9-cm-%C",
    "-o", "ControlPersist=600",
    "-o", "ServerAliveInterval=15",
    "-o", "LogLevel=ERROR",
]


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def password() -> str:
    value = os.environ.get("H9_SSH_PASSWORD")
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
        completed = subprocess.run(argv, input=(pw + "\n") if sudo else None, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                   timeout=timeout, check=False)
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


def scp_to(local: list, host: str, remote_dir: str, pw: str) -> None:
    env = os.environ.copy()
    env["SSHPASS"] = pw
    subprocess.run(["sshpass", "-e", "scp", *SSH_OPTS, *[str(p) for p in local],
                    "%s:%s/" % (host, remote_dir)], env=env, check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def manifest_of(version: str) -> dict:
    return json.loads((POLICY_DIR / ("policy-%s.json" % version)).read_text())


# ------------------------------------------------------------------ prepare

def lut_index(c: int, t: int, n: int, k: int, tier: int) -> int:
    return (((c << 9) | (t << 5) | (n << 2) | k) << 3) | tier


def cmd_prepare(_args) -> int:
    table = list(struct.unpack("<32768H", (POLICY_DIR / "policy-1.1.0.bin").read_bytes()))
    record = []
    for stream, c, t, n, k, tier, bit in CORRUPT:
        index = lut_index(c, t, n, k, tier)
        before = table[index]
        table[index] = before ^ (1 << bit)
        record.append({"stream": stream, "c": c, "t": t, "n": n, "k": k, "tier": tier,
                       "index": index, "bit": bit, "before": before, "after": table[index]})
    out = POLICY_DIR / "policy-1.1.0-corrupt.bin"
    out.write_bytes(struct.pack("<32768H", *table))
    (POLICY_DIR / "corrupt.json").write_text(json.dumps({
        "base": "policy-1.1.0.bin", "file": out.name, "sha256": sha256_file(out),
        "note": "identifiers advertised with this table are those of policy 1.1.0",
        "entries": record}, indent=1) + "\n")
    print(json.dumps(record, indent=1))
    return 0


def cmd_plan(_args) -> int:
    rng = random.Random(PLAN_SEED)
    counters = {arm: 0 for arm in ARMS}
    trials = []
    for block in range(1, TRIALS_PER_ARM + 1):
        order = list(ARMS)
        rng.shuffle(order)
        for arm in order:
            counters[arm] += 1
            trials.append({"block": block, "arm": arm,
                           "name": "trial-%s-%03d" % (arm, counters[arm])})
    PLAN.write_text(json.dumps({"seed": PLAN_SEED, "trials_per_arm": TRIALS_PER_ARM,
                                "segment_s": SEGMENT_S, "tiers": TIERS,
                                "trials": trials}, indent=1) + "\n")
    print("wrote %s (%d trials, sha256 %s)" % (PLAN.name, len(trials), sha256_file(PLAN)))
    return 0


# --------------------------------------------------------------------- pins

def collect_pins(pw: str) -> dict:
    pins = {"local_source_sha256": {name: sha256_file(HERE / name) for name in SOURCES},
            "local_table_sha256": {name: sha256_file(POLICY_DIR / name) for name in TABLES}}
    ts = ssh(TS7970, "cd %s && sha256sum src/build/h9_dds_endpoint %s %s" % (
        TS_DIR, " ".join("src/" + s for s in SOURCES), " ".join("policy/" + t for t in TABLES)),
        pw).stdout
    pins["ts7970"] = {line.split()[1]: line.split()[0] for line in ts.splitlines() if line.strip()}
    jetson = ssh(JETSON, "cd %s && sha256sum %s" % (
        JETSON_DIR, " ".join("policy/" + t for t in TABLES)), pw).stdout
    pins["jetson"] = {line.split()[1]: line.split()[0] for line in jetson.splitlines() if line.strip()}
    image = ssh(JETSON, "sh -c " + shlex.quote(
        "docker image inspect %s --format '{{.Id}}'; "
        "docker run --rm --entrypoint sha256sum %s /build-h9/h9_dds_endpoint /src-h9/h9_dds_endpoint.cpp"
        % (JETSON_IMAGE, JETSON_IMAGE)), pw, sudo=True).stdout.split()
    pins["jetson_image_id"] = image[0]
    pins["jetson_binary_sha256"] = image[1]
    pins["jetson_image_source_sha256"] = image[3]
    return pins


def verify_pins(pw: str) -> dict:
    frozen = json.loads(PINS.read_text())
    current = collect_pins(pw)
    if current != frozen["pins"]:
        raise RuntimeError("deployed artifacts differ from h9_pins.json")
    source = current["local_source_sha256"]["h9_dds_endpoint.cpp"]
    if (current["ts7970"]["src/h9_dds_endpoint.cpp"] != source
            or current["jetson_image_source_sha256"] != source):
        raise RuntimeError("endpoint source differs between hosts")
    for name in TABLES:
        local = current["local_table_sha256"][name]
        if current["ts7970"]["policy/" + name] != local or current["jetson"]["policy/" + name] != local:
            raise RuntimeError("table %s differs between hosts" % name)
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
    owner = "H9 %s pid %d" % (utc_now(), os.getpid())
    while True:
        out = ssh(JETSON, "mkdir %s 2>/dev/null && echo %s > %s/owner && echo ACQUIRED || cat %s/owner"
                  % (RIG_LOCK, shlex.quote(owner), RIG_LOCK, RIG_LOCK), pw, check=False).stdout
        if "ACQUIRED" in out:
            return
        print("rig lock held by: %s; retrying in 60 s" % out.strip(), flush=True)
        time.sleep(60)


def release_lock(pw: str) -> None:
    ssh(JETSON, "grep -q '^H9 ' %s/owner 2>/dev/null && rm -rf %s; true" % (RIG_LOCK, RIG_LOCK),
        pw, check=False)


def refuse_leftovers(pw: str) -> None:
    containers = ssh(JETSON, "sh -c " + shlex.quote(
        "docker ps -a --filter name=ddspa-h9- --format '{{.Names}}'"), pw, sudo=True).stdout.strip()
    running = ssh(TS7970, "pgrep -x h9_dds_endpoint || true", pw).stdout.strip()
    if containers or running:
        raise RuntimeError("leftover H9 container or publisher: %r %r" % (containers, running))


# -------------------------------------------------------------------- trial

def policy_env(version: str, table_path: str) -> dict:
    manifest = manifest_of(version)
    return {
        "H9_TABLE": table_path,
        "H9_FP8": ",".join(manifest["band_fingerprints_8"]),
        "H9_PDIGEST": manifest["pdigest64"],
        "H9_ROOT": manifest["root_v2"],
    }


def run_trial(arm: str, name: str, out_dir: Path, pw: str) -> dict:
    advertised, table_file, carrier, fault, match = ARMS[arm]
    run_id = "h9-" + secrets.token_hex(6)
    container = "ddspa-h9-" + run_id
    out_dir.mkdir(parents=True, exist_ok=False)
    manifest = {
        "trial": name, "arm": arm, "run_id": run_id, "started_utc": utc_now(),
        "segment_s": SEGMENT_S, "tiers": TIERS,
        "publisher": {"advertised_policy": advertised, "table_file": table_file,
                      "carrier": carrier, "fault": fault, "host": TS7970},
        "consumer": {"policy": CONSUMER_POLICY, "table_file": CONSUMER_TABLE,
                     "match": match, "host": JETSON, "image": JETSON_IMAGE},
    }

    consumer_env = policy_env(CONSUMER_POLICY, "/policy/" + CONSUMER_TABLE)
    consumer_env.update({"H9_MATCH": match, "DDSPA_CLONE3_ENOSYS": "1"})
    start = ["docker", "run", "-d", "--name", container, "--network", "host",
             "-v", JETSON_DIR + "/policy:/policy:ro"]
    for key, value in consumer_env.items():
        start += ["-e", "%s=%s" % (key, value)]
    start += [JETSON_IMAGE, "consumer", JETSON_IFACE, "under-test", str(CONSUMER_CAP_S)]

    publisher_env = policy_env(advertised, "policy/" + table_file)
    publisher_env.update({"H9_RUN_ID": run_id, "H9_CARRIER": carrier, "H9_FAULT": fault,
                          "H9_TIERS": TIERS})
    publisher = "cd %s && env %s timeout %d %s publisher %s %d; echo H9_PUBLISHER_EXIT=$?" % (
        TS_DIR, " ".join("%s=%s" % (k, shlex.quote(v)) for k, v in publisher_env.items()),
        PUBLISHER_TIMEOUT_S, TS_ENDPOINT, TS_IFACE, SEGMENT_S)

    try:
        ssh(JETSON, "sh -c " + shlex.quote(" ".join(shlex.quote(a) for a in start)),
            pw, sudo=True, retry=False)
        pub = ssh(TS7970, publisher, pw, check=False, retry=False,
                  timeout=PUBLISHER_TIMEOUT_S + 30)
        lines = pub.stdout.splitlines()
        exit_line = next((l for l in reversed(lines) if l.startswith("H9_PUBLISHER_EXIT=")), None)
        manifest["publisher_exit"] = int(exit_line.split("=")[1]) if exit_line else None
        manifest["publisher_stderr"] = (pub.stderr or "").strip()[-600:]
        (out_dir / "publisher.jsonl").write_text(
            "\n".join(l for l in lines if not l.startswith("H9_PUBLISHER_EXIT=")) + "\n")
        waited = ssh(JETSON, "sh -c " + shlex.quote(
            "timeout 60 docker wait %s; echo H9_WAIT_DONE; docker logs %s 2>/dev/null" % (
                container, container)), pw, sudo=True, check=False, timeout=120)
        head, _, logs = waited.stdout.partition("H9_WAIT_DONE\n")
        code = head.strip().splitlines()[-1] if head.strip() else ""
        manifest["consumer_exit"] = int(code) if code.lstrip("-").isdigit() else None
        (out_dir / "consumer.jsonl").write_text(logs)
    finally:
        ssh(JETSON, "sh -c " + shlex.quote("docker rm -f %s >/dev/null 2>&1; true" % container),
            pw, sudo=True, check=False)
        ssh(TS7970, "pkill -x h9_dds_endpoint; true", pw, check=False)
    manifest["finished_utc"] = utc_now()
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    analysis = analyze_h9.analyze(out_dir, POLICY_DIR)
    (out_dir / "analysis.json").write_text(json.dumps(analysis, indent=1, sort_keys=True) + "\n")
    sums = {p.name: sha256_file(p) for p in sorted(out_dir.iterdir()) if p.is_file()}
    (out_dir / "SHA256SUMS.json").write_text(json.dumps(sums, indent=1) + "\n")
    return analysis


def one_line(analysis: dict) -> str:
    checks = analysis["checks"]
    present = {k: v["present"] for k, v in checks.items() if v["present"] or v["flagged"]}
    return "%s complete=%s refused=%s delivered=%s present=%s missed=%d false=%d %s" % (
        analysis["trial"], analysis["complete"], analysis["refused_bands"],
        {k: v["delivered"] for k, v in analysis["streams"].items()}, present,
        analysis["missed_total"], analysis["false_alarm_total"],
        "; ".join(analysis["problems"]))


def cmd_trial(args) -> int:
    pw = password()
    out_dir = RESULTS / "commissioning" / args.name
    acquire_lock(pw)
    try:
        refuse_leftovers(pw)
        analysis = run_trial(args.arm, args.name, out_dir, pw)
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
                    analysis = run_trial(trial["arm"], trial["name"], out_dir, pw)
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
    sub.add_parser("prepare").set_defaults(func=cmd_prepare)
    sub.add_parser("plan").set_defaults(func=cmd_plan)
    pins = sub.add_parser("pins")
    pins.add_argument("--write", action="store_true")
    pins.set_defaults(func=cmd_pins)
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
