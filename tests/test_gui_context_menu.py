"""The track context menu: entries per view, counts, reasons, and the ways it opens."""

import pytest
import qt
from qt import qml, row, settle


@pytest.fixture
def window(app, tmp_path):
    with qt.main_window(tmp_path) as (win, bridge, warnings):
        bridge.receive('ready', {})
        yield win, bridge
        assert not warnings


def shown(win):
    """Every entry on offer: the menu's own, then those of Find in stores and More."""
    return [name for menu in qt.MENUS for name in qt.menu_shown(win, menu)]


def entry(win, name):
    return qt.menu_entry(name)


def test_menu_entries_follow_the_view_and_name_counts(window):
    from PySide6.QtGui import QGuiApplication
    win, bridge = window
    win.setWidth(1200)
    bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=1,
                                rows=[dict(row('a', 'Alpha'), url='https://soundcloud.com/x/a'),
                                      dict(row('b', 'Beta'), url='javascript:alert(1)'), row('c', 'Gamma')]))
    bridge.table.selectAll()
    qml(win, 'contextMenu.open()')
    settle(win)
    assert qt.menu_shown(win, 'contextMenu') == ['play', 'acquire', 'owned', 'skip', 'remove']
    assert qt.menu_shown(win, 'storesMenu') == ['findInStores']
    assert qt.menu_shown(win, 'moreMenu') == ['open', 'reset', 'resetGlobal', 'unshare', 'assignFile', 'detachFile', 'copy', 'copyLink']
    # Rows without a SoundCloud track link cannot have their reposts undone.
    assert qml(win, entry(win, 'unshare') + '.enabled') is False and qml(win, entry(win, 'unshare') + '.reason')
    # Translations may already be installed by another test, so labels are checked by what they carry.
    assert '3' in qml(win, entry(win, 'remove') + '.text')
    assert qml(win, entry(win, 'remove') + '.destructive') is True
    assert qml(win, entry(win, 'acquire') + '.shortcutText') == 'D'
    qml(win, 'contextMenu.close()')
    win.setWidth(760)
    qml(win, 'sidebar.SplitView.preferredWidth = 320')
    settle(win)
    assert qml(win, 'moreActions.visible') and qml(win, 'acquireButton.visible')
    qml(win, 'contextMenu.open()')
    settle(win)
    assert {'acquire', 'owned', 'skip'} <= set(shown(win))
    assert {'selectAll', 'invert'}.isdisjoint(shown(win))
    qml(win, 'contextMenu.close()')
    win.setWidth(1200)
    # Only web addresses are copied.
    bridge.copyLinks()
    assert QGuiApplication.clipboard().text() == 'https://soundcloud.com/x/a'

    bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=2,
                                rows=[row('a', 'Alpha'), row('b', 'Beta')]))
    bridge.table.selectAll()
    qml(win, 'contextMenu.open()')
    settle(win)
    assert shown(win) == ['play', 'skip', 'reveal', 'findInStores', 'reset', 'edit', 'analyze', 'export', 'copy',
                          'deleteFiles']
    assert '2' in qml(win, entry(win, 'deleteFiles') + '.text')
    # Disabled entries say why.
    assert qml(win, entry(win, 'edit') + '.enabled') is False
    for name in ('edit', 'reveal'):
        item = entry(win, name)
        assert qml(win, f'{item}.reason') and qml(win, f'{item}.contentItem.children[0].text') == qml(win, f'{item}.text + " (" + {item}.reason + ")"')
    qml(win, 'contextMenu.close()')


def test_menu_opens_from_keyboard_and_empty_area_and_saves_an_edit(window):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    win, bridge = window
    bridge.receive('view', dict(title='Local', source='fixture', local=True, generation=1,
                                rows=[row('a', 'Alpha'), row('b', 'Beta')]))
    bridge.table.select(1)
    table = win.findChild(QQuickItem, 'trackTable')
    table.forceActiveFocus()
    settle(win)
    QTest.keyClick(win, Qt.Key_Menu)
    assert qml(win, 'contextMenu.visible') is True
    qml(win, 'contextMenu.close()')
    settle(win)
    QTest.keyClick(win, Qt.Key_F10, Qt.ShiftModifier)
    assert qml(win, 'contextMenu.visible') is True
    qml(win, 'contextMenu.close()')
    settle(win)
    # Below the last row a right click keeps the selection and opens the menu.
    below = table.mapToScene(QPointF(40, table.height() - 10)).toPoint()
    QTest.mouseClick(win, Qt.RightButton, pos=below)
    assert qml(win, 'contextMenu.visible') is True and bridge.table.keys() == ['b']
    qml(win, 'contextMenu.close()')
    settle(win)
    # A right click while a name is being edited saves the edit before the menu opens.
    qml(win, 'table.startEditing("a", titleColumn)')
    settle(win)
    QTest.keyClick(win, 'Z')
    other = table.mapToScene(QPointF(40, 34 + 17)).toPoint()
    QTest.mouseClick(win, Qt.RightButton, pos=other)
    settle(win)
    assert ('rename', dict(keys=['a'], field='title', value='Z', generation=1)) in bridge.backend.calls
    assert qml(win, 'contextMenu.visible') is True
    assert qml(win, 'table.editKey') == ''
    qml(win, 'contextMenu.close()')
    settle(win)
    assert table.hasActiveFocus()


def test_send_to_and_find_in_follow_the_current_selection(window):
    win, bridge = window
    bridge.receive('view', dict(title='Playlist', source='sc:1', local=False, generation=3,
                                rows=[dict(row('a', 'Alpha'), url='https://soundcloud.com/x/a', publishable=True),
                                      dict(row('b', 'Beta'), media='local-file')]))
    bridge.receive('sidebar', dict(items=[dict(source='local-playlist:1', title='Local', count=0),
                                          dict(source='remote', title='Mine', count=0, owned=True),
                                          dict(source='foreign', title='Other', count=0),
                                          dict(source='sc-snapshot:daily', title='Daily', count=2)]))
    bridge.table.select(0)
    qml(win, 'contextMenu.open()')
    settle(win)
    # Playlists sit under a heading for where they live, without a suffix on every row.
    entries = [qml(win, f'sendToMenu.itemAt({i}).text ?? sendToMenu.itemAt({i}).title') for i in range(qml(win, 'sendToMenu.count'))]
    assert entries == ['Create playlist from selection…', 'SoundCloud', 'Mine', 'DJ Digger', 'Local', 'Other', 'Daily']
    assert qml(win, 'sendToMenu.itemAt(2).enabled')
    assert 'openSoundCloud' in qt.menu_shown(win, 'moreMenu')
    websites = 'Array.from({length: storesMenu.count}, (_, i) => storesMenu.itemAt(i)).filter(i => i.visible && !i.objectName).map(i => i.text).join("|")'
    qml(win, 'storesMenu.open()')
    settle(win)
    assert qml(win, websites).split('|')[1:] == ['Beatport', 'Bandcamp', 'YouTube', 'YouTube Music', 'Spotify']  # after their heading
    qml(win, 'Array.from({length: storesMenu.count}, (_, i) => storesMenu.itemAt(i)).find(i => i.text === "YouTube Music").triggered()')
    assert ('track_link', dict(keys=['a'], generation=3, provider='YouTube Music')) in bridge.backend.calls
    bridge.table.selectAll()
    assert qml(win, 'storesMenu.enabled') and qml(win, websites) == ''  # a website is searched for one track at a time
    assert qml(win, 'sendToMenu.itemAt(2).enabled && sendToMenu.itemAt(4).enabled && sendToMenu.itemAt(5).enabled')
    assert not qml(win, 'sendToMenu.itemAt(6).enabled')
    assert qml(win, 'sendToMenu.itemAt(6).reason') == 'Recommendation snapshots are read-only'
    qml(win, 'sendToMenu.itemAt(5).triggered()')
    assert ('add_to_playlist', dict(source='foreign', keys=['a', 'b'], generation=3)) in bridge.backend.calls
    assert 'openSoundCloud' not in qt.menu_shown(win, 'moreMenu')
    qml(win, 'sendToMenu.itemAt(4).triggered()')
    assert ('add_to_playlist', dict(source='local-playlist:1', keys=['a', 'b'], generation=3)) in bridge.backend.calls


def test_one_remove_entry_also_in_an_owned_soundcloud_playlist(window):
    """Remove takes tracks out here and, in a set the account owns, on SoundCloud too: there is no second entry."""
    win, bridge = window
    rows = [dict(row('a', 'Alpha'), url='https://soundcloud.com/x/a'), dict(row('b', 'Beta'), url='https://soundcloud.com/x/b')]
    bridge.receive('sidebar', dict(items=[dict(source='https://soundcloud.com/me/sets/mine', title='Mine', count=2, owned=True)]))
    bridge.receive('view', dict(title='Mine', source='https://soundcloud.com/me/sets/mine', local=False, generation=2, rows=rows))
    bridge.table.selectAll()
    qml(win, 'contextMenu.open()')
    settle(win)
    assert 'removeFromSoundCloud' not in shown(win) and 'remove' in shown(win)
    item = entry(win, 'remove')
    assert qml(win, f'{item}.destructive') is True and qml(win, f'{item}.enabled') is True
    qml(win, f'{item}.action.trigger()')
    calls = [c for c in bridge.backend.calls if c[0] in ('remove', 'remove_from_soundcloud')]
    assert len(calls) == 1 and calls[0][0] == 'remove' and calls[0][1]['keys'] == ['a', 'b']
    qml(win, 'contextMenu.close()')


def test_nothing_animates_or_ticks_at_idle(window):
    """No track, nothing busy, window active: no frame loop, animation or timer is left running (idle CPU)."""
    from PySide6.QtCore import QObject
    win, _bridge = window
    win.setProperty('animations', True)
    win.show()
    win.requestActivate()
    settle(win)
    assert qml(win, 'motion') is True

    def running():
        return sorted(o.objectName() or o.metaObject().className() for o in win.findChildren(QObject)
                      if any(kind in o.metaObject().className() for kind in ('Animation', 'Timer'))
                      and o.property('running') and not o.property('paused'))

    # Start-up one-shots (the play button's pop, 50 ms settles) end first.
    assert qt.wait(lambda: not running(), 3000), running()
