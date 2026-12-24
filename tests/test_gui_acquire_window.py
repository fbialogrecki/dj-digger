"""The one button, its key and its report in the real window (Main.qml, AcquireReport.qml)."""

import pytest
import qt
from PySide6.QtCore import Qt


@pytest.fixture
def ui(app, tmp_path):
    qt.untranslated(app)
    with qt.desk(tmp_path) as ui:
        yield ui


@pytest.fixture
def sent(ui, monkeypatch):
    calls = []
    monkeypatch.setattr(ui.bridge.backend, 'submit', lambda action, values=None, *rest: calls.append((action, values)))
    return calls


def show(ui, source='sc:1', *stores):
    ui.bridge.receive('view', dict(title='Night', source=source, local=False, generation=1, rows=[
        dict(qt.row(str(n), f'Track {n}'), stores=store, storeNames=store) for n, store in enumerate(stores, 1)]))
    ui.settle()


def acquired(calls):
    return [values for action, values in calls if action == 'acquire']


def test_the_button_counts_what_is_left_and_the_key_needs_a_selection(ui, sent):
    show(ui, 'sc:1', 'gate', 'bandcamp', 'beatport')
    assert ui.item('acquireButton').property('text') == 'Download / add to cart (3)'
    ui.key(Qt.Key_D)
    assert not acquired(sent)
    ui.click(ui.item('acquireButton'))
    assert [(v['keys'], v['routes']) for v in acquired(sent)] == [(['1', '2', '3'], 'both')]
    ui.bridge.table.select(1)
    ui.settle()
    assert ui.item('acquireButton').property('text') == 'Add to cart'
    ui.key(Qt.Key_D)
    assert [(v['keys'], v['routes']) for v in acquired(sent)][1:] == [(['2'], 'cart')]


def test_a_sidebar_playlist_opens_first_and_then_starts_with_all_its_tracks(ui, sent):
    show(ui, 'sc:1', 'gate')
    ui.qml('root.acquirePlaylist("sc:2")')
    assert not acquired(sent), 'it waits for the playlist it is about'
    show(ui, 'sc:2', 'gate', 'bandcamp')
    assert ui.wait(lambda: acquired(sent))
    assert [(v['keys'], v['routes']) for v in acquired(sent)] == [(['1', '2'], 'both')]


def test_the_report_opens_by_itself_and_its_steps_name_their_run_and_track(ui, sent):
    track = dict(key='7', label='Ilsa – Harbor', reason=['several store tracks match; choose one'], choose=True, page=True)
    report = dict(id='run', notes=[], actions=[['resume', 'Try again ({0})', 2]], sections=[
        dict(name='failed', label='Failed', rows=[track]),
        dict(name='skipped', label='Skipped', rows=[dict(track, key='8', label='Owned', choose=False, page=False)])])
    ui.bridge.receive('acquireReport', report)
    assert ui.wait(lambda: ui.qml('acquireDialog.opened'))
    ui.settle()
    assert [line.get('label') for line in ui.qml('acquireView.lines').toVariant()] == ['Failed', 'Ilsa – Harbor', 'Skipped']
    ui.click(ui.item('acquire-page', ui.item('acquireList')))
    assert ui.qml('acquireDialog.opened') and sent[-1] == ('acquire_next', dict(id='run', choice='page', key='7'))
    ui.click(ui.item('acquire-choose', ui.item('acquireList')))
    assert sent[-1][0] == 'store_review' and sent[-1][1]['keys'] == ['7']
    ui.click(ui.item('acquire-resume', ui.item('acquireActions')))
    assert sent[-1] == ('acquire_next', dict(id='run', choice='resume', key=''))
    assert ui.wait(lambda: not ui.qml('acquireDialog.visible'))
