import subprocess
import unittest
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

    def test_github_failure_does_not_publish(self):
        with patch.object(publish_release, 'run_cmd', side_effect=subprocess.CalledProcessError(1, 'gh')):
            with self.assertRaises(subprocess.CalledProcessError):
                publish_release.verify_default_branch_head('HEAD', 'abc')
