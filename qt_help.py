"""Qt troubleshooting UI with sortable/movable error columns and resolved-error cleanup."""
import json
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QFontDatabase, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QScrollArea, QVBoxLayout, QWidget,
)

from qt_preview import ResponsiveActions, fit_to_screen


class _NumericTableItem(QTableWidgetItem):
    def __init__(self, value: int):
        super().__init__(str(value))
        self._num = int(value)

    def __lt__(self, other):
        if isinstance(other, _NumericTableItem):
            return self._num < other._num
        return super().__lt__(other)


class DiagnosticsDialog(QDialog):
    COLUMNS = ('Nivå', 'Antal', 'Senaste', 'Modul', 'Felmeddelande')

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('FolderForge – felsökning och fellista')
        self.digest = None
        self.issues = []
        self.visible = []
        self.current_id = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(8)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        notice = QLabel(
            'Komplett applogg (logs/folderforge.log), uppdateringslogg (logs/folderforge-update.log) '
            'och aktiv fellogg (logs/folderforge-errors.log).\n'
            'Äldre dagars app- och uppdateringsloggar arkiveras och rensas efter 7 dagar.\n'
            'När ett fel har åtgärdats kan du rensa bort valt fel eller alla åtgärdade fel ur felloggen.\n'
            'Tips: Klicka på kolumnrubrikerna för att sortera eller dra rubrikerna för att flytta kolumner.'
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)

        filters = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText('Sök i fel, modul eller traceback…')
        self.level = QComboBox()
        self.level.addItems(['Alla nivåer', 'WARNING', 'ERROR', 'CRITICAL'])
        filters.addWidget(self.query, 1)
        filters.addWidget(self.level)
        layout.addLayout(filters)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(list(self.COLUMNS))
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(150)
        self.table.setAccessibleName('Aktiva fel')
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(max(32, self.table.fontMetrics().height() + 16))
        hdr = self.table.horizontalHeader()
        hdr.setSectionsMovable(True)
        hdr.setSectionsClickable(True)
        hdr.setStretchLastSection(True)
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        for col, width in enumerate((100, 75, 160, 160, 300)):
            hdr.resizeSection(col, width)
        self.table.setSortingEnabled(True)
        self._restore_columns()
        hdr.sectionMoved.connect(lambda *_: self._save_columns())
        hdr.sortIndicatorChanged.connect(lambda *_: self._save_columns())
        self._width_timer = QTimer(self)
        self._width_timer.setSingleShot(True)
        self._width_timer.timeout.connect(self._save_columns)
        hdr.sectionResized.connect(lambda logical, *_: self._width_timer.start(500)
            if hdr.visualIndex(logical) != hdr.count() - 1 else None)
        layout.addWidget(self.table, 1)

        # Synkad QListWidget för bakåtkompatibilitet vid skriptad åtkomst
        self.list = QListWidget()
        self.list.setVisible(False)
        layout.addWidget(self.list)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(110)
        self.details.setAccessibleName('Detaljer för markerat fel')
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setStyleStrategy(QFont.PreferAntialias | QFont.PreferQuality)
        self.details.setFont(mono)
        layout.addWidget(self.details, 1)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.table.itemSelectionChanged.connect(self._on_table_selection)
        self.list.currentRowChanged.connect(self.select)
        self.query.textChanged.connect(self.filter)
        self.level.currentTextChanged.connect(self.filter)

        action_row_1 = ResponsiveActions()
        for title, callback in [
            ('Uppdatera', self.refresh),
            ('Markera valt fel åtgärdat…', self.resolve),
            ('Rensa alla åtgärdade fel…', self.resolve_all),
        ]:
            btn = QPushButton(title)
            btn.clicked.connect(callback)
            action_row_1.addButton(btn)
        layout.addWidget(action_row_1)
        self.issue_actions = action_row_1

        action_row_2 = ResponsiveActions()
        for title, callback in [
            ('Kopiera dagens loggar och olösta fel…', self.copy_logs),
            ('Öppna fellogg', self._open_error_log),
            ('Öppna applogg', self._open_app_log),
            ('Start-/systemkontroll', self.system_check),
            ('Exportera ZIP…', self.export),
        ]:
            btn = QPushButton(title)
            btn.clicked.connect(callback)
            action_row_2.addButton(btn)
        layout.addWidget(action_row_2)
        self.log_actions = action_row_2

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.CoarseTimer)
        self.timer.timeout.connect(self.refresh)
        self._log_watcher = None
        try:
            log_dir = self._base_dir() / 'logs'
            log_dir.mkdir(parents=True, exist_ok=True)
            err_file = log_dir / 'folderforge-errors.log'
            err_file.touch(exist_ok=True)
            self._log_watcher = QFileSystemWatcher([str(log_dir), str(err_file)], self)
            self._log_watcher.fileChanged.connect(self._refresh_if_visible)
            self._log_watcher.directoryChanged.connect(self._refresh_if_visible)
        except Exception:
            self._log_watcher = None
        self.timer.start(10000 if self._log_watcher is not None else 3000)
        self.refresh()
        screen = self.screen() or QApplication.primaryScreen()
        max_h = screen.availableGeometry().height() - 24 if screen else 780
        fit_to_screen(self, 960, max(620, max_h))

    def _columns_state_file(self) -> Path:
        return self._base_dir() / 'data/qt-diagnostics-columns.json'

    def _restore_columns(self):
        try:
            data = json.loads(self._columns_state_file().read_text(encoding='utf-8'))
            hdr = self.table.horizontalHeader()
            order = data.get('visual_order')
            if isinstance(order, list) and len(order) == len(self.COLUMNS) and sorted(order) == list(range(len(self.COLUMNS))):
                for target_visual, logical in enumerate(order):
                    current_visual = hdr.visualIndex(logical)
                    if current_visual != target_visual:
                        hdr.moveSection(current_visual, target_visual)
            widths = data.get('widths')
            if (isinstance(widths, list) and len(widths) == hdr.count()
                    and all(isinstance(w, int) and not isinstance(w, bool) and 40 <= w <= 4096 for w in widths)):
                for logical, width in enumerate(widths):
                    hdr.resizeSection(logical, width)
            sec = data.get('sort_section')
            asc = data.get('sort_ascending', True)
            if isinstance(sec, int) and 0 <= sec < len(self.COLUMNS):
                hdr.setSortIndicator(sec, Qt.AscendingOrder if asc else Qt.DescendingOrder)
        except Exception:
            pass

    def _save_columns(self):
        try:
            from historik import atomic_write_json
            hdr = self.table.horizontalHeader()
            order = [hdr.logicalIndex(v) for v in range(len(self.COLUMNS))]
            atomic_write_json(self._columns_state_file(), {
                'visual_order': order,
                'widths': [hdr.sectionSize(i) for i in range(hdr.count())],
                'sort_section': hdr.sortIndicatorSection(),
                'sort_ascending': hdr.sortIndicatorOrder() == Qt.AscendingOrder,
            }, backup=False)
        except Exception:
            pass

    def showEvent(self, event):
        super().showEvent(event)
        if not self.timer.isActive():
            self.timer.start(10000 if self._log_watcher is not None else 3000)
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _base_dir(self) -> Path:
        parent = self.parentWidget()
        if parent is not None and hasattr(parent, 'workspace'):
            return Path(parent.workspace.base)
        from settings import BASE_DIR
        return Path(BASE_DIR)

    def copy_logs(self):
        from logg import collect_today_logs
        if QMessageBox.question(
            self, 'Kopiera dagens loggar och olösta fel?',
            'Dagens loggposter kopieras tillsammans med samtliga kvarvarande olösta fel, även äldre och odaterade fel. Dagens arkiverade och åtgärdade fel ingår också. Odaterad inledande text i övriga loggar utelämnas.\n\n'
            'Loggar kan innehålla personliga sökvägar, projektnamn och feltexter. '
            'Granska texten innan du delar den. Ingenting skickas automatiskt.',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            text = collect_today_logs(self._base_dir() / 'logs')
            QApplication.clipboard().setText(text)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, 'Kunde inte kopiera loggar', str(exc))
            return
        QMessageBox.information(self, 'Loggar kopierade',
                                'Dagens loggar och olösta fel finns nu i urklipp. Granska dem innan du delar dem.')

    def _open_error_log(self):
        path = self._base_dir() / 'logs/folderforge-errors.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_app_log(self):
        path = self._base_dir() / 'logs/folderforge.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _refresh_if_visible(self, *_args):
        # A hidden dialog can still receive filesystem notifications.
        if self.isVisible():
            self.refresh()

    def refresh(self):
        from logg import get_error_issues
        try:
            issues, digest = get_error_issues()
            if digest == self.digest:
                return
            self.issues, self.digest = issues, digest
            self.filter()
        except OSError as exc:
            self.summary.setText(f'Kunde inte läsa felloggen: {exc}')

    def filter(self):
        from logg import filter_error_issues
        selected = self.current_id
        self.visible = filter_error_issues(self.issues, self.query.text(), self.level.currentText())

        self.list.blockSignals(True)
        self.list.clear()
        for issue in self.visible:
            self.list.addItem(f"{issue['level']} · {issue['count']} gånger · {issue['module']} · {issue['message']}")

        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.visible))
        selected_row = -1
        for row, issue in enumerate(self.visible):
            lvl = QTableWidgetItem(str(issue['level']))
            lvl.setData(Qt.UserRole, issue['id'])
            cnt = _NumericTableItem(int(issue['count']))
            last = QTableWidgetItem(str(issue['last']))
            mod = QTableWidgetItem(str(issue['module']))
            msg = QTableWidgetItem(str(issue['message']))
            for col, item in enumerate((lvl, cnt, last, mod, msg)):
                item.setToolTip(item.text())
                self.table.setItem(row, col, item)
            if issue['id'] == selected:
                selected_row = row
        if selected_row == -1 and self.visible:
            selected_row = 0
        self.table.blockSignals(False)
        self.table.setSortingEnabled(sorting)

        if 0 <= selected_row < self.table.rowCount():
            for r in range(self.table.rowCount()):
                item = self.table.item(r, 0)
                if item and item.data(Qt.UserRole) == (selected or self.visible[0]['id']):
                    self.table.selectRow(r)
                    break
        else:
            self.current_id = None
            self.details.clear()

        list_idx = next((n for n, issue in enumerate(self.visible) if issue['id'] == self.current_id), -1)
        self.list.setCurrentRow(list_idx)
        self.list.blockSignals(False)

        self.summary.setText(
            f'{len(self.visible)} visade aktiva felgrupper av {len(self.issues)}. '
            'Åtgärdade fel tas bort ur felloggen och raderas automatiskt ur arkivet efter 7 dagar.'
        )

    def _on_table_selection(self):
        row = self.table.currentRow()
        if row < 0:
            self.current_id = None
            self.details.clear()
            return
        item = self.table.item(row, 0)
        issue_id = item.data(Qt.UserRole) if item else None
        issue = next((it for it in self.visible if it['id'] == issue_id), None)
        if issue is not None:
            self.current_id = issue['id']
            self.details.setPlainText(f"Första: {issue['first']}\nSenaste: {issue['last']}\n\n{issue['text']}")
        else:
            self.current_id = None
            self.details.clear()

    def select(self, index):
        if 0 <= index < len(self.visible):
            issue = self.visible[index]
            self.current_id = issue['id']
            self.details.setPlainText(f"Första: {issue['first']}\nSenaste: {issue['last']}\n\n{issue['text']}")
        else:
            self.current_id = None
            self.details.clear()

    def resolve(self):
        if not self.current_id:
            QMessageBox.information(self, 'Inget fel markerat', 'Markera ett åtgärdat fel i tabellen först.')
            return
        from logg import resolve_error_issue
        if QMessageBox.question(
            self, 'Ta bort åtgärdat fel ur felloggen?',
            'Detta rensar bort det markerade felet ur den aktiva felloggen (folderforge-errors.log).\n'
            'En arkivkopia sparas i resolved-errors i 7 dagar innan den raderas. Fortsätt?',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            resolve_error_issue(self.current_id, self.digest)
            self.digest = None
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, 'Rensning stoppad', str(exc))
        self.refresh()

    def resolve_all(self):
        if not self.issues:
            QMessageBox.information(self, 'Felloggen är tom', 'Inga aktiva fel finns att rensa.')
            return
        from logg import archive_resolved_errors
        if QMessageBox.question(
            self, 'Rensa alla åtgärdade fel ur felloggen?',
            f'Detta tömmer samtliga {len(self.issues)} aktiva felgrupper ur folderforge-errors.log.\n'
            'Arkivkopian sparas i resolved-errors i 7 dagar och raderas därefter automatiskt. Fortsätt?',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        try:
            archive_resolved_errors(expected_digest=self.digest)
            self.digest = None
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, 'Rensning stoppad', str(exc))
        self.refresh()

    def display_report(self):
        from qt_diagnostics import startup_report
        from PySide6.QtCore import qVersion
        report = startup_report(self._base_dir(), 'manual-system-check')
        report['qt_version'] = qVersion()
        report['screens'] = [dict(width=s.availableGeometry().width(), height=s.availableGeometry().height(),
                                  dpi=round(s.logicalDotsPerInch(), 2), ratio=s.devicePixelRatio())
                             for s in QApplication.screens()]
        return report

    def system_check(self):
        self.timer.stop()
        try:
            self.details.setPlainText(json.dumps(self.display_report(), ensure_ascii=False, indent=2))
        except Exception as exc:
            QMessageBox.warning(self, 'Systemkontroll misslyckades', str(exc))

    def export(self):
        from logg import export_diagnostic_package
        if QMessageBox.question(
            self, 'Exportera lokalt felsökningspaket?',
            'ZIP-filen innehåller loggar, fel, tolk-/paketversioner, uppdateringsstatus och skärmdata.\n'
            'Personliga sökvägar och feltexter kan finnas. Inga projektfiler eller '
            'inställningsfiler samlas in och ingenting skickas. Granska ZIP-filen innan delning.',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Spara felsökningspaket', 'FolderForge-felsokning.zip', 'ZIP (*.zip)')
        if not path:
            return
        try:
            export_diagnostic_package(path, self.display_report())
            QMessageBox.information(self, 'Export klar', f'Sparad lokalt:\n{path}\nIngenting har skickats.')
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, 'Export misslyckades', str(exc))
