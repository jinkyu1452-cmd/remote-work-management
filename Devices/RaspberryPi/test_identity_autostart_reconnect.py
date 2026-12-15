"""Refresh only deployment facts; preserve restart policy, profiles and service."""
from pathlib import PurePosixPath
import unittest

from identity_autostart_install import unit_override
from identity_autostart_reconnect import refreshed_inputs, refreshed_override, service_arguments, switch_stopped


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.source = PurePosixPath("/opt/remotework-device/current")
        self.previous = "/etc/remotework-device/restarts/old/policy.json"
        self.raw = unit_override(python="/home/moble/finger-env/bin/python3", source=self.source,
            config="/private/enrollment.json", identity_config="/private/identity.json",
            bundle="/private/old-bundle", sources="/opt/remotework-device/current/old-sources.json", policy=self.previous)

    def test_current_code_keys_paths_and_restart_behavior_remain_unchanged(self):
        updated, old = refreshed_override(self.raw, self.source, self.previous, bundle="/private/new-bundle",
            sources="/opt/remotework-device/current/new-sources.json", policy="/etc/remotework-device/restarts/new/policy.json")
        new_args, values = service_arguments(updated, self.source, "/etc/remotework-device/restarts/new/policy.json")
        self.assertEqual(old["--config"], values["--config"])
        self.assertEqual(old["--identity-config"], values["--identity-config"])
        self.assertEqual("/private/new-bundle", values["--restart-bundle"])
        self.assertIn(b"Restart=on-failure\nRestartSec=5", updated)
        self.assertIn(b"identity_autostart.py --policy /etc/remotework-device/restarts/new/policy.json", updated)
        self.assertNotIn(b"restarts/old/policy.json", updated)
        self.assertEqual(str(self.source / "pi_api_identity_service.py"), new_args[3])

    def test_old_one_shot_changed_prestart_or_wrong_policy_is_refused(self):
        for raw in (self.raw.replace(b"identity_autostart.py", b"identity_transition.py"),
                    self.raw.replace(b"Restart=on-failure", b"Restart=no"),
                    self.raw.replace(b"--config /private/enrollment.json", b"--unknown /private/enrollment.json"),
                    self.raw.replace(b"--restart-policy", b"--handoff")):
            with self.subTest(raw=raw[:40]), self.assertRaises(RuntimeError):
                refreshed_override(raw, self.source, self.previous, bundle="/new", sources="/new-source", policy="/new-policy")
        with self.assertRaises(RuntimeError): service_arguments(self.raw, self.source, "/wrong-policy")

    def test_old_observation_is_preserved_outside_new_policy_inputs(self):
        from pathlib import Path
        names = {"one.json", "SHA256SUMS.txt"}
        original = {str(Path("/old") / n): "a" * 64 for n in names}
        original.update({"/old-source": "b" * 64, "/config": "c" * 64, "/runtime.py": "d" * 64})
        new_files = {str(Path("/new") / n): "e" * 64 for n in names}
        refreshed = refreshed_inputs(original, "/old", "/old-source", new_files, "/new-source", "f" * 64, names)
        self.assertEqual("c" * 64, refreshed["/config"])
        self.assertEqual("d" * 64, refreshed["/runtime.py"])
        self.assertNotIn("/old-source", refreshed)
        self.assertIn("/old-source", original)  # Never mutate old authorization/evidence.
        self.assertEqual("e" * 64, refreshed[str(Path("/new") / "one.json")])
        with self.assertRaises(RuntimeError):
            refreshed_inputs({"/config": "c" * 64}, "/old", "/old-source", new_files, "/new-source", "f" * 64, names)

    class Operations:
        def __init__(self, fail=()):
            self.events, self.fail, self.installed = [], set(fail), False
        def __getattr__(self, name):
            def operation():
                self.events.append(name)
                if name in self.fail: raise RuntimeError(name)
                if name == "install": self.installed = True
            return operation

    def test_refreshed_service_starts_once_without_legacy_fallback(self):
        ops = self.Operations()
        switch_stopped(ops)
        self.assertEqual(["preflight", "backup", "install", "start", "verify"], ops.events)

    def test_failed_start_is_drained_before_exact_stopped_state_restore(self):
        ops = self.Operations(["verify"])
        with self.assertRaisesRegex(RuntimeError, "refresh_failed_previous_stopped_state_restored"):
            switch_stopped(ops)
        self.assertEqual(["diagnose", "stop", "drain", "restore"], ops.events[-4:])
        self.assertNotIn("start_previous", ops.events)

    def test_active_context_or_failed_install_never_stops_another_process(self):
        for fail in ("preflight", "install"):
            ops = self.Operations([fail])
            with self.assertRaises(RuntimeError): switch_stopped(ops)
            self.assertNotIn("stop", ops.events)
            self.assertNotIn("restore", ops.events)

    def test_unreleased_lock_never_restores_a_second_writer(self):
        ops = self.Operations(["verify", "drain"])
        with self.assertRaises(RuntimeError): switch_stopped(ops)
        self.assertNotIn("restore", ops.events)


if __name__ == "__main__":
    unittest.main()
