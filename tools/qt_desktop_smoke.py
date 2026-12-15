"""Real default startup/tray/duplicate/Qt update test in a disposable app copy."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback


def main():
    import psutil
    source = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(source))
    import updater
    root = Path(tempfile.mkdtemp(prefix='FolderForge-Qt-desktop-')).resolve()
    current_pid = None
    env = os.environ.copy()
    env.pop('QT_QPA_PLATFORM', None)
    os.environ.pop('QT_QPA_PLATFORM', None)  # Native trial must not inherit offscreen widget-test mode.
    env.pop('FOLDERFORGE_GUI', None)
    env['FOLDERFORGE_QT_SMOKE'] = '1'
    # Exercise the real 2-second fallback, not a filesystem notification.
    env['FOLDERFORGE_TEST_NO_LOCK_WATCHER'] = '1'
    env['PYTHONUTF8'] = '1'
    try:
        for name in updater.FILES | updater.OPTIONAL_FILES:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, root / name)
        shutil.copytree(source / 'Icon', root / 'Icon')
        (root / 'data').mkdir()
        (root / 'data/settings.json').write_text(json.dumps({'save_root': str(root / 'Projects')}))
        def read_status():
            try:
                return json.loads((root / 'data/qt-smoke-status.json').read_text())
            except (OSError, ValueError):
                return {}
        def wait(predicate, description, timeout=70):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                status = read_status()
                if status:
                    assert not status['tk_loaded'], 'Default app imported Tk'
                if predicate(status):
                    return status
                time.sleep(.1)
            errors = root / 'logs/folderforge-errors.log'
            raise AssertionError(description + '\n' + repr(read_status()) + '\n' +
                                 (errors.read_text(encoding='utf-8', errors='replace')[-10000:] if errors.exists() else 'No error log'))
        def command(action, number):
            path = root / 'data/qt-smoke-command.json'
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(dict(pid=read_status()['pid'], id=number, action=action)))
            # Windows briefly denies replacement while the GUI reads the command.
            # Retry only this idempotent test-IPC write, never production actions.
            for attempt in range(40):
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError:
                    if attempt == 39:
                        raise
                    time.sleep(.025)
        def launch():
            # Exercise the exact command stored by autostart in an isolated
            # configuration. This simulates execution, not an actual OS login.
            import os_startup
            from unittest.mock import patch
            if os.name == 'nt':
                import uuid
                name = 'FolderForgeSmoke_' + uuid.uuid4().hex
                launcher = updater.ensure_launcher(root, Path(sys.executable), root / 'Icon/projektmapp.ico')
                command_line = f'"{launcher}" "--tray"'
                try:
                    ok, stored = os_startup.write_autostart_entry(name, command_line)
                    assert ok and stored == command_line, f'Autostart registry write/readback failed: {stored!r}'
                    subprocess.Popen(stored, cwd=root, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                finally:
                    original_error = sys.exc_info()[0] is not None
                    removed = os_startup.delete_autostart_entry(name)
                    if not removed:
                        print('Temporary autostart registry entry could not be verified as removed', flush=True)
                        if not original_error:
                            raise AssertionError('Temporary autostart registry entry not removed')
            elif sys.platform == 'darwin':
                import plistlib
                with patch('os_startup.Path.home', return_value=root):
                    assert os_startup.configure_autostart(True, root, system='darwin')['ok']
                    path = root / 'Library/LaunchAgents/se.folderforge.autostart.plist'
                    args = plistlib.loads(path.read_bytes())['ProgramArguments']
                    subprocess.Popen(args, cwd=root, env=env)
                    assert os_startup.configure_autostart(False, root, system='darwin')['ok']
            else:
                import shlex
                with patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'xdg')):
                    assert os_startup.configure_autostart(True, root, system='linux')['ok']
                    path = root / 'xdg/autostart/FolderForge.desktop'
                    line = next(line for line in path.read_text(encoding='utf-8').splitlines() if line.startswith('Exec='))
                    subprocess.Popen(shlex.split(line[5:].replace('%%', '%')), cwd=root, env=env)
                    assert os_startup.configure_autostart(False, root, system='linux')['ok']
        launch()
        status = wait(lambda s: s.get('tray') and not s.get('visible'), 'Default hidden Qt startup failed')
        current_pid = status['pid']
        diag_path = root / 'logs/startup-diagnostics.json'
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                if json.loads(diag_path.read_text(encoding='utf-8')).get('phase') == 'ready':
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.1)
        from instance_lock import default_lock_dir
        from settings import APP_NAME
        lock_dir = default_lock_dir(APP_NAME)
        # A fresh challenge must succeed without watcher notifications. Test
        # repeatedly so a lucky timer phase cannot hide the 15-second regression.
        for _ in range(3):
            assert updater.probe_instance(lock_dir, current_pid, timeout=5), 'UI did not answer health probe without watcher'
        interpreter = Path(sys.executable)
        if os.name == 'nt':
            interpreter = interpreter.with_name('pythonw.exe')
        duplicate_env = dict(env, FOLDERFORGE_RUNTIME_READY='1', FOLDERFORGE_RUNTIME_POLICY='system-python')
        duplicate = subprocess.Popen([str(interpreter), str(root / 'Starta-FolderForge-Qt.py'), '--tray'], cwd=root,
                                     env=duplicate_env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            assert duplicate.wait(timeout=20) == 0, 'Duplicate did not exit cleanly'
        finally:
            if duplicate.poll() is None:
                duplicate.terminate()
                duplicate.wait(timeout=10)
        assert read_status()['pid'] == current_pid and not read_status()['visible'], 'Duplicate start changed window/instance'
        diag_after = json.loads(diag_path.read_text(encoding='utf-8'))
        assert diag_after.get('phase') == 'ready' and diag_after.get('pid') == current_pid, diag_after
        command('restore', 1)
        wait(lambda s: s.get('visible'), 'Restore failed')
        command('project-dialog', 2)
        wait(lambda s: s.get('dialog') and s.get('project_focused'), 'Project name did not get focus')
        command('close-project-dialog', 3)
        wait(lambda s: not s.get('dialog'), 'Dialog did not close')
        command('close-main', 4)
        wait(lambda s: not s.get('visible') and s.get('tray'), 'Close did not hide to tray')
        command('restore', 5)
        wait(lambda s: s.get('visible'), 'Second restore failed')
        command('minimize-main', 6)
        wait(lambda s: not s.get('visible') and s.get('tray'), 'Minimize did not hide to tray')
        # Stage a valid update while the real app is running. An open project
        # dialog must defer restart; closing it must trigger the entire path.
        command('restore', 7)
        wait(lambda s: s.get('visible'), 'Restore before update failed')
        command('project-dialog', 8)
        wait(lambda s: s.get('dialog'), 'Update guard dialog did not open')
        command('edit-project-name', 9)
        wait(lambda s: s.get('project_name') == 'Osparat test', 'Unsaved project text was not entered')
        pending = root / 'data/update-pending'
        pending.mkdir()
        for name in updater.FILES | updater.OPTIONAL_FILES:
            (pending / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, pending / name)
        shutil.copytree(root / 'Icon', pending / 'Icon')
        updater.write_state(root, dict(installed='v0.0.2', pending='v0.0.2', pending_hashes=updater.content_manifest(pending)))
        time.sleep(6)  # More than two restart timer intervals.
        assert (read_status().get('pid') == current_pid and read_status().get('dialog')
                and read_status().get('project_name') == 'Osparat test'), 'Update interrupted unsaved project input'
        command('close-project-dialog', 10)
        status = wait(lambda s: s.get('pid') != current_pid and s.get('tray') and not s.get('visible'),
                      'Automatic update restart did not return to the tray', timeout=110)
        current_pid = status['pid']
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if updater.read_state(root).get('startup_verified_at') and not (root / 'data/update-backup').exists():
                break
            time.sleep(.1)
        assert updater.read_state(root).get('startup_verified_at'), 'Qt did not acknowledge update'
        assert not (root / 'data/update-backup').exists(), 'Confirmed Qt update must remove backup'
        command('exit', 11)
        psutil.Process(current_pid).wait(timeout=15)
        print('Default Qt desktop OK: hidden startup, tray, duplicate, focus, close/minimize, exit, actual update acknowledgement')
    finally:
        if current_pid:
            try:
                proc = psutil.Process(current_pid)
                if proc.is_running(): proc.terminate(); proc.wait(timeout=10)
            except psutil.Error:
                pass
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('::error title=Default Qt desktop::' + traceback.format_exc().replace('%','%25').replace('\r','%0D').replace('\n','%0A'), flush=True)
        raise
