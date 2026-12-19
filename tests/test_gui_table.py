"""Track table: selection, keyboard row, sorting, columns and the QML interactions on top of them."""
import json
import os
from contextlib import contextmanager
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
    if QQuickStyle.name() != 'Basic':  # set once, before any module loads QML into the shared application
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
        pending_renames = {}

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
    bridge._stored_settings.result(5)  # read off the Qt thread and applied as the window is created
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
        # Screen readers read the keyboard row, its selection and its place from the table.
        from PySide6.QtGui import QAccessible
        described = lambda: QAccessible.queryAccessibleInterface(table).text(QAccessible.Description)  # noqa: E731
        assert described() == 'Track 1, New, selected, 2 of 60'
        bridge.table.select(1, True)
        assert described() == 'Track 1, New, 2 of 60'
        bridge.table.select(1, True)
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
        # Status words and the artist hold 4.5:1 on every row surface, the playing track's tint included,
        # and selected text on the accent, for every pair and theme.
        worst = qml('''(function() {
            let ratio = (a, b) => { let x = luminance(Qt.lighter(a, 1)), y = luminance(Qt.lighter(b, 1)); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05) }
            let tint = Array.prototype.find.call(table.itemAtIndex(desktop.model.index(0, 0)).children, item => item.objectName === "playingTint")
            if (!tint.visible) return 0
            let tinted = surface => Qt.tint(surface, Qt.rgba(accent.r, accent.g, accent.b, tint.opacity))
            let worst = 99, pair = colorPair, theme = themeChoice
            for (let t of ["dark", "light", "contrast"]) for (let p of Object.keys(colorPairs)) {
                themeChoice = t; colorPair = p
                for (let text of ["new", "played", "opened", "got", "skip"].map(statusColor).concat([silver]))
                    for (let surface of [bg, panel, hoverSurface, tinted(bg), tinted(panel)])
                        worst = Math.min(worst, ratio(text, surface))
                worst = Math.min(worst, ratio(rowSelectionText, rowSelection))
            }
            themeChoice = theme; colorPair = pair
            return worst
        })()''')
        assert worst >= 4.5
        # The hover shade never stacks under that tint, where it would take the words below 4.5:1.
        bridge.receive('audio', dict(key='1', title='Track 1', playing=True, duration=180, position=3))
        settle()
        QTest.mouseMove(window, table.mapToScene(QPointF(x, qml('rowHeight') * 1.5)).toPoint())
        settle()
        assert qml('table.hoverRow') == 1
        hovered = qml('table.itemAtIndex(desktop.model.index(1, 0))')
        assert hovered.findChild(QQuickItem, 'playingTint').isVisible()
        assert hovered.findChild(QQuickItem, 'hoverShade').property('opacity') == 0
        # A refresh of the open list keeps its place, and another list opens at its top.
        tracks = [row(str(i), f'Track {i}') for i in range(60)]
        qml('table.positionViewAtRow(59, TableView.Contain)')
        settle()
        bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=2, rows=tracks))
        settle()
        assert qml('table.topRow') > 30
        bridge.receive('view', dict(title='Other', source='other', local=True, generation=3, rows=tracks))
        settle()
        assert qml('table.topRow') == 0
        # So does an opened link summary, which has a file name and no source.
        qml('table.positionViewAtRow(59, TableView.Contain)')
        settle()
        bridge.receive('view', dict(title='summary.csv', local=False, generation=4, rows=tracks))
        settle()
        assert qml('table.topRow') == 0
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
        bridge._stored_settings.result(5)  # read off the Qt thread and applied as the window is created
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


def queue_view(count=200, repeat=None):
    """A view whose rows carry source row numbers; ``repeat`` makes row 150 a second copy of that row's track."""
    rows = [dict(named(str(i), f'Track {i}', 'Artist'), position=i + 1) for i in range(count)]
    if repeat is not None:
        rows[150] = dict(rows[repeat], position=151)
    return dict(title='Set', source='set', local=False, generation=4, rows=rows)


def advanced(previous, before, key, position, generation=4, source='set'):
    return dict(generation=generation, source=source, previousKey=previous, previousPosition=before, key=key, position=position)


def test_a_queue_step_moves_only_a_lone_selection_of_the_finished_copy(app):
    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            self.calls = []
        def submit(self, *args):
            self.calls.append(args)

    bridge = Bridge(None, backend_factory=PassiveBackend)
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

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass
        def submit(self, *args):
            pass

    bridge = Bridge(None, backend_factory=PassiveBackend)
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

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass
        def submit(self, *args):
            pass

    bridge = Bridge(SimpleNamespace(retranslate=lambda: None), backend_factory=PassiveBackend)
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


def test_the_table_scrolls_with_a_queue_step_only_while_the_finished_row_is_in_sight(app, tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression
    from PySide6.QtTest import QSignalSpy

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass
        def submit(self, *args):
            pass

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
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
        bridge.receive('ready', {})
        bridge.receive('view', queue_view())

        def qml(expression):
            return QQmlExpression(QQmlEngine.contextForObject(window), window, expression).evaluate()[0]

        def settle():
            painted = QSignalSpy(window.frameSwapped)
            window.update()
            assert painted.wait(3000)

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
        assert not warnings, warnings
    finally:
        shiboken6.delete(engine)


@contextmanager
def table_window(tmp_path, monkeypatch, width=1400, bridge_class=None):
    """Main.qml over a passive backend: the bridge, a QML evaluator and every QML warning while the window lives."""
    import shiboken6
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            pass

        def submit(self, *args):
            pass

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = (bridge_class or Bridge)(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    try:
        window = engine.rootObjects()[0]
        window.setProperty('animations', False)
        window.setWidth(width)
        bridge.receive('ready', {})

        def qml(expression):
            result = QQmlExpression(QQmlEngine.contextForObject(window), window, expression)
            value, _ = result.evaluate()
            assert not result.hasError(), result.error().toString()
            return value
        yield bridge, qml, warnings
    finally:
        shiboken6.delete(engine)


def test_store_badges_show_their_names_as_plain_text(app, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    name = '<b>Gate</b> & Co'
    with table_window(tmp_path, monkeypatch) as (bridge, qml, warnings):
        bridge.receive('view', dict(source='playlist', title='Set', local=False, generation=1,
                                    rows=[dict(row('a', 'T'), stores='gate', storeNames=name)]))
        QTest.qWait(80)
        found = json.loads(qml(f'JSON.stringify((function find(item) {{ let out = []; for (let c of item.children) {{'
                               f' if (c.visible && c.text === {json.dumps(name)} && c.textFormat !== undefined)'
                               ' out.push([c.textFormat, c.implicitWidth, badgeMetrics.advanceWidth(c.text)]);'
                               ' out = out.concat(find(c)) } return out })(table.contentItem))'))
        assert found and all(text_format == 0 and abs(width - advance) < 1 for text_format, width, advance in found), found
        assert not warnings, warnings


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


def test_cells_follow_folder_and_playlist_views_without_reading_the_view_each(app, tmp_path, monkeypatch):
    from PySide6.QtCore import Property
    from PySide6.QtTest import QTest

    from dj_digger.gui.bridge import Bridge
    reads = []

    class CountingBridge(Bridge):
        view = Property('QVariantMap', lambda self: reads.append(1) or self._view, notify=Bridge.changed)

    rows = [dict(named(str(i), f'Title {i}', 'Artist'), local=i % 2 == 0, media=i % 2 == 0) for i in range(30)]
    folder = dict(source='folder:/music', title='Music', local=True, generation=1, rows=rows)
    mixed = dict(source='local-playlist:1', title='Mix', local=False, localPlaylist=True, mixedPlaylist=True, generation=2, rows=rows)
    marks = ['skip', 'got']
    with table_window(tmp_path, monkeypatch, bridge_class=CountingBridge) as (bridge, qml, warnings):
        def cells():
            return json.loads(qml('JSON.stringify(Array.from(table.contentItem.children).filter(c => c.visible && c.column !== undefined'
                                  ' && [1, 2, 6].indexOf(c.column) >= 0).map(c => [c.row, c.column, c.local, c.found, c.editable]))'))
        # The same pooled cells switch between a folder, a mixed playlist and the folder again.
        for view in (folder, mixed, folder):
            bridge.receive('view', view)
            QTest.qWait(80)
            shown = cells()
            assert len(shown) > 30
            for _, column, local, found, editable in shown:
                assert found == (column == 2 and local and not view['local'])
                assert editable == (view['local'] and column in (1, 2))
        # A status mark and its notice read the view as often with twice the cells in sight (440 and more before).
        counted_reads = []
        for height in (500, 1000):
            qml(f'height = {height}')
            QTest.qWait(80)
            reads.clear()
            bridge.receive('rowPatch', dict(generation=1, patches={'0': {'status': marks.pop()}}))
            bridge.receive('message', dict(text='Marked as Skipped'))
            QTest.qWait(50)
            counted_reads.append((len(cells()), len(reads)))
        (few, first), (many, second) = counted_reads
        assert many > few and first == second, counted_reads
        assert not warnings, warnings


def test_only_shown_columns_are_measured_and_a_shown_column_fits_the_current_rows(app, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    with table_window(tmp_path, monkeypatch, width=1800) as (bridge, qml, warnings):
        def widest(column, texts):
            """The column's width straight from the font metrics, as the header and cells draw them."""
            return qml(f'Math.ceil(Math.max(40, fitMetrics.advanceWidth(desktop.model.headerName({column}) + " ▲") + 14,'
                       f' ...{json.dumps(texts)}.map(t => cellMetrics.advanceWidth(t) + 14)))')

        def shown_width(column):
            return qml(f'table.columnWidth(columnOrder.indexOf({column}))')

        short = [named(str(i), f'Title {i}', 'Ann') for i in range(20)]
        bridge.receive('view', dict(source='playlist', title='Set', local=False, generation=1, rows=short))
        QTest.qWait(80)
        # Unavailable outside folders (BPM, key, format, comment): not measured.
        assert [qml(f'measuredWidths[{c}]') for c in (4, 5, 10, 11)] == [0, 0, 0, 0]
        assert qml('measuredWidths[1]') == widest(1, ['Ann']) == shown_width(1)
        qml('toggleColumn(1)')
        assert qml('measuredWidths[1]') == 0 and shown_width(1) <= 0
        # Hidden while another list with a much longer artist opens, then shown again in the same step.
        wide = [named(str(i), f'Title {i}', 'W' * 30 if i == 17 else 'Bo') for i in range(20)]
        bridge.receive('view', dict(source='other', title='Other', local=False, generation=2, rows=wide))
        QTest.qWait(80)
        qml('toggleColumn(1)')
        assert qml('measuredWidths[1]') == widest(1, ['W' * 30, 'Bo']) == shown_width(1) > widest(1, ['Ann'])
        # The same after a filter that leaves only the short artists, with the column hidden meanwhile.
        qml('toggleColumn(1)')
        bridge.table.filter('Title 1', {})
        QTest.qWait(80)
        qml('toggleColumn(1)')
        texts = sorted({r['artist'] for r in bridge.table.visible})
        assert 'W' * 30 in texts and qml('measuredWidths[1]') == widest(1, texts) == shown_width(1)
        bridge.table.filter('Title 2', {})
        QTest.qWait(80)
        assert qml('measuredWidths[1]') == widest(1, ['Bo']) == shown_width(1)
        assert not warnings, warnings


# The pre-audit column width, straight from the font metrics, for checking the remembered text widths.
MEASURED = ('(function(column) { let inset = column === 0 || column === titleColumn ? 32 : 14;'
            ' let width = Math.max(40, fitMetrics.advanceWidth(desktop.model.headerName(column) + " ▲") + inset);'
            ' for (let text of desktop.model.columnTexts(column)) { let needed;'
            ' if (column === 9) { let badges = text ? text.split(", ") : []; needed = 14 + Math.max(0, badges.length - 1) * 4;'
            ' for (let badge of badges) needed += badgeMetrics.advanceWidth(badge) + 30 }'
            ' else if (column === 4 || column === 5) needed = chipMetrics.advanceWidth(text) + 26;'
            ' else needed = cellMetrics.advanceWidth(text) + (column === titleColumn ? 52 : inset);'
            ' width = Math.max(width, needed) } return Math.ceil(width) })')


def test_remembered_text_widths_stay_exact_through_fonts_languages_views_and_odd_titles(app, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    with table_window(tmp_path, monkeypatch, width=1800) as (bridge, qml, warnings):
        def exact(step):
            QTest.qWait(80)
            assert json.loads(qml(f'JSON.stringify(allColumns.map(c => columnVisible(c) ? {MEASURED}(c) : 0))')) \
                == json.loads(qml('JSON.stringify(measuredWidths)')), step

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
        assert not warnings, warnings
