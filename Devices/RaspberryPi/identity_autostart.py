"""Explicit root policy for ordinary restarts; never an online capture permit.

Each systemd start measures a NEW boot/invocation and the free shared lock. Old
handoffs are not reused. MySQL's existing one-capture fence and fresh signed
approvals remain authoritative, including when an interrupted attempt is retried.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

if __name__ == "__main__":
    # Root ExecStartPre uses -I; only the installed, root-owned sibling modules
    # may be imported, never a service user's PYTHONPATH/current directory.
    installed = Path(__file__)
    for part in (installed, *installed.parents):
        info = part.stat()
        if part.is_symlink() or info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise SystemExit("STOPPED: identity_restart_root_source_required")
    sys.path.insert(0, str(installed.parent))

from fingerprint_enrollment_private import ConfigurationError, _no_symlinks
import fingerprint_identity_wire as wire
from identity_startup import StartupBinding, profile_digest, read_root_document

SERVICE = "attendance-device.service"
HANDOFF = Path("/run/remotework-identity/handoff.json")
POLICY_ROOT = Path("/etc/remotework-device/restarts")


def parse_policy(value):
    fields = set("version deployment_id service user profile_sha256 state_directory inputs guards".split())
    if (type(value) is not dict or set(value) != fields or type(value["version"]) is not int
            or value["version"] != 1 or value["service"] != SERVICE
            or not isinstance(value["user"], str) or not re.fullmatch(r"[a-z_][a-z0-9_-]*", value["user"])):
        raise ConfigurationError("identity_restart_policy_invalid")
    wire.canonical_uuid(value["deployment_id"])
    if not re.fullmatch("[0-9a-f]{64}", value["profile_sha256"]):
        raise ConfigurationError("identity_restart_policy_invalid")
    for name in ("inputs", "guards"):
        items = value[name]
        if type(items) is not dict or not 1 <= len(items) <= 100:
            raise ConfigurationError("identity_restart_policy_invalid")
        for path, digest in items.items():
            if (not Path(path).is_absolute() or ".." in Path(path).parts
                    or type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest)):
                raise ConfigurationError("identity_restart_policy_invalid")
    directory = Path(value["state_directory"])
    if not directory.is_absolute() or ".." in directory.parts:
        raise ConfigurationError("identity_restart_policy_invalid")
    return value


def load_policy(path):
    path = Path(path)
    if path.name != "policy.json" or path.parent.parent != POLICY_ROOT:
        raise ConfigurationError("identity_restart_policy_path")
    value, digest = read_root_document(path)
    return parse_policy(value), digest


def validate_restart_handoff(document, policy, policy_sha, policy_path, profile, stamp):
    """Runtime still requires actual MainPID/invocation/cgroup and held lease."""
    try:
        parse_policy(policy)
        fields = set("version deployment_id boot_id invocation_id profile_sha256 policy_sha256 lock_available_after_stop inputs".split())
        if (type(document) is not dict or set(document) != fields
                or type(document["version"]) is not int or document["version"] != 2
                or document["deployment_id"] != policy["deployment_id"]
                or document["boot_id"] != stamp[0] or document["invocation_id"] != stamp[1]
                or document["profile_sha256"] != policy["profile_sha256"]
                or document["profile_sha256"] != profile_digest(profile)
                or document["policy_sha256"] != policy_sha
                or document["lock_available_after_stop"] is not True
                or document["inputs"] != policy["inputs"]):
            raise ValueError()
        inputs = dict(policy["inputs"])
        if str(policy_path) in inputs:
            raise ValueError()
        inputs[str(policy_path)] = policy_sha
        return StartupBinding(policy["deployment_id"], stamp[0], stamp[1],
                              policy["profile_sha256"], tuple(sorted(inputs.items())))
    except Exception:
        raise ConfigurationError("identity_restart_startup_required") from None


def manager():
    fields = "User MainPID InvocationID ControlGroup ActiveState SubState".split()
    result = subprocess.run(
        ["/usr/bin/systemctl", "--system", "show", SERVICE, "--no-pager"]
        + [arg for name in fields for arg in ("--property", name)],
        capture_output=True, text=True, check=True, timeout=3,
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"})
    lines = result.stdout.splitlines()
    values = dict(line.split("=", 1) for line in lines)
    if len(lines) != len(fields) or set(values) != set(fields):
        raise ConfigurationError("identity_restart_unit_required")
    return values


def check_start_context(state, *, user, pid, invocation, group, pids):
    if (state["User"] != user or state["MainPID"] != "0"
            or state["ActiveState"] != "activating" or state["SubState"] != "start-pre"
            or not re.fullmatch("[0-9a-f]{32}", invocation)
            or state["InvocationID"] != invocation
            or group != "/system.slice/attendance-device.service" or state["ControlGroup"] != group
            or set(pids) != {str(pid)}):
        raise ConfigurationError("identity_restart_unit_not_empty")


def check_hashes(items):
    for name, digest in items.items():
        path = Path(name)
        _no_symlinks(path)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 131072
                    or hashlib.file_digest(stream, "sha256").hexdigest() != digest):
                raise ConfigurationError("identity_restart_input_changed")


def check_lock(path, uid):
    import fcntl
    _no_symlinks(path)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise ConfigurationError("identity_restart_lock_changed")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def runtime_directory(gid):
    # systemd inherits the existing service's restrictive UMask=0077. mkdir's
    # requested 0750 becomes 0700 unless explicitly finalized after creation.
    # This fixed /run directory contains OS evidence only, never keys or a DB.
    path = HANDOFF.parent
    _no_symlinks(path)
    parent = path.parent.stat()
    if parent.st_uid != 0 or stat.S_IMODE(parent.st_mode) & 0o022:
        raise ConfigurationError("identity_restart_runtime_parent")
    if path.exists():
        info = path.stat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or info.st_gid not in (0, gid) or stat.S_IMODE(info.st_mode) not in (0o700, 0o750)):
            raise ConfigurationError("identity_restart_runtime_directory")
    else:
        path.mkdir(mode=0o750)
    os.chown(path, 0, gid)
    os.chmod(path, 0o750)


def replace_handoff(raw, *, gid):
    from identity_transition import write_new_or_same
    runtime_directory(gid)
    if HANDOFF.exists() or HANDOFF.is_symlink():
        read_root_document(HANDOFF)  # Never replace an unsafe or user-owned file.
    temporary = HANDOFF.with_name("restart-" + os.urandom(12).hex() + ".tmp")
    write_new_or_same(temporary, raw, gid=gid)
    try:
        os.replace(temporary, HANDOFF)
        fd = os.open(HANDOFF.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temporary.exists():
            temporary.unlink()


def prepare_start(policy_path):
    import pwd
    if os.geteuid() != 0:
        raise ConfigurationError("identity_restart_root_required")
    policy, policy_sha = load_policy(policy_path)
    owner = pwd.getpwnam(policy["user"])
    state = manager()
    groups = [line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::")]
    if len(groups) != 1:
        raise ConfigurationError("identity_restart_unit_required")
    group = groups[0]
    # Fixed system unit only; do not resolve caller-controlled cgroup paths.
    if group != "/system.slice/attendance-device.service":
        raise ConfigurationError("identity_restart_unit_required")
    pids = (Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.procs").read_text().split()
    invocation = os.environ.get("INVOCATION_ID", "")
    check_start_context(state, user=policy["user"], pid=os.getpid(), invocation=invocation, group=group, pids=pids)
    check_hashes(policy["inputs"])
    check_hashes(policy["guards"])
    check_lock(Path(policy["state_directory"]) / "runtime.lock", owner.pw_uid)
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    wire.canonical_uuid(boot)
    if manager() != state or load_policy(policy_path)[1] != policy_sha:
        raise ConfigurationError("identity_restart_changed_during_start")
    value = dict(version=2, deployment_id=policy["deployment_id"], boot_id=boot,
                 invocation_id=invocation, profile_sha256=policy["profile_sha256"],
                 policy_sha256=policy_sha, lock_available_after_stop=True, inputs=policy["inputs"])
    replace_handoff(json.dumps(value, sort_keys=True).encode(), gid=owner.pw_gid)
    print("PASS: fresh systemd restart handoff; shared lock free; no sensor or database changes.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", required=True)
    args = parser.parse_args()
    try:
        prepare_start(args.policy)
        return 0
    except Exception as error:
        code = str(error) if isinstance(error, (ConfigurationError, RuntimeError)) else "identity_restart_preflight_failed"
        if not re.fullmatch("[a-z_]{1,100}", code):
            code = "identity_restart_preflight_failed"
        print("STOPPED: " + code + "; fingerprints and database unchanged.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # Isolated system Python excludes the script directory from sys.path.
    raise SystemExit(main())
