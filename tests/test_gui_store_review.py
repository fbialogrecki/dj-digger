"""The desktop's store search: offer, results, review, covers, Preferences and cart safety words (§3.8).

Everything is fed in as events: no extension, store page or cover server is ever reached."""
import json
import struct
import zlib
from pathlib import Path

import pytest
from test_gui import app, backend, row, wait_event  # noqa: F401  (skips without PySide6; fixtures)
from test_store_search import browser  # noqa: F401  (a fake extension session)

from dj_digger.cart_models import CartResult
from dj_digger.services.store_search import Result
from dj_digger.store_match import Candidate

SOURCE = 'csv:spotify:abc'
COVER = 'https://geo-media.beatport.com/image_size/500x500/cover.jpg'
LANGUAGES = ('de', 'es', 'fr', 'it', 'pl', 'ru')


def png(width, height):
    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtGui import QColor, QImage
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor('#408294'))
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.WriteOnly)
    image.save(buffer, 'PNG')
    return bytes(data)


def png_header(width, height):
    """A PNG that only claims its size: decoding it would need width × height × 4 bytes."""
    body = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    chunk = b'IHDR' + body
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I', len(body)) + chunk + struct.pack('>I', zlib.crc32(chunk))


def test_store_cover_reads_the_header_before_decoding(app):  # noqa: F811
    from PySide6.QtGui import QImage

    from dj_digger.gui.artwork import store_cover
    image = store_cover(png(300, 200))
    assert image.startswith('data:image/png;base64,')
    import base64
    decoded = QImage.fromData(base64.b64decode(image.partition(',')[2]))
    assert (decoded.width(), decoded.height()) == (96, 96)
    for refused in (b'', b'not a picture', png_header(100_000, 100_000), png(5000, 1), b'GIF89a' + b'\0' * 32,
                    png(300, 200)[:40]):
        assert store_cover(refused) == ''


def coloured(width, height, kind='PNG'):
    """A picture whose centre square is green and whose rest is red."""
    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtGui import QColor, QImage, QPainter
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor('red'))
    side = min(width, height)
    painter = QPainter(image)
    painter.fillRect((width - side) // 2, (height - side) // 2, side, side, QColor('lime'))
    painter.end()
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.WriteOnly)
    assert image.save(buffer, kind)
    return bytes(data)


def cover_pixels(url):
    import base64

    from PySide6.QtGui import QImage
    assert url.startswith('data:image/png;base64,')
    return QImage.fromData(base64.b64decode(url.partition(',')[2]))


@pytest.mark.parametrize('width, height', [(400, 3), (3, 400)])
def test_store_cover_never_makes_a_picture_bigger_than_the_one_it_read(app, monkeypatch, width, height):  # noqa: F811
    """Cropping a long thin cover: no step may hold more pixels than the decoded picture or the result."""
    from PySide6.QtGui import QImage, QImageReader

    from dj_digger.gui import artwork
    made = []

    class Watched(QImage):
        def scaled(self, *args):
            made.append(super().scaled(*args).size())
            return Watched(super().scaled(*args))

        def copy(self, *args):
            made.append(super().copy(*args).size())
            return Watched(super().copy(*args))

    class Reader(QImageReader):
        def read(self):
            return Watched(super().read())

    monkeypatch.setattr(artwork, 'QImageReader', Reader)
    picture = cover_pixels(artwork.store_cover(coloured(width, height)))
    assert (picture.width(), picture.height()) == (96, 96)
    assert max([size.width() * size.height() for size in made], default=0) <= max(width * height, 96 * 96), made


@pytest.mark.parametrize('kind', ['PNG', 'JPEG', 'WEBP'])
@pytest.mark.parametrize('width, height', [(4096, 1), (1, 4096), (300, 120), (120, 300), (200, 200)])
def test_store_cover_keeps_the_centre_of_any_shape(app, kind, width, height):  # noqa: F811
    from PySide6.QtGui import QColor

    from dj_digger.gui.artwork import store_cover
    picture = cover_pixels(store_cover(coloured(width, height, kind)))
    assert (picture.width(), picture.height()) == (96, 96)
    if min(width, height) > 1:  # one pixel row: a lossy format blends it with its red neighbours
        centre = picture.pixelColor(48, 48)
        assert centre.green() > 200 and centre.red() < 60, (kind, width, height, centre.name())
    else:
        assert picture.pixelColor(48, 48) == picture.pixelColor(0, 95) != QColor('transparent'), 'one pixel fills it'


@pytest.fixture
def window(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from dj_digger.gui.bridge import Bridge

    class PassiveBackend:
        def __init__(self, emit):
            self.calls = []
        def submit(self, *args):
            self.calls.append(args)

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda items: warnings.extend(str(w) for w in items))
    bridge = Bridge(engine, backend_factory=PassiveBackend, home_path=tmp_path)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    win = engine.rootObjects()[0]
    win.setProperty('animations', False)
    win.setWidth(1200)
    bridge.receive('ready', {})
    try:
        yield win, bridge
        assert not warnings
    finally:
        import shiboken6
        shiboken6.delete(engine)


def qml(win, expression):
    from PySide6.QtQml import QQmlEngine, QQmlExpression
    return QQmlExpression(QQmlEngine.contextForObject(win), win, expression).evaluate()[0]


def settle(win):
    from PySide6.QtTest import QSignalSpy
    painted = QSignalSpy(win.frameSwapped)
    win.update()
    assert painted.wait(3000)


def child(win, name):
    from PySide6.QtCore import QObject
    return win.findChild(QObject, name)


def calls(bridge, name):
    return [values for action, *rest in bridge.backend.calls if action == name for values in rest]


def view(bridge, rows, generation=1):
    bridge.receive('view', dict(title='Imported', source=SOURCE, local=False, generation=generation, rows=rows))


def track(key, title, **extra):
    return dict(row(key, title), artist='Supra', storeSearch=True, **extra)


def candidate(title, version='Original Mix', duration=372000, artwork=COVER):
    return dict(title=title, artist='Supra', version=version, duration=duration, artwork=artwork, isrc='')


def result(key, store, status, candidates=(), saved='', token=None):
    return dict(key=key, store=store, status=status, token=token or f'{key}-{store}', saved=saved, candidates=list(candidates))


def results(bridge, items, code='ok', resume='', generation=1):
    bridge.receive('storeResults', dict(generation=generation, source=SOURCE, code=code, results=items, resume=resume))


def test_offer_is_a_banner_beside_import_questions_and_searches_only_when_asked(window):
    win, bridge = window
    view(bridge, [track('a', 'Orbit'), track('b', 'Halo')])
    # An import's own question is open; the offer never covers it with a second dialog.
    bridge.receive('question', dict(id='q1', title='Import', body='', fields=[], ok='OK', cancel='Cancel', error=''))
    bridge.receive('storeOffer', dict(generation=2, source=SOURCE, token='old', count=2))
    assert not bridge.storeOffer, 'an offer for another view is dropped'
    bridge.receive('storeOffer', dict(generation=1, source=SOURCE, token='t1', count=2))
    settle(win)
    assert qml(win, 'dialog.visible') and not qml(win, 'storeDialog.visible')
    banner = child(win, 'storeBanner')
    assert banner.property('visible') and '2 tracks' in child(win, 'storeBannerText').property('text')
    assert 'adds nothing to a cart' in child(win, 'storeBannerText').property('text')
    child(win, 'storeBannerDismiss').clicked.emit()
    assert not banner.property('visible') and not calls(bridge, 'store_search')
    bridge.receive('storeOffer', dict(generation=1, source=SOURCE, token='t2', count=2))
    child(win, 'storeBannerSearch').clicked.emit()
    assert calls(bridge, 'store_search') == [dict(generation=1, source=SOURCE, token='t2')]
    assert not bridge.storeOffer
    results(bridge, [], code='busy')
    assert bridge.storeOffer['token'] == 't2' and banner.property('visible'), 'a busy worker leaves the offer open'
    bridge.acceptStoreOffer()
    assert len(calls(bridge, 'store_search')) == 2
    results(bridge, [result('a', 'beatport', 'none')])
    bridge.acceptStoreOffer()
    assert len(calls(bridge, 'store_search')) == 2, 'a token is sent once it is accepted'


def test_long_results_list_only_what_is_shown_and_fetch_few_covers_at_a_time(window):
    from PySide6.QtTest import QSignalSpy
    win, bridge = window
    view(bridge, [track(str(i), f'Track {i}') for i in range(250)])
    items = [result(str(i), store, 'choose' if i % 2 else 'certain',
                    [candidate(f'Track {i}'), candidate(f'Track {i}', 'Extended Mix', 0)])
             for i in range(250) for store in ('beatport', 'bandcamp')]
    results(bridge, items)
    settle(win)
    assert child(win, 'storeBanner').property('visible')
    assert 'To choose: 250' in child(win, 'storeBannerText').property('text')
    assert COVER not in json.dumps(bridge.storeResults.items), 'no cover address reaches QML'
    assert calls(bridge, 'store_cover') == [], 'no cover is fetched before the review is open'
    child(win, 'storeBannerReview').clicked.emit()
    settle(win)
    assert qml(win, 'storeDialog.visible') and qml(win, 'storeList.count') == 500
    shown = qml(win, 'storeList.contentItem.children.length')
    assert shown < 40, 'a delegate exists only near the visible rows'
    assert qml(win, 'storeList.itemAtIndex(0).entry.status') == 'choose', 'rows to choose come first'
    requested = calls(bridge, 'store_cover')
    assert len(requested) == 3 and all(set(r) == {'token', 'index'} for r in requested)
    spy = QSignalSpy(bridge.storeCover)
    first = requested[0]
    import base64
    picture = 'data:image/png;base64,' + base64.b64encode(png(4, 4)).decode()
    bridge.receive('storeCover', dict(first, image=picture))
    assert bridge.storeCoverFor(first['token'], first['index']) == picture and spy.count() == 1
    assert len(calls(bridge, 'store_cover')) == 4, 'the next shown cover is asked for once one is back'
    # Refused or late: an address, or a list no longer shown, is never kept or passed on.
    second = requested[1]
    bridge.receive('storeCover', dict(second, image=COVER))
    bridge.receive('storeCover', dict(token='gone', index=0, image=picture))
    assert bridge.storeCoverFor(second['token'], second['index']) == '' and spy.count() == 1
    bridge.receive('storeCover', dict(requested[2], image=''))  # absent or broken: the store mark stays
    assert spy.count() == 2
    qml(win, 'storeList.positionViewAtEnd()')
    settle(win)
    assert len(calls(bridge, 'store_cover')) <= 3 + 3 + 1, 'scrolled-past covers are dropped from the queue'
    results(bridge, [result('1', 'beatport', 'none', token='fresh')])
    bridge.receive('storeCover', dict(requested[0], image=picture))
    assert bridge.storeCoverFor(requested[0]['token'], requested[0]['index']) == '', 'a late cover never lands on a new list'


def test_keyboard_moves_between_results_and_decides_once(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    win, bridge = window
    view(bridge, [track('a', 'Orbit'), track('b', 'Halo'), track('c', 'Dune')])
    results(bridge, [result('b', 'beatport', 'certain', [candidate('Halo', artwork='')], saved='certain'),
                     result('a', 'beatport', 'choose', [candidate('Orbit', artwork=''), candidate('Orbit', 'Extended Mix', artwork='')]),
                     result('c', 'bandcamp', 'blocked')])
    child(win, 'storeBannerReview').clicked.emit()
    settle(win)
    focused = win.activeFocusItem()
    assert focused.objectName() == 'storeChoose' and qml(win, 'storeList.currentIndex') == 0
    assert qml(win, 'storeList.itemAtIndex(0).Accessible.name').startswith('Beatport. Supra – Orbit. Choose the right track')
    # Rows to choose first, then what could not be checked, then what was found.
    QTest.keyClick(win, Qt.Key_Down)
    settle(win)
    assert qml(win, 'storeList.currentIndex') == 1 and win.activeFocusItem().objectName() == 'storeFind'
    QTest.keyClick(win, Qt.Key_Space)
    assert calls(bridge, 'track_link') == [dict(provider='Bandcamp', keys=['c'], generation=1)]
    QTest.keyClick(win, Qt.Key_End)
    settle(win)
    assert qml(win, 'storeList.currentIndex') == 2 and win.activeFocusItem().objectName() == 'storeNotThis'
    QTest.keyClick(win, Qt.Key_Tab)
    assert win.activeFocusItem().objectName() == 'storeForget', 'Tab stays in the current row'
    QTest.keyClick(win, Qt.Key_Home)
    settle(win)
    QTest.keyClick(win, Qt.Key_Space)
    assert calls(bridge, 'store_decide') == [dict(generation=1, source=SOURCE, token='a-beatport', choice=0)]
    assert qml(win, 'storeList.itemAtIndex(0).entry.pending')
    bridge.decideStore(0, 'reject')
    assert len(calls(bridge, 'store_decide')) == 1, 'one decision per result'
    bridge.receive('storeDecision', dict(generation=1, source=SOURCE, key='a', store='beatport', status='manual'))
    settle(win)
    assert qml(win, 'storeList.itemAtIndex(0).entry.decided') == 'manual'
    assert qml(win, 'root.storeStatusHint(storeList.itemAtIndex(0).entry)') == 'Saved. It now counts as a Beatport link.'
    assert win.activeFocusItem().objectName() == 'storeAgain', 'the keyboard is not stranded after a decision'
    assert not calls(bridge, 'cart') and not calls(bridge, 'acquire'), 'choosing never adds to a cart'


def test_busy_keeps_the_list_and_a_used_up_choice_shows_what_is_saved(window):
    win, bridge = window
    view(bridge, [track('a', 'Orbit')])
    results(bridge, [result('a', 'beatport', 'choose', [candidate('Orbit')]),
                     result('a', 'bandcamp', 'unverified')])
    results(bridge, [], code='busy')
    assert len(bridge.storeResults.items) == 2 and 'current task' in bridge.message
    bridge.decideStore(0, 0)
    results(bridge, [], code='busy')
    assert not bridge.storeResults.items[0]['pending'], 'a choice refused as busy can be made again'
    bridge.decideStore(0, 0)
    assert len(calls(bridge, 'store_decide')) == 2
    results(bridge, [], code='stale')
    assert calls(bridge, 'store_review') == [dict(generation=1, source=SOURCE, keys=['a'])]
    results(bridge, [result('a', 'beatport', 'manual', [candidate('Orbit')], saved='manual', token='n1')])
    assert bridge.storeResults.items[0]['token'] == 'n1' and qml(win, 'storeDialog.visible'), 'a review opens itself'
    results(bridge, [], code='stale')
    assert 'changed' in bridge.message and len(calls(bridge, 'store_review')) == 1, 'reloaded once, not in a loop'
    bridge.decideStore(0, 'reject')
    results(bridge, [], code='stale')
    results(bridge, [], code='empty')
    assert not bridge.storeResults.items and not bridge.storeReport, 'nothing stale stays waiting after the reload'
    assert bridge.message == 'No saved store results for the selection.'


def test_missing_extension_offers_connect_and_resume_and_a_new_view_clears_it(window):
    win, bridge = window
    view(bridge, [track('a', 'Orbit')])
    results(bridge, [], code='missing', resume='r1')
    settle(win)
    assert 'browser extension' in child(win, 'storeBannerText').property('text')
    assert child(win, 'storeBannerConnect').property('visible') and child(win, 'storeBannerResume').property('visible')
    assert not child(win, 'storeBannerReview').property('visible')
    child(win, 'storeBannerConnect').clicked.emit()
    child(win, 'storeBannerResume').clicked.emit()
    child(win, 'storeBannerResume').clicked.emit()
    assert calls(bridge, 'connect_browser') == [{}]
    assert calls(bridge, 'store_search') == [dict(generation=1, source=SOURCE, token='r1')], 'a resume token is used once'
    results(bridge, [], code='busy')
    assert bridge.storeReport['resume'] == 'r1', 'a busy worker keeps Resume'
    results(bridge, [result('a', 'beatport', 'none')], code='cancelled', resume='r2')
    assert 'Resume looks up the rest' in child(win, 'storeBannerText').property('text')
    view(bridge, [track('b', 'Halo')], generation=2)
    assert not bridge.storeReport and not bridge.storeResults.items and not child(win, 'storeBanner').property('visible')
    results(bridge, [result('a', 'beatport', 'none')], generation=1)
    assert not bridge.storeResults.items, 'results for an earlier view are dropped'


def test_menu_offers_search_and_review_only_where_they_apply(window):
    win, bridge = window
    view(bridge, [track('a', 'Orbit', storeSaved=True), dict(track('b', 'Halo'), storeSearch=False, youtubeApi=True),
                  dict(track('c', 'Dune'), storeSearch=False)])
    entry = 'Array.from({length: contextMenu.count}, (_, i) => contextMenu.itemAt(i)).find(i => i.objectName === "%s")'
    bridge.table.select(1)
    qml(win, 'contextMenu.open()')
    settle(win)
    assert not qml(win, entry % 'findInStores' + '.enabled')
    assert qml(win, entry % 'findInStores' + '.reason') == 'YouTube titles stay in DJ Digger'
    assert not qml(win, entry % 'storeResults' + '.visible')
    qml(win, 'contextMenu.close()')
    bridge.table.select(2)
    assert qml(win, entry % 'findInStores' + '.reason') == 'no title to look up'
    bridge.table.select(0)
    qml(win, 'contextMenu.open()')
    settle(win)
    assert qml(win, entry % 'findInStores' + '.enabled') and qml(win, entry % 'storeResults' + '.visible')
    qml(win, (entry % 'findInStores') + '.triggered()')
    qml(win, (entry % 'storeResults') + '.triggered()')
    assert calls(bridge, 'store_search')[0]['keys'] == ['a'] and calls(bridge, 'store_review')[0]['keys'] == ['a']
    results(bridge, [], code='empty')
    assert bridge.message == 'No saved store results for the selection.'


def test_cover_is_fetched_by_token_only_and_always_answered(backend, monkeypatch):  # noqa: F811
    import dj_digger.stores.search as transport
    worker, events = backend
    fetched = []
    replies = {COVER: png(200, 200), COVER + '2': png_header(100_000, 100_000), COVER + '3': b''}

    def fake(url):
        fetched.append(url)
        return replies[url]

    monkeypatch.setattr(transport, 'artwork_bytes', fake)
    items = tuple(Candidate('beatport', 'https://www.beatport.com/track/x/1', 'X', artwork=art)
                  for art in (COVER, COVER + '2', COVER + '3', ''))
    worker.store_choices['tok'] = Result('k', 'beatport', 'choose', items)
    answers = []
    for values in ({'token': 'tok', 'index': 0}, {'token': 'tok', 'index': 1}, {'token': 'tok', 'index': 2},
                   {'token': 'tok', 'index': 3}, {'token': 'tok', 'index': 4}, {'token': 'tok', 'index': True},
                   {'token': 'other', 'index': 0}, {'token': 'tok', 'index': 0, 'url': 'https://evil.invalid/x.png'}):
        worker.submit('store_cover', values)
        answers.append(wait_event(events, 'storeCover'))
    assert answers[0]['image'].startswith('data:image/png;base64,') and answers[7]['image'] == answers[0]['image']
    assert [a['image'] for a in answers[1:7]] == [''] * 6
    assert fetched == [COVER, COVER + '2', COVER + '3', COVER], 'only a shown result\'s own cover address is fetched'
    assert COVER not in json.dumps(answers)


def test_preferences_ask_when_to_search_the_stores(backend, tmp_path):  # noqa: F811
    worker, events = backend
    worker.submit('settings', {})
    question = wait_event(events, 'question')
    fields = {f['name']: f for f in question['fields']}
    assert fields['store_search']['value'] == 'ask'
    assert [o[0] for o in fields['store_search']['options']] == ['ask', 'always', 'never']
    names = [f['name'] for f in question['fields']]
    assert names.index('section_gates') < names.index('store_search') < names.index('section_folders')
    answer = dict({f['name']: f['value'] for f in question['fields']}, download_directory=str(tmp_path))
    worker.answer(question['id'], dict(answer, store_search='sometimes'))
    again = wait_event(events, 'question')
    assert again['focus'] == 'store_search'
    worker.answer(again['id'], dict(answer, store_search='never'))
    wait_event(events, 'sidebar')
    assert json.loads((tmp_path / 'config.json').read_text())['store_search'] == 'never'


@pytest.mark.parametrize('code', LANGUAGES)
def test_cart_safety_stops_read_in_every_language(app, code):  # noqa: F811
    from PySide6.QtCore import QTranslator

    from dj_digger.gui.backend import (
        CART_REASONS,
        acquire_reason,
        cart_reason,
        cart_status,
        line_text,
    )
    translator = QTranslator()
    assert translator.load(f'dj_digger/gui/translations/{code}.qm')

    def tr(text):
        return translator.translate('Bridge', text) or text

    for template in CART_REASONS.values():
        assert tr(template) != template and ';' not in template + tr(template), template
    after_add = CartResult('k', 'Supra – Orbit', 'beatport', 'failed', 'Store cart changed after Add', 'cart_unverified',
                           add_attempted=True)
    line = line_text(['{0}: {1} {2}', after_add.track_label, cart_status(after_add), cart_reason(after_add.reason)], tr)
    assert line.startswith('Supra – Orbit: ') and tr(CART_REASONS['Store cart changed after Add']) in line
    assert tr('failed') in line
    # A store's own text is never a template: braces and words stay as they came.
    assert line_text(['{0}: {1} {2}', 'x', cart_status(after_add), cart_reason('{0} {1} Add')], tr).endswith(' {0} {1} Add')

    class Disposition:
        kind, unproven, download = 'store_report', False, None
        cart = CartResult('k', 'x', 'bandcamp', 'skipped', 'Store price or currency changed before Add', 'price_conflict')

    assert line_text(acquire_reason(Disposition()), tr) == (
        tr('not added:') + ' ' + tr('Store price or currency changed before Add'))


def test_cart_safety_words_match_the_engine_text_exactly():
    from dj_digger.gui.backend import CART_REASONS
    assert CART_REASONS['Store cart changed after Add'].endswith('It is not added again automatically')
    # Stopped before the click: nothing was added. After it: the track may be in the cart.
    for reason in ('Store cart changed before Add', 'Store cart changed after preflight',
                   'product identity or price changed after preflight', 'bandcamp product identity or listed price changed after preflight'):
        assert CART_REASONS[reason].endswith('Nothing was added')
    for reason in ('Store cart changed after Add', 'cart state is uncertain after Add'):
        assert 'may be in the cart' in CART_REASONS[reason] and 'Nothing was added' not in CART_REASONS[reason]
    assert {'Store cart changed before Add', 'Store cart changed after preflight', 'Store cart changed after Add',
            'Store product ID or identity changed before Add', 'Store price or currency changed before Add'} <= set(CART_REASONS)
    engine = ''.join(path.read_text(encoding='utf-8') for folder in ('dj_digger/services', 'dj_digger/stores')
                     for path in Path(folder).glob('*.py'))
    engine = engine.replace('{expected.store}', 'bandcamp') + engine.replace('{expected.store}', 'beatport')
    for reason in CART_REASONS:
        assert f'"{reason}"' in engine, f'{reason!r} is no longer raised word for word'


def test_closing_waits_out_a_cover_in_flight_and_sends_nothing_after(backend, monkeypatch):  # noqa: F811
    import threading

    import dj_digger.stores.search as transport
    worker, events = backend
    started, release = threading.Event(), threading.Event()

    def slow(url):
        started.set()
        release.wait(5)  # the real transport gives up within its own time limit
        return png(10, 10)

    monkeypatch.setattr(transport, 'artwork_bytes', slow)
    worker.store_choices['tok'] = Result('k', 'beatport', 'choose', (
        Candidate('beatport', 'https://www.beatport.com/track/x/1', 'X', artwork=COVER),))
    worker.submit('store_cover', {'token': 'tok', 'index': 0})
    assert started.wait(5)
    worker.close()
    threading.Timer(.3, release.set).start()
    worker.thread.join(timeout=10)
    assert not worker.thread.is_alive()
    kinds = []
    while not events.empty():
        kinds.append(events.get_nowait()[0])
    assert 'storeCover' not in kinds and 'closed' in kinds


def test_a_cover_finishing_after_its_list_was_replaced_keeps_its_own_token(backend, monkeypatch):  # noqa: F811
    """The answer names the list it was asked for, which the window no longer shows, and uses up no choice."""
    import threading

    import dj_digger.stores.search as transport
    worker, events = backend
    started, release = threading.Event(), threading.Event()

    def slow(url):
        started.set()
        release.wait(5)
        return coloured(30, 10)

    monkeypatch.setattr(transport, 'artwork_bytes', slow)
    worker.store_choices['old'] = Result('k', 'beatport', 'choose', (
        Candidate('beatport', 'https://www.beatport.com/track/x/1', 'X', artwork=COVER),))
    worker.submit('store_cover', {'token': 'old', 'index': 0})
    assert started.wait(5)
    new = Result('k', 'beatport', 'choose', (Candidate('beatport', 'https://www.beatport.com/track/x/2', 'Y'),))
    worker.store_choices.clear()  # a new review replaced every token meanwhile
    worker.store_choices['new'] = new
    release.set()
    answer = wait_event(events, 'storeCover')
    assert (answer['token'], answer['index']) == ('old', 0)
    assert cover_pixels(answer['image']).pixelColor(48, 48).green() > 200
    assert worker.store_choices == {'new': new}


def test_real_worker_and_bridge_offer_search_decide_and_categories(app, backend, browser, tmp_path):  # noqa: F811
    from test_backend_store_search import add_csv
    from test_store_search import BANDCAMP, BC, BEATPORT, BP

    from dj_digger.gui.bridge import Bridge
    worker, events = backend

    class Forward:
        def __init__(self, emit):
            pass

        def submit(self, action, values=None):
            if action != 'start':
                worker.submit(action, values or {})

    bridge = Bridge(None, backend_factory=Forward, home_path=tmp_path)

    def pump(kind):
        while True:
            received, value = events.get(timeout=10)
            if received == 'error':
                pytest.fail(value['text'])
            bridge.receive(received, value)
            if received == kind:
                return value

    add_csv(worker, tmp_path)
    pump('storeOffer')
    assert bridge.storeOffer['count'] == 1 and not browser.visits
    browser.pages = [(200, BEATPORT), (200, BANDCAMP)]
    bridge.acceptStoreOffer()
    pump('storeResults')
    items = bridge.storeResults.items
    assert sorted(item['store'] for item in items) == ['bandcamp', 'beatport']
    assert BP not in json.dumps(items) and BC not in json.dumps(items)
    assert {'beatport', 'bandcamp'} <= set(bridge.table.rows[0]['stores'].split(', ')), 'both stores become categories'
    first, second = items[0]['store'], items[1]['store']
    bridge.decideStore(0, 'reject')
    assert pump('storeDecision')['status'] == 'rejected'
    bridge.decideStore(1, 'forget')  # a sibling's token stays good after the first decision
    assert pump('storeDecision')['status'] == ''
    assert [item['decided'] for item in bridge.storeResults.items] == ['rejected', 'forgotten']
    stores = set(bridge.table.rows[0]['stores'].split(', '))
    assert first not in stores and second not in stores, 'rejected and forgotten matches leave the filters'
    bridge.receive('view', dict(title='Other', source='sc:other', local=False, generation=worker.generation + 1, rows=[]))
    assert not bridge.storeResults.items


def item_text(win, row, name):
    """Window coordinates just inside the left of the first item called ``name`` in result ``row``."""
    found = qml(win, f'JSON.stringify((function() {{ let item = (function find(item) {{ if (item.objectName === "{name}") return item;'
                     f' for (let c of item.children) {{ let f = find(c); if (f) return f }} return null }})(storeList.itemAtIndex({row}));'
                     ' let p = item.mapToItem(null, 4, item.height / 2); return [Math.round(p.x), Math.round(p.y)] })())')
    from PySide6.QtCore import QPoint
    return QPoint(*json.loads(found))


INSIDE = '(function(row) { let i = activeFocusItem; while (i && i !== storeList.itemAtIndex(row)) i = i.parent; return !!i })'
TABBED = ('(function(row) { let out = []; (function walk(item) { if (item.activeFocusOnTab && item.visible)'
          ' out.push(item.objectName); for (let c of item.children) walk(c) })(storeList.itemAtIndex(row)); return JSON.stringify(out) })')


def two_to_choose(win, bridge, code):
    """Two results to choose with the keyboard on the first one's second choice, reached by Tab."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    bridge.language(code)
    view(bridge, [track('a', 'Orbit'), track('b', 'Halo')])
    results(bridge, [result(name, 'beatport', 'choose', [candidate(title, artwork=''), candidate(title, 'Extended Mix', artwork='')])
                     for name, title in (('a', 'Orbit'), ('b', 'Halo'))])
    child(win, 'storeBannerReview').clicked.emit()
    settle(win)
    QTest.keyClick(win, Qt.Key_Tab)
    assert win.activeFocusItem().objectName() == 'storeChoose' and qml(win, INSIDE + '(0)')
    assert 'Extended Mix' in qml(win, 'activeFocusItem.Accessible.name')
    assert qml(win, 'storeList.itemAtIndex(0).entry.token') == 'a-beatport'


@pytest.mark.parametrize('code', ['pl', 'ru'])
@pytest.mark.parametrize('key', ['Space', 'Enter', 'Tab', 'Backtab'])
def test_a_click_on_another_result_takes_the_keyboard_with_it(window, code, key):
    """A button of one result has the keyboard when a click on the text of another result makes that one current.
    The next key acts there, nothing reaches the result left behind, and Qt reports no focus conflict."""
    from PySide6.QtCore import Qt, qInstallMessageHandler
    from PySide6.QtTest import QTest
    win, bridge = window
    messages = []
    try:
        two_to_choose(win, bridge, code)
        previous = qInstallMessageHandler(lambda kind, context, text: messages.append(text))
        try:
            QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, item_text(win, 1, 'storeHint'))
            settle(win)
            assert qml(win, 'storeList.currentIndex') == 1 and qml(win, INSIDE + '(1)'), 'the keyboard went with the click'
            assert win.activeFocusItem().objectName() == 'storeChoose' and 'Extended Mix' not in qml(win, 'activeFocusItem.Accessible.name')
            assert json.loads(qml(win, TABBED + '(0)')) == [], 'the old result leaves the Tab order'
            assert json.loads(qml(win, TABBED + '(1)')) == ['storeChoose', 'storeChoose', 'storeReject']
            if key == 'Backtab':
                QTest.keyClick(win, Qt.Key_Tab, Qt.ShiftModifier)
                assert not qml(win, INSIDE + '(0)'), 'Shift+Tab never lands on the old result'
                QTest.keyClick(win, Qt.Key_Space)
            else:
                QTest.keyClick(win, {'Space': Qt.Key_Space, 'Enter': Qt.Key_Return, 'Tab': Qt.Key_Tab}[key])
            settle(win)
        finally:
            qInstallMessageHandler(previous)
        decided = calls(bridge, 'store_decide')
        if key == 'Space':
            assert decided == [dict(generation=1, source=SOURCE, token='b-beatport', choice=0)]
        else:
            assert not decided, decided
        if key == 'Tab':
            assert qml(win, INSIDE + '(1)') and 'Extended Mix' in qml(win, 'activeFocusItem.Accessible.name')
        assert not [text for text in messages if 'focus' in text.casefold()], messages
    finally:
        bridge.language('en')


def test_a_click_on_another_results_button_decides_that_result(window):
    from PySide6.QtCore import Qt, qInstallMessageHandler
    from PySide6.QtTest import QTest
    win, bridge = window
    messages = []
    try:
        two_to_choose(win, bridge, 'pl')
        previous = qInstallMessageHandler(lambda kind, context, text: messages.append(text))
        try:
            QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, item_text(win, 1, 'storeReject'))
            settle(win)
        finally:
            qInstallMessageHandler(previous)
        assert calls(bridge, 'store_decide') == [dict(generation=1, source=SOURCE, token='b-beatport', choice='reject')]
        assert qml(win, 'storeList.currentIndex') == 1 and qml(win, INSIDE + '(1)')
        assert json.loads(qml(win, TABBED + '(0)')) == []
        assert not [text for text in messages if 'focus' in text.casefold()], messages
    finally:
        bridge.language('en')
