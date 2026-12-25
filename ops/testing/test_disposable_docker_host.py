from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TESTING = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTING))
import disposable_docker_host as host  # noqa: E402


class DisposableDockerHostTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def write(self, name, text=''):
        path = self.home/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def installation(self):
        self.write('cedar-docker-build/bin/cedar-images-base.sh', 'export IMAGE_VERSION=1.2.3-SNAPSHOT\n')
        self.write('cedar-docker-deploy/cedar-microservices/docker-compose.yml', 'services:\n  server-user:\n    image: a\n  server-worker:\n')

    def test_copies_a_checkout_as_it_stands(self):
        for name in ('kept', 'removed', 'ignored', '.gitignore'):
            self.write(name, 'ignored\n')
        run = lambda *arguments: subprocess.run(['git', *arguments], cwd=self.home, check=True)
        run('init', '--quiet')
        run('add', 'kept', 'removed', '.gitignore')
        self.write('new')
        (self.home/'removed').unlink()
        self.assertEqual(sorted(host.checkout_files(self.home)), ['.gitignore', 'kept', 'new'])

    def test_finds_the_jar_of_every_server_and_of_the_admin_tool(self):
        self.installation()
        self.assertEqual(host.built_jars(self.home), {
            'cedar-user-server': 'cedar-user-server-application/target/cedar-user-server-application-1.2.3-SNAPSHOT.jar',
            'cedar-worker-server': 'cedar-worker-server-application/target/cedar-worker-server-application-1.2.3-SNAPSHOT.jar',
            'cedar-admin-tool': 'target/cedar-admin-tool-1.2.3-SNAPSHOT.jar'})

    def test_copies_nothing_when_a_jar_is_missing_or_stale(self):
        self.installation()
        with mock.patch.object(host, 'inside') as inside, mock.patch.object(host, 'send') as send:
            with self.assertRaisesRegex(SystemExit, 'cedarcli build java first(.|\\n)*cedar-user-server has no jar'):
                host.sync_local(self.home)
            with mock.patch.object(host, 'stale_jars', return_value=['cedar-user-server was built from another commit']), \
                    self.assertRaisesRegex(SystemExit, 'another commit'):
                host.sync_local(self.home)
        inside.assert_not_called()
        send.assert_not_called()

    def test_refuses_local_images_for_other_rehearsals_and_on_a_kept_stack(self):
        for arguments in (['--local', 'faults'], ['--local', '--keep', 'search']):
            with self.subTest(arguments=arguments), mock.patch.object(sys, 'argv', ['host', 'rehearse', '--output', '/none', *arguments]), \
                    mock.patch.object(host, 'up') as up, mock.patch('sys.stderr'):
                self.assertRaises(SystemExit, host.main)
                up.assert_not_called()


if __name__ == '__main__':
    unittest.main()
