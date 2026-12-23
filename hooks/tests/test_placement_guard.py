"""Placement guard: which briefs are sent to the dedicated host. No real SSH."""
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

HOOK = Path(__file__).resolve().parents[1] / 'placement_guard.py'
spec = importlib.util.spec_from_file_location('placement_guard', HOOK)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

CONFIG = dict(roles=dict(dedicated=dict(max_tasks=10, cores_per_task=2, ram_gib_per_task=4)),
              hosts=[dict(env_label='dev-dedicated', ssh='dev-dedicated', role='dedicated', enabled=True)])
ROOM = dict(reachable=True, cores=16, total_memory_gib=30, available_memory_gib=24, memory_pressure=0,
            memory_pressure_kind='psi_some_avg60', swap_used_fraction=0, load_per_core=0.3, free_disk_gib=800)


class PlacementGuard(unittest.TestCase):
    def run_hook(self, task='Run the tests.', target=None, readings=ROOM, hostname='dev-desktop',
                 tool='mcp__t3-code__delegate_task'):
        event = json.dumps({'tool_name': tool, 'tool_input': {'task': task, 'target': target}})
        with patch.object(guard.socket, 'gethostname', return_value=hostname), \
                patch.object(guard.pool, 'load_config', return_value=CONFIG), \
                patch.object(guard.pool, 'probe', return_value=readings), \
                patch('sys.stdin', io.StringIO(event)), patch('sys.stdout', io.StringIO()) as out:
            guard.main()
        return out.getvalue()

    def test_local_helper_is_returned_while_the_dedicated_host_has_room(self):
        reply = json.loads(self.run_hook())['hookSpecificOutput']
        self.assertEqual(reply['permissionDecision'], 'deny')
        self.assertIn('dev-dedicated has room (24 GiB', reply['permissionDecisionReason'])

    def test_passes(self):
        for name, case in {
            'already placed': dict(target={'environmentId': 'x'}),
            'reason given': dict(task='Goal: x\n- **Stays here:** needs the Android emulator'),
            'Terra': dict(task='Use @Chrome; first read chrome.md'),
            'Neon': dict(target={'providerInstanceId': 'antigravity'}),
            'host busy': dict(readings=dict(ROOM, load_per_core=1.2)),
            'host down': dict(readings={'reachable': False}),
            'already on that host': dict(hostname='dev-dedicated'),
            'other tool': dict(tool='Agent'),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.run_hook(**case), '')

    def test_an_empty_reason_does_not_pass(self):
        for task in ('Stays here:\nGoal: x', '**Stays here:**\nGoal: x'):
            self.assertTrue(self.run_hook(task=task), task)


if __name__ == '__main__':
    unittest.main()
