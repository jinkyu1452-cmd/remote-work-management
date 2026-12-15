"""Refresh an installed restart policy after a coordinated server deployment.

Preserves the running code, private profiles, restart behavior and database. The
service must already be stopped; never replace it with the older code in a ZIP.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
from uuid import uuid4


OPTIONS = {"--config", "--identity-config", "--restart-bundle", "--reviewed-server-sources", "--handoff", "--restart-policy"}


def service_arguments(override, source, policy):
    starts = [line[len("ExecStart="):] for line in override.decode().splitlines()
              if line.startswith("ExecStart=") and line != "ExecStart="]
    if len(starts) != 1:
        raise RuntimeError("refresh_service_entry_required")
    args = shlex.split(starts[0])
    source = Path(source).as_posix()
    if (len(args) != 16 or args[1:4] != ["-B", "-u", source + "/pi_api_identity_service.py"]
            or set(args[4::2]) != OPTIONS or len(set(args[4::2])) != len(OPTIONS)):
        raise RuntimeError("refresh_installed_autostart_required")
    values = dict(zip(args[4::2], args[5::2]))
    if (values["--restart-policy"] != str(policy)
            or values["--handoff"] != "/run/remotework-identity/handoff.json"):
        raise RuntimeError("refresh_policy_context_changed")
    return args, values


def refreshed_override(override, source, previous_policy, *, bundle, sources, policy):
    args, values = service_arguments(override, source, previous_policy)
    replacements = {"--restart-bundle": str(bundle), "--reviewed-server-sources": str(sources), "--restart-policy": str(policy)}
    for index in range(4, len(args), 2):
        if args[index] in replacements:
            args[index + 1] = replacements[args[index]]
    if any(not re.fullmatch(r"[a-zA-Z0-9_./:-]+", arg) for arg in args):
        raise RuntimeError("refresh_argument_path")
    expected_pre = ("ExecStartPre=+/usr/bin/python3 -I " + Path(source).as_posix()
                    + "/identity_autostart.py --policy " + str(previous_policy))
    lines, pre_count = [], 0
    for line in override.decode().splitlines():
        if line.startswith("ExecStart=") and line != "ExecStart=":
            line = "ExecStart=" + " ".join(args)
        elif line.startswith("ExecStartPre=") and line != "ExecStartPre=":
            if line != expected_pre:
                raise RuntimeError("refresh_prestart_changed")
            line = expected_pre[: -len(str(previous_policy))] + str(policy)
            pre_count += 1
        lines.append(line)
    if pre_count != 1 or "Restart=on-failure" not in lines or "RestartSec=5" not in lines:
        raise RuntimeError("refresh_restart_behavior_changed")
    return ("\n".join(lines) + "\n").encode(), values


def refreshed_inputs(old_inputs, old_bundle, old_sources, new_bundle_hashes, new_source, new_source_hash, names):
    values = dict(old_inputs)
    required = {str(Path(old_bundle) / name) for name in names} | {str(old_sources)}
    if not required <= set(values):
        raise RuntimeError("refresh_previous_inputs_incomplete")
    for name in required:
        del values[name]
    values.update(new_bundle_hashes)
    values[str(new_source)] = new_source_hash
    return values


def switch_stopped(ops):
    ops.preflight()
    ops.backup()
    try:
        ops.install()
        ops.start()
        ops.verify()
    except Exception:
        if not ops.installed:
            raise
        ops.diagnose()
        ops.stop()
        ops.drain()
        ops.restore()
        raise RuntimeError("refresh_failed_previous_stopped_state_restored") from None


def trusted_directory(path):
    path = Path(path)
    if path.parent != Path("/opt/remotework-device"):
        raise RuntimeError("refresh_runtime_source_path")
    for part in (path, *path.parents):
        info = part.stat()
        if part.is_symlink() or info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise RuntimeError("refresh_root_source_required")
    return path


class Refresh:
    def __init__(self, path, expected):
        if os.geteuid() != 0:
            raise RuntimeError("refresh_root_required")
        # The bootstrap pins this tool's bytes; never import a staging module.
        own = Path(__file__)
        trusted_directory(own.parent)
        info = own.stat()
        if own.is_symlink() or info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise RuntimeError("refresh_root_source_required")
        raw = Path(path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise RuntimeError("refresh_manifest_changed")
        self.manifest = json.loads(raw)
        m = self.manifest
        if (set(m) != {"version", "source", "previous_policy", "bundle", "sources", "files"}
                or type(m["version"]) is not int or m["version"] != 1):
            raise RuntimeError("refresh_manifest_invalid")
        self.source = trusted_directory(m["source"])
        sys.path.insert(0, str(self.source))
        from identity_autostart import POLICY_ROOT
        self.deployment = POLICY_ROOT / ("refresh-" + expected)
        self.policy_path = self.deployment / "policy.json"
        self.installed = False

    def preflight(self):
        import pwd
        from identity_autostart import check_hashes, check_lock, load_policy
        from identity_autostart_install import check_inactive
        from identity_transition import DROPIN, PROBE, cgroup_empty, command, digest, install_server_sources, properties, read, require_server_ready
        m = self.manifest
        self.old_policy, self.old_sha = load_policy(m["previous_policy"])
        check_hashes(self.old_policy["inputs"])
        check_hashes(self.old_policy["guards"])
        self.before = properties()
        check_inactive(self.before)
        if self.before["User"] != self.old_policy["user"] or not cgroup_empty(
                self.before["ControlGroup"] or "/system.slice/attendance-device.service"):
            raise RuntimeError("refresh_service_not_drained")
        self.owner = pwd.getpwnam(self.old_policy["user"])
        check_lock(Path(self.old_policy["state_directory"]) / "runtime.lock", self.owner.pw_uid)
        self.old_override = read(DROPIN)
        self.args, self.old_args = service_arguments(self.old_override, self.source, m["previous_policy"])
        from identity_restart import MANIFEST_FILES, SOURCE_FILES
        self.names = MANIFEST_FILES | {"SHA256SUMS.txt"}
        expected_files = {str(Path(m["bundle"]) / name) for name in self.names} | {m["sources"]}
        if type(m["files"]) is not dict or set(m["files"]) != expected_files:
            raise RuntimeError("refresh_manifest_files")
        check_hashes(m["files"])
        self.sources = json.loads(read(m["sources"]))
        if set(self.sources) != SOURCE_FILES or any(not re.fullmatch("[0-9a-f]{64}", v) for v in self.sources.values()):
            raise RuntimeError("refresh_server_source_map")
        self.sources_path = install_server_sources(self.source, self.sources, gid=self.owner.pw_gid)
        observed = json.loads(command(["/usr/sbin/runuser", "-u", self.old_policy["user"], "--", self.args[0], "-B", "-c", PROBE,
            str(self.source), self.old_args["--config"], self.old_args["--identity-config"], m["bundle"], str(self.sources_path)]))
        require_server_ready(observed)
        if (observed["profile_sha256"] != self.old_policy["profile_sha256"]
                or observed["state_directory"] != self.old_policy["state_directory"]):
            raise RuntimeError("refresh_profiles_or_keys_changed")
        self.override, _ = refreshed_override(self.old_override, self.source, m["previous_policy"],
            bundle=m["bundle"], sources=self.sources_path, policy=self.policy_path)
        inputs = refreshed_inputs(self.old_policy["inputs"], self.old_args["--restart-bundle"],
            self.old_args["--reviewed-server-sources"], {k: v for k, v in m["files"].items() if k != m["sources"]},
            self.sources_path, digest(read(self.sources_path)), self.names)
        self.policy = dict(self.old_policy, deployment_id=str(uuid4()), inputs=inputs,
                           guards=self.old_policy["guards"] | {str(DROPIN): digest(self.override)})
        self.old_handoff = None
        from identity_autostart import HANDOFF
        if HANDOFF.exists():
            from identity_startup import read_root_document
            read_root_document(HANDOFF)
            self.old_handoff = read(HANDOFF)
        print("PASS: stopped current auto-restart service, same profiles/keys/lock and new ON server sources agree.")

    def backup(self):
        from identity_autostart import load_policy, parse_policy
        from identity_transition import command, root_directory, write_new_or_same
        root_directory(self.deployment, 0o750, exist_ok=False, gid=self.owner.pw_gid)
        self.backup_path = self.deployment / "backup"
        root_directory(self.backup_path, 0o700, exist_ok=False)
        write_new_or_same(self.backup_path / "previous-override.conf", self.old_override, mode=0o600)
        write_new_or_same(self.backup_path / "previous-policy.json", json.dumps(self.old_policy).encode(), mode=0o600)
        if self.old_handoff is not None:
            write_new_or_same(self.backup_path / "previous-handoff.json", self.old_handoff, mode=0o600)
        parse_policy(self.policy)
        write_new_or_same(self.policy_path, json.dumps(self.policy, sort_keys=True).encode(), gid=self.owner.pw_gid)
        command(["/usr/sbin/runuser", "-u", self.old_policy["user"], "--", self.args[0], "-B", "-c",
            "import sys;sys.path.insert(0,sys.argv[1]);from identity_autostart import load_policy,check_hashes;p,h=load_policy(sys.argv[2]);check_hashes(p['inputs'])",
            str(self.source), str(self.policy_path)])

    def install(self):
        from identity_autostart import check_hashes, load_policy
        from identity_transition import DROPIN, command, properties, read, write_new_or_same
        if properties() != self.before or read(DROPIN) != self.old_override or load_policy(self.manifest["previous_policy"])[1] != self.old_sha:
            raise RuntimeError("refresh_service_changed_before_install")
        check_hashes(self.old_policy["inputs"])
        check_hashes(self.old_policy["guards"])
        temporary = DROPIN.with_name("80-member5-identity.refresh.tmp")
        write_new_or_same(temporary, self.override, mode=0o644)
        os.replace(temporary, DROPIN)
        self.installed = True
        command(["/usr/bin/systemctl", "daemon-reload"])

    def start(self):
        from identity_transition import command
        command(["/usr/bin/systemctl", "reset-failed", "attendance-device.service"])
        command(["/usr/bin/systemctl", "start", "attendance-device.service"])

    def verify(self):
        from identity_autostart_install import verify_http
        verify_http(self.source)

    def diagnose(self):
        from identity_transition import command
        try:
            for line in command(["/usr/bin/journalctl", "-u", "attendance-device.service", "-n", "20", "--no-pager", "-o", "cat"]).splitlines():
                match = re.fullmatch(r"STOPPED: ([a-z_]{1,100})(?:;.*)?", line)
                if match: print("DIAG: " + match.group(1))
        except Exception:
            print("DIAG: refresh_service_log_unavailable")

    def stop(self):
        from identity_transition import command
        command(["/usr/bin/systemctl", "stop", "attendance-device.service"])

    def drain(self):
        from identity_autostart import check_lock
        from identity_transition import require_stopped
        require_stopped(self.before["ControlGroup"] or "/system.slice/attendance-device.service", clean=False)
        check_lock(Path(self.old_policy["state_directory"]) / "runtime.lock", self.owner.pw_uid)

    def restore(self):
        from identity_autostart import HANDOFF, replace_handoff
        from identity_startup import read_root_document
        from identity_transition import DROPIN, command, read, write_new_or_same
        if read(DROPIN) != self.override:
            raise RuntimeError("refresh_override_changed_no_rollback")
        if HANDOFF.exists():
            read_root_document(HANDOFF)
            write_new_or_same(self.backup_path / "failed-handoff.json", read(HANDOFF), mode=0o600)
        temporary = DROPIN.with_name("80-member5-identity.refresh-restore.tmp")
        write_new_or_same(temporary, self.old_override, mode=0o644)
        os.replace(temporary, DROPIN)
        if self.old_handoff is not None:
            replace_handoff(self.old_handoff, gid=self.owner.pw_gid)
        elif HANDOFF.exists():
            HANDOFF.unlink()
        command(["/usr/bin/systemctl", "daemon-reload"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        ops = Refresh(args.manifest, args.sha256)
        switch_stopped(ops)
        print("PASS: latest server observation/source pins connected; existing code and automatic restart preserved.")
        print("PASS: health/motion/enrollment/identity HTTP 200; no fingerprint or database writes.")
        print("BACKUP: " + str(ops.backup_path))
        print("DONE: coordinated server refresh complete. Fingerprint login is a separate user action.")
        return 0
    except Exception as error:
        code = str(error)
        if not re.fullmatch("[a-z_]{1,100}", code): code = "refresh_failed_private_review_required"
        print("STOPPED: " + code + "; no reset or legacy fallback.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
