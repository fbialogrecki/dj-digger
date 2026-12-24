"""Qt-owned table state; external values are always displayed as plain text."""
from collections import Counter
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
# In the table a gate reads as its site (Hypeddit ...). The generic words are in the catalogs.
STORE_LABELS = {'soundcloud': 'SoundCloud', 'no-link': 'No link', 'bandcamp': 'Bandcamp', 'beatport': 'Beatport',
                'traxsource': 'Traxsource', 'junodownload': 'Juno Download', 'apple': 'Apple Music', 'shop': 'Shop',
                'gate': 'Gate', 'smartlink': 'Hub', 'streaming': 'Streaming', 'others': 'Others'}


def clock(seconds):
    """m:ss, or h:mm:ss from an hour: a two-hour mix reads 2:20:08, not 140:08."""
    hours, rest = divmod(int(seconds), 3600)
    return f'{hours}:{rest // 60:02d}:{rest % 60:02d}' if hours else f'{rest // 60}:{rest % 60:02d}'


# What the "Download / add to cart" button does with each category it can act on.
DOWNLOAD_CATEGORIES = {'gate', 'soundcloud'}
CART_CATEGORIES = {'bandcamp', 'beatport'}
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


# What each role after Qt.DisplayRole reads from a row, numbered from Qt.UserRole in this order.
ROLES = {
    b'trackKey': lambda model, row: row['key'],
    b'chosen': lambda model, row: row['key'] in model.selected,
    b'status': lambda model, row: row['status'],
    b'progress': lambda model, row: model.progress.get(row['key'], -1.0),
    b'local': lambda model, row: bool(row.get('local')),
    b'camelot': lambda model, row: row.get('camelot', ''),
    b'stores': lambda model, row: ', '.join(category for _, category in store_pairs(row)),
    b'manual': lambda model, row: bool(row.get('manual')),
    b'youtubeApi': lambda model, row: bool(row.get('youtubeApi')),
}
ROLE_READERS = dict(enumerate(ROLES.values(), Qt.UserRole))


class TrackModel(QAbstractTableModel):
    changed = Signal()
    storesChanged = Signal()
    columnContentsChanged = Signal()
    statusContentsChanged = Signal()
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
        # Store categories and statuses to keep; empty keeps all.
        self.store_filter = set()
        self.statuses = set()
        # BPM bounds (0 = open), Camelot codes to keep and a genre fragment.
        self.bpm = (0.0, 0.0)
        self.key_codes = set()
        self.genre = ''
        self.sort_column = -1
        self._columns_moved = False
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
        kept = () if stores else ('stores', 'content', 'pending') if selection else ('stores',)
        self._cache = {name: value for name, value in self._cache.items() if name in kept}
        if stores:
            self.storesChanged.emit()
        self.changed.emit()

    def _cached(self, name, compute):
        if name not in self._cache:
            self._cache[name] = compute()
        return self._cache[name]

    def roleNames(self):
        return {Qt.DisplayRole: b'display', **dict(enumerate(ROLES, Qt.UserRole))}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.visible):
            return None
        row = self.visible[index.row()]
        if role == Qt.DisplayRole:
            return self.text(row, COLUMNS[index.column()])
        read = ROLE_READERS.get(role)
        return read(self, row) if read else None

    def text(self, row, name):
        value = row.get(name, '')
        if name == 'status':
            if row['key'] in self.progress:
                # -1 is the batch's "settled without a file"; the bar hides, the cell says so.
                done = self.progress[row['key']]
                return self.tr('✗ Failed') if done < 0 else f"{done * 100:.0f}%"
            return self.status_label(value)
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

    def status_label(self, status):
        return self.tr(STATUS_LABELS.get(status, status)) if status else ''

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.tr(HEADERS[section])
        return super().headerData(section, orientation, role)

    @Slot(int, result=str)
    def headerName(self, column):
        return self.headerData(column, Qt.Horizontal) if 0 <= column < len(COLUMNS) else ''

    @Slot(result=str)
    def longestPosition(self):
        return str(max((r.get('position', 0) for r in self.visible), default=0) or '')

    @Slot(int, result='QStringList')
    def columnTexts(self, column):
        """Distinct displayed values for measuring all filtered rows once per content change."""
        if not 0 <= column < len(COLUMNS):
            return []
        name = COLUMNS[column]
        if name == 'stores':
            return list({', '.join(self.store_label(label) for label, category in store_pairs(row) if category != 'no-link')
                         for row in self.visible})
        if name == 'status' and not self.progress:
            values = {self.status_label(s) for s in {row['status'] for row in self.visible}}
        else:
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
        self.repaint(updates)

    def patch_rows(self, patches):
        """Patch all occurrences of a key. The visible list refers to the same row dictionaries."""
        before = self.visible
        fields = set()
        flashed = {}
        status_changed = False
        for row in self.rows:
            patch = patches.get(row['key'])
            if patch:
                fields.update(patch)
                if 'status' in patch and row['status'] != patch['status']:
                    status_changed = True
                    if patch['status'] != 'played':
                        flashed[row['key']] = patch['status']
                row.update(patch)
        if not fields:
            return
        stores = not fields.isdisjoint(('stores', 'storeNames'))
        if (self.statuses and 'status' in fields or self.filtering() and fields != {'status'}
                or self.sort_column >= 0 and fields.intersection((COLUMNS[self.sort_column], 'artist', 'title'))):
            self.refilter(stores)
        else:
            self.repaint(patches)
            self._changed(stores)
        self.rowsChanged.emit()
        if fields != {'status'} or (self.statuses and before != self.visible):
            self.columnContentsChanged.emit()
        elif status_changed:
            self.statusContentsChanged.emit()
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
            self.repaint(changed)
            self._changed(stores=True)
        if changed:
            self.rowsChanged.emit()
            self.columnContentsChanged.emit()
        if 0 < len(flashed) <= FLASH_LIMIT:
            self.statusFlashed.emit(flashed)

    def filtering(self):
        return bool(self.search or self.store_filter or self.statuses or any(self.bpm) or self.key_codes or self.genre)

    def keep(self, row, tokens):
        if tokens:
            search = row['search'].casefold()
            for token in tokens:
                if token not in search:
                    return False
        low, high = self.bpm
        bpm = float(row.get('bpm') or 0) if low or high else 0
        return ((not self.store_filter or not self.store_filter.isdisjoint(c for _, c in store_pairs(row)))
                and (not self.statuses or row['status'] in self.statuses)
                and (not low or bpm >= low) and (not high or 0 < bpm <= high)
                and (not self.key_codes or row.get('camelot', '') in self.key_codes)
                and (not self.genre or self.genre in str(row.get('genre', '')).casefold()))

    @Slot()
    def noteColumnMove(self):
        # Qt 6.11 can retain its row mapping even after a column moves back.
        self._columns_moved = True

    def _filter_ranges(self, visible):
        """Only insert or remove occurrences if the shorter result is a subsequence."""
        if len(visible) == len(self.visible):
            return all(a is b for a, b in zip(self.visible, visible))
        if self._columns_moved:
            return False
        adding = len(visible) > len(self.visible)
        shorter, longer = (self.visible, visible) if adding else (visible, self.visible)
        ranges = []
        matched = start = 0
        for i, row in enumerate(longer):
            if matched < len(shorter) and row is shorter[matched]:
                if i > start:
                    ranges.append((start, i))
                start = i + 1
                matched += 1
            elif i == start and len(ranges) == 16:  # Bound list shifts and Qt notifications for scattered results.
                return False
        if matched != len(shorter):
            return False
        if start < len(longer):
            ranges.append((start, len(longer)))
        if adding:
            for start, stop in ranges:
                self.beginInsertRows(QModelIndex(), start, stop - 1)
                self.visible[start:start] = visible[start:stop]
                self.endInsertRows()
        else:
            for start, stop in reversed(ranges):
                self.beginRemoveRows(QModelIndex(), start, stop - 1)
                del self.visible[start:stop]
                self.endRemoveRows()
        return True

    def refilter(self, stores=False, *, filter_change=False):
        tokens = self.search.casefold().split()
        visible = [r for r in self.rows if self.keep(r, tokens)] if self.filtering() else list(self.rows)
        if self.sort_column >= 0:
            name = COLUMNS[self.sort_column]
            numeric = name in {'bpm', 'duration', 'year', 'position'}
            order = camelot_order if name == 'keySignature' else (lambda r: float(r.get(name) or 0)) if numeric \
                else (lambda r: str(r.get(name, '')).casefold())
            # Ties keep artist, then title order in either direction (Python's sort is stable).
            visible.sort(key=lambda r: (str(r.get('artist', '')).casefold(), str(r.get('title', '')).casefold()))
            visible.sort(key=order, reverse=self.reverse)
        if not filter_change or not self._filter_ranges(visible):
            self.beginResetModel()
            self.visible = visible
            self.endResetModel()
            self._columns_moved = False  # TableView cleared its row mapping in onModelReset.
        self._changed(stores)

    def store_counts(self):
        """The store filter's entries: one per category, so every gate site counts under "Gate"."""
        return [dict(name=name, label=self.store_label(name), count=count, category=name)
                for name, count in Counter(category for row in self.rows
                                           for category in {c for _, c in store_pairs(row)}).most_common()]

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
            self.anchor, self.cursor, self.cursor_position = key, key, position
            self.set_selection({key})
        return row

    @Slot(str, 'QVariantMap')
    def filter(self, text, options):
        """Search text plus ``options``: stores, statuses and keys (lists), bpmMin, bpmMax and genre."""
        stores = set(options.get('stores') or ())
        statuses = set(options.get('statuses') or ())
        bpm = (float(options.get('bpmMin') or 0), float(options.get('bpmMax') or 0))
        keys = set(options.get('keys') or ())
        genre = str(options.get('genre') or '').casefold().strip()
        if (text == self.search and stores == self.store_filter and statuses == self.statuses
                and bpm == self.bpm and keys == self.key_codes and genre == self.genre):
            return
        self.search, self.store_filter, self.statuses = text, stores, statuses
        self.bpm, self.key_codes, self.genre = bpm, keys, genre
        self.refilter(filter_change=True)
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
        key = self.visible[row]['key']
        previous, self.cursor, self.cursor_position = self.cursor, key, self.visible[row].get('position', 0)
        if extend:
            # Without a visible anchor (after Select all, a filter or in a new view) the range starts at the cursor.
            anchor = self.row_of(self.anchor)
            if anchor < 0:
                anchor = self.row_of(previous)
                anchor = row if anchor < 0 else anchor
                self.anchor = self.visible[anchor]['key']
            span = {r['key'] for r in self.visible[min(row, anchor):max(row, anchor)+1]}
            self.set_selection(self.selected | span if toggle else span)
        else:
            self.anchor = key
            self.set_selection(self.selected ^ {key} if toggle else {key})

    @Slot()
    def selectAll(self):
        if self.row_of(self.cursor) < 0 and self.visible:
            self.cursor, self.cursor_position = self.visible[0]['key'], self.visible[0].get('position', 0)
        self.anchor = self.cursor
        self.set_selection({r['key'] for r in self.visible})

    @Slot()
    def invertSelection(self):
        """Select the visible rows that are not selected; hidden rows drop out of the selection."""
        self.set_selection({r['key'] for r in self.visible} - self.selected)

    @Slot()
    def clearSelection(self):
        self.set_selection(set())

    def set_selection(self, keys):
        """Select exactly ``keys``. Set the cursor first: the change signal makes the window read it."""
        flipped, self.selected = self.selected ^ keys, keys
        self.selection_serial += 1
        self.repaint(flipped, [Qt.UserRole + 1])
        self._changed(selection=True)

    def repaint(self, keys, roles=()):
        """Announce the visible rows of ``keys``, one signal per contiguous run; no roles means all of them."""
        if keys:
            for hit, run in groupby(enumerate(self.visible), key=lambda item: item[1]['key'] in keys):
                if hit:
                    run = list(run)
                    self.dataChanged.emit(self.index(run[0][0], 0), self.index(run[-1][0], len(COLUMNS)-1), roles)

    def picked(self):
        """The visible selected rows, a repeated track once per copy."""
        return [r for r in self.visible if r['key'] in self.selected]

    firstSelectedKey = Property(str, lambda self: self._cached(
        'first', lambda: next((r['key'] for r in self.visible if r['key'] in self.selected), '')), notify=changed)

    def selection_kinds(self):
        from ..services.opening import soundcloud_track_url

        content = self._cached('content', self.content_counts)
        picked = self.picked()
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

    def pending(self):
        """The visible tracks still to get, each once: not owned, not skipped, no file here."""
        return list({r['key']: r for r in self.visible if r['status'] not in ('got', 'skip')
                     and not r.get('local') and not r.get('media') and not r.get('youtubeApi')}.values())

    def acquire_plan(self, everything=False):
        """What "Download / add to cart" would act on now, and how: the selection, else every pending track.
        Ticked Gate, SoundCloud, Beatport or Bandcamp set the route; without them the tracks' own stores do."""
        rows = [] if everything else self.selected_rows()
        rows = rows or self._cached('pending', self.pending)
        kinds = self.store_filter & (DOWNLOAD_CATEGORIES | CART_CATEGORIES)
        kinds = kinds or {c for stores in {r.get('stores', '') for r in rows} for c in stores.split(', ')}
        routes = 'download' if kinds <= DOWNLOAD_CATEGORIES else 'cart' if kinds <= CART_CATEGORIES else 'both'
        return dict(keys=[r['key'] for r in rows], routes=routes if rows else 'both')

    def acquire_summary(self):
        plan = self.acquire_plan()
        return dict(count=len(plan['keys']), routes=plan['routes'], pending=len(self._cached('pending', self.pending)))

    acquire = Property('QVariantMap', lambda self: self._cached('acquire', self.acquire_summary), notify=changed)

    def keys(self):
        return [r['key'] for r in self.picked()]

    def selected_rows(self):
        """The selected tracks, each once, in visible order."""
        return list({r['key']: r for r in self.picked()}.values())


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
