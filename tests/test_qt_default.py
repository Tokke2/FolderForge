"""Default routing, explicit reserve, update diagnostics and privacy contracts."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import updater
from qt_diagnostics import save_startup_report


class QtDefaultTests(unittest.TestCase):
    def test_default_dispatch_is_before_tk_imports_and_reserve_is_explicit(self):
        source = Path('folder.pyw').read_text()
        self.assertLess(source.index('from gui_entry import main'), source.index('import tkinter'))
        self.assertIn("environ.get('FOLDERFORGE_GUI') != 'tk'", source)
        reserve = Path('Starta-FolderForge-Tk.py').read_text()
        self.assertIn("os.environ['FOLDERFORGE_GUI'] = 'tk'", reserve)
        self.assertNotIn('pip install', reserve)

    @unittest.skipIf(os.name == 'nt', 'POSIX unit branch; native Windows bootstrap covered separately')
    def test_entry_calls_qt_without_importing_or_starting_tk(self):
        import gui_entry
        run = Mock(return_value=0)
        with patch.dict('sys.modules', {'logg': SimpleNamespace(init_logging=Mock()),
                'qt_app': SimpleNamespace(run=run),
                'qt_diagnostics': SimpleNamespace(save_startup_report=Mock())}):
            self.assertEqual(gui_entry.main(), 0)
        run.assert_called_once()

    def test_local_startup_report_has_no_environment_or_project_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'data').mkdir()
            (root / 'data/settings.json').write_text('{"secret": "PRIVATE_PROJECT_NAME"}')
            with patch.dict(os.environ, SECRET_DIAG_TEST='PRIVATE_TOKEN'):
                report = save_startup_report(root, 'ready')
            text = json.dumps(report)
            self.assertNotIn('PRIVATE_TOKEN', text)
            self.assertNotIn('PRIVATE_PROJECT_NAME', text)
            self.assertEqual(report['gui'], 'Qt')
            self.assertEqual(json.loads((root / 'logs/startup-diagnostics.json').read_text())['phase'], 'ready')

    def test_shared_hotkeys_execute_in_the_real_module_namespace(self):
        from app_core import validate_hotkey_combo, hotkey_expression
        valid, keys, error = validate_hotkey_combo(['ctrl', 'alt', 'm'])
        self.assertTrue(valid, error)
        self.assertEqual(hotkey_expression(keys), '<ctrl>+<alt>+m')

    def test_manifest_diagnostics_name_only_real_modified_app_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in updater.FILES:
                (root / name).write_text('# app')
            manifest = updater.content_manifest(root)
            (root / 'settings.py').write_text('# changed')
            self.assertEqual(updater.manifest_differences(root, manifest), ['settings.py'])
            manifest['../outside'] = 'anything'
            self.assertEqual(updater.manifest_differences(root, manifest), ['otillåten manifestsökväg'])

    def test_default_runtime_has_real_update_acknowledgement_and_deferred_restart(self):
        source = Path('qt_preview.py').read_text()
        for token in ('apply_pending(ROOT)', 'confirm_startup(ROOT)', 'window.can_restart()',
                      'launch_update_trial(ROOT', 'restart_timer.start(2000)'):
            self.assertIn(token, source)

    def test_duplicate_loading_qt_does_not_clobber_live_primary_diagnostics(self):
        import instance_lock
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'logs').mkdir()
            diag = root / 'logs/startup-diagnostics.json'
            diag.write_text(json.dumps({'phase': 'ready', 'pid': os.getpid() + 50000, 'gui': 'Qt'}))
            with patch.object(instance_lock, '_pid_alive', return_value=True):
                save_startup_report(root, 'loading-qt')
            saved = json.loads(diag.read_text(encoding='utf-8'))
            self.assertEqual(saved['phase'], 'ready')
            self.assertEqual(saved['pid'], os.getpid() + 50000)
            with patch.object(instance_lock, '_pid_alive', return_value=False):
                save_startup_report(root, 'loading-qt')
            saved = json.loads(diag.read_text(encoding='utf-8'))
            self.assertEqual(saved['phase'], 'loading-qt')
            self.assertEqual(saved['pid'], os.getpid())

    def test_production_qt_host_recovers_hung_instances_and_uses_raster_tray_assets(self):
        source = Path('qt_preview.py').read_text(encoding='utf-8')
        for token in ("recover_unresponsive_instance(lock, ROOT / 'folder.pyw')",
                      "Icon/folderforge-tray.png", "Icon/projektmapp.ico",
                      "QSystemTrayIcon.DoubleClick", "FolderForge redo i systemfältet"):
            self.assertIn(token, source)

    def test_qt_project_dialog_has_ruta_damage_chips_and_settings_profiles_subtab(self):
        source = Path('qt_app.py').read_text(encoding='utf-8')
        for token in ('DAMAGE_TYPE_CHIPS', 'RUTA_CHOICES', 'toggle_damage_word',
                      "self.settings_subtabs.addTab(profiles_tab, 'Profiler')",
                      'folderforge-logo-inverse.svg', '_default_screen_geometry'):
            self.assertIn(token, source)
        import ast
        tree = ast.parse(source)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'toggle_damage_word')
        ns = {'RUTA_CHOICES': ('SIDORUTA', 'BAKRUTA')}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), 'damage', 'exec'), ns)
        toggle = ns['toggle_damage_word']
        self.assertEqual(toggle('ABC123', 'VINDRUTA'), 'ABC123 VINDRUTA')
        self.assertEqual(toggle('ABC123 vindruta', 'VINDRUTA'), 'ABC123')
        self.assertEqual(toggle('ABC123 SIDORUTA', 'BAKRUTA'), 'ABC123 BAKRUTA')
        self.assertEqual(toggle('ABC123 BAKRUTA', 'STENSKOTT'), 'ABC123 BAKRUTA STENSKOTT')

    def test_sortable_movable_columns_resolved_error_cleanup_and_agents_rules(self):
        qt_app_src = Path('qt_app.py').read_text(encoding='utf-8')
        qt_help_src = Path('qt_help.py').read_text(encoding='utf-8')
        agents_src = Path('AGENTS.md').read_text(encoding='utf-8')
        for src in (qt_app_src, qt_help_src):
            self.assertIn('setSortingEnabled(True)', src)
            self.assertIn('setSectionsMovable(True)', src)
        for token in ('def resolve(', 'def resolve_all(', 'archive_resolved_errors', 'resolve_error_issue'):
            self.assertIn(token, qt_help_src)
        self.assertIn('-WindowStyle Hidden', Path('Starta-FolderForge.vbs').read_text(encoding='utf-8'))
        for rule in ('Latest', 'REQ-K4', 'publish_release.py', 'ARCHIVE_RETENTION_DAYS = 7', '- hård regel'):
            self.assertIn(rule, agents_src)


class ProductNameTests(unittest.TestCase):
    def test_production_uses_product_name_without_gui_framework(self):
        source = Path('qt_app.py').read_text(encoding='utf-8')
        self.assertIn("self.setWindowTitle(f'FolderForge {APP_VERSION}')", source)
        self.assertIn("self.exit_action.setText('Avsluta FolderForge')", source)
        for old in ('Skapa standardprojekt – Qt', 'Avsluta FolderForge Qt',
                    'Uppdateringsstatus – Qt', 'FolderForge {APP_VERSION} · Qt'):
            self.assertNotIn(old, source)
        self.assertIn("tray.setToolTip('FolderForge' if production", Path('qt_preview.py').read_text(encoding='utf-8'))


class FamiliarDesignTests(unittest.TestCase):
    def test_layout_density_requires_room_in_both_dimensions_and_scales_with_text(self):
        import ast
        tree = ast.parse(Path('qt_app.py').read_text(encoding='utf-8'))
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'layout_density')
        ns = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'density', 'exec'), ns)
        density = ns['layout_density']
        self.assertEqual(density(1100, 850, '100%'), 'spacious')
        self.assertEqual(density(1099, 850, '100%'), 'compact')
        self.assertEqual(density(1100, 849, '100%'), 'compact')
        self.assertEqual(density(1100, 850, '150%'), 'compact')
        self.assertEqual(density(1650, 1275, '150%'), 'spacious')

    def test_production_reuses_legacy_design_palette_and_shell(self):
        source = Path('qt_app.py').read_text(encoding='utf-8')
        for shared in ('UI_BACKGROUND[index]', 'UI_SURFACE[index]', 'UI_BORDER[index]',
                       'UI_TEXT[index]', 'UI_MUTED[index]', 'UI_PRIMARY[index]'):
            self.assertIn(shared, source)
        for element in ('appHeader', 'appFooter', 'appLogo', 'projectCard', 'navigationTab',
                        'folderforge-logo.svg', 'Minimera till fältet'):
            self.assertIn(element, source)
