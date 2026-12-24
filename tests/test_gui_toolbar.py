"""The track toolbar: store pills, status and BPM/key/genre filters, and bulk confirmations."""

import pytest
import qt
from PySide6.QtCore import QPointF, Qt
from qt import online_rows, row, wait_event

from dj_digger.gui.model import TrackModel


def track(key, stores, status='new', **values):
    return {**row(key, key), 'stores': stores, 'status': status, **values}


def keys(model):
    return [r['key'] for r in model.visible]


def test_store_filter_takes_several_stores_and_one_gate_entry(app):
    model = TrackModel()
    model.replace([track('a', 'bandcamp'), track('b', 'beatport'), track('c', 'gate', storeNames='Hypeddit'),
                   track('d', 'bandcamp, beatport'), track('e', 'no-link'),
                   track('f', 'gate, gate', storeNames='Droploud, Hypeddit')])
    assert {s['name']: s['count'] for s in model.stores} == {'bandcamp': 2, 'beatport': 2, 'gate': 2, 'no-link': 1}
    # Pills read display names; the filter below still takes the names.
    assert {s['name']: s['label'] for s in model.stores} == {'bandcamp': 'Bandcamp', 'beatport': 'Beatport', 'gate': model.tr('Gate'), 'no-link': model.tr('No link')}
    model.filter('', {'stores': ['beatport', 'gate']})
    assert keys(model) == ['b', 'c', 'd', 'f']
    # Names, not substrings or positions: a store missing from the view matches nothing.
    model.filter('', {'stores': ['beat']})
    assert keys(model) == []
    model.filter('', {})
    assert keys(model) == ['a', 'b', 'c', 'd', 'e', 'f']


def test_the_main_button_reads_its_route_from_the_filter_or_the_tracks(app):
    model = TrackModel()
    model.replace([track('a', 'gate', storeNames='Hypeddit'), track('b', 'soundcloud'), track('c', 'bandcamp'),
                   track('d', 'gate, beatport', storeNames='Hypeddit, beatport'), track('e', 'streaming'),
                   track('f', 'gate', 'got'), track('g', 'gate', 'skip'), track('h', 'gate', local=True), track('a', 'gate')])
    # Nothing selected: what is still to get, a repeated track once.
    assert model.acquire == dict(count=5, routes='both', pending=5)
    for chosen, routes in (({'a', 'b'}, 'download'), ({'c'}, 'cart'), ({'a', 'c'}, 'both'), ({'d'}, 'both'), ({'e'}, 'both'),
                           ({'f'}, 'download')):
        model.set_selection(chosen)
        assert model.acquire == dict(count=len(chosen), routes=routes, pending=5), chosen
    model.set_selection({'d'})
    for stores, routes in ((['gate'], 'download'), (['beatport'], 'cart'), (['beatport', 'gate'], 'both')):
        model.filter('', {'stores': stores})
        assert model.acquire_plan() == dict(keys=['d'], routes=routes)
    # Any other store only narrows the list.
    model.filter('', {'stores': ['streaming']})
    model.set_selection(set())
    assert model.acquire_plan() == dict(keys=['e'], routes='both')
    model.filter('', {'stores': ['gate']})
    assert model.acquire_plan(everything=True) == dict(keys=['a', 'd'], routes='download')


def test_identical_filter_skips_work_but_keeps_exact_export_query(app):
    from PySide6.QtTest import QSignalSpy

    model = TrackModel()
    model.replace([track('a', 'bandcamp', bpm=125, camelot='8A', genre='House')])
    options = dict(stores=['bandcamp', 'beatport'], statuses=['new'], bpmMin=125, bpmMax=130, keys=['8A'], genre='House')
    model.filter('A', options)
    resets, widths = QSignalSpy(model.modelReset), QSignalSpy(model.columnContentsChanged)
    model.filter('A', dict(options, stores=['beatport', 'bandcamp'], bpmMin='125', genre=' house '))
    assert resets.count() == widths.count() == 0
    model.filter(' a ', options)
    assert model.search == ' a ' and keys(model) == ['a']
    for field, value in (('stores', ['beatport']), ('statuses', ['skip']), ('bpmMin', 126),
                         ('bpmMax', 124), ('keys', ['9B']), ('genre', 'bass')):
        model.filter(' a ', dict(options, **{field: value}))
        assert not model.visible
        model.filter(' a ', options)
        assert keys(model) == ['a']


def test_status_bpm_key_and_genre_filters_combine(app):
    model = TrackModel()
    model.replace([track('a', '', 'new', bpm=124, camelot='8A', genre='Deep House'),
                   track('b', '', 'played', bpm=128, camelot='9A', genre='Techno'),
                   track('c', '', 'got', bpm=126, camelot='8A', genre='House'),
                   track('d', '', 'skip', bpm='', camelot='', genre='house')])
    model.filter('', {'statuses': ['new', 'played', 'opened']})
    assert keys(model) == ['a', 'b']
    model.update_rows([*model.rows[:3], dict(model.rows[3], status='new')])
    assert keys(model) == ['a', 'b', 'd']
    model.filter('', {'bpmMin': 125})
    assert keys(model) == ['b', 'c']
    # A track without a BPM never passes a BPM bound.
    model.filter('', {'bpmMax': 126})
    assert keys(model) == ['a', 'c']
    model.filter('', {'keys': ['8A', '7A']})
    assert keys(model) == ['a', 'c']
    model.filter('', {'genre': ' HOUSE '})
    assert keys(model) == ['a', 'c', 'd']
    model.filter('', {'genre': 'house', 'statuses': ['got'], 'bpmMin': 120, 'bpmMax': 130})
    assert keys(model) == ['c']


def test_open_honours_the_store_filter_including_gates(backend):
    from dj_digger.models import LinkRecord
    worker, events = backend
    rows = online_rows(1)
    rows[0].records.append(LinkRecord('gate', rows[0].track, 'https://hypd.it/x', ''))
    worker.rows = rows
    opened = []
    worker.services.opening.open_one = lambda url, *args: opened.append(url)
    worker.submit('open', {'keys': ['1'], 'generation': 0, 'stores': ['gate', 'beatport']})
    wait_event(events, 'rows')
    assert opened == ['https://beatport.com/track/0']
    opened.clear()
    worker.submit('open', {'keys': ['1'], 'generation': 0, 'stores': ['gate']})
    wait_event(events, 'rows')
    assert opened == ['https://hypd.it/x']


def test_filter_rows_keeps_the_chosen_statuses():
    from dj_digger.playlist import filter_rows

    class Item:
        def __init__(self, key, haystack):
            self.key, self.haystack = key, haystack
    rows = [Item('a', 'alpha'), Item('b', 'beta')]
    status = {'a': 'got', 'b': 'new'}
    assert filter_rows(rows, '', ['new'], lambda r: status[r.key]) == [rows[1]]
    assert filter_rows(rows, 'alp', (), lambda r: status[r.key]) == [rows[0]]


def show(ui, rows, source='sc:1', generation=1):
    ui.bridge.receive('view', dict(title='Playlist', source=source, local=False, generation=generation, rows=rows))
    ui.settle()


@pytest.fixture
def ui(app, tmp_path):
    with qt.desk(tmp_path) as ui:
        ui.qml('filterTimer.interval = 0')  # the real debounced filter, on the next Qt tick
        show(ui, ROWS)
        yield ui


ROWS = [track('a', 'bandcamp'), track('b', 'beatport'), track('c', 'bandcamp, beatport', 'got')]


def marks(ui):
    return sorted(m.property('category') for m in ui.item('storeFilter').property('contentItem').childItems()
                  if m.objectName() == 'storeFilterMark' and m.isVisible())


def test_switching_views_resets_once_and_cancels_pending_search(app, tmp_path):
    from PySide6.QtTest import QSignalSpy

    with qt.desk(tmp_path) as ui:
        model = ui.bridge.table
        show(ui, ROWS)
        for status, rows, source in [('', [], 'empty'), ('skip', [track('s', '', 'skip')], 'other')]:
            ui.qml(f'statusFilter = "{status}"; applyFilters(); search.text = "pending"')
            assert ui.qml('filterTimer.running')
            resets, widths = QSignalSpy(model.modelReset), QSignalSpy(model.columnContentsChanged)
            show(ui, rows, source, 2 if not status else 3)
            assert resets.count() == widths.count() == 1
            assert not ui.qml('filterTimer.running') and not model.search
            assert model.statuses == ({status} if status else set()) and model.visible == rows


def test_search_keystrokes_and_pending_filter_do_not_retarget_skip(app, tmp_path):
    from PySide6.QtTest import QTest

    with qt.desk(tmp_path) as ui:
        model = ui.bridge.table
        show(ui, ROWS)
        model.select(0)
        ui.qml('search.forceActiveFocus()')
        QTest.keyClick(ui.window, Qt.Key_K)
        assert ui.qml('search.text') == 'k' and not model.search
        assert not any(call[0] == 'mark' for call in ui.bridge.backend.calls)
        QTest.keyClick(ui.window, Qt.Key_Backspace)
        ui.qml('setStatusFilter("new"); search.text = "pending"')
        show(ui, [track('other', 'bandcamp'), track('hidden', 'bandcamp', 'skip')], 'sc:2', 2)
        assert keys(model) == ['other'] and not ui.qml('filterTimer.running')
        ui.item('trackTable').forceActiveFocus()
        ui.key(Qt.Key_Down)
        ui.key(Qt.Key_K)
        assert ui.bridge.backend.calls[-1] == ('mark', dict(keys=['other'], generation=2, status='skip'))


def test_qml_stores_are_ticked_with_the_mouse_and_cleared_at_once(ui):
    """One drop-down of store ticks: it stays open while several are ticked, and none ticked shows every store."""
    table, button, qml = ui.bridge.table, ui.item('storeFilter'), ui.qml
    assert button.property('text') == 'Stores' and not button.property('checked') and not marks(ui)
    ui.click(button)
    options = {name: ui.item('storeOption-' + name) for name in ('bandcamp', 'beatport')}
    assert [(o.property('text'), o.property('count')) for o in options.values()] == [('Bandcamp', 2), ('Beatport', 2)]
    ui.click(options['beatport'])
    assert table.store_filter == {'beatport'} and keys(table) == ['b', 'c'] and marks(ui) == ['beatport']
    assert [o.property('checked') for o in options.values()] == [False, True]
    assert button.property('text') == 'Stores: Beatport' and button.property('checked')
    ui.click(options['bandcamp'])
    assert table.store_filter == {'beatport', 'bandcamp'} and marks(ui) == ['bandcamp', 'beatport']
    qml('storePopup.close(); setStatusFilter("skip")')
    ui.settle()
    # One button clears every filter and leaves with them; so does the empty state's.
    clear = ui.item('clearAllFilters')
    ui.click(clear)
    assert table.store_filter == set() and qml('statusFilter') == '' and not clear.isVisible()
    assert ui.window.activeFocusItem() is ui.item('trackTable')
    qml('setStatusFilter("skip"); search.text = "zzz"')
    ui.settle()
    ui.click(ui.item('clearFilters'))
    assert keys(table) == ['a', 'b', 'c'] and qml('statusFilter + search.text') == ''


def test_qml_stores_are_ticked_with_the_keyboard(ui):
    window, table, button, qml = ui.window, ui.bridge.table, ui.item('storeFilter'), ui.qml

    def focused(index):
        """Whether the ring is on the ``index``-th store."""
        item = qml(f'storeOptions.itemAt({index})')
        return window.activeFocusItem() is item and item.property('visualFocus')

    button.forceActiveFocus(Qt.TabFocusReason)
    ui.key(Qt.Key_Space)
    assert qml('storePopup.opened') and focused(0)
    ui.key(Qt.Key_Down)
    assert focused(1)
    ui.key(Qt.Key_Down)  # past the last store the list wraps, never leaves the popup
    assert focused(0)
    ui.key(Qt.Key_Up)
    ui.key(Qt.Key_Space)
    store = window.activeFocusItem().property('category')
    assert focused(1) and table.store_filter == {store}
    ui.key(Qt.Key_Escape)
    assert not qml('storePopup.visible') and window.activeFocusItem() is button and button.property('visualFocus')
    # While a track is loaded Space plays; Return opens the list and ticks just the same, ring and all, every time.
    ui.bridge.receive('audio', dict(key='a', title='a', playing=True, position=1, duration=60))
    for _ in range(2):
        ui.key(Qt.Key_Return)
        assert qml('storePopup.opened') and focused(0)
        first = window.activeFocusItem().property('category')
        for ticked in ({store} ^ {first}, {store}):
            ui.key(Qt.Key_Return)
            assert table.store_filter == ticked
        ui.key(Qt.Key_Escape)
        assert window.activeFocusItem() is button and button.property('visualFocus')


def test_qml_filters_follow_the_view(ui):
    table, qml = ui.bridge.table, ui.qml
    # H toggles the status filter between all and unhandled; the combo box follows.
    ui.item('trackTable').forceActiveFocus()
    ui.key(Qt.Key_H)
    assert keys(table) == ['a', 'b'] and qml('statusBox.currentIndex') == 1
    # A store that leaves the view leaves the filter; another view clears search, keeps the status.
    qml('toggleStore("beatport"); search.text = "a"')
    ui.settle()
    assert table.store_filter == {'beatport'}
    show(ui, [track('a', 'bandcamp')], generation=2)
    assert table.store_filter == set() and qml('search.text') == 'a'
    show(ui, ROWS, 'sc:2', 3)
    assert qml('search.text') == '' and table.statuses == {'new', 'played', 'opened'}
    # A long list stops above the window's bottom edge and scrolls the rest; three marks at most fit the button.
    show(ui, [track('m', 'bandcamp, beatport, traxsource, junodownload, apple, soundcloud, streaming, others')], 'sc:4', 4)
    for name in ('bandcamp', 'beatport', 'traxsource', 'apple', 'soundcloud'):
        qml(f'toggleStore("{name}")')
    ui.settle()
    button = ui.item('storeFilter')
    assert len(marks(ui)) == 3 and ui.item('storeFilterMore', button).property('text') == '+2'
    ui.window.setHeight(int(button.mapToScene(QPointF(0, button.height())).y()) + 200)
    ui.settle()
    ui.click(button)
    bottom = button.mapToScene(QPointF(0, button.height())).y() + qml('storePopup.height')
    assert bottom <= ui.window.height() and qml('storePopup.contentItem.contentHeight > storePopup.contentItem.height')


def test_the_selection_count_clears_and_the_main_button_stays_in_the_smallest_window(app, tmp_path):
    with qt.main_window(tmp_path) as (win, bridge, warnings):
        bridge.receive('ready', {})
        bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=1,
                                    rows=[dict(track(k, 'bandcamp'), url=f'https://soundcloud.com/x/{k}') for k in 'abc']))
        for language, width in (('en', 1400), ('en', 760), ('ru', 760)):
            bridge.language(language)
            win.setWidth(width)
            qt.settle(win)
            count, acquire = (qt.find(win.contentItem(), name) for name in ('selectionCount', 'acquireButton'))
            assert not count.isVisible()
            bridge.table.selectAll()
            qt.settle(win)
            assert count.isVisible() and '3' in count.property('text')
            for button in (count, acquire):
                left = button.mapToScene(QPointF(0, 0)).x()
                assert button.isVisible() and left >= 0 and left + button.width() <= win.width()
            assert qt.qml(win, 'acquireButton.Accessible.name')
            # Only the longest filter names take room from Mark owned and Skip; those two stay in the menu.
            assert qt.qml(win, 'ownedButton.visible && skipButton.visible') is (language == 'en')
            qt.click(win, count)
            assert bridge.table.keys() == [] and win.findChild(type(acquire), 'trackTable').hasActiveFocus()
        bridge.language('en')
        assert not warnings
