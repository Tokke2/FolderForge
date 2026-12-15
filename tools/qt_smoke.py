"""Real optional Qt widget smoke test in an isolated copy, with no Tk process."""
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt, QTimer, QPoint, QPointF
from PySide6.QtTest import QTest
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QScrollArea, QComboBox, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget


def main():
    source = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix='FolderForge-Qt-test-') as temp:
        root = Path(temp).resolve()
        for name in ('qt_preview.py', 'qt_app.py', 'workspace.py', 'app_core.py', 'instance_lock.py', 'settings.py', 'historik.py', 'qt_help.py', 'qt_diagnostics.py', 'updater.py', 'logg.py', 'qt_integrations.py'):
            shutil.copy2(source / name, root / name)
        (root / 'Icon').mkdir()
        shutil.copy2(source / 'Icon/projektmapp_icon_256.png', root / 'Icon/projektmapp_icon_256.png')
        shutil.copy2(source / 'Icon/swish-folderforge.png', root / 'Icon/swish-folderforge.png')
        shutil.copy2(source / 'Icon/folderforge-logo.png', root / 'Icon/folderforge-logo.png')
        for vector in (source / 'Icon').glob('*.svg'):
            shutil.copy2(vector, root / 'Icon' / vector.name)
        for icon in (source / 'Icon').glob('nav-*.png'):
            shutil.copy2(icon, root / 'Icon' / icon.name)
        def snapshot():
            return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in root.rglob('*') if p.is_file() and '__pycache__' not in p.parts}
        before = snapshot()
        sys.path.insert(0, str(root))
        from qt_preview import PreviewWindow, fit_to_screen
        app = QApplication([])
        window = PreviewWindow()
        assert not window.isVisible(), 'Preview must not show at construction/start'
        window.restore()
        QTest.qWait(100)
        assert window.isVisible()
        for width, height in ((420, 400), (900, 650)):
            fit_to_screen(window, width, height)
            QTest.qWait(20)
            assert window.screen().availableGeometry().contains(window.frameGeometry()), window.frameGeometry()
        window.open_project()
        dialog = window.dialog
        dialog.name.setText('Testprojekt')
        dialog.focus_name()
        QTest.qWait(100)
        assert app.focusWidget() is dialog.name, repr(app.focusWidget())
        assert dialog.name.selectedText() == 'Testprojekt'
        QTest.keyClick(dialog.name, Qt.Key_Tab)
        assert app.focusWidget() is dialog.location
        dialog.location.setText('Kista')
        dialog.year.setEditText('2026')
        assert dialog.preview.text() == 'Testprojekt Kista 2026'
        window.open_project()
        assert window.dialog is dialog, 'Do not duplicate a visible dialog'
        QTest.keyClick(dialog, Qt.Key_Escape)
        assert not dialog.isVisible()
        window.close()
        app.processEvents()
        assert snapshot() == before, 'Preview must not write production files'
        assert not (root / 'data').exists()
        print('Qt smoke OK: hidden startup, screen fit, dialog focus/selection, Tab, preview, Escape, no data writes')
        window.deleteLater()
        app.processEvents()
        from instance_lock import SingleInstanceLock
        from workspace import Workspace
        from qt_app import QtWindow
        from unittest.mock import patch
        import uuid
        from PySide6.QtWidgets import QMessageBox
        import historik
        lock = SingleInstanceLock('FolderForge-Qt-CI-' + uuid.uuid4().hex, root / 'test-lock')
        assert lock.acquire()
        try:
            ws = Workspace(lock, root)
            ws.config.save_root = str(root / 'Projects')
            ws.config.open_after_creation = False
            ws.raw['future_key'] = 'preserved'
            ws.save_settings()
            functional = QtWindow(ws)
            assert functional.findChild(QWidget, 'appLogo').renderer().isValid()
            assert functional.findChild(QWidget, 'appHeader')
            assert functional.findChild(QWidget, 'appFooter')
            assert not functional._update_summary_timer.isActive(), 'Hidden startup must not poll UI status'
            functional.show()
            app.processEvents()
            assert functional._update_summary_timer.isActive()
            functional.hide()
            app.processEvents()
            assert not functional._update_summary_timer.isActive()
            from qt_app import navigation_icon
            first_icon = navigation_icon('create', '-light.svg')
            assert navigation_icon('create', '-light.svg') is first_icon
            assert navigation_icon.cache_info().maxsize == 32

            if sys.platform == 'win32':
                import builtins
                from qt_integrations import HotkeyBridge, WindowsHotkey
                original_import = builtins.__import__
                def no_pynput(name, *args, **kwargs):
                    if name == 'pynput' or name.startswith('pynput.'):
                        raise AssertionError('Windows native hotkey must not import pynput')
                    return original_import(name, *args, **kwargs)
                bridge = HotkeyBridge(functional)
                with patch('builtins.__import__', side_effect=no_pynput):
                    bridge.register(['ctrl', 'alt', 'shift', 'f23'])
                    assert isinstance(bridge.listener, WindowsHotkey)
                    assert bridge.listener.active
                    bridge.stop()
            # Real wheel dispatch: focused controls stay unchanged; containing page scrolls.
            wheel_page = QScrollArea()
            wheel_page.setWidgetResizable(True)
            wheel_body = QWidget()
            wheel_layout = QVBoxLayout(wheel_body)
            combo = QComboBox()
            combo.addItems(['A', 'B', 'C'])
            combo.setCurrentIndex(1)
            line = QLineEdit('unchanged')
            multi = QPlainTextEdit('\n'.join(str(n) for n in range(100)))
            multi.setFixedHeight(80)
            for control in (combo, line, multi):
                wheel_layout.addWidget(control)
            wheel_layout.addSpacing(2000)
            wheel_page.setWidget(wheel_body)
            wheel_page.resize(400, 280)
            wheel_page.show()
            QTest.qWait(50)
            for control in (combo, line, multi.viewport()):
                wheel_page.verticalScrollBar().setValue(0)
                control.setFocus()
                before_text_scroll = multi.verticalScrollBar().value()
                event = QWheelEvent(QPointF(8, 8), QPointF(control.mapToGlobal(QPoint(8, 8))),
                    QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
                QApplication.sendEvent(control, event)
                assert combo.currentIndex() == 1
                assert line.text() == 'unchanged'
                assert multi.verticalScrollBar().value() == before_text_scroll
                assert wheel_page.verticalScrollBar().value() > 0, 'Wheel must scroll outer page'
            combo.setFocus()
            QTest.keyClick(combo, Qt.Key_Down)
            assert combo.currentIndex() == 2, 'Keyboard selection must remain available'
            wheel_page.close()
            wheel_page.deleteLater()
            # A legacy small saved window should open at usable full height,
            # but an intentional resize must survive later tray restores.
            area = functional.screen().availableGeometry()
            historik.atomic_write_json(root / 'data/qt-window-placement.json', {
                'x': area.x() + 20, 'y': area.y() + 20, 'width': 360, 'height': 300})
            functional.restore()
            QTest.qWait(50)
            assert functional.frameGeometry().height() >= area.height() - 80, (area, functional.frameGeometry())
            assert functional.width() >= min(area.width() - 30, 800), (area, functional.width())
            evidence_dir = os.environ.get('FOLDERFORGE_UI_EVIDENCE')
            if evidence_dir:
                previous_theme = ws.config.theme
                ws.config.theme = 'Dark'
                functional.apply_accessibility()
                QTest.qWait(100)
                Path(evidence_dir).mkdir(parents=True, exist_ok=True)
                assert functional.grab().save(str(Path(evidence_dir) / 'startsida-dark.png'))
                ws.config.theme = previous_theme
                functional.apply_accessibility()
                for index, filename in ((0, 'startsida-light.png'), (1, 'historik.png'),
                                        (2, 'mallar.png'), (4, 'installningar-profiler.png')):
                    functional.tabs.setCurrentIndex(index)
                    if index == 4:
                        functional.settings_subtabs.setCurrentIndex(1)
                    QTest.qWait(100)
                    assert functional.grab().save(str(Path(evidence_dir) / filename))
                functional.tabs.setCurrentIndex(0)
                functional.settings_subtabs.setCurrentIndex(0)
            functional.resize(min(650, functional.width()), min(480, functional.height()))
            manual_size = functional.size()
            functional.hide()
            functional.restore()
            QTest.qWait(50)
            assert functional.size() == manual_size, (manual_size, functional.size())
            assert functional.font().family(), 'Use a real system UI font'
            # SVG rasterises for each requested pixel density, not from a fixed small bitmap.
            vector_icon = functional.tabs.buttons[0].icon()
            for density in (1.0, 1.25, 1.5, 2.0):
                from PySide6.QtCore import QSize
                rendered = vector_icon.pixmap(QSize(24, 24), density)
                assert not rendered.isNull()
                assert rendered.width() >= round(24 * density), (density, rendered.size())

            assert not functional._global_update_button.icon().isNull()
            assert not functional.theme_toggle.icon().isNull()
            functional.resize(900, 700)
            QTest.qWait(50)
            functional.tabs.reflow(force=True)
            tab_widths = [b.fontMetrics().horizontalAdvance(b.text()) + b.iconSize().width() + 38
                          for b in functional.tabs.buttons]
            if sum(tab_widths) + 30 <= functional.tabs.width() - 20:
                assert functional.tabs.columns == 6, 'Tabs should use one row when all labels fit'
            previous_structure = functional.structure.toPlainText()
            functional.structure.setPlainText('Pågående osparat arbete')
            functional.structure.document().setModified(True)
            functional._on_screen_changed(functional.screen())
            assert functional.structure.toPlainText() == 'Pågående osparat arbete'
            assert functional.structure.document().isModified()
            for width, expected_mode in ((1100, 'wide'), (760, 'medium'), (500, 'narrow'), (360, 'tiny')):
                functional.resize(width, 700)
                QTest.qWait(50)
                functional._reflow_header(force=True)
                assert functional._header_wide == expected_mode, (width, functional.width(), functional._header_wide)
            functional.structure.setPlainText(previous_structure)
            functional.structure.document().setModified(False)
            # Reflow changes spacing only: keep all profile edits, selection and
            # history behavior intact through compact and spacious layouts.
            saved_name = functional.settings_profile_name.text()
            saved_root = functional.settings_profile_root.text()
            saved_tree = functional.settings_profile_structure.toPlainText()
            selected_profile = functional.home_profile.currentText()
            assert functional.default_template_label.buddy() is functional.home_profile
            assert functional.tabs.count() == 6
            functional.settings_profile_name.setText('Osparat profilnamn')
            functional.settings_profile_name.setModified(True)
            functional.settings_profile_root.setText('Osparad sparplats')
            functional.settings_profile_root.setModified(True)
            functional.settings_profile_structure.setPlainText('Osparad mappstruktur')
            functional.settings_profile_structure.document().setModified(True)
            for width, height, mode in ((900, 700, 'compact'), (1300, 900, 'spacious'), (900, 700, 'compact')):
                functional.resize(width, height)
                QTest.qWait(50)
                functional._update_layout_density(force=True)
                assert functional._layout_density == mode
                margin = functional._density_cards[0].layout().contentsMargins().left()
                assert margin == (18 if mode == 'spacious' else 14), margin
                assert functional.settings_profile_name.text() == 'Osparat profilnamn'
                assert functional.settings_profile_root.text() == 'Osparad sparplats'
                assert functional.settings_profile_structure.toPlainText() == 'Osparad mappstruktur'
                assert functional.settings_profile_structure.document().isModified()
                assert functional.home_profile.currentText() == selected_profile
                assert functional.history_table.isSortingEnabled()
                assert not functional.can_restart(), 'Unsaved profile must block restart during reflow'
            functional.settings_profile_name.setText(saved_name)
            functional.settings_profile_name.setModified(False)
            functional.settings_profile_root.setText(saved_root)
            functional.settings_profile_root.setModified(False)
            functional.settings_profile_structure.setPlainText(saved_tree)
            functional.settings_profile_structure.document().setModified(False)
            for width, columns in ((760, 1), (1100, 2), (500, 1)):
                functional.resize(width, 700)
                QTest.qWait(50)
                functional.reflow_home(force=True)
                assert functional._home_columns == columns, (width, functional._home_columns)
                assert functional._home_grid.count() == 2
            # Every two-card page switches between wide and stacked layouts.
            for width, expected in ((1100, 2), (760, 1), (1100, 2)):
                functional.resize(width, 700)
                QTest.qWait(50)
                functional.reflow_secondary_pages(force=True)
                assert functional._secondary_columns == expected
                for grid, left, right, _ in functional._responsive_grids:
                    assert grid.getItemPosition(grid.indexOf(left))[:2] == (0, 0)
                    assert grid.getItemPosition(grid.indexOf(right))[:2] == ((0, 1) if expected == 2 else (1, 0))
            ws.config.text_size = '150%'
            functional.apply_accessibility()
            functional.resize(1100, 700)
            QTest.qWait(50)
            functional.reflow_home(force=True)
            assert functional._home_columns == 1, 'Large text needs single-column reading width'
            assert functional.tabs.buttons[0].iconSize().width() == 33
            assert functional.history_table.verticalHeader().defaultSectionSize() >= functional.history_table.fontMetrics().height() + 16
            ws.config.text_size = '100%'
            functional.apply_accessibility()
            functional.restore()
            QTest.qWait(50)
            assert functional.screen().availableGeometry().contains(functional.frameGeometry()), (
                functional.screen().availableGeometry(), functional.frameGeometry())
            QTest.qWait(50)
            functional.open_project()
            dialog = functional.dialog
            assert set(dialog.damage_buttons) == {'STENSKOTT', 'VINDRUTA', 'SIDORUTA', 'BAKRUTA'}
            dialog.damage_actions.resize(220, 100)
            dialog.damage_actions.reflow(force=True)
            assert dialog.damage_actions.columns < 4, 'Damage choices must wrap in a narrow dialog'
            dialog.damage_actions.resize(1200, 100)
            dialog.damage_actions.reflow(force=True)
            assert dialog.damage_actions.columns == 4
            assert all(not b.text().startswith('…') for b in dialog.damage_buttons.values())
            dialog.name.setText('abc123')
            dialog.damage_buttons['SIDORUTA'].click()
            assert 'SIDORUTA' in dialog.name.text().upper()
            dialog.damage_buttons['BAKRUTA'].click()
            assert 'BAKRUTA' in dialog.name.text().upper()
            assert 'SIDORUTA' not in dialog.name.text().upper()
            dialog.name.setText('abc123 vindruta')
            assert dialog.damage_buttons['VINDRUTA'].isChecked()
            dialog.year.setEditText('2026')
            QTest.qWait(100)
            dialog.name.setFocus()
            assert app.focusWidget() is dialog.name
            with patch('qt_app.QMessageBox.question', return_value=QMessageBox.Yes):
                dialog.create()
            entries = ws.history.get_all()
            assert len(entries) == 1, entries
            project = Path(entries[0]['path'])
            assert project.parent == root / 'Projects'
            assert project.name == 'ABC123 VINDRUTA 2026', project
            assert (project / 'Bilder').is_dir()
            # Fälten ska tömmas efter lyckat skapande (behåller vald profil/template).
            assert dialog.name.text() == '', 'Project name must clear after creation'
            assert dialog.year.currentText() == '—', 'Year must reset after creation'
            assert not dialog.create_button.isEnabled(), 'Create disabled until next name entered'
            assert all(not b.isChecked() for b in dialog.damage_buttons.values()), 'Damage chips must clear after creation'
            assert len(historik.ProjectHistory(root / 'data/history.json').get_all()) == 1
            assert Workspace(lock, root).raw['future_key'] == 'preserved'
            assert Workspace(lock, root).config.last_template == dialog.template.currentText(), 'Remember even when user created with the initial default'
            assert functional.tabs.count() == 6
            assert [b.text() for b in functional.tabs.buttons] == [
                'Skapa', 'Historik', 'Mallar', 'Exportera', 'Inställningar', 'Snabbtangent']
            assert all(not b.icon().isNull() for b in functional.tabs.buttons)
            functional.tabs.setTabVisible(5, False)
            assert 5 in functional.tabs.hidden_tabs
            functional.tabs.setTabVisible(5, True)
            assert 5 not in functional.tabs.hidden_tabs
            assert functional.hotkey_recorder.accessibleName() == 'Spela in snabbtangent'
            functional.history_filter.setText('NO-SUCH-PROJECT')
            assert functional.history_list.count() == 0
            functional.history_filter.clear()
            assert functional.history_list.count() == 1
            functional.history_list.setCurrentRow(0)
            assert functional.history_list.currentItem().data(Qt.UserRole) == str(project)
            with patch('qt_app.QMessageBox.question', return_value=QMessageBox.No):
                functional.remove_history(True)
            assert len(ws.history.get_all()) == 1
            with patch('qt_app.QMessageBox.question', return_value=QMessageBox.Yes):
                functional.remove_history(False)
            assert not ws.history.get_all()
            assert project.is_dir(), 'History removal must never delete a project'
            ws.history.add(project)
            functional.refresh_history()
            ws.config.text_size = '150%'
            ws.config.high_contrast = True
            functional.apply_accessibility()
            assert '22px' in functional.styleSheet()
            ws.config.text_size = '100%'
            ws.config.high_contrast = False
            ws.config.theme = 'Light'
            functional.apply_accessibility()
            assert '#F3F6FA' in functional.styleSheet()
            ws.config.theme = functional.theme.currentText()
            ws.config.text_size = functional.text_size.currentText()
            ws.config.high_contrast = functional.high_contrast.isChecked()
            assert not functional.can_restart(), 'An open project dialog must defer restart'
            dialog.reject()
            assert functional.can_restart(), 'Clean UI must allow a ready update'
            functional.structure.insertPlainText('\n    unsaved/')
            assert not functional.can_restart(), 'Unsaved template must defer restart'
            functional.structure.document().setModified(False)
            assert functional.history_table.isSortingEnabled()
            assert functional.history_table.horizontalHeader().sectionsMovable()
            functional.history_table.horizontalHeader().moveSection(0, 2)
            functional.history_table.horizontalHeader().resizeSection(0, 240)
            functional._save_history_columns()
            import json
            history_columns = json.loads((root / 'data/qt-history-columns.json').read_text(encoding='utf-8'))
            assert history_columns['widths'][0] == 240
            functional.history_table.horizontalHeader().resizeSection(0, 140)
            functional._restore_history_columns()
            assert functional.history_table.horizontalHeader().sectionSize(0) == 240
            from qt_help import DiagnosticsDialog
            diagnostics = DiagnosticsDialog(functional)
            with patch.object(diagnostics, 'refresh') as refresh_diagnostics:
                diagnostics._refresh_if_visible('changed')
                refresh_diagnostics.assert_not_called()
                diagnostics.show()
                app.processEvents()
                refresh_diagnostics.reset_mock()
                diagnostics._refresh_if_visible('changed')
                refresh_diagnostics.assert_called_once()
                diagnostics.hide()
            assert diagnostics.table.isSortingEnabled()
            assert diagnostics.table.horizontalHeader().sectionsMovable()
            for actions in (diagnostics.issue_actions, diagnostics.log_actions):
                actions.resize(240, 200)
                actions.reflow(force=True)
                assert actions.columns < len(actions.controls), 'Actions should wrap on small screens'
                required = max(b.sizeHint().width() for b in actions.controls) * len(actions.controls)
                required += 6 * (len(actions.controls) - 1)
                actions.resize(max(1800, required + 30), 200)
                actions.reflow(force=True)
                assert actions.columns == len(actions.controls)
            assert callable(getattr(diagnostics, 'resolve_all', None))
            assert any('Kopiera dagens loggar och olösta fel' in b.text() for b in diagnostics.findChildren(QPushButton))
            clipboard = QApplication.clipboard()
            clipboard.setText('tidigare innehåll')
            with patch('qt_help.QMessageBox.question', return_value=QMessageBox.No):
                diagnostics.copy_logs()
            assert clipboard.text() == 'tidigare innehåll'
            logfiles = root / 'logs'
            logfiles.mkdir(exist_ok=True)
            from datetime import datetime
            stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            for filename, content in [('folderforge.log', 'apptext åäö'),
                                      ('folderforge-update.log', 'uppdateringstext'),
                                      ('folderforge-errors.log', 'feltext')]:
                (logfiles / filename).write_text(stamp + ' INFO ' + content + '\n', encoding='utf-8')
            with (logfiles / 'folderforge-errors.log').open('a', encoding='utf-8') as stream:
                stream.write('2001-01-01 00:00:00 ERROR gammalt olöst fel\nspårning\n')
            with (logfiles / 'folderforge.log').open('a', encoding='utf-8') as stream:
                stream.write('2001-01-01 00:00:00 INFO gammal logg\n')
            with patch('qt_help.QMessageBox.question', return_value=QMessageBox.Yes), \
                 patch('qt_help.QMessageBox.information'):
                diagnostics.copy_logs()
            copied = clipboard.text()
            assert all(text in copied.replace('\r\n', '\n') for text in ('apptext åäö', 'uppdateringstext', 'feltext', 'gammalt olöst fel\nspårning'))
            assert 'gammal logg' not in copied
            assert all(name in copied for name in ('folderforge.log', 'folderforge-update.log', 'folderforge-errors.log'))
            clipboard.setText('behåll vid fel')
            with patch('qt_help.QMessageBox.question', return_value=QMessageBox.Yes), \
                 patch('qt_help.QMessageBox.warning') as warning, \
                 patch('logg.collect_today_logs', side_effect=OSError('kan inte läsa')):
                diagnostics.copy_logs()
            warning.assert_called_once()
            assert clipboard.text() == 'behåll vid fel'
            diagnostics.system_check()
            assert 'qt_version' in diagnostics.details.toPlainText()
            diagnostics.reject()
            donation_errors = []
            def inspect_donation():
                donation = app.activeModalWidget()
                try:
                    assert isinstance(donation, QDialog)
                    assert donation.windowTitle() == 'Donationer – Stöd FolderForge'
                    qr = donation.findChild(QLabel, 'swishQr')
                    assert qr and not qr.pixmap().isNull(), 'Offline Swish QR not rendered'
                    assert donation.findChild(QScrollArea), 'Small screens need scrolling without clipping'
                    controls = donation.findChildren(QPushButton)
                    assert any('PayPal' in c.text() for c in controls)
                    assert any('Ko-fi' in c.text() for c in controls)
                except Exception as exc:
                    donation_errors.append(str(exc))
                finally:
                    if donation:
                        donation.reject()
            from unittest.mock import patch
            with patch('qt_app.webbrowser.open') as opened:
                QTimer.singleShot(100, inspect_donation)
                functional.donations()
                opened.assert_not_called()
            assert not donation_errors, donation_errors
            update_errors = []
            def inspect_update():
                dialog = app.activeModalWidget()
                try:
                    assert dialog and dialog.windowTitle() == 'Uppdateringsstatus'
                    install = dialog.findChild(QPushButton, 'installUpdate')
                    assert install and not install.isEnabled(), 'No candidate must mean disabled installation'
                except Exception as exc:
                    update_errors.append(str(exc))
                finally:
                    if dialog:
                        dialog.reject()
            with patch('qt_app.threading.Thread'), patch('updater.pending_ready_for_restart', return_value=False):
                QTimer.singleShot(100, inspect_update)
                functional.check_updates()
            assert not update_errors, update_errors
            # Save a profile through the real editor, then create in its own destination.
            functional.tabs.setCurrentIndex(2)
            functional.template_name.setText('CI Profil')
            functional.structure.setPlainText('Bilder/\nUnderlag/\n')
            profile_root = root / 'Profile Projects'
            functional.profile_root_edit.setText(str(profile_root))
            save_profile = next(b for b in functional.findChildren(QPushButton)
                                if b.text() == 'Spara profil (mall + sparplats)')
            save_profile.click()
            assert ws.profile_root('CI Profil') == profile_root
            assert functional.templates.currentText() == 'CI Profil'
            functional.open_project()
            profile_dialog = functional.dialog
            profile_dialog.template.setCurrentText('CI Profil')
            profile_dialog.name.setText('DEF456')
            profile_dialog.year.setEditText('2026')
            summary = profile_dialog.preview.text()
            assert 'Profil: CI Profil' in summary
            assert 'Sparplats: ' + str(profile_root) in summary
            assert 'Projektnamn: DEF456 2026' in summary
            assert str(profile_root / 'DEF456 2026') in summary
            assert 'Profilens struktur' in summary
            profile_dialog.resize(400, 500)
            QTest.qWait(50)
            assert profile_dialog.name.text() == 'DEF456'
            assert profile_dialog.create_button.isVisible()
            assert profile_dialog.create_button.isEnabled()
            assert profile_dialog.summary_scroll.maximumHeight() == 110
            profile_dialog.custom.setPlainText('Tillfällig/\n')
            assert 'Tillfällig egen struktur' in profile_dialog.preview.text()
            profile_dialog.custom.clear()
            with patch('qt_app.QMessageBox.question', return_value=QMessageBox.No) as confirm:
                profile_dialog.create()
            confirm_text = confirm.call_args.args[2]
            assert 'Profil: CI Profil' in confirm_text and 'Projektnamn: DEF456 2026' in confirm_text
            assert str(profile_root / 'DEF456 2026') in confirm_text
            assert not (profile_root / 'DEF456 2026').exists()
            assert profile_dialog.name.text() == 'DEF456'
            with patch('qt_app.QMessageBox.question', return_value=QMessageBox.Yes), \
                 patch('qt_app.QMessageBox.warning') as warning, \
                 patch.object(ws, 'create_project', side_effect=OSError('lagring otillgänglig')), \
                 patch('qt_app.logging.getLogger'):
                profile_dialog.create()
            assert 'delvis skapad projektmapp' in warning.call_args.args[2]
            assert profile_dialog.name.text() == 'DEF456'
            profile_dialog.name.clear()
            assert 'Profil: CI Profil' in profile_dialog.preview.text()
            assert str(profile_root) in profile_dialog.preview.text()
            assert not profile_dialog.create_button.isEnabled()
            profile_dialog.name.setText('DEF456')
            with patch('qt_app.QMessageBox.question', return_value=QMessageBox.Yes):
                profile_dialog.create()
            assert (profile_root / 'DEF456 2026/Bilder').is_dir()
            assert (profile_root / 'DEF456 2026/Underlag').is_dir()
            assert not (root / 'Projects/DEF456 2026').exists()
            profile_dialog.reject()
            assert functional.home_profile.currentText() == 'CI Profil'
            assert str(profile_root) in functional.save_root_label.text()
            assert Workspace(lock, root).selected_profile() == 'CI Profil'
            assert ws.config.default_template == 'Skaderapport', 'Recent choice must not overwrite default'
            functional.home_profile.setCurrentText('Skaderapport')
            assert Workspace(lock, root).selected_profile() == 'Skaderapport'
            functional.home_profile.setCurrentText('CI Profil')
            functional.open_project()
            assert functional.dialog.template.currentText() == 'CI Profil'
            # Verify Settings -> Profiler sub-tab and Maxhöjd screen fit.
            functional.tabs.setCurrentIndex(4)
            assert functional.settings_subtabs.count() == 2
            assert functional.settings_subtabs.tabText(1) == 'Profiler'
            functional.settings_subtabs.setCurrentIndex(1)
            functional.settings_profile_name.setText('Inställningsprofil')
            functional.settings_profile_root.setText(str(root / 'Settings Profile Projects'))
            functional.settings_profile_structure.setPlainText('Foto/\nKvitton/\n.gitignore\n')
            functional.save_settings_profile()
            assert ws.profile_root('Inställningsprofil') == root / 'Settings Profile Projects'
            assert '2 mappar, 1 filer' in functional.settings_profile_summary.text()

            # Overwrite existing custom profile AND built-in profile cleanly.
            overwritten_root = root / 'Overwritten Profile Projects'
            functional.settings_profile_name.setText('Inställningsprofil')
            functional.settings_profile_root.setText(str(overwritten_root))
            functional.settings_profile_structure.setPlainText('Bilder/\nUnderlag/\nDokument/\n.gitignore\n')
            functional.save_settings_profile()
            assert ws.profile_root('Inställningsprofil') == overwritten_root
            assert 'Dokument/' in ws.templates.list_templates()['Inställningsprofil']

            # Create project containing .gitignore via ProjectDialog (regression for FGZ029 screenshot).
            functional.dialog.template.setCurrentText('Inställningsprofil')
            functional.dialog.name.setText('FGZ029 VINDRUTA')
            functional.dialog.location.setCurrentText('LAXÅ')
            functional.dialog.year.setEditText('2021')
            functional.dialog.vehicle.setCurrentIndex(1)
            functional.dialog.custom.setPlainText('Bilder/\nUnderlag/\nDokument/\n.gitignore\n')
            project_name, _ = functional.dialog.prepare()
            before_fields = (functional.dialog.name.text(), functional.dialog.vehicle.currentText(),
                functional.dialog.location.currentText(), functional.dialog.year.currentText(),
                functional.dialog.template.currentText(), functional.dialog.custom.toPlainText())
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
                functional.dialog.create()
            assert not (overwritten_root / project_name).exists()
            assert before_fields == (functional.dialog.name.text(), functional.dialog.vehicle.currentText(),
                functional.dialog.location.currentText(), functional.dialog.year.currentText(),
                functional.dialog.template.currentText(), functional.dialog.custom.toPlainText())
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes), \
                 patch.object(QMessageBox, 'warning'), \
                 patch.object(ws, 'create_project', side_effect=OSError('test failure')):
                functional.dialog.create()
            assert before_fields == (functional.dialog.name.text(), functional.dialog.vehicle.currentText(),
                functional.dialog.location.currentText(), functional.dialog.year.currentText(),
                functional.dialog.template.currentText(), functional.dialog.custom.toPlainText())
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
                functional.dialog.create()
            assert (overwritten_root / project_name / '.gitignore').is_file()
            assert functional.dialog.name.text() == ''
            assert functional.dialog.custom.toPlainText() == ''
            assert functional.dialog.vehicle.currentText() == '—'
            assert functional.dialog.location.currentText() == '—'
            assert functional.dialog.year.currentText() == '—'
            assert functional.dialog.template.currentText() == 'Inställningsprofil'
            assert all(not b.isChecked() for b in functional.dialog.damage_buttons.values())
            assert not functional.dialog.create_button.isEnabled()
            functional.dialog.name.setText('NEXT')
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
                functional.dialog.create()
            assert (overwritten_root / 'NEXT' / '.gitignore').is_file()
            assert functional.dialog.name.text() == ''

            # Overwrite built-in profile and delete both custom and built-in profiles cleanly.
            builtin_custom_root = root / 'Custom Webb Root'
            functional.settings_profile_picker.setCurrentText('Webb Projekt')
            functional.settings_profile_root.setText(str(builtin_custom_root))
            functional.settings_profile_structure.setPlainText('public/\nREADME.md\n')
            functional.save_settings_profile()
            assert ws.profile_root('Webb Projekt') == builtin_custom_root

            with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
                functional.settings_profile_picker.setCurrentText('Inställningsprofil')
                functional.delete_settings_profile()
                assert 'Inställningsprofil' not in ws.templates.list_templates()
                functional.settings_profile_picker.setCurrentText('Webb Projekt')
                functional.delete_settings_profile()
                assert 'Webb Projekt' not in ws.templates.list_templates()
            functional._restore_builtin_profiles()
            assert 'Webb Projekt' in ws.templates.list_templates()

            functional.fit_window_to_screen()
            QTest.qWait(50)
            assert functional.screen().availableGeometry().contains(functional.frameGeometry())
            functional.dialog.reject()
            functional.default_profile.setCurrentText('Python Projekt')
            assert not functional.can_restart(), 'Unsaved default-profile change must defer updates'
            functional.default_profile.setCurrentText(ws.config.default_template)
            primary = functional.findChildren(QPushButton, 'primaryAction')
            assert len(primary) == 1 and primary[0].text() == 'Skapa projekt'
            for state in ('Söker senaste stabila release…', 'Hämtar uppdatering…',
                          'Uppdatering hämtad – väntar på omstart'):
                report = {'Status': state, 'Senaste kontrollförsök': 'Nu',
                          'Hämtning': '1 KiB', 'Senaste fel': 'Inget'}
                with patch('updater.get_update_status', return_value=report):
                    functional.refresh_update_summary()
                assert state in functional.update_summary.text()

            functional.close()
            functional.deleteLater()
            print('Qt functional smoke OK: shared lock, real isolated project, persistent history/settings, templates, five pages')
        finally:
            lock.release()
        app.processEvents()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        import traceback
        detail = traceback.format_exc()
        print('::error title=Qt integration::' + detail.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A'), flush=True)
        raise
