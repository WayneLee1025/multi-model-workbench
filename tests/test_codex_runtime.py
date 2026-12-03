from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import server


class CodexRuntimeTests(unittest.TestCase):
    def test_chooses_newest_executable_regardless_of_path_order(self):
        versions = {'desktop-codex': '0.171.0-alpha.13.2', 'path-codex': '0.164.0'}
        def version(cmd, **unused):
            value = versions.get(cmd[0])
            return SimpleNamespace(returncode=0 if value else 1,
                                   stdout=f'codex-cli {value}' if value else '')
        with patch.object(server, 'desktop_codex_candidates', return_value=['desktop-codex']), \
             patch.object(server.shutil, 'which', return_value='path-codex'), \
             patch.object(server.subprocess, 'run', side_effect=version):
            self.assertEqual(server.choose_codex()[:2], ('desktop-codex', 'desktop'))
            versions['path-codex'] = '0.172.0'
            self.assertEqual(server.choose_codex()[:2], ('path-codex', 'path'))
            del versions['path-codex']
            self.assertEqual(server.choose_codex()[:2], ('desktop-codex', 'desktop'))

    def test_old_cli_cannot_dispatch_gpt62(self):
        runtime = {'codex': {'available': True, 'cliVersion': '0.164.0'}}
        role = {'engine': 'codex', 'model': 'gpt-6.2-sol'}
        self.assertIn('0.166.0', server.Desk.binding_issue(role, runtime))
        self.assertFalse(server.Desk.binding_issue(dict(role, model='gpt-6.1-sol'), runtime))
        runtime['codex']['cliVersion'] = '0.171.0-alpha.13.2'
        self.assertFalse(server.Desk.binding_issue(role, runtime))

    def test_status_and_named_dispatch_use_the_same_executable(self):
        with TemporaryDirectory() as folder, \
             patch.object(server, 'choose_codex', return_value=('desktop-codex','desktop','0.171.0',(0,171,0))), \
             patch.object(server, 'configured_windows_sandbox', return_value=None), \
             patch.object(server, 'inspect_codex', return_value={'available': True}) as status:
            desk = server.Desk(Path(folder))
            desk.runtimes()
            status.assert_called_once_with('desktop-codex','desktop','0.171.0')
            seen = []
            def reject(cmd, prompt, **unused):
                seen.append(cmd)
                return 1, '', 'model_not_in_accessible_catalog'
            role = {'engine': 'codex', 'model': 'gpt-6.2-sol', 'access': 'read-only'}
            _, error, _ = desk.run_codex({'workspace': folder}, {'role': role}, 'test', reject)
            self.assertIn('不能单独证明账号无权限', error)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][0], 'desktop-codex')
            self.assertEqual(seen[0][seen[0].index('-m')+1], role['model'])
