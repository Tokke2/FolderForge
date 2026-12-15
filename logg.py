# logg.py
# -*- coding: utf-8 -*-
"""
logg.py — hela appens loggning, samlad på ett ställe.

Bröts ut ur folder.pyw (modularisering). Innehåller:
  * LOG_FILE            — fullständig logg
  * UPDATE_LOG_FILE     — dagens uppdateringshändelser
  * ERROR_LOG_FILE      — samlade olösta varningar/fel från alla appmoduler
  * init_logging()      — dagsarkiv + beständig fellogg + konsoll, idempotent
  * kraschloggning      — sys.excepthook + threading.excepthook

Designregler (oförändrade sedan utbrottet):
  * Handlare kopplas på ROT-loggaren — då når de även historik.py och
    framtida moduler via propagation, inte bara huvudfilen.
  * Appens DEBUG-diagnostik sparas. Pillow-brus kräver tillfälligt detaljläge.
    pythonw har ingen konsoll, så filen är den som räknas.
  * Loggningen kastar aldrig — den får aldrig stoppa appen den övervakar.

Beroenderiktning: settings.py → logg.py → historik.py → folder.pyw.
Denna modul importerar aldrig folder.pyw (ingen cirkel).
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
from contextlib import contextmanager
from datetime import date, datetime
import hashlib
import tempfile
import uuid
from pathlib import Path
from typing import Final

from settings import APP_NAME, APP_VERSION, LOG_DIR

# Loggfilens sökväg — härledd ur LOG_DIR i settings.py (sektion 2).
LOG_FILE: Final[Path] = LOG_DIR / "folderforge.log"
UPDATE_LOG_FILE: Final[Path] = LOG_DIR / "folderforge-update.log"
ERROR_LOG_FILE: Final[Path] = LOG_DIR / "folderforge-errors.log"
LEGACY_LOG_DIR: Final[Path] = LOG_DIR.parent / "data" / "logs"
ARCHIVE_RETENTION_DAYS: Final[int] = 7
ACTIVE_LOG_NAMES: Final[tuple[str, ...]] = (
    'folderforge.log', 'folderforge-update.log', 'folderforge-errors.log',
)
MAX_CLIPBOARD_LOG_BYTES: Final[int] = 16 * 1024 * 1024


def collect_active_logs(folder=None, *, max_bytes=MAX_CLIPBOARD_LOG_BYTES):
    """Read complete current logs only; fail rather than copy a truncated result."""
    folder = Path(folder) if folder is not None else LOG_DIR
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 1:
        raise ValueError('Ogiltig storleksgräns för loggar')
    try:
        folder_stat = folder.lstat()
    except FileNotFoundError:
        raise FileNotFoundError('Loggmappen finns inte ännu.') from None
    if folder.is_symlink() or getattr(folder_stat, 'st_file_attributes', 0) & 0x400:
        raise OSError('Loggmappen är en länk; kopiering avbruten')
    sections, total, found = [], 0, 0
    for name in ACTIVE_LOG_NAMES:
        path = folder / name
        try:
            stat = path.lstat()
        except FileNotFoundError:
            sections.append(f'=== logs/{name} ===\n[Loggfilen saknas]')
            continue
        if path.is_symlink() or getattr(stat, 'st_file_attributes', 0) & 0x400:
            raise OSError(f'Loggfilen {name} är en länk; kopiering avbruten')
        if not path.is_file():
            raise OSError(f'Loggfilen {name} är inte en vanlig fil')
        with path.open('rb') as stream:
            data = stream.read(max_bytes - total + 1)
        total += len(data)
        if total > max_bytes:
            raise ValueError('Loggarna är för stora för urklipp. Använd Exportera ZIP i stället; inget har kopierats.')
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError(f'Loggfilen {name} kan inte läsas som UTF-8; inget har kopierats.') from exc
        found += 1
        sections.append(f'=== logs/{name} ===\n{text}')
    if not found:
        raise FileNotFoundError('Inga aktuella loggfiler hittades.')
    return '\n\n'.join(sections)


_LOG_ENTRY_START = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:[,.]\d+)?\s')


def collect_today_logs(folder=None, *, today=None, max_bytes=MAX_CLIPBOARD_LOG_BYTES):
    """Copy today's logs and all remaining unresolved errors, regardless of date.

    Undated fragments in ordinary logs cannot be assigned a day, but the entire
    unresolved error log is included. Never return a truncated result.
    """
    folder = Path(folder) if folder is not None else LOG_DIR
    today = local_today() if today is None else today
    if not isinstance(today, date) or not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 1:
        raise ValueError('Ogiltigt datum eller storleksgräns för loggar')
    if not folder.is_dir() or _is_unsafe_link(folder):
        raise OSError('Loggmappen saknas eller är en länk; kopiering avbruten')
    sections, total, found = [], 0, 0
    with _locked_logs(folder):
        paths = [folder / name for name in ACTIVE_LOG_NAMES]
        for name in ACTIVE_LOG_NAMES:
            paths.extend(sorted(folder.glob(name + '.[0-9]*')))
        # These locations can contain today's records after archival or a
        # confirmed resolution. Never follow an archive directory symlink.
        for sub in ('archive', 'resolved-errors'):
            parent = folder / sub
            day_dir = parent / today.isoformat()
            for directory in (parent, day_dir):
                if _is_unsafe_link(directory):
                    raise OSError(f'Loggarkivet {directory.name} är en länk; kopiering avbruten')
            if day_dir.is_dir():
                paths.extend(sorted(day_dir.glob('*.log')))
        for path in paths:
            try:
                stat = path.lstat()
            except FileNotFoundError:
                if path.parent == folder and path.name in ACTIVE_LOG_NAMES:
                    sections.append(f'=== logs/{path.name} ===\n[Loggfilen saknas]')
                continue
            if path.is_symlink() or getattr(stat, 'st_file_attributes', 0) & 0x400:
                raise OSError(f'Loggfilen {path.name} är en länk; kopiering avbruten')
            if not path.is_file():
                raise OSError(f'Loggfilen {path.name} är inte en vanlig fil')
            found += 1
            unresolved = (path.parent == folder and
                          (path.name == ERROR_LOG_FILE.name or
                           re.fullmatch(re.escape(ERROR_LOG_FILE.name) + r'\.\d+', path.name)))
            selected, active, undated, seen_header = [], False, False, False
            try:
                with path.open('r', encoding='utf-8', newline='') as stream:
                    for line in stream:
                        if not unresolved and _LOG_ENTRY_START.match(line):
                            seen_header = True
                            active = line[:10] == today.isoformat()
                        elif not unresolved and not seen_header and line.strip():
                            # Unknown initial fragments cannot safely be attributed to today.
                            undated = True
                        if unresolved or active:
                            total += len(line.encode('utf-8'))
                            if total > max_bytes:
                                raise ValueError('Loggarna och olösta fel är för stora för urklipp. Använd Exportera ZIP i stället; inget har kopierats.')
                            selected.append(line)
            except UnicodeDecodeError as exc:
                raise ValueError(f'Loggfilen {path.name} kan inte läsas som UTF-8; inget har kopierats.') from exc
            if selected or undated or path.parent == folder and path.name in ACTIVE_LOG_NAMES:
                content = ''.join(selected) or ('[Inga kvarvarande olösta fel]' if unresolved else '[Inga daterade poster från idag]')
                if undated:
                    content += '\n[Odaterad inledande text utelämnad; datum kan inte fastställas]'
                label = ' – alla kvarvarande olösta fel, alla datum' if unresolved else ' – dagens poster'
                sections.append(f'=== logs/{path.relative_to(folder).as_posix()}{label} ===\n{content}')
        if not found:
            raise FileNotFoundError('Inga loggfiler hittades.')
    return f'FolderForge – loggar för {today.isoformat()} (lokalt datum) och kvarvarande olösta fel från alla datum\n\n' + '\n\n'.join(sections)


# Vanliga loggar arkiveras per lokalt kalenderdatum och rensas efter 7 dagar.
# Aktiva/olösta fel i folderforge-errors.log roteras eller raderas aldrig bort.
_file_lock = threading.RLock()


def local_today():
    return datetime.now().date()


@contextmanager
def _locked_logs(folder, filename=".folderforge-log.lock"):
    """Samma kortlivade fillås i alla processer, även före appens instanslås."""
    with _file_lock:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / filename).open("a+b") as stream:
            if stream.seek(0, os.SEEK_END) == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _atomic_bytes(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".log-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _atomic_text(path, text):
    _atomic_bytes(path, text.encode("utf-8"))


def migrate_legacy_logs():
    """Flytta tidigare data/logs utan att skriva över nyare loggar eller arkiv."""
    legacy = LEGACY_LOG_DIR
    if not legacy.is_dir() or legacy.resolve() == LOG_DIR.resolve():
        return
    if legacy.is_symlink() or getattr(legacy.lstat(), "st_file_attributes", 0) & 0x400:
        raise OSError("Den gamla loggmappen är en länk; flytta loggarna manuellt")
    with _locked_logs(legacy), _locked_logs(LOG_DIR):
        for source in sorted(legacy.rglob("*")):
            if not source.is_file() or source.is_symlink() or source.name == ".folderforge-log.lock":
                continue
            relative = source.relative_to(legacy)
            target = LOG_DIR / relative
            content = source.read_bytes()
            is_log = len(relative.parts) == 1 and re.fullmatch(r"folderforge(?:-errors)?\.log(?:\.\d+)?", source.name)
            digest = hashlib.sha256(content).hexdigest()
            marker = ("\n[Flyttad äldre logg " + source.name + " sha256=" + digest + "]\n").encode("utf-8")
            if target.exists():
                existing = target.read_bytes()
                if existing == content:
                    source.unlink()
                    continue
                if is_log:
                    # Om processen avbröts efter kopiering men före borttagning: kopiera inte igen.
                    if marker not in existing:
                        _atomic_bytes(target, content + marker + existing)
                else:
                    target = target.with_name(target.name + ".migrated-" + digest)
                    _atomic_bytes(target, content)
            else:
                _atomic_bytes(target, content + marker if is_log else content)
            # Originalet tas bort först när hela målfilen säkrats atomiskt.
            source.unlink()


def _archive_general(source, today):
    """Dela även blandade äldre loggar efter postdatum; behåll traceback intakt."""
    if not source.is_file():
        return
    text = source.read_text(encoding="utf-8", errors="replace")
    current = datetime.fromtimestamp(source.stat().st_mtime).date()
    buckets = {}
    retained = []
    archived = False
    for line in text.splitlines(keepends=True):
        if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:[,.]\d+)?\s", line):
            try:
                current = date.fromisoformat(line[:10])
            except ValueError:
                pass
        if current < today:
            buckets.setdefault(current, []).append(line)
        else:
            retained.append(line)
    for day, lines in buckets.items():
        if day >= today:
            continue
        content = "".join(lines)
        digest = hashlib.sha256((source.name + "\0" + content).encode("utf-8")).hexdigest()
        target = source.parent / "archive" / day.isoformat() / f"folderforge-{digest}.log"
        # Deterministiskt namn gör ett avbrutet arkiveringsförsök säkert att upprepa.
        _atomic_text(target, content)
        archived = True
    if archived:
        _atomic_text(source, "".join(retained))


def _is_unsafe_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def prune_archived_logs(folder=None, today=None, max_age_days: int = ARCHIVE_RETENTION_DAYS) -> int:
    """Rensa arkiverade loggar äldre än max_age_days (7 dagar). Rör aldrig aktiva loggar/olösta fel."""
    folder = Path(folder or LOG_DIR)
    if not folder.is_dir() or _is_unsafe_link(folder):
        return 0
    today = local_today() if today is None else today
    cutoff_seconds = max_age_days * 24 * 60 * 60
    now_ts = datetime.combine(today, datetime.min.time()).timestamp()
    removed = 0
    for subname in ("archive", "resolved-errors"):
        root = folder / subname
        if not root.is_dir() or _is_unsafe_link(root):
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if _is_unsafe_link(entry):
                continue
            if entry.is_dir():
                try:
                    archive_day = date.fromisoformat(entry.name)
                except ValueError:
                    archive_day = None
                if archive_day is not None:
                    if (today - archive_day).days <= max_age_days:
                        continue
                    try:
                        for child in list(entry.iterdir()):
                            if not _is_unsafe_link(child) and child.is_file():
                                child.unlink()
                                removed += 1
                        entry.rmdir()
                    except OSError:
                        pass
                else:
                    try:
                        for child in list(entry.rglob("*")):
                            if not _is_unsafe_link(child) and child.is_file():
                                if now_ts - child.stat().st_mtime > cutoff_seconds:
                                    child.unlink()
                                    removed += 1
                        if not any(entry.iterdir()):
                            entry.rmdir()
                    except OSError:
                        pass
            elif entry.is_file():
                try:
                    if now_ts - entry.stat().st_mtime > cutoff_seconds:
                        entry.unlink()
                        removed += 1
                except OSError:
                    pass
    return removed


class DailyArchiveHandler(logging.Handler):
    def __init__(self, path):
        super().__init__(logging.DEBUG)
        self.path = Path(path)
        self.day = None
        self.archive()

    def archive(self):
        today = local_today()
        with _locked_logs(self.path.parent):
            for source in [self.path, *sorted(self.path.parent.glob(self.path.name + ".[0-9]*"))]:
                _archive_general(source, today)
            self.path.touch(exist_ok=True)
            prune_archived_logs(self.path.parent, today)
            self.day = today

    def emit(self, record):
        try:
            if self.day != local_today():
                self.archive()
            with _locked_logs(self.path.parent):
                # En annan process kan också arkivera: inga filhandtag lämnas öppna.
                day = datetime.fromtimestamp(record.created).date()
                target = self.path
                if day < local_today():
                    target = self.path.parent / "archive" / day.isoformat() / (self.path.stem + "-late.log")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("a", encoding="utf-8") as stream:
                    stream.write(self.format(record) + "\n")
        except Exception:
            self.handleError(record)


class PersistentErrorHandler(logging.Handler):
    """Olösta varningar/fel: ingen storleks-, datum- eller antalsrensning."""
    def __init__(self, path):
        super().__init__(logging.WARNING)
        self.path = Path(path)
        with _locked_logs(self.path.parent):
            self.path.touch(exist_ok=True)

    def emit(self, record):
        try:
            with _locked_logs(self.path.parent):
                with self.path.open("a", encoding="utf-8") as stream:
                    stream.write(self.format(record) + "\n")
        except Exception:
            self.handleError(record)


def _merge_legacy_errors():
    """Även gamla storleksroterade fel betraktas som olösta."""
    with _locked_logs(ERROR_LOG_FILE.parent):
        sources = sorted((p for p in ERROR_LOG_FILE.parent.glob(ERROR_LOG_FILE.name + ".*")
                          if p.name.rsplit(".", 1)[-1].isdigit() and p.is_file()),
                         key=lambda p: int(p.name.rsplit(".", 1)[-1]), reverse=True)
        if not sources:
            return
        content = "".join(p.read_text(encoding="utf-8", errors="replace") for p in sources)
        if ERROR_LOG_FILE.exists():
            content += ERROR_LOG_FILE.read_text(encoding="utf-8", errors="replace")
        _atomic_text(ERROR_LOG_FILE, content)
        for source in sources:
            target = ERROR_LOG_FILE.parent / "archive" / "legacy-error-copies" / (source.name + "-" + uuid.uuid4().hex)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)


def error_log_snapshot():
    with _locked_logs(ERROR_LOG_FILE.parent):
        content = ERROR_LOG_FILE.read_bytes() if ERROR_LOG_FILE.is_file() else b""
        return hashlib.sha256(content).hexdigest()


def archive_resolved_errors(expected_digest=None):
    """Anropas ENDAST efter användarens bekräftelse att samtliga listade fel är lösta."""
    with _locked_logs(ERROR_LOG_FILE.parent):
        if not ERROR_LOG_FILE.is_file() or not ERROR_LOG_FILE.stat().st_size:
            return None
        if expected_digest is not None:
            digest = hashlib.sha256(ERROR_LOG_FILE.read_bytes()).hexdigest()
            if digest != expected_digest:
                raise ValueError("Nya fel har tillkommit. Öppna felloggen och granska dem innan du bekräftar igen.")
        # Förhindra återimport även om processen stoppas precis efter flytten.
        (ERROR_LOG_FILE.parent / ".errors-history-imported").touch(exist_ok=True)
        now = datetime.now()
        target = (ERROR_LOG_FILE.parent / "resolved-errors" / now.date().isoformat()
                  / (now.strftime("%H%M%S") + "-" + uuid.uuid4().hex + ".log"))
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(ERROR_LOG_FILE, target)
        ERROR_LOG_FILE.touch()
        prune_archived_logs(ERROR_LOG_FILE.parent)
        return target


def archive_old_logs():
    for handler in logging.getLogger().handlers[:]:
        if isinstance(handler, DailyArchiveHandler) and handler.day != local_today():
            handler.archive()
    prune_archived_logs(ERROR_LOG_FILE.parent)


def start_log_archiver():
    """Arkivera inom en minut efter midnatt, även om ingen ny loggrad skrivs."""
    stop = threading.Event()
    def worker():
        while not stop.wait(60):
            try:
                archive_old_logs()
            except Exception:
                _logger.error("Kunde inte arkivera tidigare dagars loggar", exc_info=True)
    threading.Thread(target=worker, name="daily-log-archive", daemon=True).start()
    return stop


_initierad: bool = False
_logger = logging.getLogger(__name__)


def report_import_failure(error, base):
    """Explain a normal import failure; never execute a check or an installer."""
    import shlex
    executable = str(sys.executable)
    if executable.lower().endswith(('\\pythonw.exe', '/pythonw.exe')):
        executable = executable[:-len('pythonw.exe')] + 'python.exe'
    _logger.error('Import misslyckades: %s | Python=%s | Version=%s | prefix=%s',
                  error, sys.executable, sys.version.split()[0], sys.prefix)
    if getattr(error, 'name', None) in {'tkinter', '_tkinter'}:
        _logger.error('Tkinter saknas i denna Python. Be IT aktivera/installera Tk-stöd för samma tolk; '
                      'Tkinter installeras inte med pip. Ingen automatisk installation görs.')
        return
    requirements = Path(base) / 'requirements.txt'
    arguments = ['-m', 'pip', 'install']
    if requirements.is_file():
        arguments += ['-r', str(requirements)]
    else:
        arguments += ['customtkinter', 'Pillow', 'pystray', 'pynput', 'tkinterdnd2']
    if sys.platform == 'win32':
        def quote(value):
            return "'" + value.replace("'", "''") + "'"
        command = '& ' + quote(executable) + ' -m pip install '
        command += '-r ' + quote(str(requirements)) if requirements.is_file() else ' '.join(arguments[3:])
    else:
        command = ' '.join(shlex.quote(value) for value in [executable] + arguments)
    _logger.error('Manuell åtgärd, endast om IT-policy tillåter: %s | '
                  'Använd samma Python som ovan. Ingen installation körs av FolderForge.', command)


def init_logging() -> None:
    """
    Koppla in dagsarkiverad loggfil, beständig fellogg + konsoll (om någon finns). Idempotent —
    ett andra anrop ändrar inget (och varnar i loggen).

    Handlarna sätts medvetet på ROT-loggaren: modul-loggare (folder,
    historik, logg) propagerar dit, så en enda konfiguration täcker
    hela appen. Kastar aldrig.
    """
    global _initierad
    if _initierad:
        _logger.warning("init_logging() anropad igen — hoppar över "
                        "(handlare fanns redan)")
        return

    migration_error = None
    try:
        migrate_legacy_logs()
    except Exception as exc:
        migration_error = (type(exc), exc, exc.__traceback__)

    rot = logging.getLogger()           # rot — allt propagerar hit
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s:%(lineno)d] [%(threadName)s] %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    # Importera fel INNAN vanliga historiska loggar flyttas till datumarkiv.
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        # Separate process-wide initialization lock; handler writes below use
        # the ordinary log lock and must never recursively lock the same file.
        with _locked_logs(LOG_DIR, '.folderforge-log-init.lock'):
            marker = LOG_DIR / ".errors-history-imported"
            import_history = (not marker.exists() and not ERROR_LOG_FILE.exists()
                              and not any(LOG_DIR.glob(ERROR_LOG_FILE.name + ".[0-9]*")))
            _merge_legacy_errors()
            errors = PersistentErrorHandler(ERROR_LOG_FILE)
            errors.setFormatter(fmt)
            rot.addHandler(errors)
            if import_history:
                _import_existing_errors(errors)
            marker.touch(exist_ok=True)
    except Exception:
        _logger.error("Kunde inte öppna den samlade felloggen", exc_info=True)

    try:
        fil = DailyArchiveHandler(LOG_FILE)
        fil.setFormatter(fmt)
        fil.addFilter(LibraryNoiseFilter())
        rot.addHandler(fil)
    except Exception:
        _logger.error("Kunde inte öppna eller arkivera den vanliga loggen", exc_info=True)

    try:
        updates = DailyArchiveHandler(UPDATE_LOG_FILE)
        updates.setFormatter(fmt)
        updates.addFilter(UpdateLogFilter())
        rot.addHandler(updates)
    except Exception:
        _logger.error("Kunde inte öppna eller arkivera uppdateringsloggen", exc_info=True)

    if sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)():
        # Detached launch stderr is the error file, not an interactive console.
        kons = logging.StreamHandler()
        kons.setFormatter(fmt)
        kons.addFilter(LibraryNoiseFilter())
        rot.addHandler(kons)

    rot.setLevel(logging.DEBUG)
    _initierad = True
    if migration_error:
        _logger.error("Kunde inte flytta äldre loggar till appens logs-mapp; originalen sparas för nytt försök",
                      exc_info=migration_error)
    koppla_kraschloggning()
    _logger.info("──── %s %s startar — pid=%d argv=%s — loggfil: %s ────",
                 APP_NAME, APP_VERSION, os.getpid(), sys.argv, LOG_FILE)
    _logger.info('Starttolk: %s | Python %s | prefix=%s | base_prefix=%s',
                 sys.executable, sys.version.split()[0], sys.prefix, sys.base_prefix)


def _import_existing_errors(handler) -> None:
    """Engångsimport från befintliga app-loggar, inklusive flerradiga traceback."""
    header = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:[,.]\d+)?\s+(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s")
    sources = [LOG_FILE.with_name(LOG_FILE.name + f".{number}") for number in (3, 2, 1)] + [LOG_FILE]
    for source in sources:
        try:
            with source.open(encoding="utf-8", errors="replace") as stream:
                selected = False
                record = []
                def emit():
                    if record:
                        level = getattr(logging, header.match(record[0]).group(1), logging.WARNING)
                        item = logging.LogRecord("tidigare_logg", level, str(source), 0,
                                                 "Tidigare poster från %s:\n%s", (source.name, "".join(record).rstrip()), None)
                        handler.handle(item)
                for line in stream:
                    match = header.match(line)
                    if match:
                        emit()
                        record = []
                        selected = match.group(1) in {"WARNING", "ERROR", "CRITICAL"}
                    if selected:
                        record.append(line)
                emit()
        except FileNotFoundError:
            continue
        except OSError:
            _logger.warning("Kunde inte importera tidigare fel från %s", source, exc_info=True)


def _log_ofangat(exc_type, exc_value, exc_tb) -> None:
    """Ofångade undantag — annars dör pythonw tyst utan spår i loggen."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    _logger.critical("OFÅNGAT UNDANTAG — appen avslutas oväntat",
                     exc_info=(exc_type, exc_value, exc_tb))


def koppla_kraschloggning() -> None:
    """Fånga alla ofångade undantag — huvudtråd OCH bakgrundstrådar."""
    sys.excepthook = _log_ofangat
    # Undantag i bakgrundstrådar (hotkey-lyssnaren, storleksräkning, ...)
    # hamnar annars heller ingenstans — fånga dem via samma väg.
    threading.excepthook = (lambda a: _log_ofangat(a.exc_type, a.exc_value,
                                                   a.exc_traceback))

# Detaljerad biblioteksloggning är tillfällig och återställs även vid omstart.
_debug_until = 0.0


def enable_detailed_logging(minutes=15):
    import time
    global _debug_until
    _debug_until = time.monotonic() + max(0, min(float(minutes), 60)) * 60


def detailed_logging_remaining():
    import time
    return max(0, int(_debug_until - time.monotonic()))


class UpdateLogFilter(logging.Filter):
    """Uppdaterarens moduler och dedikerade uppdateringstrådar, inte övriga loggar."""
    def filter(self, record):
        return (record.name == 'updater' or record.name.startswith('updater.')
                or record.name == 'qt.update' or record.name.startswith('qt.update.')
                or record.threadName in {'release-updater', 'manual-release-check'})


class LibraryNoiseFilter(logging.Filter):
    def filter(self, record):
        return not ((record.name == 'PIL' or record.name.startswith('PIL.')) and record.levelno < logging.WARNING
                    and not detailed_logging_remaining())


_ERROR_HEADER = re.compile(
    r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:[,.]\d+)?\s+'
    r'(WARNING|ERROR|CRITICAL)\s+(?:\[([^\]]+)\]\s+\[[^\]]+\]\s+)?(.*)')


def _error_entries(text):
    entries, current = [], None
    for line in text.splitlines(keepends=True):
        match = _ERROR_HEADER.match(line)
        if match:
            # Äldre importomslag är metadata; själva originalposten grupperas nedan.
            if current:
                entries.append(current)
            if (match[3] or '').startswith('tidigare_logg:'):
                current = None
                continue
            module = (match[3] or 'äldre_logg').rsplit(':', 1)[0]
            message = match[4].rstrip('\r\n')
            if module == 'äldre_logg' and message.startswith('[launcher] '):
                module, message = 'launcher', message[len('[launcher] '):]
            identity = '\0'.join((module, match[2], message))
            current = dict(id=hashlib.sha256(identity.encode()).hexdigest(),
                           first=match[1], level=match[2], module=module,
                           message=message, text=line)
        elif current:
            current['text'] += line
        elif line.strip() and not line.startswith('[Flyttad äldre logg '):
            # Även oformaterade/native poster måste kunna granskas, aldrig tappas bort.
            identity = hashlib.sha256(line.encode()).hexdigest()
            entries.append(dict(id=identity, first='Okänd tid', level='ERROR',
                                module='övrigt', message=line.strip(), text=line))
    if current:
        entries.append(current)
    for entry in entries:
        if 'Traceback (most recent call last)' in entry['text']:
            last_line = next(line for line in reversed(entry['text'].rstrip().splitlines())
                             if line.strip() and not line.startswith('[Flyttad äldre logg '))
            entry['id'] = hashlib.sha256((entry['id'] + '\0' + last_line).encode()).hexdigest()
    return entries


def get_error_issues():
    with _locked_logs(ERROR_LOG_FILE.parent):
        raw = ERROR_LOG_FILE.read_bytes() if ERROR_LOG_FILE.exists() else b''
        text = raw.decode('utf-8', errors='replace')
        snapshot = hashlib.sha256(raw).hexdigest()
        groups = {}
        for entry in _error_entries(text):
            if entry['id'] not in groups:
                groups[entry['id']] = dict(entry, last=entry['first'], count=0)
            group = groups[entry['id']]
            group['count'] += 1
            group['first'] = min(group['first'], entry['first'])
            if entry['first'] >= group['last']:
                group['text'] = entry['text']
            group['last'] = max(group['last'], entry['first'])
            # Senaste traceback finns i detaljvyn.
        return list(groups.values()), snapshot


def resolve_error_issue(issue_id, expected_digest):
    with _locked_logs(ERROR_LOG_FILE.parent):
        raw = ERROR_LOG_FILE.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_digest:
            raise ValueError('Felloggen har ändrats. Uppdatera listan och granska felet igen.')
        entries = _error_entries(raw.decode('utf-8', errors='replace'))
        selected = [entry['text'] for entry in entries if entry['id'] == issue_id]
        if not selected:
            raise ValueError('Felet finns inte längre i den aktiva listan.')
        target = (ERROR_LOG_FILE.parent / 'resolved-errors' / local_today().isoformat()
                  / (uuid.uuid4().hex + '.log'))
        # Arkiv först: ett avbrott kan lämna felet aktivt, men aldrig tappa det.
        (ERROR_LOG_FILE.parent / '.errors-history-imported').touch(exist_ok=True)
        _atomic_text(target, ''.join(selected))
        _atomic_text(ERROR_LOG_FILE, ''.join(entry['text'] for entry in entries if entry['id'] != issue_id))
        prune_archived_logs(ERROR_LOG_FILE.parent)
        return target


def resolve_matching_errors(*, modules=(), text_contains=''):
    """Tar automatiskt bort åtgärdade felposter ur den aktiva felloggen när motsvarande
    operation nu lyckats. Arkiveras till resolved-errors/ och raderas efter 7 dagar."""
    mod_set = {str(m) for m in modules if m}
    needle = str(text_contains or '').casefold()
    if not mod_set and not needle:
        return 0
    with _locked_logs(ERROR_LOG_FILE.parent):
        if not ERROR_LOG_FILE.is_file() or not ERROR_LOG_FILE.stat().st_size:
            return 0
        raw = ERROR_LOG_FILE.read_bytes()
        entries = _error_entries(raw.decode('utf-8', errors='replace'))
        matched, kept = [], []
        for entry in entries:
            mod_ok = (not mod_set) or (entry['module'] in mod_set)
            txt_ok = (not needle) or (needle in entry['text'].casefold())
            if mod_ok and txt_ok:
                matched.append(entry['text'])
            else:
                kept.append(entry['text'])
        if not matched:
            return 0
        target = (ERROR_LOG_FILE.parent / 'resolved-errors' / local_today().isoformat()
                  / ('auto-' + uuid.uuid4().hex + '.log'))
        (ERROR_LOG_FILE.parent / '.errors-history-imported').touch(exist_ok=True)
        _atomic_text(target, ''.join(matched))
        _atomic_text(ERROR_LOG_FILE, ''.join(kept))
        prune_archived_logs(ERROR_LOG_FILE.parent)
        return len(matched)


def export_diagnostic_package(destination, display_info=None):
    """Endast utvalda loggar/status, inga inställningar, projekt eller miljövariabler."""
    import json
    import platform
    import zipfile
    from settings import BASE_DIR
    from updater import get_update_status
    destination = Path(destination)
    if destination.suffix.lower() != '.zip':
        raise ValueError('Felsökningspaketet måste sparas som .zip, inte över en logg eller appfil.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.diagnostic-', dir=destination.parent)
    os.close(fd)
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as output:
            report = dict(app=APP_NAME, version=APP_VERSION, python=platform.python_version(),
                          system=platform.system(), update=get_update_status(BASE_DIR, APP_VERSION), files=[])
            if display_info is not None:
                report['display'] = display_info
            with _locked_logs(LOG_DIR):
                def safe_log(path):
                    return (path.is_file() and not path.is_symlink()
                            and path.resolve().is_relative_to(LOG_DIR.resolve()))
                archives = sorted((p for p in (LOG_DIR / 'archive').rglob('*.log') if safe_log(p)),
                                  key=lambda p: p.stat().st_mtime, reverse=True)[:3]
                for path in [LOG_FILE, UPDATE_LOG_FILE, ERROR_LOG_FILE, LOG_DIR / "startup-diagnostics.json", *archives]:
                    if not safe_log(path):
                        continue
                    size = path.stat().st_size
                    with path.open('rb') as stream:
                        stream.seek(max(0, size - 2 * 1024 * 1024))
                        content = stream.read(2 * 1024 * 1024)
                    name = 'logs/' + path.relative_to(LOG_DIR).as_posix()
                    output.writestr(name, content)
                    report['files'].append(dict(name=name, original_bytes=size, truncated=size > len(content)))
            output.writestr('diagnostic.json', json.dumps(report, ensure_ascii=False, indent=2))
            output.writestr('LAS-MIG.txt', 'Kan innehålla personliga sökvägar och felmeddelanden. Granska innan delning.\n'
                            'Varje logg begränsas till de sista 2 MiB. Se diagnostic.json för begränsningar.\n')
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return destination


def filter_error_issues(issues, query='', level='Alla nivåer', module='Alla moduler'):
    query = query.strip().casefold()
    levels = {'Varningar': {'WARNING'}, 'Fel': {'ERROR', 'CRITICAL'}, 'Kritiska': {'CRITICAL'}}
    selected_levels = levels.get(level, {level} if level in {'WARNING', 'ERROR', 'CRITICAL'} else None)
    return [issue for issue in issues
            if (selected_levels is None or issue['level'] in selected_levels)
            and (module == 'Alla moduler' or issue['module'] == module)
            and (not query or query in '\n'.join(str(issue.get(key, '')) for key in
                                                 ('message', 'module', 'level', 'text')).casefold())]
