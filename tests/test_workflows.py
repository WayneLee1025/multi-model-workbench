from pathlib import Path
import unittest

from workflow_config import prepare, seed_roles, templates


CONFIG = Path(__file__).resolve().parents[1] / 'config'


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.roles = seed_roles(CONFIG / 'roles.json')

    def plan(self, key):
        return prepare(CONFIG / 'workflows.json', {'template': key, 'brief': '演示任务'}, self.roles)

    def test_all_shipped_templates_resolve(self):
        for key in templates(CONFIG / 'workflows.json'):
            with self.subTest(template=key):
                self.assertTrue(self.plan(key)['steps'])

    def test_decision_hands_off_between_three_engines(self):
        steps = self.plan('decision')['steps']
        self.assertEqual([(s['phase'], s['role']['engine']) for s in steps],
                         [(1, 'antigravity'), (2, 'claude'), (3, 'codex')])

    def test_evidence_reads_in_parallel_before_review(self):
        steps = self.plan('evidence')['steps']
        self.assertEqual([s['phase'] for s in steps], [1, 1, 2])
        self.assertTrue(all(s['role']['access'] == 'read-only' for s in steps))

    def test_missing_role_stops_the_plan(self):
        self.roles = [role for role in self.roles if role['id'] != 'editor']
        with self.assertRaisesRegex(ValueError, 'editor'):
            self.plan('decision')
