import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from tools import publish_release


class PublishBranchTests(unittest.TestCase):
    def check(self, branch, sha, default='arena/work', remote='abc'):
        responses = [subprocess.CompletedProcess([], 0, default + '\n', ''),
                     subprocess.CompletedProcess([], 0, remote + '\n', '')]
        with patch.object(publish_release, 'run_cmd', side_effect=responses):
            publish_release.verify_default_branch_head(branch, sha)

    def test_default_head_and_detached_ci_are_allowed(self):
        self.check('arena/work', 'abc')
        self.check('HEAD', 'abc')

    def test_outdated_or_other_branch_refused(self):
        with self.assertRaises(SystemExit):
            self.check('arena/work', 'old')
        with self.assertRaises(SystemExit):
            self.check('arena/other', 'abc')
        with self.assertRaises(SystemExit):
            self.check('main', 'abc', default='main')

    def test_complete_bundle_contains_only_committed_files(self):
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
        with tempfile.TemporaryDirectory() as folder:
            archive, checksum = publish_release.build_release_bundle('v0.0.12', sha, Path(folder))
            tracked = set(subprocess.check_output(['git', 'ls-tree', '-r', '--name-only', sha], text=True).splitlines())
            with zipfile.ZipFile(archive) as bundle:
                self.assertEqual({name for name in bundle.namelist() if not name.endswith('/')}, tracked)
                self.assertIsNone(bundle.testzip())
            self.assertEqual(checksum.read_text(), hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')

    def test_github_failure_does_not_publish(self):
        with patch.object(publish_release, 'run_cmd', side_effect=subprocess.CalledProcessError(1, 'gh')):
            with self.assertRaises(subprocess.CalledProcessError):
                publish_release.verify_default_branch_head('HEAD', 'abc')
