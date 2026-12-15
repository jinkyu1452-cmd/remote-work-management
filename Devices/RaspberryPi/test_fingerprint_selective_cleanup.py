import unittest
from fingerprint_selective_cleanup import CleanupError, cleanup_selected


class Sensor:
    library_size = 300
    system_id = 0
    def __init__(self, slots=(1, 2, 3, 4, 7)):
        self.present = set(slots)
        self.calls = []
        self.fail = None
        self.change_other = False
    def read_sysparam(self): return 0
    def count_templates(self): self.template_count = len(self.present); return 0
    def read_templates(self): self.templates = sorted(self.present); return 0
    def delete_model(self, slot):
        self.calls.append(slot)
        if slot == self.fail: raise RuntimeError("private error")
        self.present.remove(slot)
        if self.change_other: self.present.discard(7)
        return 0


class CleanupTests(unittest.TestCase):
    def run_cleanup(self, sensor, record=None, idle=lambda: None, protected=(7,), approved=(1, 2, 3, 4)):
        return cleanup_selected(sensor, 0, protected=protected, approved=approved,
            expected_capacity=300, ensure_idle=idle, record=record or (lambda event: None))
    def test_only_reviewed_slots_deleted(self):
        s = Sensor(); events = []; result = self.run_cleanup(s, events.append)
        self.assertEqual(s.calls, [1, 2, 3, 4]); self.assertEqual(result['remaining_slots'], [7])
        self.assertEqual([e['phase'] for e in events].count('delete_intent'), 4)
        self.assertFalse(result['server_reallocation_authorized'])
    def test_new_inventory_resumes_survivors_only(self):
        s = Sensor([3, 4, 7]); result = self.run_cleanup(s)
        self.assertEqual(s.calls, [3, 4]); self.assertEqual(result['already_absent_slots'], [1, 2])
    def test_absent_protected_no_delete(self):
        s = Sensor([1, 2]);
        with self.assertRaises(CleanupError): self.run_cleanup(s)
        self.assertEqual(s.calls, [])
    def test_unknown_slot_no_delete(self):
        s = Sensor([1, 5, 7])
        with self.assertRaises(CleanupError): self.run_cleanup(s)
        self.assertEqual(s.calls, [])
    def test_overlap_no_delete(self):
        s = Sensor()
        with self.assertRaises(CleanupError): self.run_cleanup(s, approved=(1, 7))
        self.assertEqual(s.calls, [])
    def test_failing_journal_prevents_command(self):
        s = Sensor()
        def record(event):
            if event['phase'] == 'delete_intent': raise OSError('disk full')
        with self.assertRaises(OSError): self.run_cleanup(s, record)
        self.assertEqual(s.calls, [])
    def test_lock_loss_prevents_command(self):
        s = Sensor()
        with self.assertRaises(RuntimeError): self.run_cleanup(s, idle=lambda: (_ for _ in ()).throw(RuntimeError('lock lost')))
        self.assertEqual(s.calls, [])
    def test_partial_failure_is_not_replayed(self):
        s = Sensor(); s.fail = 2; events = []
        with self.assertRaisesRegex(CleanupError, 'delete_command_uncertain'): self.run_cleanup(s, events.append)
        self.assertEqual(s.calls, [1, 2]); self.assertEqual(s.present, {2, 3, 4, 7})
        self.assertEqual(events[-1]['phase'], 'delete_uncertain')
    def test_unexpected_protected_loss_stops(self):
        s = Sensor(); s.change_other = True
        with self.assertRaisesRegex(CleanupError, 'protected_slot_missing'): self.run_cleanup(s)
        self.assertEqual(s.calls, [1])
    def test_non_ok_even_with_physical_change_stops(self):
        s = Sensor(); original = s.delete_model
        def bad(slot): original(slot); return 1
        s.delete_model = bad
        with self.assertRaisesRegex(CleanupError, 'delete_result_requires_review'): self.run_cleanup(s)
        self.assertEqual(s.calls, [1]); self.assertIn(7, s.present)


if __name__ == '__main__': unittest.main()
