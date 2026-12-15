"""Restart/boot proof and interrupted capture regression; no real sensor/DB."""
import copy
import contextlib
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
from uuid import uuid4

from fingerprint_enrollment_private import ConfigurationError
from fingerprint_identity import IdentityAttempt, IdentityUnavailable
import fingerprint_identity_wire as wire
from identity_autostart import (check_hashes, check_start_context, manager, parse_policy,
                               prepare_start, runtime_directory, validate_restart_handoff)
from identity_autostart_install import check_inactive, separate_root_guards, unit_override
from identity_startup import StartupReadiness, profile_digest
import test_fingerprint_identity as capture_fixtures
import test_identity_startup as startup_fixtures
import test_pi_api_identity_service as host_fixtures


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.original = startup_fixtures.StartupTests()
        self.original.setUp()
        self.addCleanup(self.original.doCleanups)
        self.profile = self.original.profile
        self.path = self.original.file
        self.inputs = {str(self.path): hashlib.sha256(self.path.read_bytes()).hexdigest()}
        self.policy = dict(version=1, deployment_id=str(uuid4()), service="attendance-device.service", user="moble",
            profile_sha256=profile_digest(self.profile), state_directory=str(self.path.parent),
            inputs=self.inputs, guards={str(self.path): self.inputs[str(self.path)]})
        self.policy_sha = "a" * 64
        self.policy_path = str(self.path.parent / "policy.json")
        self.stamp = (str(uuid4()), "b" * 32, 4321, "100")
        self.document = self.fresh(self.stamp)

    def fresh(self, stamp):
        return dict(version=2, deployment_id=self.policy["deployment_id"], boot_id=stamp[0], invocation_id=stamp[1],
            profile_sha256=self.policy["profile_sha256"], policy_sha256=self.policy_sha,
            lock_available_after_stop=True, inputs=dict(self.inputs))

    def binding(self, document=None, stamp=None):
        return validate_restart_handoff(self.document if document is None else document,
            self.policy, self.policy_sha, self.policy_path, self.profile, stamp or self.stamp)

    def test_new_measured_start_works_after_restart_and_reboot_without_new_zip(self):
        first = self.binding()
        for stamp in ((self.stamp[0], "c" * 32, 4322, "200"), (str(uuid4()), "d" * 32, 1001, "300")):
            with self.assertRaises(ConfigurationError):
                self.binding(stamp=stamp)  # Old volatile proof can never be reused.
            fresh = self.binding(self.fresh(stamp), stamp)
            self.assertNotEqual((first.boot_id, first.invocation_id), (fresh.boot_id, fresh.invocation_id))
            self.assertEqual(first.cycle_id, fresh.cycle_id)  # Root deployment stays approved.

    def test_policy_hash_profile_inputs_and_lock_are_required(self):
        changes = [dict(version=True), dict(version=1), dict(deployment_id=str(uuid4())),
            dict(policy_sha256="f" * 64), dict(profile_sha256="f" * 64),
            dict(lock_available_after_stop=1), dict(lock_available_after_stop=False),
            dict(inputs={}), dict(ready=True)]
        for changeset in changes:
            with self.subTest(changes=changeset), self.assertRaises(ConfigurationError):
                self.binding(self.document | changeset)

    def test_policy_removal_or_changes_close_live_readiness_permanently(self):
        # Real gate, controlled root/OS readers. Policy is an input too.
        policy_file = Path(self.policy_path)
        policy_file.write_bytes(b"root synthetic policy")
        digest = hashlib.sha256(policy_file.read_bytes()).hexdigest()
        self.policy_sha = digest
        document = self.fresh(self.stamp)
        binding = self.binding(document)
        gate = StartupReadiness(binding, self.profile, SimpleNamespace(current=lambda: True),
            SimpleNamespace(stopping=self.original.service.stopping), evidence_path=self.path,
            evidence_sha256="e" * 64, stamp_reader=lambda: self.stamp,
            root_reader=lambda _: ({}, "e" * 64))
        self.assertTrue(gate(self.profile))
        policy_file.unlink()
        self.assertFalse(gate(self.profile))
        policy_file.write_bytes(b"root synthetic policy")
        self.assertFalse(gate(self.profile))

    def test_no_ready_boolean_or_user_override_is_a_policy(self):
        for changes in (dict(version=True), dict(user="root;command"), dict(service="other.service"),
                        dict(inputs={}), dict(guards={}), dict(ready=True), dict(state_directory="../state")):
            with self.subTest(changes=changes), self.assertRaises((ConfigurationError, ValueError)):
                parse_policy(self.policy | changes)

    def test_changed_config_fails_before_sensor_open(self):
        check_hashes(self.inputs)
        self.path.write_bytes(b"different config/key")
        with self.assertRaises(ConfigurationError):
            check_hashes(self.inputs)

    def test_root_only_service_override_does_not_close_user_readiness(self):
        protected = str(self.path.parent / "protected-service-dropin.conf")
        inputs, guards = separate_root_guards(self.inputs | {protected: "f" * 64},
            self.policy["guards"], protected, b"approved service override")
        self.assertNotIn(protected, inputs)
        self.assertIn(protected, guards)
        self.policy.update(inputs=inputs, guards=guards)
        policy_file = Path(self.policy_path)
        policy_file.write_bytes(b"synthetic root policy")
        self.policy_sha = hashlib.sha256(policy_file.read_bytes()).hexdigest()
        document = self.fresh(self.stamp)
        gate = StartupReadiness(self.binding(document), self.profile, SimpleNamespace(current=lambda: True),
            self.original.service, evidence_path=self.path, evidence_sha256="e" * 64,
            stamp_reader=lambda: self.stamp, root_reader=lambda _: ({}, "e" * 64))
        from fingerprint_enrollment_private import _no_symlinks
        def user_read(path):
            if str(path) == protected:
                raise PermissionError("root-only recovery directory")
            return _no_symlinks(path)
        with patch("identity_startup._no_symlinks", side_effect=user_read):
            self.assertTrue(gate(self.profile))

    def test_installer_refuses_active_or_nonempty_previous_process(self):
        for state in (dict(ActiveState="active", MainPID="42"), dict(ActiveState="failed", MainPID="42")):
            with self.assertRaises(RuntimeError): check_inactive(state)
        check_inactive(dict(ActiveState="failed", MainPID="0"))

    def test_unit_starts_normal_boot_and_retries_without_legacy_claim(self):
        raw = unit_override(python="/home/moble/finger-env/bin/python3", source=Path("/opt/remotework-device/new"),
            config="/private/enrollment.json", identity_config="/private/identity.json", bundle="/private/bundle",
            sources="/opt/remotework-device/new/server.json", policy="/var/lib/remotework-device/restarts/new/policy.json")
        self.assertIn(b"Restart=on-failure\nRestartSec=5", raw)
        self.assertIn(b"ExecStartPre=\nExecStartPre=+/usr/bin/python3 -I", raw)
        self.assertIn(b"identity_autostart.py --policy", raw)
        self.assertIn(b"--restart-policy", raw)
        self.assertNotIn(b"identity_transition.py claim", raw)


class StartContextTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(User="moble", MainPID="0", InvocationID="a" * 32,
            ActiveState="activating", SubState="start-pre", ControlGroup="/system.slice/attendance-device.service")

    def check(self, state=None, **changes):
        args = dict(user="moble", pid=1001, invocation="a" * 32,
                    group="/system.slice/attendance-device.service", pids=["1001"])
        check_start_context(self.state if state is None else state, **(args | changes))

    def test_only_the_new_root_prestart_in_its_system_unit_is_allowed(self):
        self.check()
        for changes in (dict(MainPID="12"), dict(User="other"), dict(InvocationID="b" * 32),
                        dict(ActiveState="active"), dict(SubState="running"), dict(ControlGroup="/attacker")):
            with self.subTest(changes=changes), self.assertRaises(ConfigurationError):
                self.check(self.state | changes)
        for changes in (dict(pids=[]), dict(pids=["1001", "55"]), dict(group="/attacker"), dict(invocation="")):
            with self.subTest(changes=changes), self.assertRaises(ConfigurationError):
                self.check(**changes)

    def test_trusted_system_manager_query_has_bounded_wait_and_clean_environment(self):
        with patch("identity_autostart.subprocess.run", return_value=SimpleNamespace(
                stdout="\n".join(k + "=" + v for k, v in self.state.items()))) as run:
            self.assertEqual(self.state, manager())
            args, kwargs = run.call_args
            self.assertEqual("/usr/bin/systemctl", args[0][0])
            self.assertEqual(3, kwargs["timeout"])
            self.assertNotIn("DBUS_SYSTEM_BUS_ADDRESS", kwargs["env"])
            run.return_value.stdout += "\nUser=attacker"
            with self.assertRaises(ConfigurationError): manager()


class RootPrestartTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Linux service umask/directory modes")
    def test_restrictive_service_umask_and_existing_0700_runtime_directory(self):
        # Real mkdir/chmod with synthetic root ownership; no actual /run change.
        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder) / "runtime"
            original_stat = Path.stat
            def owned_stat(path, *args, **kwargs):
                result = original_stat(path, *args, **kwargs)
                if path in (runtime, runtime.parent):
                    return SimpleNamespace(st_uid=0, st_gid=0, st_mode=result.st_mode)
                return result
            previous = os.umask(0o077)
            try:
                with patch("identity_autostart.HANDOFF", runtime / "handoff.json"), \
                     patch("identity_autostart.Path.stat", autospec=True, side_effect=owned_stat), \
                     patch("identity_autostart.os.chown"):
                    runtime_directory(os.getgid())
                    self.assertEqual(0o750, stat.S_IMODE(original_stat(runtime).st_mode))
                    os.chmod(runtime, 0o700)  # Left by an older failed prestart.
                    runtime_directory(os.getgid())
                    self.assertEqual(0o750, stat.S_IMODE(original_stat(runtime).st_mode))
            finally:
                os.umask(previous)

    def test_prestart_remeasures_two_boots_and_never_reuses_old_handoff(self):
        env = RestartTests()
        env.setUp()
        self.addCleanup(env.doCleanups)
        state = dict(User="moble", MainPID="0", InvocationID="a" * 32,
            ActiveState="activating", SubState="start-pre", ControlGroup="/system.slice/attendance-device.service")
        boot = str(uuid4())
        def read_proc(path, *args, **kwargs):
            name = path.as_posix()
            if name == "/proc/self/cgroup": return "0::/system.slice/attendance-device.service\n"
            if name.endswith("/cgroup.procs"): return "1001\n"
            if name.endswith("/boot_id"): return boot
            raise AssertionError(name)
        with patch.dict(sys.modules, {"pwd": SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1000, pw_gid=1000))}), \
             patch("identity_autostart.os.geteuid", return_value=0, create=True), \
             patch("identity_autostart.os.getpid", return_value=1001), \
             patch("identity_autostart.os.environ", {"INVOCATION_ID": state["InvocationID"]}), \
             patch("identity_autostart.Path.read_text", autospec=True, side_effect=read_proc), \
             patch("identity_autostart.manager", side_effect=lambda: dict(state)), \
             patch("identity_autostart.load_policy", return_value=(env.policy, env.policy_sha)), \
             patch("identity_autostart.check_hashes") as hashes, \
             patch("identity_autostart.check_lock") as lock, \
             patch("identity_autostart.replace_handoff") as replace:
            prepare_start(env.policy_path)
            first = json.loads(replace.call_args.args[0])
            boot = str(uuid4())
            state["InvocationID"] = "b" * 32
            with patch("identity_autostart.os.environ", {"INVOCATION_ID": state["InvocationID"]}):
                prepare_start(env.policy_path)
            second = json.loads(replace.call_args.args[0])
            self.assertNotEqual(first["boot_id"], second["boot_id"])
            self.assertNotEqual(first["invocation_id"], second["invocation_id"])
            self.assertEqual(2, lock.call_count)
            self.assertEqual(4, hashes.call_count)

    def test_taken_shared_lock_never_writes_fresh_proof(self):
        # The OS-bound context must be valid before reaching the busy lease.
        with patch.dict(sys.modules, {"pwd": SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1000, pw_gid=1000))}), \
             patch("identity_autostart.os.geteuid", return_value=0, create=True), \
             patch("identity_autostart.os.getpid", return_value=1001), \
             patch("identity_autostart.os.environ", {"INVOCATION_ID": "a" * 32}), \
             patch("identity_autostart.Path.read_text", return_value="0::/system.slice/attendance-device.service"), \
             patch("identity_autostart.manager", return_value={}), \
             patch("identity_autostart.load_policy", return_value=({"user": "moble", "inputs": {}, "guards": {}, "state_directory": "/private/state"}, "a" * 64)), \
             patch("identity_autostart.check_start_context"), patch("identity_autostart.check_hashes"), \
             patch("identity_autostart.check_lock", side_effect=BlockingIOError()), \
             patch("identity_autostart.replace_handoff") as replace:
            with self.assertRaises(BlockingIOError): prepare_start("/protected/policy.json")
            replace.assert_not_called()


class CaptureAcrossRestartTests(unittest.TestCase):
    def test_server_capture_fence_prevents_old_ticket_from_recapturing_after_ram_loss(self):
        env = capture_fixtures.AdapterTests()
        env.setUp()
        capture_nonce = None
        def server(raw, stopping):
            nonlocal capture_nonce
            probe = wire.verify(raw, kind="id_probe", device_id=env.profile.device_id,
                                key_id=env.profile.key_id, key=env.keys["id_probe"])
            if probe["scope"] == "capture":
                # Same persisted-nonce rule as the existing MySQL approvals route.
                if capture_nonce is not None and capture_nonce != probe["probe_nonce"]:
                    raise IdentityUnavailable()
                capture_nonce = probe["probe_nonce"]
            return env.exchange(raw, stopping)
        first = env.new_attempt()
        first.run(server)
        calls = env.sensor.get_image.call_count
        restarted = env.new_attempt()  # New RAM owner, same original signed ticket.
        with self.assertRaises(IdentityUnavailable): restarted.run(server)
        self.assertEqual(calls, env.sensor.get_image.call_count)
        env.sensor.store_model.assert_not_called()
        env.sensor.delete_model.assert_not_called()

    def test_server_off_or_disconnected_never_uses_sensor_after_restart(self):
        env = capture_fixtures.AdapterTests()
        env.setUp()
        with self.assertRaises(IdentityUnavailable):
            env.new_attempt().run(Mock(side_effect=ConnectionError("offline")))
        env.sensor.get_image.assert_not_called()


class HostedRestartTests(unittest.TestCase):
    def test_approved_restart_uses_same_sensor_lease_and_real_systemd_readiness(self):
        env = host_fixtures.ServiceHostTests()
        env.setUp()
        self.addCleanup(env.doCleanups)
        lease = SimpleNamespace(current=lambda: True)
        @contextlib.contextmanager
        def session(config):
            yield lease
        with env.setup(mysql_runtime_session=session, StartupReadiness=Mock(return_value=Mock(return_value=True))) as values, \
             patch("identity_autostart.load_policy", return_value=({}, "a" * 64)), \
             patch("identity_autostart.validate_restart_handoff", return_value=env.binding) as validate, \
             patch("pi_api.main") as main:
            import pi_api_identity_service as host
            self.assertEqual(0, host.run(env.args + ["--restart-policy", "/protected/policy.json"]))
            values["validate_handoff"].assert_not_called()
            validate.assert_called_once()
            service = SimpleNamespace(stopping=env.fixture.service.stopping)
            composed = main.call_args.kwargs["identity_factory"](service)
            self.assertIs(lease, values["StartupReadiness"].call_args.args[2])
            self.assertIs(service, values["IdentityRuntime"].call_args.args[0])
            composed.close()

    def test_restart_policy_is_checked_before_lease_or_sensor(self):
        env = host_fixtures.ServiceHostTests()
        env.setUp()
        self.addCleanup(env.doCleanups)
        with env.setup() as values, patch("identity_autostart.load_policy", side_effect=ConfigurationError("missing")):
            import pi_api_identity_service as host
            self.assertEqual(1, host.run(env.args + ["--restart-policy", "/protected/policy.json"]))
            values["mysql_runtime_session"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
