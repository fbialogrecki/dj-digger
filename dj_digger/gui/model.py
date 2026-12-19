"""Qt-owned table state; external values are always displayed as plain text."""
from itertools import groupby

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QAbstractTableModel,
    QModelIndex,
    Qt,
    Signal,
    Slot,
)

from ..links import SHOP_CATEGORIES

COLUMNS = ('status', 'artist', 'title', 'genre', 'bpm', 'keySignature', 'year', 'label', 'duration', 'stores', 'format', 'comment', 'position')
HEADERS = ('Status', 'Artist', 'Track name', 'Genre', 'BPM', 'Key', 'Year', 'Label', 'Time', 'Stores', 'Format', 'Comment', '#')
# Bulk status changes skip the row flash: a hundred rows lighting up is noise, not feedback.
FLASH_LIMIT = 100
# A played track is not decided on yet; the view mutes it, so the listening history still shows.
STATUS_LABELS = {'new': 'New', 'played': 'Played', 'opened': 'Opened', 'got': 'Owned', 'skip': 'Skipped'}
# How a link category reads in the Stores column and on the store pills; the filter keeps the category.
# Gates already read as their site (Hypeddit, ToneDen ...). The generic words are in the catalogs.
STORE_LABELS = {'soundcloud': 'SoundCloud', 'no-link': 'No link', 'bandcamp': 'Bandcamp', 'beatport': 'Beatport',
                'traxsource': 'Traxsource', 'junodownload': 'Juno Download', 'apple': 'Apple Music', 'shop': 'Shop',
                'gate': 'Gate', 'smartlink': 'Hub', 'streaming': 'Streaming', 'others': 'Others'}


def clock(seconds):
    """m:ss, or h:mm:ss from an hour: a two-hour mix reads 2:20:08, not 140:08."""
    hours, rest = divmod(int(seconds), 3600)
    return f'{hours}:{rest // 60:02d}:{rest % 60:02d}' if hours else f'{rest // 60}:{rest % 60:02d}'


# A hub (smart link) only lists shops and streaming, so beside any of these it is left out.
HUB_HIDDEN_BY = {'soundcloud', 'gate', *SHOP_CATEGORIES}


def store_pairs(row):
    """(name, category) of each store the Stores cell shows: a gate by its site, a hub only when nothing better is there."""
    categories = row.get('stores', '').split(', ')
    pairs = [(name, category) for name, category in zip(row.get('storeNames', row.get('stores', '')).split(', '), categories) if name]
    return [pair for pair in pairs if pair[1] != 'smartlink'] if HUB_HIDDEN_BY.intersection(categories) else pairs


def store_names(row):
    """The stores of a row as its Stores cell names them."""
    return [name for name, _ in store_pairs(row)]


def camelot_order(row):
    """Keys sort around the Camelot wheel (1A, 1B, 2A ...); unknown keys last, by text."""
    code = row.get('camelot', '')
    return (0, int(code[:-1]), code[-1], '') if code else (1, 0, '', str(row.get('keySignature', '')).casefold())


class TrackModel(QAbstractTableModel):
    changed = Signal()
    storesChanged = Signal()
    columnContentsChanged = Signal()
    # Any change to the rows themselves (a new list, an update or a patch), emitted within the call that makes it.
    rowsChanged = Signal()
    # Track key -> new status, for rows whose status just changed.
    statusFlashed = Signal('QVariantMap')

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.visible = []
        self.selected = set()
        self.search = ''
        # Store names (as the Stores column shows them) and statuses to keep; empty keeps all.
        self.store_filter = set()
        self.statuses = set()
        # BPM bounds (0 = open), Camelot codes to keep and a genre fragment.
        self.bpm = (0.0, 0.0)
        self.key_codes = set()
        self.genre = ''
        self.sort_column = -1
        self.reverse = False
        # Range selection grows from the anchor; the keyboard row is the cursor. Both are track keys,
        # so a sort or a filter never leaves them on another track.
        self.anchor = ''
        self.cursor = ''
        # The keyboard row's source row number: which copy of a repeated track it is on.
        self.cursor_position = 0
        # Counts selection changes, so a queue step can tell the person picked something meanwhile.
        self.selection_serial = 0
        self.progress = {}
        self.key_notation = 'camelot'
        # Bindings read counts and stores many times per change; each is computed once per change.
        self._cache = {}

    def _changed(self, stores=False, selection=False):
        # Store counts read only the rows' store fields, so they go with ``stores`` alone; row totals ignore the selection.
        kept = () if stores else ('stores', 'content') if selection else ('stores',)
        self._cache = {name: value for name, value in self._cache.items() if name in kept}
        if stores:
            self.storesChanged.emit()
        self.changed.emit()

    def _cached(self, name, compute):
        if name not in self._cache:
            self._cache[name] = compute()
        return self._cache[name]

    def roleNames(self):
        return {Qt.DisplayRole: b'display', Qt.UserRole: b'trackKey', Qt.UserRole + 1: b'chosen',
                Qt.UserRole + 2: b'status', Qt.UserRole + 3: b'progress', Qt.UserRole + 4: b'local',
                Qt.UserRole + 5: b'camelot', Qt.UserRole + 6: b'stores', Qt.UserRole + 7: b'manual',
                Qt.UserRole + 8: b'youtubeApi'}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.visible):
            return None
        row = self.visible[index.row()]
        if role == Qt.UserRole:
            return row['key']
        if role == Qt.UserRole + 1:
            return row['key'] in self.selected
        if role == Qt.UserRole + 2:
            return row['status']
        if role == Qt.UserRole + 3:
            return self.progress.get(row['key'], -1.0)
        if role == Qt.UserRole + 4:
            return bool(row.get('local'))
        if role == Qt.UserRole + 5:
            return row.get('camelot', '')
        if role == Qt.UserRole + 6:
            return ', '.join(category for _, category in store_pairs(row))
        if role == Qt.UserRole + 7:
            return bool(row.get('manual'))
        if role == Qt.UserRole + 8:
            return bool(row.get('youtubeApi'))
        if role == Qt.DisplayRole:
            return self.text(row, COLUMNS[index.column()])
        return None

    def text(self, row, name):
        value = row.get(name, '')
        if name == 'status':
            if row['key'] in self.progress:
                # -1 is the batch's "settled without a file"; the bar hides, the cell says so.
                done = self.progress[row['key']]
                return self.tr('✗ Failed') if done < 0 else f"{done * 100:.0f}%"
            label = STATUS_LABELS.get(value, value)
            return self.tr(label) if label else ''
        if name == 'stores':
            return ', '.join(self.store_label(store) for store in store_names(row))
        if name == 'duration':
            return clock(int(value or 0) // 1000)
        if name == 'bpm' and value != '':
            return f'{float(value):.1f}'.removesuffix('.0')
        if name == 'keySignature':
            return row.get('camelot' if self.key_notation == 'camelot' else 'classicKey') or str(value)
        return str(value)

    def store_label(self, name):
        return self.tr(STORE_LABELS.get(name, name))

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.tr(HEADERS[section])
        return super().headerData(section, orientation, role)

    @Slot(int, result=str)
    def headerName(self, column):
        return self.headerData(column, Qt.Horizontal) if 0 <= column < len(COLUMNS) else ''

    @Slot(int, result='QStringList')
    def columnTexts(self, column):
        """Distinct displayed values for measuring all filtered rows once per content change."""
        if not 0 <= column < len(COLUMNS):
            return []
        name = COLUMNS[column]
        if name == 'stores':
            return list({', '.join(self.store_label(label) for label, category in store_pairs(row) if category != 'no-link')
                         for row in self.visible})
        values = {self.text(row, name) for row in self.visible}
        if name == 'status':
            values.update(('100%', self.tr('✗ Failed')))
        return list(values)

    def replace(self, rows):
        self.rows = rows
        self.progress.clear()
        self.selected.intersection_update(r['key'] for r in rows)
        self.refilter(stores=True)
        self.rowsChanged.emit()
        self.columnContentsChanged.emit()

    def update_progress(self, updates):
        self.progress.update(updates)
        for i, row in enumerate(self.visible):
            if row['key'] in updates:
                self.dataChanged.emit(self.index(i, 0), self.index(i, len(COLUMNS)-1))

    def patch_rows(self, patches):
        """Patch all occurrences of a key. The visible list refers to the same row dictionaries."""
        fields = set()
        flashed = {}
        for row in self.rows:
            patch = patches.get(row['key'])
            if patch:
                fields.update(patch)
                if 'status' in patch and row['status'] != patch['status'] and patch['status'] != 'played':
                    flashed[row['key']] = patch['status']
                row.update(patch)
        if not fields:
            return
        stores = not fields.isdisjoint(('stores', 'storeNames'))
        if (self.statuses and 'status' in fields or self.filtering() and fields != {'status'}
                or self.sort_column >= 0 and fields.intersection((COLUMNS[self.sort_column], 'artist', 'title'))):
            self.refilter(stores)
        else:
            for index, row in enumerate(self.visible):
                if row['key'] in patches:
                    self.dataChanged.emit(self.index(index, 0), self.index(index, len(COLUMNS) - 1))
            self._changed(stores)
        self.rowsChanged.emit()
        if 0 < len(flashed) <= FLASH_LIMIT:
            self.statusFlashed.emit(flashed)

    def update_rows(self, rows):
        changed = set(self.progress)
        self.progress.clear()
        if [r['key'] for r in rows] != [r['key'] for r in self.rows]:
            self.replace(rows)
            return
        changed.update(a['key'] for a, b in zip(self.rows, rows) if a != b)
        # Starting a track takes its "new" away; that is not a decision worth a flash.
        flashed = {b['key']: b['status'] for a, b in zip(self.rows, rows) if a['status'] != b['status'] and b['status'] != 'played'}
        self.rows = rows
        if self.filtering() or self.sort_column >= 0:
            self.refilter(stores=True)
        else:
            self.visible = list(rows)
            for i, row in enumerate(self.visible):
                if row['key'] in changed:
                    self.dataChanged.emit(self.index(i, 0), self.index(i, len(COLUMNS)-1))
            self._changed(stores=True)
        if changed:
            self.rowsChanged.emit()
            self.columnContentsChanged.emit()
        if 0 < len(flashed) <= FLASH_LIMIT:
            self.statusFlashed.emit(flashed)

    def filtering(self):
        return bool(self.search or self.store_filter or self.statuses or any(self.bpm) or self.key_codes or self.genre)

    def keep(self, row, tokens):
        bpm = float(row.get('bpm') or 0)
        low, high = self.bpm
        return (all(t in row['search'].casefold() for t in tokens)
                and (not self.store_filter or not self.store_filter.isdisjoint(store_names(row)))
                and (not self.statuses or row['status'] in self.statuses)
                and (not low or bpm >= low) and (not high or 0 < bpm <= high)
                and (not self.key_codes or row.get('camelot', '') in self.key_codes)
                and self.genre in str(row.get('genre', '')).casefold())

    def refilter(self, stores=False):
        tokens = self.search.casefold().split()
        visible = [r for r in self.rows if self.keep(r, tokens)]
        if self.sort_column >= 0:
            name = COLUMNS[self.sort_column]
            numeric = name in {'bpm', 'duration', 'year', 'position'}
            order = camelot_order if name == 'keySignature' else (lambda r: float(r.get(name) or 0)) if numeric \
                else (lambda r: str(r.get(name, '')).casefold())
            # Ties keep artist, then title order in either direction (Python's sort is stable).
            visible.sort(key=lambda r: (str(r.get('artist', '')).casefold(), str(r.get('title', '')).casefold()))
            visible.sort(key=order, reverse=self.reverse)
        self.beginResetModel()
        self.visible = visible
        self.endResetModel()
        self._changed(stores)

    def store_counts(self):
        counts, categories = {}, {}
        for row in self.rows:
            for store, category in store_pairs(row):
                counts[store] = counts.get(store, 0) + 1
                categories[store] = category
        return [dict(name=name, label=self.store_label(name), count=count, category=categories[name])
                for name, count in sorted(counts.items(), key=lambda item: -item[1])]

    def content_counts(self):
        """Totals over all rows and the filtered ones, which a click leaves as they are."""
        return dict(visible=len(self.visible), total=len(self.rows),
                    got=sum(r['status'] == 'got' for r in self.rows), skipped=sum(r['status'] == 'skip' for r in self.rows),
                    visibleFiles=sum(bool(r.get('media')) for r in self.visible),
                    visibleExportable=sum(bool(r.get('exportable', r.get('local'))) for r in self.visible),
                    visibleApi=sum(bool(r.get('youtubeApi')) for r in self.visible))

    def summary(self):
        content = self._cached('content', self.content_counts)
        return dict({name: content[name] for name in ('visible', 'total', 'got', 'skipped')}, selected=len(self.keys()))

    stores = Property('QVariantList', lambda self: self._cached('stores', self.store_counts), notify=storesChanged)
    counts = Property('QVariantMap', lambda self: self._cached('counts', self.summary), notify=changed)
    sortColumn = Property(int, lambda self: self.sort_column, notify=changed)
    sortReverse = Property(bool, lambda self: self.reverse, notify=changed)
    # The keyboard row's index among the visible rows; -1 without one or while its track is filtered out.
    cursorRow = Property(int, lambda self: self._cached('cursor', self.cursor_row), notify=changed)

    def row_of(self, key):
        return next((i for i, r in enumerate(self.visible) if r['key'] == key), -1) if key else -1

    def occurrence_row(self, key, position):
        return next((i for i, r in enumerate(self.visible) if r['key'] == key and r.get('position') == position), -1)

    def cursor_row(self):
        """The keyboard row's own copy of its track, else the track's first visible copy."""
        row = self.occurrence_row(self.cursor, self.cursor_position)
        return row if row >= 0 else self.row_of(self.cursor)

    def play_request(self):
        """The visible index to start and every visible row's source number, for the backend's queue.

        Play starts the first selected track as before, but on the copy the keyboard row is on."""
        index = next((i for i, r in enumerate(self.visible) if r['key'] in self.selected), -1)
        if index < 0:
            return {}
        cursor = self.cursor_row()
        if cursor >= 0 and self.visible[cursor]['key'] == self.visible[index]['key']:
            index = cursor
        positions = [r.get('position') for r in self.visible]
        return dict(position=index, positions=positions) if None not in positions else dict(position=index)

    def follow(self, previous_key, previous_position, key, position):
        """Move a selection of only the finished occurrence to the next one; its visible row, or -1."""
        if self.selected != {previous_key} or (self.cursor, self.cursor_position) != (previous_key, previous_position):
            return -1
        row = self.occurrence_row(key, position)
        if row >= 0:
            before = set(self.selected)
            self.selected, self.anchor, self.cursor, self.cursor_position = {key}, key, key, position
            self.selection_changed(before)
        return row

    @Slot(str, 'QVariantMap')
    def filter(self, text, options):
        """Search text plus ``options``: stores, statuses and keys (lists), bpmMin, bpmMax and genre."""
        self.search = text
        self.store_filter = set(options.get('stores') or ())
        self.statuses = set(options.get('statuses') or ())
        self.bpm = (float(options.get('bpmMin') or 0), float(options.get('bpmMax') or 0))
        self.key_codes = set(options.get('keys') or ())
        self.genre = str(options.get('genre') or '').casefold().strip()
        self.refilter()
        self.columnContentsChanged.emit()

    @Slot(str)
    def setKeyNotation(self, notation):
        if notation not in ('camelot', 'classic') or notation == self.key_notation:
            return
        self.key_notation = notation
        column = COLUMNS.index('keySignature')
        if self.visible:
            self.dataChanged.emit(self.index(0, column), self.index(len(self.visible) - 1, column), [Qt.DisplayRole])
            self.columnContentsChanged.emit()

    @Slot(int)
    def sortBy(self, column):
        """A new column sorts ascending, the second click descending, the third back to source order."""
        if self.sort_column != column:
            self.sort_column, self.reverse = column, False
        elif not self.reverse:
            self.reverse = True
        else:
            self.sort_column, self.reverse = -1, False
        self.refilter()

    @Slot(int, bool)
    def setSort(self, column, reverse):
        """Restores a saved sort; a column out of range means source order."""
        self.sort_column, self.reverse = (column, bool(reverse)) if 0 <= column < len(COLUMNS) else (-1, False)
        self.refilter()

    @Slot(int, bool, bool)
    def select(self, row, toggle=False, extend=False):
        """Click, Ctrl (toggle), Shift (anchor..row replaces the selection) or Ctrl+Shift (adds anchor..row)."""
        if not 0 <= row < len(self.visible):
            return
        before = set(self.selected)
        key = self.visible[row]['key']
        if extend:
            # Without a visible anchor (after Select all, a filter or in a new view) the range starts at the cursor.
            anchor = self.row_of(self.anchor)
            if anchor < 0:
                anchor = self.row_of(self.cursor)
                anchor = row if anchor < 0 else anchor
                self.anchor = self.visible[anchor]['key']
            span = {r['key'] for r in self.visible[min(row, anchor):max(row, anchor)+1]}
            self.selected = self.selected | span if toggle else span
        elif toggle:
            self.selected = self.selected ^ {key}
            self.anchor = key
        else:
            self.selected = {key}
            self.anchor = key
        self.cursor, self.cursor_position = key, self.visible[row].get('position', 0)
        self.selection_changed(before)

    @Slot()
    def selectAll(self):
        before = set(self.selected)
        self.selected = {r['key'] for r in self.visible}
        if self.row_of(self.cursor) < 0 and self.visible:
            self.cursor, self.cursor_position = self.visible[0]['key'], self.visible[0].get('position', 0)
        self.anchor = self.cursor
        self.selection_changed(before)

    @Slot()
    def invertSelection(self):
        """Select the visible rows that are not selected; hidden rows drop out of the selection."""
        before = set(self.selected)
        self.selected = {r['key'] for r in self.visible} - self.selected
        self.selection_changed(before)

    @Slot()
    def clearSelection(self):
        before = set(self.selected)
        self.selected = set()
        self.selection_changed(before)

    def selection_changed(self, before):
        # Only rows whose selection flipped repaint, with one signal per contiguous run of them.
        flipped = before ^ self.selected
        self.selection_serial += 1
        if flipped:
            for hit, run in groupby(enumerate(self.visible), key=lambda item: item[1]['key'] in flipped):
                if hit:
                    run = list(run)
                    self.dataChanged.emit(self.index(run[0][0], 0), self.index(run[-1][0], len(COLUMNS)-1), [Qt.UserRole + 1])
        self._changed(selection=True)

    firstSelectedKey = Property(str, lambda self: self._cached(
        'first', lambda: next((r['key'] for r in self.visible if r['key'] in self.selected), '')), notify=changed)

    def selection_kinds(self):
        from ..services.opening import soundcloud_track_url

        content = self._cached('content', self.content_counts)
        picked = [r for r in self.visible if r['key'] in self.selected]
        # Each track once: a repeated track is one decision and one file.
        tracks = list({r['key']: r for r in picked}.values())
        return dict(files=sum(bool(r.get('media')) for r in picked), visibleFiles=content['visibleFiles'],
                    soundcloud=bool(picked) and all(soundcloud_track_url(r.get('url')) for r in picked),
                    tracks=len(tracks), sources=sum(not r.get('media') for r in tracks),
                    withFile=sum(bool(r.get('local')) for r in tracks),
                    analyzable=sum(bool(r.get('analyzable', r.get('local'))) for r in tracks),
                    exportable=sum(bool(r.get('exportable', r.get('local'))) for r in tracks),
                    visibleExportable=content['visibleExportable'],
                    assigned=sum(bool(r.get('assigned')) for r in tracks),
                    # Rows from before these flags existed play as they always did.
                    playable=sum(r.get('playable', True) is not False for r in tracks),
                    # YouTube API videos: their titles and links stay in the app (§10.5).
                    api=sum(bool(r.get('youtubeApi')) for r in tracks),
                    visibleApi=content['visibleApi'],
                    # Tracks the store search may look up, and tracks with a saved store result to review.
                    storeSearch=sum(bool(r.get('storeSearch')) for r in tracks),
                    storeSaved=sum(bool(r.get('storeSaved')) for r in tracks),
                    # One track with a page at Spotify, TIDAL or YouTube to open (open_provider).
                    provider=tracks[0].get('provider', '') if len(tracks) == 1 and tracks[0].get('openable')
                    and tracks[0].get('provider') not in (None, 'soundcloud') else '')

    selectionKinds = Property('QVariantMap', lambda self: self._cached('selectionKinds', self.selection_kinds), notify=changed)

    def keys(self):
        return [r['key'] for r in self.visible if r['key'] in self.selected]

    def selected_rows(self):
        """The selected tracks, each once, in visible order."""
        return list({r['key']: r for r in self.visible if r['key'] in self.selected}.values())


class StoreResults(QAbstractListModel):
    """The store search results the review dialog lists, one track and store per row, as plain values.
    A decision changes its own row, so the list keeps its place and focus."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []

    def roleNames(self):
        return {Qt.UserRole: b'entry'}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role=Qt.UserRole):
        return self.items[index.row()] if index.isValid() and index.row() < len(self.items) and role == Qt.UserRole else None

    def replace(self, items):
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def update(self, row, **values):
        self.items[row] = dict(self.items[row], **values)
        self.dataChanged.emit(self.index(row), self.index(row), [Qt.UserRole])
