"""One-time reviewed upgrade from a stopped identity deployment. No DB writes.

Sources are installed/pinned by the transport before this root-only tool runs.
Only our exact 80 drop-in is replaced. Keys, holds, release, templates, jobs,
MySQL records and the shared lock file are preserved.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import time
from uuid import uuid4


def trusted_source():
    source = Path(__file__).parent
    for part in (Path(__file__), *Path(__file__).parents):
        info = part.stat()
        if part.is_symlink() or info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise RuntimeError("root_installed_source_required")
    sys.path.insert(0, str(source))
    return source


def unit_override(*, python, source, config, identity_config, bundle, sources, policy):
    source = PurePosixPath(source.as_posix())
    args = [python, "-B", "-u", str(source / "pi_api_identity_service.py"),
            "--config", config, "--identity-config", identity_config, "--restart-bundle", bundle,
            "--reviewed-server-sources", str(sources), "--handoff", "/run/remotework-identity/handoff.json",
            "--restart-policy", str(policy)]
    if any(not re.fullmatch(r"[a-zA-Z0-9_./:-]+", value) for value in args):
        raise RuntimeError("service_argument_path")
    return ("[Unit]\nWants=network-online.target\nAfter=network-online.target\nStartLimitIntervalSec=0\n"
            "[Service]\nExecStart=\nExecStart=" + " ".join(args)
            + "\nExecStartPre=\nExecStartPre=+/usr/bin/python3 -I " + str(source / "identity_autostart.py")
            + " --policy " + str(policy)
            + "\nKillSignal=SIGINT\nTimeoutStopSec=45\nRestart=on-failure\nRestartSec=5\n").encode()


def check_inactive(state):
    if state["ActiveState"] not in ("failed", "inactive") or state["MainPID"] != "0":
        raise RuntimeError("stop_current_identity_before_upgrade")


def separate_root_guards(inputs, guards, override_path, override):
    runtime = dict(inputs)
    runtime.pop(str(override_path), None)
    protected = dict(guards)
    protected[str(override_path)] = hashlib.sha256(override).hexdigest()
    return runtime, protected


def verify_http(source):
    import urllib.request
    for attempt in range(40):
        try:
            from identity_transition import properties
            current = properties()
            pid = int(current["MainPID"])
            argv = (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
            if (current["ActiveState"] != "active" or
                    str(source / "pi_api_identity_service.py").encode() not in argv):
                raise RuntimeError("restart_service_entry")
            for path, method in (("/health", "GET"), ("/motion", "GET"),
                                 ("/identity/v2/jobs", "OPTIONS"), ("/enrollments/jobs", "OPTIONS")):
                with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8080" + path, method=method), timeout=2) as response:
                    if response.status != 200:
                        raise RuntimeError("restart_service_http")
            return
        except Exception:
            if attempt == 39:
                raise RuntimeError("restart_service_not_ready") from None
            time.sleep(0.25)


def install(manifest_path, expected):
    import pwd
    if os.geteuid() != 0:
        raise RuntimeError("root_install_required")
    source = trusted_source()
    from identity_autostart import check_hashes, check_lock, parse_policy
    from identity_startup import read_root_document
    from identity_transition import (
        DROPIN, PROBE, cgroup_empty, command, digest, install_server_sources,
        properties, read, root_directory, write_new_or_same,
    )
    raw = read(manifest_path)
    if digest(raw) != expected:
        raise RuntimeError("restart_manifest_changed")
    manifest = json.loads(raw)
    if (set(manifest) != {"version", "files", "previous_backup"}
            or type(manifest["version"]) is not int or manifest["version"] != 1
            or type(manifest["files"]) is not dict or not 10 <= len(manifest["files"]) <= 64):
        raise RuntimeError("restart_manifest_invalid")
    names = manifest["files"]
    for name in names:
        if not re.fullmatch(r"[a-z_]+\.py", name):
            raise RuntimeError("restart_source_name")
    check_hashes({str(source / name): value for name, value in names.items()})
    if not {"identity_autostart.py", "identity_autostart_install.py", "pi_api_identity_service.py"} <= set(names):
        raise RuntimeError("restart_source_incomplete")
    previous = Path(manifest["previous_backup"])
    if previous.parent != Path("/var/lib/remotework-device/transitions"):
        raise RuntimeError("previous_backup_path")
    root_directory(previous, 0o700)
    old = json.loads(read(previous / "manifest.json"))
    old_override = read(previous / "identity-override.conf")
    if read(DROPIN) != old_override:
        raise RuntimeError("existing_override_changed")
    state = properties()
    check_inactive(state)
    if not cgroup_empty(state["ControlGroup"] or "/system.slice/attendance-device.service"):
        raise RuntimeError("previous_service_not_empty")
    if state["User"] != old["user"]:
        raise RuntimeError("existing_service_user_changed")
    owner = pwd.getpwnam(old["user"])
    sources = install_server_sources(source, old["server_sources"], gid=owner.pw_gid)
    # The bundle is deployment provenance/key audit, NOT a new zero-work claim.
    # Existing per-operation online approvals are required after EVERY restart.
    observed = json.loads(command(["/usr/sbin/runuser", "-u", old["user"], "--", old["python"], "-B", "-c", PROBE,
        str(source), old["config"], old["identity_config"], old["bundle_directory"], str(sources)]))
    if observed["identity_enabled"] is not True:
        raise RuntimeError("initial_identity_deployment_not_enabled")
    check_lock(Path(observed["state_directory"]) / "runtime.lock", owner.pw_uid)
    hold = Path("/etc/systemd/system/attendance-device.service.d/90-member5-recovery-hold.conf")
    release = Path(old["config"]).parent / "recovery-writer-release"
    if (b"ConditionPathExists=" + str(release).encode() not in read(hold).splitlines()
            or digest(read(release)) != "fdd5a7dec4ee5a1886f2fde7894d98455cd64d55f2c473d543aa5d19a3a37ece"):
        raise RuntimeError("existing_hold_or_release_changed")
    # Keep service-readable policy separate from the root-private /var/lib
    # transition backups. Do not broaden backup/evidence directory permissions.
    root_directory(Path("/etc/remotework-device"), 0o750, gid=owner.pw_gid)
    root = Path("/etc/remotework-device/restarts")
    root_directory(root, 0o750, gid=owner.pw_gid)
    deployment = root / expected
    root_directory(deployment, 0o750, exist_ok=False, gid=owner.pw_gid)
    policy_path = deployment / "policy.json"
    override = unit_override(python=old["python"], source=source, config=old["config"],
        identity_config=old["identity_config"], bundle=old["bundle_directory"], sources=sources, policy=policy_path)
    inputs = {str(source / name): value for name, value in names.items()}
    if not re.fullmatch("[0-9a-f]{40}", old["source_commit"]):
        raise RuntimeError("previous_source_invalid")
    labels = Path("/opt/remotework-device") / old["source_commit"] / "user_names.local.json"
    if labels.exists():
        label_bytes = read(labels, 16384)
        write_new_or_same(source / "user_names.local.json", label_bytes, gid=owner.pw_gid)
        inputs[str(source / "user_names.local.json")] = digest(label_bytes)
    paths = [old["config"], old["identity_config"], str(sources)]
    from identity_restart import MANIFEST_FILES
    paths += [str(Path(old["bundle_directory"]) / name) for name in MANIFEST_FILES | {"SHA256SUMS.txt"}]
    inputs.update({path: digest(read(path, 131072)) for path in paths})
    guards = {str(path): digest(read(path)) for path in (hold, release)}
    # The existing recovery drop-in directory may be root-only. Check its
    # contents in root prestart, never in the service user's live file reader.
    inputs, guards = separate_root_guards(inputs, guards, DROPIN, override)
    policy = dict(version=1, deployment_id=str(uuid4()), service="attendance-device.service", user=old["user"],
                  profile_sha256=observed["profile_sha256"], state_directory=observed["state_directory"],
                  inputs=inputs, guards=guards)
    parse_policy(policy)
    backup = deployment / "backup"
    root_directory(backup, 0o700, exist_ok=False)
    write_new_or_same(backup / "previous-override.conf", old_override, mode=0o600)
    handoff = Path("/run/remotework-identity/handoff.json")
    old_handoff = None
    if handoff.exists() or handoff.is_symlink():
        read_root_document(handoff)
        old_handoff = read(handoff)
        write_new_or_same(backup / "previous-handoff.json", old_handoff, mode=0o600)
    write_new_or_same(backup / "manifest.json", raw, mode=0o600)
    write_new_or_same(policy_path, json.dumps(policy, sort_keys=True).encode(), gid=owner.pw_gid)
    command(["/usr/sbin/runuser", "-u", old["user"], "--", old["python"], "-B", "-c",
             "import sys;sys.path.insert(0,sys.argv[1]);from identity_autostart import load_policy,check_hashes;p,h=load_policy(sys.argv[2]);check_hashes(p['inputs'])",
             str(source), str(policy_path)])
    # Recheck after preparing durable files; no blind stop of an active writer.
    if properties() != state or read(DROPIN) != old_override:
        raise RuntimeError("service_changed_during_restart_install")
    temporary = DROPIN.with_name("80-member5-identity.restart.tmp")
    write_new_or_same(temporary, override, mode=0o644)
    os.replace(temporary, DROPIN)
    try:
        command(["/usr/bin/systemctl", "daemon-reload"])
        command(["/usr/bin/systemctl", "reset-failed", "attendance-device.service"])
        command(["/usr/bin/systemctl", "start", "attendance-device.service"])
        verify_http(source)
    except Exception:
        try:
            log = command(["/usr/bin/journalctl", "-u", "attendance-device.service", "-n", "30", "--no-pager", "-o", "cat"])
            for line in log.splitlines():
                match = re.fullmatch(r"STOPPED: ([a-z_]{1,100})(?:;.*)?", line)
                if match:
                    print("DIAG: " + match.group(1))
        except Exception:
            print("DIAG: service_start_failed_log_unavailable")
        command(["/usr/bin/systemctl", "stop", "attendance-device.service"])
        stopped = properties()
        check_inactive(stopped)
        if not cgroup_empty(stopped["ControlGroup"] or "/system.slice/attendance-device.service"):
            raise RuntimeError("restart_install_failed_drain_required") from None
        check_lock(Path(observed["state_directory"]) / "runtime.lock", owner.pw_uid)
        if read(DROPIN) != override:
            raise RuntimeError("restart_install_failed_override_changed") from None
        # Restore only our exact override and old handoff; don't start old writer.
        temporary = DROPIN.with_name("80-member5-identity.restore.tmp")
        write_new_or_same(temporary, old_override, mode=0o644)
        os.replace(temporary, DROPIN)
        if handoff.exists():
            read_root_document(handoff)
            write_new_or_same(backup / "failed-candidate-handoff.json", read(handoff), mode=0o600)
        if old_handoff is not None:
            from identity_autostart import replace_handoff
            replace_handoff(old_handoff, gid=owner.pw_gid)
        elif handoff.exists():
            read_root_document(handoff)
            handoff.unlink()
        command(["/usr/bin/systemctl", "daemon-reload"])
        raise RuntimeError("restart_install_failed_previous_stopped_state_restored") from None
    print("PASS: persistent root restart policy installed; new boot/invocation measured on every start.")
    print("PASS: single service active; health/motion/enrollment/identity HTTP 200.")
    print("BACKUP: " + str(backup))
    print("DONE: restart support installed; fingerprints/keys/MySQL/mappings preserved. Reboot check is separate.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        install(args.manifest, args.sha256)
        return 0
    except Exception as error:
        code = str(error)
        if not re.fullmatch("[a-z_]{1,100}", code):
            code = "restart_install_failed_private_review_required"
        print("STOPPED: " + code + "; no fingerprint reset or database writes.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
