"""Native asynchronous directory listing with accurate leaf indicators."""
import os
import threading
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import Property, QDir, QModelIndex, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QFileSystemModel

from ..services.local_library import _is_audio_entry
from ..volumes import within

# A folder with no audio among this many entries below it is treated as having none.
SCAN_LIMIT = 20000


def name_below(model, index, text, name):
    """Whether ``name`` of this index, or of one below it the model already holds, contains the casefolded ``text``."""
    return text in name(index).casefold() or any(
        name_below(model, model.index(row, 0, index), text, name) for row in range(model.rowCount(index)))


class DirectoryModel(QFileSystemModel):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._revision = 0
        self.protected = ()
        self.setReadOnly(True)
        self.setFilter(QDir.Filter.Dirs | QDir.Filter.NoDotAndDotDot)
        # Windows dot directories need name filtering in addition to Hidden attributes.
        self.setNameFilters(['[!.]*'])
        self.setNameFilterDisables(False)
        self.directoryLoaded.connect(self._changed)
        self.rowsInserted.connect(self._changed)
        self.rowsRemoved.connect(self._changed)

    def _changed(self, *args):
        self._revision += 1
        self.changed.emit()

    revision = Property(int, lambda self: self._revision, notify=changed)

    def hasChildren(self, parent=QModelIndex()):
        if parent.isValid():
            if self.is_protected(self.filePath(parent)):
                return False
            if self.canFetchMore(parent):
                self.fetchMore(parent)  # QFileSystemModel enumerates in its own thread.
            return self.rowCount(parent) > 0
        return super().hasChildren(parent)

    def is_protected(self, path):
        return any(within(path, root) for root in self.protected)

    def canFetchMore(self, parent):
        return not self.is_protected(self.filePath(parent)) and super().canFetchMore(parent)


class VolumeDirectoryModel(QStandardItemModel):
    """Value-only tree. A requested node receives one list of direct children."""
    PATH = Qt.ItemDataRole.UserRole + 1

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.nodes = {}
        self.loaded = set()
        self.appendRow(self.item_for(path))

    def roleNames(self):
        return {Qt.ItemDataRole.DisplayRole: b'fileName', self.PATH: b'filePath'}

    def item_for(self, path):
        item = QStandardItem(os.path.basename(path) or path)
        item.setData(path, self.PATH)
        self.nodes[path] = item
        return item

    def index_for(self, path):
        item = self.nodes.get(path)
        return item.index() if item else QModelIndex()

    def replace_children(self, path, children):
        parent = self.nodes.get(path)
        if parent is None:
            return False
        wanted = set(children)
        # Keep indexes and expansion state for surviving children.
        gone = [row for row in reversed(range(parent.rowCount())) if parent.child(row).data(self.PATH) not in wanted]
        below = defaultdict(list)  # known paths by the direct child of ``path`` they are in, read once for all rows
        if gone:
            base = os.path.join(os.path.normcase(path), '')
            for key in self.nodes:
                inner = os.path.normcase(key)
                if inner.startswith(base):
                    below[inner[len(base):].partition(os.sep)[0]].append(key)
        for row in gone:
            for key in below[os.path.basename(os.path.normcase(parent.child(row).data(self.PATH)))]:
                self.nodes.pop(key, None)
                self.loaded.discard(key)
            parent.removeRow(row)
        for row, child in enumerate(children):
            if child not in self.nodes:
                parent.insertRow(row, self.item_for(child))
        self.loaded.add(path)
        return True

    def matches(self, index, text):
        return name_below(self, index, text.casefold(), lambda current: self.data(current) or '')


NONE, NESTED, OWN = 'none', 'nested', 'own'


def has_audio(path, stop, protected=()):
    """OWN when ``path`` holds an audio file itself, NESTED when only a visible folder
    below it does, else NONE; the folder itself is read whole before any below it."""
    pending, seen = deque([path]), 0
    while pending and not stop.is_set():
        current = pending.popleft()
        if any(within(current, root) for root in protected):
            continue
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    seen += 1
                    if seen > SCAN_LIMIT or stop.is_set():
                        return NONE
                    if entry.name.startswith('.'):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif _is_audio_entry(entry):
                        return OWN if current == path else NESTED
        except OSError:
            continue
    return NONE


class MusicFolders(QSortFilterProxyModel):
    """The folder tree without folders that hold no music, checked off the UI thread.

    A folder shows once a scan finds audio in it or below it. Roots and the folders
    above them always show, so every root keeps its place in the tree, unless hidden.
    """
    changed = Signal()
    _found = Signal(str, str, int)

    def __init__(self, source, parent=None):
        super().__init__(parent)
        self.setSourceModel(source)
        self._audio = {}
        self._pending = set()
        self._roots = set()
        self._hidden = set()
        self._revision = 0
        self._epoch = 0
        self._stop = threading.Event()
        self._pool = ThreadPoolExecutor(2, thread_name_prefix='music-folders')
        self._found.connect(self._remember)
        # A native row signal can arrive inside index creation or proxy refiltering.
        self._notify = QTimer(self, singleShot=True, timeout=self._publish_revision)
        # Results arrive one by one; the tree is filtered again once they settle.
        self._settle = QTimer(self, singleShot=True, interval=100, timeout=self._refilter)
        # ponytail: folders without music of their own are checked again every 30 s, so a download
        # landing in one shows up; a folder that loses its music keeps showing until the next start.
        self._recheck = QTimer(self, interval=30000, timeout=self._check_empty)
        self._recheck.start()
        source.changed.connect(self._source_changed)

    revision = Property(int, lambda self: self._revision, notify=changed)

    @staticmethod
    def _identity(path):
        return os.path.normcase(os.path.normpath(path))

    def set_roots(self, paths):
        self._roots = {self._identity(path) for path in paths}
        # Roots always show, but a click needs to know whether they hold music themselves.
        for path in paths:
            if self._identity(path) not in self._audio:
                self._scan(self._identity(path), path)
        self._refilter()

    def set_hidden(self, paths):
        self._hidden = {self._identity(path) for path in paths}
        self._refilter()

    def set_protected(self, paths):
        source = self.sourceModel()
        protected = tuple(paths)
        if protected == source.protected:
            return
        source.protected = protected
        self._epoch += 1
        self._pending.clear()
        self._audio = {path: found for path, found in self._audio.items()
                       if not any(within(path, root) or within(root, path) for root in protected)}
        self._refilter()

    def is_hidden(self, path):
        return self._identity(path) in self._hidden

    def music(self, path):
        """OWN, NESTED or NONE once the folder was checked, '' before."""
        return self._audio.get(self._identity(path), '')

    def filterAcceptsRow(self, row, parent):
        index = self.sourceModel().index(row, 0, parent)
        path = self.sourceModel().filePath(index)
        identity = self._identity(path)
        if identity in self._hidden or self.sourceModel().is_protected(identity):
            return False
        if any(within(root, identity) for root in self._roots):
            return True
        if not any(within(identity, root) for root in self._roots):
            return False
        if identity not in self._audio:
            self._scan(identity, path)
            return False
        return self._audio[identity] != NONE

    def _scan(self, identity, path):
        source = self.sourceModel()
        if identity not in self._pending and not self._stop.is_set() and not source.is_protected(identity):
            self._pending.add(identity)
            epoch, protected = self._epoch, source.protected
            self._pool.submit(lambda: self._stop.is_set() or epoch != self._epoch
                              or self._found.emit(identity, has_audio(path, self._stop, protected), epoch))

    def _remember(self, identity, found, epoch):
        if epoch != self._epoch:
            return
        self._pending.discard(identity)
        if self._audio.get(identity) != found:
            self._audio[identity] = found
            self._settle.start()

    def _check_empty(self):
        for identity, found in list(self._audio.items()):
            if found != OWN and any(within(identity, root) for root in self._roots):
                self._scan(identity, identity)

    def _refilter(self):
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        self._source_changed()

    def _source_changed(self, *args):
        if not self._stop.is_set():
            self._notify.start()

    def _publish_revision(self):
        self._revision += 1
        self.changed.emit()

    def path(self, index):
        return self.sourceModel().filePath(self.mapToSource(index))

    def rescan(self, path):
        """Check a folder and those below it again; each keeps its place until its answer arrives."""
        top = self._identity(path)
        for identity in [top, *(i for i in self._audio if i.startswith(top.rstrip(os.sep) + os.sep))]:
            self._scan(identity, identity)

    def matches(self, index, text):
        """Whether the folder's name holds ``text`` (any case), or that of a folder below it already read."""
        if not text or not index.isValid():
            return True
        # Only folders already read: filtering never makes the tree read more of the disk.
        return name_below(self, index, text.casefold(), lambda current: os.path.basename(self.path(current).rstrip('/\\')))

    def stop(self):
        self._stop.set()
        self._notify.stop()
        self._settle.stop()
        self._recheck.stop()
        self._pool.shutdown(wait=False, cancel_futures=True)
