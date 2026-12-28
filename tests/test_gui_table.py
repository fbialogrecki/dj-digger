"""Track table: selection, keyboard row, sorting, columns and the QML interactions on top of them."""
import json

import pytest
import qt
from PySide6.QtCore import QObject, QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from qt import row

from dj_digger.gui.bridge import Bridge
from dj_digger.gui.model import COLUMNS, TrackModel


def named(key, title, artist=''):
    return dict(row(key, title), artist=artist)


def test_invert_selection_flips_only_visible_rows(app):
    model = TrackModel()
    model.replace([row('a', 'Alpha'), row('b', 'Beta'), row('c', 'Gamma')])
    model.select(0)
    model.invertSelection()
    assert model.keys() == ['b', 'c']
    model.filter('Beta', {})
    model.invertSelection()
    assert not model.keys() and not model.selected
    model.filter('', {})
    assert not model.keys()
    model.invertSelection()
    assert model.keys() == ['a', 'b', 'c']


def test_shift_selects_the_range_and_ctrl_shift_adds_it(app):
    model = TrackModel()
    model.replace([row(str(i), f'T{i}') for i in range(8)])
    model.select(1)
    model.select(3, False, True)
    assert model.keys() == ['1', '2', '3']
    # A shorter range replaces the longer one instead of piling up.
    model.select(2, False, True)
    assert model.keys() == ['1', '2']
    model.select(6, True, False)
    assert model.keys() == ['1', '2', '6']
    # Ctrl+Shift keeps what was selected and adds anchor..row (the anchor is now 6).
    model.select(7, True, True)
    assert model.keys() == ['1', '2', '6', '7']
    assert model.cursorRow == 7


def test_range_without_a_visible_anchor_starts_at_the_keyboard_row(app):
    model = TrackModel()
    model.replace([row(str(i), f'T{i}') for i in range(6)])
    model.select(4)
    model.selectAll()
    model.select(2, False, True)
    assert model.keys() == ['2', '3', '4']
    # The anchor's track filtered out: the range starts where the keyboard row is.
    model.select(5)
    model.filter('T1 ', {})
    model.filter('', {})
    model.anchor = 'gone'
    model.select(3, False, True)
    assert model.keys() == ['3', '4', '5']
    # Nothing to start from at all: the row itself.
    fresh = TrackModel()
    fresh.replace([row('a', 'A'), row('b', 'B')])
    assert fresh.cursorRow == -1
    fresh.select(1, False, True)
    assert fresh.keys() == ['b'] and fresh.anchor == 'b'


def test_keyboard_row_follows_its_track_through_sort_and_filter(app):
    model = TrackModel()
    model.replace([row('c', 'Charlie'), row('a', 'Alpha'), row('b', 'Beta')])
    model.select(0)
    assert model.cursorRow == 0
    model.sortBy(2)
    assert model.cursorRow == 2 and model.visible[2]['key'] == 'c'
    model.filter('alpha', {})
    assert model.cursorRow == -1
    model.filter('', {})
    assert model.cursorRow == 2
    model.selectAll()
    assert model.cursorRow == 2 and model.anchor == 'c'


def test_search_folds_each_occurrence_once_and_skips_inactive_fields(app):
    class Search(str):
        calls = 0

        def casefold(self):
            Search.calls += 1
            return super().casefold()

    model = TrackModel()
    model.replace([dict(row('a', 'Mix'), search=Search('Straße Mix')) for _ in range(2)])
    model.filter('', {'statuses': ['new']})
    assert Search.calls == 0
    model.filter('MIX STRASSE', {})
    assert Search.calls == 2 and len(model.visible) == 2


def test_sort_cycles_back_to_source_order_with_stable_ties(app):
    model = TrackModel()
    rows = [named('1', 'Zulu', 'B'), named('2', 'Alpha', 'B'), named('3', 'Mike', 'A'), dict(named('4', 'Echo', 'A'), bpm=90)]
    model.replace(rows)
    bpm = COLUMNS.index('bpm')
    model.sortBy(bpm)
    # Equal BPMs fall back to artist, then title, ascending in both directions.
    assert [r['key'] for r in model.visible] == ['4', '3', '2', '1']
    model.sortBy(bpm)
    assert [r['key'] for r in model.visible] == ['3', '2', '1', '4'] and model.sortReverse
    model.sortBy(bpm)
    assert [r['key'] for r in model.visible] == ['1', '2', '3', '4'] and model.sortColumn == -1
    model.setSort(2, True)
    assert [r['key'] for r in model.visible] == ['1', '3', '4', '2']
    model.setSort(99, True)
    assert model.sortColumn == -1 and not model.sortReverse


def test_filter_changes_only_subsequence_ranges_and_preserves_indexes(app, capfd):
    from PySide6.QtCore import QPersistentModelIndex
    from PySide6.QtTest import QAbstractItemModelTester, QSignalSpy

    model = TrackModel()
    QAbstractItemModelTester(model, QAbstractItemModelTester.FailureReportingMode.Warning, model)
    rows = [dict(row('same', name), position=i + 1) for i, name in enumerate(('A', 'B', 'X', 'A', 'B'))]
    model.replace(rows)
    resets = QSignalSpy(model.modelReset)
    events = []
    model.rowsRemoved.connect(lambda _, a, b: events.append((a, b, model.rowCount())))
    model.rowsInserted.connect(lambda _, a, b: events.append((a, b, model.rowCount())))
    kept = QPersistentModelIndex(model.index(3, 12))
    model.filter('A', {})
    assert events == [(4, 4, 4), (1, 2, 2)]
    assert kept.row() == 1 and kept.data() == '4'
    model.filter('a', {})
    assert len(events) == 2 and resets.count() == 0
    model.filter('', {})
    assert events[2:] == [(1, 2, 4), (4, 4, 5)] and kept.row() == 3
    model.filter('A', {})
    model.filter('B', {})
    assert resets.count() == 1 and not kept.isValid()
    model.replace([row(str(i), 'A' if i % 2 else 'B') for i in range(40)])
    events.clear()
    model.filter('', {})
    assert not events and resets.count() == 3
    assert 'FAIL!' not in capfd.readouterr().err


def test_filter_keeps_displayed_occurrences_actions_and_cursor_in_sync(app, tmp_path):
    from PySide6.QtGui import QAccessible

    with qt.desk(tmp_path, width=1800) as ui:
        bridge, qml, table = ui.bridge, ui.qml, ui.item('trackTable')
        model = bridge.table
        view = queue_view(repeat=3)
        rows = view['rows']
        for i, r in enumerate(rows):
            r['search'] = 'hit' if i in (3, 71, 150) else 'other' if i in (2, 72, 152) else 'none'
        rows[71]['status'] = 'skip'
        bridge.receive('view', view)
        model.select(150)
        model.update_progress({'2': .5})
        ui.settle()

        def verify(text, expected):
            model.filter(text, {})
            ui.settle()
            assert model.visible == expected and qml('table.rows') == len(expected)
            if not expected:
                return
            start, end = (int(qml('table.' + name)) for name in ('topRow', 'bottomRow'))
            assert 0 <= start <= end < len(expected)
            for i in range(start, end + 1):
                r = expected[i]
                for column in (0, 2, 12):
                    cell = qml(f'table.itemAtIndex(desktop.model.index({i}, {column}))')
                    assert cell.property('display') == model.text(r, COLUMNS[column])
                    assert cell.property('trackKey') == r['key']
                    assert cell.property('chosen') == (r['key'] in model.selected)
                    assert cell.property('progress') == model.progress.get(r['key'], -1)
                    if column == 0:
                        assert ui.item('statusIcon', cell).isVisible() == (r['status'] == 'skip')

        for scrolled in (False, True):
            if scrolled:
                qml('table.positionViewAtRow(185, TableView.Contain)')
                ui.settle()
                assert qml('table.topRow') > 150
            verify('hit', [rows[3], rows[71], rows[150]])
            verify('other', [rows[2], rows[72], rows[152]])
            verify('absent', [])
            verify('', rows)
        verify('hit', [rows[3], rows[71], rows[150]])
        table.forceActiveFocus()
        assert QAccessible.queryAccessibleInterface(table).text(QAccessible.Description).endswith('selected, 3 of 3')
        ui.key(Qt.Key_Return)
        action, play = bridge.backend.calls[-1]
        assert action == 'play' and play['position'] == 2 and play['positions'] == [4, 72, 151]
        assert play['order'] == ['3', '71', '3']
        bridge.mark('skip')
        assert bridge.backend.calls[-1] == ('mark', dict(keys=['3', '3'], status='skip', generation=4))
        bridge.action('open', True)
        assert bridge.backend.calls[-1][1]['keys'] == play['order']
        ui.key(Qt.Key_Up, Qt.ShiftModifier)
        assert model.keys() == ['3', '71', '3']
        verify('', rows)
        assert play['positions'] == [4, 72, 151]


def test_position_column_sorts_numbers_without_renumbering_filtered_rows(app):
    model = TrackModel()
    model.replace([dict(row('last', 'Title Z'), position=10), dict(row('early', 'Title A'), position=2)])
    column = COLUMNS.index('position')
    model.sortBy(column)
    assert [r['position'] for r in model.visible] == [2, 10]
    model.sortBy(column)
    assert [r['position'] for r in model.visible] == [10, 2]
    model.filter('Title A', {})
    assert model.data(model.index(0, column)) == '2'


def test_selection_repaints_only_the_rows_that_changed(app):
    model = TrackModel()
    model.replace([row(str(i), f'T{i}') for i in range(10)])
    model.select(2)
    spans = []
    model.dataChanged.connect(lambda first, last, roles: spans.append((first.row(), last.row())))
    model.select(5, False, True)
    assert spans == [(3, 5)]
    spans.clear()
    model.select(8, True, False)
    assert spans == [(8, 8)]
    spans.clear()
    model.select(0)
    assert spans == [(0, 0), (2, 5), (8, 8)]


def test_a_files_format_and_comment_come_from_its_probe():
    from dj_digger.services.local_library import media_track

    class Db:
        pending_renames = {}

        def media_values(self, media_id):
            return {}
    metadata = {'bit_rate': 320000, 'duration': 60, 'tags': {'comment': 'Peak\ntime  edit'}}
    track = media_track(Db(), dict(id='m', path='/music/a.mp3', signature='s', metadata_json=json.dumps(metadata)))
    assert track.audio_format == 'MP3 320 kbps' and track.comment == 'Peak time edit'
    unprobed = media_track(Db(), dict(id='m', path='/music/b.flac', signature='s', metadata_json='{}'))
    assert unprobed.audio_format == 'FLAC' and unprobed.comment == ''


def tracks(count, title='Track'):
    return [row(str(i), f'{title} {i}') for i in range(count)]


@pytest.fixture
def ui(app, tmp_path, monkeypatch):
    """Three tracks, with settings from a version that had ten columns."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    (tmp_path / 'config' / 'dj-digger').mkdir(parents=True)
    (tmp_path / 'config' / 'dj-digger' / 'gui.json').write_text(json.dumps({
        'columnWidths': [110, 150, 280, 85, 64, 64, 58, 95, 70, 140], 'hiddenColumns': [3],
        'columnOrder': list(range(10)), 'sortColumn': 2, 'sortReverse': True}), encoding='utf-8')
    with qt.desk(tmp_path, width=1800) as ui:
        # Format and Comment arrive hidden, the sort comes back.
        assert columns(ui, 'hiddenColumns') == [3, 10, 11] and columns(ui, 'columnOrder') == list(range(13))
        assert ui.bridge.table.sort_column == 2 and ui.bridge.table.reverse
        ui.qml('desktop.model.setSort(-1, false)')
        ui.bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=1, rows=tracks(3)))
        ui.settle()
        yield ui


def columns(ui, name):
    return ui.window.property(name).toVariant()


def header(ui, slot, x=40):
    """A point ``x`` px into the header of the column shown ``slot``-th."""
    left = '+'.join(['0', *(f'table.columnWidth({i})' for i in range(slot))])
    return ui.qml(f'header.mapToItem(null, {left} + {x}, 16)').toPoint()


def test_qml_a_dragged_header_moves_its_column(ui):
    window, qml, table = ui.window, ui.qml, ui.bridge.table
    points = header(ui, 0), header(ui, 1), header(ui, 2)
    # The column follows, shaded, and nothing is sorted; Esc puts it back.
    for cancel, order in ((True, [0, 1, 2]), (False, [1, 2, 0])):
        QTest.mousePress(window, Qt.LeftButton, pos=points[0])
        for point in points[1:]:
            QTest.mouseMove(window, point)
            ui.settle()
        assert columns(ui, 'columnOrder')[:3] == [1, 2, 0]
        shades = [ui.item('columnDragShade', qml(f'table.itemAtIndex(desktop.model.index(0, {c}))')) for c in range(3)]
        assert [shade.isVisible() for shade in shades] == [True, False, False]
        if cancel:
            QTest.keyClick(window, Qt.Key_Escape)
        QTest.mouseRelease(window, Qt.LeftButton, pos=points[-1])
        ui.settle()
        assert columns(ui, 'columnOrder')[:3] == order and table.sort_column == -1
    # After a move Qt 6.11 kept a row mapping of the old size, and a longer list aborted the app.
    ui.bridge.receive('view', dict(title='Longer', source='longer', local=True, generation=2, rows=tracks(60)))
    ui.settle()
    assert qml('table.bottomRow') > 3 and columns(ui, 'columnOrder')[:3] == [1, 2, 0]
    # A saved order replaces the current one, and the reset undoes both.
    for change, order in (('resetColumnOrder(); applyColumnOrder([2, 1, 0].concat(allColumns.slice(3)))', [2, 1, 0]), ('resetColumnOrder()', [0, 1, 2])):
        qml(change)
        ui.settle()
        places = [qml(f'table.itemAtIndex(desktop.model.index(0, {c})).x') for c in order]
        assert columns(ui, 'columnOrder')[:3] == order and places == sorted(places)


def test_growing_a_filter_after_moving_a_column_drops_the_qt_row_mapping(app, tmp_path):
    from PySide6.QtTest import QSignalSpy

    with qt.desk(tmp_path) as ui:
        model = ui.bridge.table
        ui.bridge.receive('view', queue_view())
        ui.settle()
        for move in ('table.moveColumn(0, 1); table.moveColumn(1, 0)',
                     'applyColumnOrder([2, 1, 0].concat(allColumns.slice(3)))'):
            model.filter('Track 199', {})
            ui.settle()
            ui.qml(move)
            ui.settle()
            resets = QSignalSpy(model.modelReset)
            for text in ('', 'Track 199', ''):
                model.filter(text, {})
                ui.settle()
                assert resets.count() == 1
                assert ui.qml('table.rows') == (1 if text else 200)
                assert ui.qml('table.itemAtIndex(desktop.model.index(0, 2)).display') == model.visible[0]['title']


def test_qml_columns_sort_resize_fit_and_hide_from_their_headers(ui):
    window, qml, table = ui.window, ui.qml, ui.bridge.table
    QTest.mouseClick(window, Qt.LeftButton, pos=header(ui, 1))
    assert table.sort_column == 1
    # The divider resizes without sorting, and fits its column on a double click.
    edge, before = header(ui, 1, -1), qml('table.columnWidth(0)')
    QTest.mouseMove(window, edge)
    ui.settle()
    QTest.mousePress(window, Qt.LeftButton, pos=edge)
    for step in (18, 36):
        QTest.mouseMove(window, edge + QPoint(step, 0))
    QTest.mouseRelease(window, Qt.LeftButton, pos=edge + QPoint(36, 0))
    ui.settle()
    assert qml('table.columnWidth(0)') > before and table.sort_column == 1
    qml('table.setColumnWidth(1, 222); table.forceLayout()')
    QTest.mouseDClick(window, Qt.LeftButton, pos=header(ui, 2, -3))
    ui.settle()
    assert qml('table.columnWidth(1)') == qml('contentWidth(1)') != 222 and table.sort_column == 1
    # A width saved by an older version never cuts statuses or times short.
    qml('table.setColumnWidth(0, 60); table.setColumnWidth(8, 40); table.forceLayout()')
    assert (qml('table.columnWidth(0)'), qml('table.columnWidth(8)')) == (104, 70)
    # The header's menu hides and shows every column but the title.
    QTest.mouseClick(window, Qt.RightButton, pos=header(ui, 1))
    ui.settle()
    assert qml('columnMenu.visible') and qml('columnMenu.column') == 1
    title, genre, stores = (window.findChild(QObject, f'column-{c}') for c in (2, 3, 9))
    assert [choice.property('checked') for choice in (title, genre, stores)] == [True, False, True]
    assert not title.property('enabled') and genre.property('enabled')
    qml('columnMenu.close(); toggleColumn(9); toggleColumn(2)')
    ui.settle()
    assert columns(ui, 'hiddenColumns') == [3, 10, 11, 9] and qml('table.columnWidth(9)') <= 0 and not stores.property('checked')
    qml('toggleColumn(9); resetColumnWidths()')
    ui.settle()
    assert columns(ui, 'hiddenColumns') == [3, 10, 11] and qml('table.columnWidth(9)') == qml('contentWidth(9)') > 40


def test_qml_rows_are_selected_by_keys_and_by_dragging(app, tmp_path):
    from PySide6.QtGui import QAccessible

    with qt.desk(tmp_path) as ui:
        bridge, qml, table = ui.bridge, ui.qml, ui.item('trackTable')
        bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=1, rows=tracks(60)))
        ui.settle()
        table.forceActiveFocus()
        # Down with no keyboard row starts at the first row; with Shift the range grows and shrinks.
        assert qml('table.keyboardRow') == -1
        for key, modifier, times, selected in ((Qt.Key_Down, Qt.NoModifier, 1, ['0']), (Qt.Key_Down, Qt.ShiftModifier, 2, ['0', '1', '2']),
                                               (Qt.Key_Up, Qt.ShiftModifier, 1, ['0', '1'])):
            ui.key(key, modifier, times)
            assert bridge.table.keys() == selected
        # Screen readers read the keyboard row, its selection and its place from the table.
        for description in ('Track 1, New, selected, 2 of 60', 'Track 1, New, 2 of 60'):
            assert QAccessible.queryAccessibleInterface(table).text(QAccessible.Description) == description
            bridge.table.select(1, True)
        # Press on one row and drag to another: the rows between are selected.
        height = qml('rowHeight')
        pressed, over, released = (table.mapToScene(QPointF(300, height * (r + .5))).toPoint() for r in (4, 5, 7))
        QTest.mousePress(ui.window, Qt.LeftButton, pos=pressed)
        assert bridge.table.keys() == ['4']
        QTest.mouseMove(ui.window, over)
        QTest.mouseMove(ui.window, released)
        QTest.mouseRelease(ui.window, Qt.LeftButton, pos=released)
        assert bridge.table.keys() == ['4', '5', '6', '7'] and qml('table.keyboardRow') == 7
        # Page Down moves by the rows that fit, more of them when rows are compact.
        page = qml('table.pageRows')
        ui.key(Qt.Key_PageDown)
        assert page > 5 and qml('table.keyboardRow') == 7 + page
        ui.window.setProperty('compactRows', True)
        ui.settle()
        assert qml('table.rowHeight') < height and qml('table.pageRows') > page


def test_drag_survives_pooling_and_applies_the_last_filter_after_release(app, tmp_path):
    with qt.desk(tmp_path) as ui:
        table, model = ui.item('trackTable'), ui.bridge.table
        ui.bridge.receive('view', queue_view(120))
        ui.settle()
        table.forceActiveFocus()
        page = int(ui.qml('table.pageRows'))
        point = table.mapToScene(QPointF(300, 14)).toPoint()
        QTest.mousePress(ui.window, Qt.LeftButton, pos=point)
        ui.qml('search.text = "Track 2"; filterTimer.stop(); applyFilters()')
        for i in range(60):
            point = table.mapToScene(QPointF(300 + i, table.height() + 5)).toPoint()
            QTest.mouseMove(ui.window, point)
            QTest.qWait(35)
            if len(model.selected) > 2 * page:
                break
        selected = model.keys()
        assert not model.search and len(selected) > 2 * page
        assert selected == [str(i) for i in range(len(selected))]
        QTest.mouseRelease(ui.window, Qt.LeftButton, pos=point)
        assert ui.wait(lambda: model.search == 'Track 2')
        assert model.keys() == [key for key in selected if '2' in key]


def test_filters_wait_for_the_pressed_row_and_the_original_editor(ui):
    qml, model = ui.qml, ui.bridge.table
    table = ui.item('trackTable')
    model.select(0)
    point = qt.center(qml('table.itemAtIndex(desktop.model.index(0, 2))'))
    QTest.mousePress(ui.window, Qt.LeftButton, pos=point)
    for text in ('1', '2'):
        qml(f'search.text = "{text}"; filterTimer.stop(); applyFilters()')
        assert model.rowCount() == 3
    QTest.mouseRelease(ui.window, Qt.LeftButton, pos=point)
    assert ui.wait(lambda: model.search == '2')
    ui.settle()
    assert not qml('slowClick.running') and model.visible[0]['key'] == '2'
    model.select(0)
    table.forceActiveFocus()
    ui.key(Qt.Key_F2)
    editor = ui.item('cellEditor')
    editor.setProperty('text', 'Renamed')
    qml('resetFilters(true)')
    assert model.search == '2' and model.rowCount() == 1
    qml('search.forceActiveFocus()')
    assert ui.wait(lambda: model.rowCount() == 3)
    assert [call[1] for call in ui.bridge.backend.calls if call[0] == 'rename'] == [
        dict(keys=['2'], field='title', value='Renamed', generation=1)]


def test_qml_playing_selected_and_hovered_rows_are_marked_and_lists_keep_their_place(app, tmp_path):
    with qt.desk(tmp_path) as ui:
        bridge, qml, table = ui.bridge, ui.qml, ui.item('trackTable')
        rows = tracks(60)

        def opened(title, source, generation, local=True):
            bridge.receive('view', dict(title=title, source=source, local=local, generation=generation, rows=rows))
            ui.settle()

        def cell(row, column=0):
            return qml(f'table.itemAtIndex(desktop.model.index({row}, {column}))')

        def shown(name, column=0):
            return [r for r in range(5) if ui.item(name, cell(r, column)).isVisible()]

        def hover(line):
            QTest.mouseMove(ui.window, table.mapToScene(QPointF(300, qml('rowHeight') * (line + .5))).toPoint())
            ui.settle()

        opened('Local', 'fixture', 1)
        bridge.receive('audio', dict(key='1', title='Track 1', playing=True, duration=180, position=3))
        bridge.table.select(1)
        ui.settle()
        # A selected row fills with the accent: its marks take the colour that reads on it, and the
        # status keeps its own colour on a pill.
        assert shown('nowPlayingBar') == shown('playState', 2) == shown('statusPill') == [1]
        filled, text = ui.window.property('rowSelection'), ui.window.property('rowSelectionText')
        assert cell(1).property('color') == filled and ui.item('nowPlayingBar', cell(1)).property('color') == text
        assert ui.item('keyboardRow', cell(1)).property('edge') == text
        # The hover shade lights a plain row, but never stacks under the playing row's tint, where the
        # words would stop being readable.
        bridge.table.clearSelection()
        for row_, lit in ((1, 0), (2, 1)):
            hover(row_)
            assert qml('table.hoverRow') == row_ and ui.item('hoverShade', cell(row_)).property('opacity') == lit
        assert shown('playingTint') == [1]
        # Hover lights the row under the pointer also once the table has scrolled.
        qml('table.contentY = rowHeight * 4')
        ui.settle()
        hover(3)
        assert qml('table.hoverRow') == 7
        # A refresh of the open list keeps its place; another list, or a link summary, which has a file
        # name and no source, opens at its top.
        for title, source, local, stays in (('Local', 'fixture', True, True), ('Other', 'other', True, False), ('summary.csv', '', False, False)):
            qml('table.positionViewAtRow(59, TableView.Contain)')
            ui.settle()
            opened(title, source, 2, local)
            assert (qml('table.topRow') > 30) == stays and (stays or qml('table.topRow') == 0)


def test_autosize_follows_the_field_across_moves_and_restarts(app, tmp_path, monkeypatch):
    from PySide6.QtCore import Slot

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    settings = tmp_path / 'dj-digger' / 'gui.json'
    settings.parent.mkdir()
    order = [12, *range(12)]
    settings.write_text(json.dumps(dict(columnOrder=order, columnWidths=[-1] * 13)))
    rows = [named('a', 'First', 'iiiiiiiiiiiiiiii'), named('b', 'Second', 'WWWWWWWWWW')]
    rows += [named(str(i), 'Other') for i in range(50)]
    rows.append(named('last', 'W' * 95))  # Widest title is outside the viewport and exceeds 600 px.

    class TestBridge(Bridge):
        @Slot()
        def close(self):
            settings.write_text(json.dumps(self._settings))

    for restart in (False, True):
        with qt.desk(tmp_path, width=1024, bridge_class=TestBridge) as ui:
            window, bridge, qml = ui.window, ui.bridge, ui.qml
            bridge.receive('view', dict(source='playlist', title='Set', local=False, rows=rows, generation=1))
            ui.settle()
            assert qml('columnOrder[0]') == 12
            assert qml('table.columnWidth(0)') < qml('table.columnWidth(1)')  # # and Status
            # A title wider than the room elides instead of pushing the other columns away: it takes what
            # they leave, down to 240 px (here they already fill the narrow test window).
            assert qml('cellMetrics.advanceWidth("W".repeat(95)) + 52') > 600
            assert qml('table.columnWidth(columnOrder.indexOf(2))') == 240
            artist = int(qml('columnOrder.indexOf(1)'))
            if restart:
                assert qml(f'table.columnWidth({artist})') == 211
                qml('resetColumnWidths()')
            assert qml(f'table.columnWidth({artist})') >= qml('cellMetrics.advanceWidth("WWWWWWWWWW") + 14')
            assert qml(f'table.columnWidth({artist})') == qml('contentWidth(1)')
            if not restart:
                qml(f'table.setColumnWidth({artist}, 211); table.moveColumn({artist}, 3)')
                ui.settle()
            window.close()
            saved = json.loads(settings.read_text())
            assert saved['columnWidthOverrides'] == ({} if restart else {'1': 211})
            assert saved['columnOrder'][:4] == [12, 0, 2, 1]


def test_fit_leaves_room_for_status_icons_and_header_insets_in_long_languages(app, tmp_path):
    with qt.desk(tmp_path, width=1800) as ui:
        bridge, qml = ui.bridge, ui.qml
        # Short titles and no genre: the title and Genre headers (sorted, with the arrow) are their columns' widest text.
        bridge.receive('view', dict(source='playlist', title='Set', local=False, rows=[row('a', 'T'), dict(row('b', 'T'), status='skip')], generation=1))
        bridge.table.update_progress({'a': -1})
        bridge.table.sortBy(3)
        for language in ('de', 'pl', 'it'):
            bridge.language(language)
            ui.settle()
            qml('measureColumns(); fitAllColumns()')
            ui.settle()
            # The status text starts past the 25 px icon slot, so the longest one ("✗ Fehlgeschlagen") still fits whole.
            cells = json.loads(qml('JSON.stringify(Array.from(table.contentItem.children).filter(c => c.column === 0 && c.visible)'
                                   '.map(c => Array.from(c.children).find(l => l.elide !== undefined && l.visible))'
                                   '.map(l => [l.text, l.implicitWidth, l.width]))'))
            assert {text for text, _, _ in cells} == {bridge.table.text(r, 'status') for r in bridge.table.visible}
            assert all(needed <= width for _, needed, width in cells), (language, cells)
            headers = json.loads(qml('JSON.stringify([0, 2, 3].map(c => header.itemAtCell(Qt.point(c, 0)).children[0])'
                                     '.map(l => [l.text, l.implicitWidth, l.width]))'))
            assert all(needed <= width for _, needed, width in headers), (language, headers)


def queue_view(count=200, repeat=None):
    """A view whose rows carry source row numbers; ``repeat`` makes row 150 a second copy of that row's track."""
    rows = [dict(named(str(i), f'Track {i}', 'Artist'), position=i + 1) for i in range(count)]
    if repeat is not None:
        rows[150] = dict(rows[repeat], position=151)
    return dict(title='Set', source='set', local=False, generation=4, rows=rows)


def advanced(previous, before, key, position, generation=4, source='set'):
    return dict(generation=generation, source=source, previousKey=previous, previousPosition=before, key=key, position=position)


def test_a_queue_step_moves_only_a_lone_selection_of_the_finished_copy(app):
    bridge = Bridge(None, backend_factory=qt.PassiveBackend)
    table = bridge.table
    bridge.receive('view', queue_view(repeat=3))
    followed = []
    bridge.queueFollowed.connect(lambda before, row: followed.append((before, row)))

    def start(row, *, step=None):
        table.select(row)
        bridge.action('play')
        bridge.receive('playLoading', {'key': table.visible[row]['key']})
        bridge.receive('playLoading', {})

    def step(event):
        bridge.receive('playLoading', {'key': event['key']})
        bridge.receive('queueAdvanced', event)
        bridge.receive('playLoading', {})

    # Play submits the clicked copy of a repeated track; the keyboard row stays on it.
    start(150)
    assert bridge.backend.calls[-1][1]['position'] == 150 and len(bridge.backend.calls[-1][1]['positions']) == 200
    assert table.cursorRow == 150
    step(advanced('3', 151, '151', 152))
    assert table.keys() == ['151'] and table.cursorRow == 151 and followed == [(150, 151)]
    # Into a repeated track: the keyboard row lands on the copy that plays, not the first one.
    table.select(149)
    step(advanced('149', 150, '3', 151))
    # Both copies show selected (selection is by track, as statuses and Remove are); the keyboard row tells them apart.
    assert table.selected == {'3'} and table.cursorRow == 150 and (table.cursor, table.cursor_position) == ('3', 151)
    # The same track but another copy selected stays put; so do several rows and another track.
    table.select(3)
    step(advanced('3', 151, '151', 152))
    assert table.selected == {'3'} and table.cursorRow == 3
    table.select(10)
    table.select(11, True)
    step(advanced('10', 11, '11', 12))
    assert table.keys() == ['10', '11']
    table.select(20)
    step(advanced('19', 20, '20', 21))
    assert table.keys() == ['20']
    # Another view generation or source, a pick made while the step loaded, or a filtered-out row keep the selection.
    step(advanced('20', 21, '21', 22, generation=3))
    step(advanced('20', 21, '21', 22, source='other'))
    assert table.keys() == ['20']
    bridge.receive('playLoading', {'key': '21'})
    table.select(20)
    bridge.receive('queueAdvanced', advanced('20', 21, '21', 22))
    bridge.receive('playLoading', {})
    assert table.cursorRow == 20
    table.filter('Track 2', {})
    table.select(table.row_of('20'))
    step(advanced('20', 21, '30', 31))
    assert table.keys() == ['20'] and len(followed) == 2
    # Skipped candidates load in turn; the follow still counts from the first of them.
    table.filter('', {})
    table.select(40)
    bridge.receive('playLoading', {'key': '41'})
    bridge.receive('playLoading', {'key': '42'})
    bridge.receive('queueAdvanced', advanced('40', 41, '42', 43))
    assert table.keys() == ['42'] and followed[-1] == (40, 42)


def test_an_unplayable_queue_entry_is_named_in_a_translated_notice(app):
    from PySide6.QtCore import QTranslator

    bridge = Bridge(None, backend_factory=qt.PassiveBackend)
    bridge.receive('view', queue_view(5))
    notices = []
    bridge.notice.connect(lambda text, level: notices.append((text, level)))
    bridge.receive('queueUnavailable', dict(key='2', position=3))
    # A row of another view, or with the same key at another place, is not named.
    bridge.receive('queueUnavailable', dict(key='2', position=4))
    assert notices == [('Skipped an unplayable track: Artist – Track 2', 'info'), ('Skipped an unplayable track', 'info')]
    translator = QTranslator()
    assert translator.load('dj_digger/gui/translations/pl.qm')
    app.installTranslator(translator)
    try:
        bridge.receive('queueUnavailable', dict(key='2', position=3))
    finally:
        app.removeTranslator(translator)
    assert notices[-1] == ('Pominięto utwór, którego nie da się odtworzyć: Artist – Track 2', 'info')
    assert bridge.message == notices[-1][0]


def test_a_grouped_run_of_unplayable_entries_shows_one_counted_notice_in_any_view_and_direction(app):
    import re
    from types import SimpleNamespace

    bridge = Bridge(SimpleNamespace(retranslate=lambda: None), backend_factory=qt.PassiveBackend)
    table = bridge.table
    bridge.receive('view', queue_view(2000))
    bridge.language('en')
    notices, followed = [], []
    bridge.notice.connect(lambda text, level: notices.append((text, level)))
    bridge.queueFollowed.connect(lambda before, row: followed.append(row))

    def gap(first, position, count, target=None):
        """The backend's sequence for a run of file-less entries: the first loads, one grouped notice, the target."""
        bridge.receive('playLoading', {'key': first})
        bridge.receive('queueUnavailable', dict(key=first, position=position, count=count))
        if target:
            bridge.receive('playLoading', {'key': target[2]})
            bridge.receive('queueAdvanced', advanced(*target))
        bridge.receive('playLoading', {})

    # Forward over three entries: one notice with their number, and the lone selection follows to the target.
    table.select(10)
    gap('11', 12, 3, ('10', 11, '14', 15))
    assert notices == [('Skipped 3 unplayable tracks', 'info')] and bridge.message == notices[-1][0]
    assert table.keys() == ['14'] and followed == [14] and bridge.loadingTrackKey == ''
    # Rearward the first skipped entry is the nearest earlier row; the count is grouped for the language.
    table.select(1500)
    gap('1499', 1500, 1234, ('1500', 1501, '265', 266))
    assert notices[-1] == ('Skipped 1,234 unplayable tracks', 'info')
    assert table.keys() == ['265'] and followed[-1] == 265
    # A run ending the queue changes no selection; another open view shows the same notice and follows nothing.
    gap('266', 267, 5)
    assert notices[-1][0] == 'Skipped 5 unplayable tracks' and table.keys() == ['265']
    bridge.receive('view', dict(queue_view(5), source='other', generation=5))
    table.select(1)
    gap('266', 267, 9998, ('265', 266, '9999', 10000))
    assert notices[-1][0] == 'Skipped 9,998 unplayable tracks' and table.keys() == ['1'] and len(followed) == 2
    assert len(notices) == 4
    try:
        bridge.language('pl')
        for count in (3, 5, 22, 12345):
            bridge.receive('queueUnavailable', dict(key='1', position=2, count=count))
        bridge.language('ru')
        bridge.receive('queueUnavailable', dict(key='1', position=2, count=21))
    finally:
        bridge.language('')
    assert [text for text, _ in notices[4:8]] == [
        'Pominięto 3 utwory, których nie da się odtworzyć', 'Pominięto 5 utworów, których nie da się odtworzyć',
        'Pominięto 22 utwory, których nie da się odtworzyć', notices[7][0]]
    assert re.fullmatch(r'Pominięto 12\D345 utworów, których nie da się odtworzyć', notices[7][0])
    assert notices[8][0] == 'Пропущен 21 трек, который не удаётся воспроизвести'


def test_the_table_scrolls_with_a_queue_step_only_while_the_finished_row_is_in_sight(app, tmp_path):
    with qt.desk(tmp_path) as ui:
        bridge, qml, settle = ui.bridge, ui.qml, ui.settle
        bridge.receive('view', queue_view())

        def step(previous, key):
            bridge.receive('playLoading', {'key': key})
            bridge.receive('queueAdvanced', advanced(previous, int(previous) + 1, key, int(key) + 1))
            bridge.receive('playLoading', {})
            settle()

        settle()
        bottom = qml('table.bottomRow')
        assert 5 < bottom < 150
        # The finished track is the last row in sight: the view moves on with the selection.
        qml(f'desktop.model.select({bottom}, false, false)')
        step(str(bottom), str(bottom + 1))
        assert qml('table.bottomRow') == bottom + 1 and qml('table.keyboardRow') == bottom + 1
        # Scrolled away from it, the selection still follows but the view stays where the person left it.
        qml('table.contentY = 120 * table.rowHeight')
        settle()
        top = qml('table.topRow')
        step(str(bottom + 1), str(bottom + 2))
        assert bridge.table.keys() == [str(bottom + 2)] and qml('table.topRow') == top


def test_store_badges_show_their_names_as_plain_text(app, tmp_path):
    name = '<b>Gate</b> & Co'
    with qt.desk(tmp_path) as ui:
        bridge, qml = ui.bridge, ui.qml
        bridge.receive('view', dict(source='playlist', title='Set', local=False, generation=1,
                                    rows=[dict(row('a', 'T'), stores='gate', storeNames=name)]))
        ui.settle()
        found = json.loads(qml(f'JSON.stringify((function find(item) {{ let out = []; for (let c of item.children) {{'
                               f' if (c.visible && c.text === {json.dumps(name)} && c.textFormat !== undefined)'
                               ' out.push([c.textFormat, c.implicitWidth, badgeMetrics.advanceWidth(c.text)]);'
                               ' out = out.concat(find(c)) } return out })(table.contentItem))'))
        assert found and all(text_format == 0 and abs(width - advance) < 1 for text_format, width, advance in found), found


def counted(model, name):
    """Calls of the model's ``name`` method from now on."""
    calls, method = [], getattr(model, name)
    setattr(model, name, lambda *args: calls.append(args) or method(*args))
    return calls


def test_a_status_patch_keeps_the_store_counts_and_a_store_patch_renews_them(app):
    model = TrackModel()
    model.replace([named('a', 'One'), dict(named('b', 'Two'), stores='beatport'), named('c', 'Three')])
    calls, renewed = counted(model, 'store_counts'), []
    model.storesChanged.connect(lambda: renewed.append(True))
    assert [s['name'] for s in model.stores] == ['bandcamp', 'beatport']
    model.patch_rows({'a': {'status': 'skip'}})
    model.filter('t', {})
    model.sortBy(2)
    model.patch_rows({'b': {'status': 'got'}})  # sorted by title, a status patch skips the refilter
    model.filter('', {'statuses': ['new']})
    model.patch_rows({'c': {'status': 'skip'}})  # with a status filter it refilters
    assert [s['name'] for s in model.stores] == ['bandcamp', 'beatport'] and len(calls) == 1 and not renewed
    # Only rows the store fields changed on count again, and the Stores filter hears of it.
    model.patch_rows({'c': {'stores': 'traxsource', 'storeNames': 'traxsource'}})
    assert renewed and {s['name']: s['count'] for s in model.stores} == {'bandcamp': 1, 'beatport': 1, 'traxsource': 1}
    assert len(calls) == 2


def mixed_rows(rng, count=40):
    """Rows of several providers in which some tracks repeat at another position."""
    tracks = {}
    for i in range(count // 2):
        provider = rng.choice(['soundcloud', 'spotify', 'youtube', 'tidal', 'local'])
        local = provider == 'local' or rng.random() < .2
        tracks[f'k{i}'] = dict(row(f'k{i}', f'Title {i % 7}'), provider=provider, openable=rng.random() < .6,
                               url=f'https://soundcloud.com/a/t{i}' if provider == 'soundcloud' else f'https://example.com/{i}',
                               youtubeApi=provider == 'youtube' and rng.random() < .5, media=local and rng.random() < .7,
                               local=local, analyzable=local and rng.random() < .8, exportable=local and rng.random() < .8,
                               assigned=rng.random() < .2, storeSearch=rng.random() < .5, storeSaved=rng.random() < .2,
                               playable=rng.random() < .9, stores=rng.choice(['bandcamp', 'beatport', 'gate', 'no-link']),
                               status=rng.choice(['new', 'got', 'skip', 'opened', 'played']))
    keys = list(tracks)
    return [dict(tracks[rng.choice(keys)], position=i) for i in range(count)]


def recounted(model):
    """The values QML reads, from a model with the same state and nothing cached."""
    fresh = TrackModel()
    fresh.rows, fresh.visible, fresh.selected = model.rows, model.visible, model.selected
    fresh.cursor, fresh.cursor_position, fresh.progress = model.cursor, model.cursor_position, model.progress
    return [fresh.counts, fresh.selectionKinds, fresh.stores, fresh.cursorRow, fresh.firstSelectedKey]


def test_cached_counters_match_a_recount_after_every_change(app):
    import random
    rng = random.Random(7)
    model = TrackModel()
    model.replace(mixed_rows(rng))
    fields = ['status', 'media', 'local', 'exportable', 'youtubeApi', 'assigned', 'storeSearch', 'stores']
    for step in range(600):
        size = len(model.visible)
        action = rng.randrange(12)
        if action < 4 and size:
            model.select(rng.randrange(size), rng.random() < .4, rng.random() < .3)
        elif action == 4:
            rng.choice([model.selectAll, model.invertSelection, model.clearSelection])()
        elif action == 5:  # often hides selected rows and repeats of selected tracks
            model.filter(rng.choice(['', 'title 1', 'title', '3']),
                         rng.choice([{}, {'statuses': ['new', 'skip']}, {'stores': ['Bandcamp']}]))
        elif action == 6:
            model.sortBy(rng.choice([1, 2, 6, 12]))
        elif action in (7, 8) and model.rows:
            name = rng.choice(fields)
            value = rng.choice(['new', 'got', 'skip']) if name == 'status' else rng.choice(['beatport', 'gate']) \
                if name == 'stores' else rng.random() < .5
            model.patch_rows({rng.choice(model.rows)['key']: {name: value}})
        elif action == 9:  # a refresh with the same tracks, some of them changed
            model.update_rows([dict(r, status=rng.choice(['new', 'got'])) if rng.random() < .2 else dict(r) for r in model.rows])
        elif action == 10:
            model.replace(mixed_rows(rng, rng.choice([0, 12, 40])) if rng.random() < .2 else [dict(r) for r in model.rows])
        else:
            model._changed(stores=True)  # a language change
        reads = [model.counts, model.selectionKinds, model.stores, model.cursorRow, model.firstSelectedKey]
        assert reads == recounted(model), (step, action)


def test_a_click_reads_the_rows_fewer_times(app):
    class Passes(list):
        def __iter__(self):
            passes.append(1)
            return super().__iter__()
    import random
    model = TrackModel()
    model.replace(mixed_rows(random.Random(3), 1000))
    model.rows, model.visible = Passes(model.rows), Passes(model.visible)
    passes = []
    model.counts, model.selectionKinds
    for index in range(5):
        passes.clear()
        model.select(index * 7, index % 2 == 1, False)
        model.counts, model.selectionKinds, model.firstSelectedKey, model.cursorRow
        # The flipped rows, the first selected key, the keyboard row, the picked rows and the selected keys.
        assert len(passes) <= 5, passes


def test_cells_follow_folder_and_playlist_views_without_reading_the_view_each(app, tmp_path):
    from PySide6.QtCore import Property

    reads = []

    class CountingBridge(Bridge):
        view = Property('QVariantMap', lambda self: reads.append(1) or self._view, notify=Bridge.changed)

    rows = [dict(named(str(i), f'Title {i}', 'Artist'), local=i % 2 == 0, media=i % 2 == 0) for i in range(30)]
    folder = dict(source='folder:/music', title='Music', local=True, generation=1, rows=rows)
    mixed = dict(source='local-playlist:1', title='Mix', local=False, localPlaylist=True, mixedPlaylist=True, generation=2, rows=rows)
    marks = ['skip', 'got']
    with qt.desk(tmp_path, bridge_class=CountingBridge) as ui:
        bridge, qml = ui.bridge, ui.qml
        def cells():
            return json.loads(qml('JSON.stringify(Array.from(table.contentItem.children).filter(c => c.visible && c.column !== undefined'
                                  ' && [1, 2, 6].indexOf(c.column) >= 0).map(c => [c.row, c.column, c.local, c.found, c.editable]))'))
        # The same pooled cells switch between a folder, a mixed playlist and the folder again.
        for view in (folder, mixed, folder):
            bridge.receive('view', view)
            ui.settle()
            shown = cells()
            assert len(shown) > 30
            for _, column, local, found, editable in shown:
                assert found == (column == 2 and local and not view['local'])
                assert editable == (view['local'] and column in (1, 2))
        # A status mark and its notice read the view as often with twice the cells in sight (440 and more before).
        counted_reads = []
        for height in (500, 1000):
            qml(f'height = {height}')
            ui.settle()
            reads.clear()
            bridge.receive('rowPatch', dict(generation=1, patches={'0': {'status': marks.pop()}}))
            bridge.receive('message', dict(text='Marked as Skipped'))
            ui.settle()
            counted_reads.append((len(cells()), len(reads)))
        (few, first), (many, second) = counted_reads
        assert many > few and first == second, counted_reads


def test_only_shown_columns_are_measured_and_a_shown_column_fits_the_current_rows(app, tmp_path):
    with qt.desk(tmp_path, width=1800) as ui:
        bridge, qml = ui.bridge, ui.qml
        def widest(column, texts):
            """The column's width straight from the font metrics, as the header and cells draw them."""
            return qml(f'Math.ceil(Math.max(40, fitMetrics.advanceWidth(desktop.model.headerName({column}) + " ▲") + 14,'
                       f' ...{json.dumps(texts)}.map(t => cellMetrics.advanceWidth(t) + 14)))')

        def shown_width(column):
            return qml(f'table.columnWidth(columnOrder.indexOf({column}))')

        short = [named(str(i), f'Title {i}', 'Ann') for i in range(20)]
        bridge.receive('view', dict(source='playlist', title='Set', local=False, generation=1, rows=short))
        ui.settle()
        # Unavailable outside folders (BPM, key, format, comment): not measured.
        assert [qml(f'measuredWidths[{c}]') for c in (4, 5, 10, 11)] == [0, 0, 0, 0]
        assert qml('measuredWidths[1]') == widest(1, ['Ann']) == shown_width(1)
        qml('toggleColumn(1)')
        assert qml('measuredWidths[1]') == 0 and shown_width(1) <= 0
        # Hidden while another list with a much longer artist opens, then shown again in the same step.
        wide = [named(str(i), f'Title {i}', 'W' * 30 if i == 17 else 'Bo') for i in range(20)]
        bridge.receive('view', dict(source='other', title='Other', local=False, generation=2, rows=wide))
        ui.settle()
        qml('toggleColumn(1)')
        assert qml('measuredWidths[1]') == widest(1, ['W' * 30, 'Bo']) == shown_width(1) > widest(1, ['Ann'])
        # The same after a filter that leaves only the short artists, with the column hidden meanwhile.
        qml('toggleColumn(1)')
        bridge.table.filter('Title 1', {})
        ui.settle()
        qml('toggleColumn(1)')
        texts = sorted({r['artist'] for r in bridge.table.visible})
        assert 'W' * 30 in texts and qml('measuredWidths[1]') == widest(1, texts) == shown_width(1)
        bridge.table.filter('Title 2', {})
        ui.settle()
        assert qml('measuredWidths[1]') == widest(1, ['Bo']) == shown_width(1)


# The pre-audit column width, straight from the font metrics, for checking the remembered text widths.
MEASURED = ('(function(column) { let inset = column === 0 || column === titleColumn ? 32 : 14;'
            ' let width = Math.max(40, fitMetrics.advanceWidth(desktop.model.headerName(column) + " ▲") + inset);'
            ' for (let text of desktop.model.columnTexts(column)) { let needed;'
            ' if (column === 9) { let badges = text ? text.split(", ") : []; needed = 14 + Math.max(0, badges.length - 1) * 4;'
            ' for (let badge of badges) needed += badgeMetrics.advanceWidth(badge) + 30 }'
            ' else if (column === 4 || column === 5) needed = chipMetrics.advanceWidth(text) + 26;'
            ' else needed = cellMetrics.advanceWidth(text) + (column === titleColumn ? 52 : inset);'
            ' width = Math.max(width, needed) } return Math.ceil(width) })')


def test_skip_and_undo_measure_only_columns_affected_by_membership(app, tmp_path):
    from PySide6.QtTest import QSignalSpy

    with qt.desk(tmp_path, width=1800) as ui:
        model, qml = ui.bridge.table, ui.qml
        rows = [dict(named('a', 'Short', 'Bob'), position=1),
                dict(named('b', 'Wide', 'W' * 24), position=10000),
                dict(named('b', 'Copy', 'Copy'), position=300)]
        ui.bridge.receive('view', dict(source='playlist', title='Set', local=False, rows=rows, generation=1))
        model.filter('', {'statuses': ['new', 'played', 'opened']})
        ui.settle()
        widths, status = QSignalSpy(model.columnContentsChanged), QSignalSpy(model.statusContentsChanged)
        wide = qml('table.columnWidth(1)')
        for i, decision in enumerate(('skip', 'new'), 1):
            model.patch_rows({'b': {'status': decision}})
            assert qml('textWidths') is None
            ui.settle()
            assert widths.count() == i and status.count() == 0
            assert model.visible == (rows[:1] if i == 1 else rows)
            assert qml('table.columnWidth(1)') == qml(f'{MEASURED}(1)')
            assert (qml('table.columnWidth(1)') < wide) == (i == 1)
            assert qml('table.columnWidth(12)') == qml(f'{MEASURED}(12)')
        model.patch_rows({'a': {'status': 'played'}})
        ui.settle()
        assert qml('table.columnWidth(0)') == max(104, qml(f'{MEASURED}(0)'))
        model.update_progress({'a': .5})
        assert widths.count() == 2 and status.count() == 1
        for query, position in [('Wide', '10000'), ('absent', '')]:
            model.filter(query, {})
            ui.settle()
            assert model.longestPosition() == position
            assert qml('measuredWidths[12]') == qml(f'{MEASURED}(12)')


def automatic_title_width(ui, widths):
    other = sum(max(w, minimum) for i, (w, minimum) in enumerate(zip(widths, columns(ui, 'minimumColumnWidths')))
                if w and i != 2)
    return max(min(widths[2], 240), ui.qml('table.width') - other)


def test_fitting_a_moved_title_uses_the_widest_filtered_row_even_offscreen(app, tmp_path):
    with qt.desk(tmp_path, width=1800) as ui:
        bridge, qml = ui.bridge, ui.qml
        rows = tracks(70) + [row('wide', 'Track ' + 'W' * 40), row('wider', 'W' * 60)]
        bridge.receive('view', dict(source='playlist', title='Set', local=False, generation=1, rows=rows))
        ui.settle()
        assert qml('table.bottomRow') < 70
        assert qml('measuredWidths[2]') == 240 < qml('table.columnWidth(2)')
        qml('table.moveColumn(2, 1); fitColumn(2)')
        ui.settle()
        widest = qml(f'{MEASURED}(2)')
        assert qml('table.columnWidth(1)') == widest > 240
        bridge.table.filter('Track', {})
        ui.settle()
        assert qml('measuredWidths[2]') == 0 < qml('measuredWidths[1]')
        assert qml('table.columnWidth(1)') == widest
        qml('fitAllColumns()')
        ui.settle()
        assert qml(f'allColumns.every(c => !columnVisible(c) || table.explicitColumnWidth(columnOrder.indexOf(c)) === {MEASURED}(c))')
        assert 240 < qml('table.columnWidth(1)') < widest
        ui.window.setWidth(1024)
        ui.settle()
        assert qml('table.columnWidth(1)') == qml(f'{MEASURED}(2)')
        qml('resetColumnWidths()')
        ui.settle()
        assert qml('measuredWidths[2]') == 240
        assert qml('table.columnWidth(1)') == automatic_title_width(ui, columns(ui, 'measuredWidths'))
        assert qml('table.columnWidth(2)') == qml(f'{MEASURED}(1)')


def test_remembered_text_widths_stay_exact_through_fonts_languages_views_and_odd_titles(app, tmp_path):
    with qt.desk(tmp_path, width=1800) as ui:
        bridge, qml = ui.bridge, ui.qml
        def exact(step):
            ui.settle()
            widths = json.loads(qml(f'JSON.stringify(allColumns.map(c => columnVisible(c) ? {MEASURED}(c) : 0))'))
            assert qml('table.columnWidth(2)') == automatic_title_width(ui, widths), step
            assert all(i == 2 or w == widths[i] for i, w in enumerate(columns(ui, 'measuredWidths'))), step

        odd = ['__proto__', 'constructor', 'toString', 'hasOwnProperty', '#', '', 'W' * 40]
        rows = [dict(named(str(i), title, odd[-1 - i]), genre=odd[i], label=odd[i], storeNames='__proto__, constructor',
                     stores='gate, bandcamp', bpm=120 + i, camelot=f'{i + 1}A', classicKey=f'{"CDEFGAB"[i]} minor',
                     local=True) for i, title in enumerate(odd)]
        bridge.receive('view', dict(source='playlist', title='Set', local=False, generation=1, rows=rows))
        exact('odd titles')
        # Asked twice, the second answer comes from the store; a name like "__proto__" or "constructor" is no exception.
        assert all(qml(f'textWidth(knownWidths(), "cell", cellMetrics, {json.dumps(text)})') == qml(
            f'cellMetrics.advanceWidth({json.dumps(text)})') for text in odd + odd)
        # A filter and its undoing measure no text again, so the store and its texts stay the same.
        known = qml('textWidths.kept = Object.keys(textWidths.cell).length')
        bridge.table.filter('W', {})
        exact('filter')
        bridge.table.filter('', {})
        exact('no filter')
        assert qml('textWidths.kept') == known == qml('Object.keys(textWidths.cell).length')
        # The same rows sent again are new rows all the same, and the store starts afresh.
        bridge.receive('view', dict(source='folder:/music', title='Music', local=True, generation=2, rows=rows))
        assert qml('textWidths') is None
        exact('folder')
        bridge.table.setKeyNotation('classic')
        exact('classic key notation')
        bridge.language('pl')
        exact('Polish')
        qml('font.pixelSize = font.pixelSize + 5')
        exact('a larger font')
        # Another view keeps none of the widths from this one.
        bridge.receive('view', dict(source='playlist:2', title='Two', local=False, generation=3,
                                    rows=[named('a', 'Alone', 'Solo')]))
        exact('another view')
        assert not [text for text in odd if text and qml(f'{json.dumps(text)} in textWidths.cell')]
        bridge.language('en')
