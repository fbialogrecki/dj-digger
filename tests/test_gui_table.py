"""Track table: selection, keyboard row, sorting, columns and the QML interactions on top of them."""
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_QUICK_BACKEND', 'software')
pytest.importorskip('PySide6')
from PySide6.QtCore import QPointF, Qt

from dj_digger.gui.model import COLUMNS, TrackModel
from tests.test_gui import row


@pytest.fixture(scope='module')
def app():
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuickControls2 import QQuickStyle
    QQuickStyle.setStyle('Basic')
    return QGuiApplication.instance() or QGuiApplication([])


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


def test_played_status_and_local_format_and_comment(app):
    from dj_digger.services.local_library import media_track
    model = TrackModel()
    model.replace([dict(row('a', 'A'), status='played', format='MP3 320 kbps', comment='Peak time')])
    assert model.data(model.index(0, 0)) == 'Played'
    assert model.columnTexts(COLUMNS.index('format')) == ['MP3 320 kbps']
    assert model.headerName(COLUMNS.index('comment')) == 'Comment'

    class Db:
        def media_values(self, media_id):
            return {}
    metadata = {'bit_rate': 320000, 'duration': 60, 'tags': {'comment': 'Peak\ntime  edit'}}
    track = media_track(Db(), dict(id='m', path='/music/a.mp3', signature='s', metadata_json=json.dumps(metadata)))
    assert track.audio_format == 'MP3 320 kbps' and track.comment == 'Peak time edit'
    unprobed = media_track(Db(), dict(id='m', path='/music/b.flac', signature='s', metadata_json='{}'))
    assert unprobed.audio_format == 'FLAC' and unprobed.comment == ''


def test_qml_table_keyboard_drag_density_and_now_playing(app, tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QSignalSpy, QTest

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            self.calls = []
        def submit(self, *args):
            self.calls.append(args)

    # Settings from a version with ten columns: Format and Comment arrive hidden, the sort comes back.
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    (tmp_path / 'config' / 'dj-digger').mkdir(parents=True)
    (tmp_path / 'config' / 'dj-digger' / 'gui.json').write_text(json.dumps({
        'columnWidths': [110, 150, 280, 85, 64, 64, 58, 95, 70, 140], 'hiddenColumns': [3],
        'columnOrder': list(range(10)), 'sortColumn': 2, 'sortReverse': True}), encoding='utf-8')
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]
        window.setProperty('animations', False)

        def settle():
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)

        def qml(expression):
            return QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0]
        assert window.property('hiddenColumns').toVariant() == [3, 10, 11]
        assert window.property('columnOrder').toVariant() == list(range(13))
        assert bridge.table.sort_column == 2 and bridge.table.reverse
        qml('desktop.model.setSort(-1, false)')
        bridge.receive('ready', {})
        bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=1,
                                    rows=[row(str(i), f'Track {i}') for i in range(60)]))
        settle()
        table = window.findChild(QQuickItem, 'trackTable')
        start = qml('header.mapToItem(null, 45, 16)').toPoint()
        middle = qml('header.mapToItem(null, table.columnWidth(0) + 40, 16)').toPoint()
        end = qml('header.mapToItem(null, table.columnWidth(0) + table.columnWidth(1) + 40, 16)').toPoint()
        for cancel in (True, False):
            QTest.mousePress(window, Qt.LeftButton, pos=start)
            QTest.mouseMove(window, middle)
            settle()
            QTest.mouseMove(window, end)
            settle()
            assert qml('columnDrag.dragging') and qml('columnDrag.source') == 0
            assert window.property('columnOrder').toVariant()[:3] == [1, 2, 0]
            assert qml('table.itemAtIndex(desktop.model.index(0, 0)).x') > qml('table.itemAtIndex(desktop.model.index(0, 2)).x')
            for logical_column in (0, 1, 2):
                cell = qml(f'table.itemAtIndex(desktop.model.index(0, {logical_column}))')
                assert cell.findChild(QQuickItem, 'columnDragShade').isVisible() == (logical_column == 0)
            if cancel:
                QTest.keyClick(window, Qt.Key_Escape)
            QTest.mouseRelease(window, Qt.LeftButton, pos=end)
            settle()
            assert not qml('columnDrag.dragging')
            assert window.property('columnOrder').toVariant()[:3] == ([0, 1, 2] if cancel else [1, 2, 0])
            assert bridge.table.sort_column == -1
        qml('resetColumnOrder(); applyColumnOrder([2, 1, 0].concat(allColumns.slice(3)))')
        settle()
        assert window.property('columnOrder').toVariant()[:3] == [2, 1, 0]
        qml('resetColumnOrder()')
        settle()
        QTest.mouseClick(window, Qt.LeftButton, pos=middle)
        assert bridge.table.sort_column == 1
        edge = qml('header.mapToItem(null, table.columnWidth(0) - 1, 16)').toPoint()
        wider = qml('header.mapToItem(null, table.columnWidth(0) + 35, 16)').toPoint()
        QTest.mouseMove(window, edge)
        settle()
        QTest.mousePress(window, Qt.LeftButton, pos=edge)
        QTest.mouseMove(window, (edge + wider) / 2)
        QTest.mouseMove(window, wider)
        QTest.mouseRelease(window, Qt.LeftButton, pos=wider)
        settle()
        assert qml('table.columnWidth(0)') > 110 and bridge.table.sort_column == 1
        qml('resetColumnWidths(); desktop.model.setSort(-1, false)')
        table.forceActiveFocus()
        # Down with no keyboard row starts at the first row.
        assert qml('table.keyboardRow') == -1
        QTest.keyClick(window, Qt.Key_Down)
        assert bridge.table.keys() == ['0'] and qml('table.keyboardRow') == 0
        QTest.keyClick(window, Qt.Key_Down, Qt.ShiftModifier)
        QTest.keyClick(window, Qt.Key_Down, Qt.ShiftModifier)
        assert bridge.table.keys() == ['0', '1', '2']
        QTest.keyClick(window, Qt.Key_Up, Qt.ShiftModifier)
        assert bridge.table.keys() == ['0', '1']
        # Press on one row and drag to another: the rows between are selected.
        x = qml('table.columnWidth(0) + table.columnWidth(1) + 40')
        start = table.mapToScene(QPointF(x, qml('rowHeight') * 4.5)).toPoint()
        end = table.mapToScene(QPointF(x, qml('rowHeight') * 7.5)).toPoint()
        QTest.mousePress(window, Qt.LeftButton, pos=start)
        assert bridge.table.keys() == ['4']
        QTest.mouseMove(window, table.mapToScene(QPointF(x, qml('rowHeight') * 5.5)).toPoint())
        QTest.mouseMove(window, end)
        QTest.mouseRelease(window, Qt.LeftButton, pos=end)
        assert bridge.table.keys() == ['4', '5', '6', '7'] and qml('table.keyboardRow') == 7
        # Page Down moves by the rows that fit at the current density.
        page = qml('table.pageRows')
        QTest.keyClick(window, Qt.Key_PageDown)
        assert qml('table.keyboardRow') == 7 + page
        window.setProperty('compactRows', True)
        settle()
        assert qml('table.rowHeight') == 24 and qml('table.pageRows') > page
        # The loaded track's row carries the bar; the play state sits in a fixed slot before the name.
        bridge.receive('audio', dict(key='0', title='Track 0', playing=True, duration=180, position=3))
        qml('table.contentY = 0')
        settle()

        def visible_items(name):
            found, stack = [], [window.contentItem()]
            while stack:
                item = stack.pop()
                if item.objectName() == name and item.isVisible():
                    found.append(item)
                stack.extend(item.childItems())
            return found
        assert len(visible_items('nowPlayingBar')) == 1
        assert len(visible_items('playState')) == 1
        # A selected row fills with the accent; its marks take the colour that reads on it, and the
        # status keeps its own colour on a panel pill.
        qml('desktop.model.select(0, false, false)')
        settle()
        cell = qml('table.itemAtIndex(desktop.model.index(0, 0))')
        assert cell.property('color') == window.property('rowSelection') == window.property('accent')
        assert cell.findChild(QQuickItem, 'statusPill').isVisible()
        assert cell.findChild(QQuickItem, 'nowPlayingBar').property('color') == window.property('rowSelectionText')
        assert cell.findChild(QQuickItem, 'keyboardRow').property('edge') == window.property('rowSelectionText')
        assert not qml('table.itemAtIndex(desktop.model.index(1, 0))').findChild(QQuickItem, 'statusPill').isVisible()
        # Status words hold 4.5:1 on every row surface, and selected text on the accent, for every pair and theme.
        worst = qml('''(function() {
            let ratio = (a, b) => { let x = luminance(Qt.lighter(a, 1)), y = luminance(Qt.lighter(b, 1)); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05) }
            let worst = 99, pair = colorPair, theme = themeChoice
            for (let t of ["dark", "light", "contrast"]) for (let p of Object.keys(colorPairs)) {
                themeChoice = t; colorPair = p
                for (let s of ["new", "played", "opened", "got", "skip"]) for (let surface of [bg, panel, hoverSurface])
                    worst = Math.min(worst, ratio(statusColor(s), surface))
                worst = Math.min(worst, ratio(rowSelectionText, rowSelection))
            }
            themeChoice = theme; colorPair = pair
            return worst
        })()''')
        assert worst >= 4.5
        assert not warnings, warnings
    finally:
        shiboken6.delete(engine)


def test_autosize_follows_the_field_across_moves_and_restarts(app, tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QUrl, Slot
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtTest import QTest

    from dj_digger.gui.bridge import Bridge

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

    class PassiveBackend:
        def __init__(self, emit):
            pass

        def submit(self, *args):
            pass

    for restart in (False, True):
        engine = QQmlApplicationEngine()
        bridge = TestBridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
        engine.rootContext().setContextProperty('desktop', bridge)
        engine.rootContext().setContextProperty('systemLanguage', 'en')
        engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
        try:
            window = engine.rootObjects()[0]
            def qml(expression):
                result = QQmlExpression(QQmlEngine.contextForObject(window), window, expression)
                value, _ = result.evaluate()
                assert not result.hasError(), result.error().toString()
                return value

            bridge.receive('view', dict(source='playlist', title='Set', local=False, rows=rows, generation=1))
            QTest.qWait(80)
            assert qml('columnOrder[0]') == 12
            assert qml('table.columnWidth(0)') < qml('table.columnWidth(1)')  # # and Status
            # A title wider than the room elides instead of pushing the other columns away: it takes what
            # they leave, down to 240 px (here they already fill the narrow test window).
            assert qml('cellMetrics.advanceWidth("W".repeat(95)) + 52') > 600
            assert qml('table.columnWidth(3)') == 240
            artist = int(qml('columnOrder.indexOf(1)'))
            if restart:
                assert qml(f'table.columnWidth({artist})') == 211
                qml('resetColumnWidths()')
            assert qml(f'table.columnWidth({artist})') >= qml('cellMetrics.advanceWidth("WWWWWWWWWW") + 14')
            assert qml(f'table.columnWidth({artist})') == qml('contentWidth(1)')
            if not restart:
                qml(f'table.setColumnWidth({artist}, 211); table.moveColumn({artist}, 1)')
                QTest.qWait(50)
            window.close()
            saved = json.loads(settings.read_text())
            assert saved['columnWidthOverrides'] == ({} if restart else {'1': 211})
            assert saved['columnOrder'][:4] == [12, 1, 0, 2]
        finally:
            shiboken6.delete(engine)


def test_fit_leaves_room_for_status_icons_and_header_insets_in_long_languages(app, tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtTest import QTest

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass

        def submit(self, *args):
            pass

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    engine = QQmlApplicationEngine()
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]

        def qml(expression):
            result = QQmlExpression(QQmlEngine.contextForObject(window), window, expression)
            value, _ = result.evaluate()
            assert not result.hasError(), result.error().toString()
            return value

        window.setWidth(1800)
        # Short titles and no genre: the title and Genre headers (sorted, with the arrow) are their columns' widest text.
        bridge.receive('view', dict(source='playlist', title='Set', local=False, rows=[row('a', 'T'), dict(row('b', 'T'), status='skip')], generation=1))
        bridge.table.update_progress({'a': -1})
        bridge.table.sortBy(3)
        for language in ('de', 'pl', 'it'):
            bridge.language(language)
            QTest.qWait(80)
            qml('measureColumns(); fitAllColumns()')
            QTest.qWait(80)
            # The status text starts past the 25 px icon slot, so the longest one ("✗ Fehlgeschlagen") still fits whole.
            cells = json.loads(qml('JSON.stringify(Array.from(table.contentItem.children).filter(c => c.column === 0 && c.visible)'
                                   '.map(c => Array.from(c.children).find(l => l.elide !== undefined && l.visible))'
                                   '.map(l => [l.text, l.implicitWidth, l.width]))'))
            assert {text for text, _, _ in cells} == {bridge.table.text(r, 'status') for r in bridge.table.visible}
            assert all(needed <= width for _, needed, width in cells), (language, cells)
            headers = json.loads(qml('JSON.stringify([0, 2, 3].map(c => header.itemAtCell(Qt.point(c, 0)).children[0])'
                                     '.map(l => [l.text, l.implicitWidth, l.width]))'))
            assert all(needed <= width for _, needed, width in headers), (language, headers)
    finally:
        bridge.language('en')
        shiboken6.delete(engine)
