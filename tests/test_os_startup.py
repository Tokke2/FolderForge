import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
from os_startup import configure_autostart


class StartupTests(unittest.TestCase):
    def test_linux_explicit_enable_disable_and_quoted_app_path(self):
        with tempfile.TemporaryDirectory() as temp:
            base = (Path(temp) / 'App with spaces').resolve()
            base.mkdir()
            (base / 'Starta-FolderForge.sh').touch()
            with patch.dict(os.environ, XDG_CONFIG_HOME=temp):
                result = configure_autostart(True, base, system='linux')
                path = Path(temp) / 'autostart/FolderForge.desktop'
                self.assertTrue(result['ok'])
                text = path.read_text()
                self.assertIn('Terminal=false', text)
                self.assertIn('Exec=/bin/sh "' + str(base).replace('\\', '\\\\'), text)
                self.assertTrue(configure_autostart(False, base, system='linux')['ok'])
                self.assertFalse(path.exists())

    def test_macos_explicit_user_login_agent(self):
        with tempfile.TemporaryDirectory() as temp, patch('os_startup.Path.home', return_value=Path(temp)):
            base = (Path(temp) / 'FolderForge').resolve()
            base.mkdir()
            (base / 'Starta-FolderForge.sh').touch()
            self.assertTrue(configure_autostart(True, base, system='darwin')['ok'])
            path = Path(temp) / 'Library/LaunchAgents/se.folderforge.autostart.plist'
            data = plistlib.loads(path.read_bytes())
            self.assertEqual(data['ProgramArguments'], ['/bin/sh', str(base / 'Starta-FolderForge.sh')])
            self.assertTrue(data['RunAtLoad'])
            self.assertTrue(configure_autostart(False, base, system='darwin')['ok'])
            self.assertFalse(path.exists())

    def test_unsupported_os_does_not_write(self):
        with self.assertRaises(ValueError):
            configure_autostart(True, system='unsupported')

    def test_windows_disable_reports_registry_failure(self):
        from os_startup import disable_autostart_all_methods
        with tempfile.TemporaryDirectory() as temp:
            with patch('os_startup.unregister_task_scheduler', return_value=(True, 'absent')):
                result = disable_autostart_all_methods('FolderForge', reg_deleter=lambda _: False,
                                                       startup_dir=Path(temp))
        self.assertFalse(result['ok'])
        self.assertFalse(result['methods']['registry']['ok'])
        self.assertTrue(result['methods']['startup_folder']['ok'])

    def test_missing_startup_folder_is_not_reported_as_deleted(self):
        from os_startup import delete_startup_shortcut
        with patch('os_startup.get_startup_folder', return_value=None):
            self.assertFalse(delete_startup_shortcut('FolderForge'))

    def test_missing_launcher_leaves_existing_entry_untouched(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, XDG_CONFIG_HOME=temp):
            target = Path(temp) / 'autostart/FolderForge.desktop'
            target.parent.mkdir()
            target.write_text('existing', encoding='utf-8')
            with self.assertRaises(FileNotFoundError):
                configure_autostart(True, Path(temp) / 'missing', system='linux')
            self.assertEqual(target.read_text(encoding='utf-8'), 'existing')

    def test_write_is_read_back_and_directory_synced(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, XDG_CONFIG_HOME=temp):
            base = Path(temp) / 'app'
            base.mkdir()
            (base / 'Starta-FolderForge.sh').touch()
            with patch('historik._fsync_dir') as sync:
                configure_autostart(True, base, system='linux')
                target = Path(temp) / 'autostart/FolderForge.desktop'
                sync.assert_called_once_with(target)

    def test_registry_backend_creates_missing_user_run_key(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import MagicMock, Mock
        import os_startup
        key = MagicMock()
        api = SimpleNamespace(HKEY_CURRENT_USER='user', KEY_SET_VALUE=2, KEY_READ=1, REG_SZ=1,
                              CreateKeyEx=Mock(return_value=key), SetValueEx=Mock(),
                              QueryValueEx=Mock(return_value=('command', 1)))
        with patch.dict(sys.modules, {'winreg': api}):
            self.assertTrue(os_startup._WinregBackend().write('run-key', 'FolderForge', 'command'))
        api.CreateKeyEx.assert_called_once_with('user', 'run-key', 0, 3)
        api.SetValueEx.assert_called_once()

    def test_missing_registry_key_counts_as_already_disabled(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import Mock
        import os_startup
        api = SimpleNamespace(HKEY_CURRENT_USER='user', KEY_SET_VALUE=2,
                              OpenKey=Mock(side_effect=FileNotFoundError()))
        with patch.dict(sys.modules, {'winreg': api}):
            self.assertTrue(os_startup._WinregBackend().delete('run-key', 'FolderForge'))
