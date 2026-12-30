"""Exercise the two Compose initialization jobs without Docker or a running database."""
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

MINIMAL = Path(__file__).parents[1] / 'minimal'
NODES = {'DORIS_FE_IP': '172.29.81.10', 'DORIS_BE_IP': '172.29.81.11'}


class MinimalDeploymentTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        path = MINIMAL / 'config/engine/init.py'
        spec = importlib.util.spec_from_file_location('minimal_init', path)
        self.job = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'bootstrap': Mock()}):
            spec.loader.exec_module(self.job)
        self.job.ROOT = self.root / 'secrets'
        self.job.KEYS = self.job.ROOT / 'credentials.json'
        self.job.STATE = self.root / 'state'
        self.job.LOG = self.root / 'log'
        self.job.LOG.mkdir()
        environment = patch.dict(os.environ, NODES)
        environment.start()
        self.addCleanup(environment.stop)
        owner = patch.object(os, 'chown', create=True)
        owner.start()
        self.addCleanup(owner.stop)

    def test_repeat_install_preserves_keys_and_limits_service_access(self):
        job = self.job
        job.prepare()
        self.assertEqual({entry.name for entry in job.LOG.iterdir()},
                         {'mysql', 'doris', 'dolphinscheduler', 'platform'})
        first = job.KEYS.read_bytes()
        job.prepare()
        self.assertTrue(first == job.KEYS.read_bytes(), 'Installation keys changed on restart')
        saved = json.loads(first)
        engine = {'DOLPHINSCHEDULER_PROJECT_CODE': 37, 'DOLPHINSCHEDULER_TOKEN': secrets.token_hex(32)}
        (job.ROOT / 'engine.json').write_text(json.dumps(engine))
        with patch.dict(os.environ, NODES, clear=True):
            job.initialize()
            job.bootstrap.main.assert_called_once_with()
            self.assertEqual(os.environ['DORIS_BE_IP'], NODES['DORIS_BE_IP'])
        worker = (job.ROOT / 'scheduler/worker.env').read_text()
        platform = (job.ROOT / 'platform/secrets.properties').read_text()
        self.assertTrue(saved['PLATFORM_INTERNAL_TOKEN'] in worker and saved['PLATFORM_INTERNAL_TOKEN'] in platform)
        self.assertTrue(saved['PLATFORM_ENCRYPTION_KEY'] in platform and saved['PLATFORM_ENCRYPTION_KEY'] not in worker)
        self.assertTrue(engine['DOLPHINSCHEDULER_TOKEN'] in platform and engine['DOLPHINSCHEDULER_TOKEN'] not in worker)
        for key in ('MYSQL_ROOT_PASSWORD', 'DORIS_ROOT_PASSWORD', 'DOLPHINSCHEDULER_ADMIN_PASSWORD'):
            self.assertFalse(saved[key] in platform or saved[key] in worker, key)

    def test_missing_keys_never_reinitialized_over_persistent_data(self):
        for store in ('mysql', 'doris/fe', 'doris/be'):
            with self.subTest(store=store):
                path = self.root / 'state' / store
                path.mkdir(parents=True)
                (path / 'existing').touch()
                with self.assertRaisesRegex(SystemExit, 'Restore'):
                    self.job.prepare()
                self.assertFalse(self.job.KEYS.exists())
                (path / 'existing').unlink()

    def test_single_container_metadata_and_address_changes_block_bootstrap(self):
        job = self.job
        job.prepare()
        for address in ('127.0.0.1', NODES['DORIS_FE_IP'], '172.29.81.12'):
            with self.subTest(address=address), patch.dict(os.environ, {'DORIS_BE_IP': address}):
                with self.assertRaises(SystemExit):
                    job.prepare()
                with self.assertRaises(SystemExit):
                    job.initialize()
        (job.ROOT / 'doris-nodes.json').unlink()
        old = job.STATE / 'doris/fe/bdb'
        old.mkdir(parents=True)
        with self.assertRaisesRegex(SystemExit, 'migrate'):
            job.prepare()
        job.bootstrap.main.assert_not_called()
        self.assertTrue(old.is_dir())

    @unittest.skipUnless(shutil.which('docker'), 'requires Docker Compose')
    def test_diagnostic_ports_are_opt_in_and_loopback_only(self):
        env_file = self.root / 'ports.env'
        env_file.touch()
        command = ['docker', 'compose', '--env-file', str(env_file), '-f', 'compose.yaml']
        ports = {
            'MYSQL_PORT': ('mysql', 13306, 3306),
            'DORIS_FE_MYSQL_PORT': ('doris-fe', 9030, 9030),
            'DORIS_FE_HTTP_PORT': ('doris-fe', 8030, 8030),
            'DORIS_BE_HTTP_PORT': ('doris-be', 8040, 8040),
            'DOLPHINSCHEDULER_PORT': ('dolphinscheduler', 12345, 12345),
        }
        env = {k: v for k, v in os.environ.items() if k not in ports}
        env['PLATFORM_BIND'] = '0.0.0.0'

        def render(*extra):
            output = subprocess.check_output([*command, *extra, 'config', '--format', 'json'], cwd=MINIMAL, env=env)
            return json.loads(output)['services']

        base = render()
        self.assertEqual({name for name, svc in base.items() if svc.get('ports')}, {'platform'})
        for offset in (0, 10000):
            if offset:
                env_file.write_text(''.join(f'{key}={host + offset}\n' for key, (_, host, _) in ports.items()))
            services = render('-f', 'compose.ports.yaml')
            mapped = [(name, p['host_ip'], int(p['published']), p['target'])
                      for name, svc in services.items() if name != 'platform' for p in svc.pop('ports', [])]
            self.assertCountEqual(mapped, [(name, '127.0.0.1', host + offset, target)
                                           for name, host, target in ports.values()])
            self.assertEqual(services, base)

    @unittest.skipUnless(shutil.which('docker'), 'requires Docker Compose')
    def test_rendered_compose_pins_nodes_and_limits_resources(self):
        command = ['docker', 'compose', 'config', '--format', 'json']
        config = json.loads(subprocess.check_output(command, cwd=MINIMAL,
                            env={**os.environ, 'DORIS_NET_PREFIX': '172.30.77'}))
        services = config['services']
        self.assertNotIn('doris', services)
        runner, = [v for v in services['dolphinscheduler']['volumes']
                   if v['target'] == '/opt/platform/bin/run_sql_task.py']
        self.assertEqual(runner['type'], 'bind')
        self.assertTrue(runner['source'].replace('\\', '/').endswith('/config/engine/generated/run_sql_task.py'))
        self.assertTrue(runner['read_only'])
        self.assertFalse(runner.get('bind', {}).get('create_host_path', False))
        for role, suffix in (('fe', '.10'), ('be', '.11')):
            service = services['doris-' + role]
            self.assertEqual(service['image'], 'apache/doris:all-in-one-4.1.3')
            self.assertEqual(service['command'], [role])
            self.assertFalse(service.get('ports'))
            address = service['networks']['default']['ipv4_address']
            self.assertEqual(address, '172.30.77' + suffix)
            for job in ('prepare', 'engine-init'):
                self.assertEqual(services[job]['environment']['DORIS_' + role.upper() + '_IP'], address)
            targets = {item['target'] for item in service['volumes']}
            self.assertEqual('/run/keys' in targets, role == 'fe')
            self.assertIn('/opt/apache-doris/' + role + '/log', targets)
        limits = {'mysql': (1, 3), 'doris-fe': (2, 3), 'doris-be': (4, 11),
                  'dolphinscheduler': (3, 6), 'platform': (2, 2)}
        for name, (cpu, memory) in limits.items():
            self.assertEqual(float(services[name]['cpus']), cpu)
            self.assertEqual(int(services[name]['mem_limit']), memory * 1024 ** 3)


if __name__ == '__main__':
    unittest.main()
