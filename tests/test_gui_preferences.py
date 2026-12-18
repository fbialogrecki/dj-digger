"""Preferences in the real window: categories at the side, one panel, drafts, validation focus and the keyboard.

The real Backend runs behind the real Bridge and Main.qml; only the keyboard drives the dialog.
"""
import json
import logging
import os
import subprocess
import sys
import time
from functools import partial
from pathlib import Path
from uuid import uuid4

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_QUICK_BACKEND', 'software')
pytest.importorskip('PySide6')
from PySide6.QtCore import QCoreApplication, QPointF, Qt  # noqa: E402

from tests import test_gui  # noqa: E402

app = test_gui.app  # shared fixture

# The dialog as it was before the category layout, captured from the real window (browser options are machine-dependent).
BEFORE = json.loads((Path(__file__).parent / 'fixtures' / 'preferences_before.json').read_text(encoding='utf-8'))
CONTROLS = ('QQuickTextField', 'QQuickComboBox', 'QQuickCheckBox', 'QQuickTextArea', 'QQuickTextEdit',
            'QQuickButton', 'QQuickLoader')


class Window:
    def __init__(self, engine, bridge):
        from PySide6.QtQml import QQmlEngine, QQmlExpression
        self.engine, self.bridge = engine, bridge
        self.window = engine.rootObjects()[0]
        self.questions, self.presentation = [], []
        bridge.question.connect(lambda q: self.questions.append(q))
        bridge.presentationChanged.connect(lambda p: self.presentation.append(p))
        self._expression = lambda text: QQmlExpression(QQmlEngine.contextForObject(self.window), self.window, text)

    def qml(self, expression):
        return self._expression(expression).evaluate()[0]

    def wait(self, condition, ms=10000):
        deadline = time.monotonic() + ms / 1000
        while not condition():
            if time.monotonic() >= deadline:
                return False
            QCoreApplication.processEvents()
            time.sleep(.005)  # Let the Python backend thread post its reply.
        return True

    def key(self, code, modifier=Qt.NoModifier, times=1):
        from PySide6.QtTest import QTest
        for _ in range(times):
            QTest.keyClick(self.window, code, modifier)
        self.settle()

    def type(self, text):
        # QTest.keyClicks takes only widgets in PySide6; these are the same key events, sent to the window.
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QGuiApplication, QKeyEvent
        for character in text:
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                QGuiApplication.sendEvent(self.window, QKeyEvent(kind, 0, Qt.NoModifier, character))

    def item(self, name, root=None):
        root = root or self.window.contentItem()
        if root.objectName() == name:
            return root
        return next((found for child in root.childItems() if (found := self.item(name, child))), None)

    def focus(self):
        """objectName of the field (or list) holding the keyboard focus."""
        item = self.window.activeFocusItem()
        while item is not None and not item.objectName().startswith(('field-', 'preferenceCategories')):
            item = item.parentItem()
        return item.objectName() if item is not None else ''

    def controls(self, name):
        """The visible controls of one field, not its wrapper."""
        found = []
        def walk(item):
            for child in item.childItems():
                if child.isVisible() and (any(child.inherits(c) for c in CONTROLS) or child.objectName() == 'coverCropPreview'
                                          or (name.startswith('section_') and child.inherits('QQuickLabel') and child.property('text'))):
                    found.append(child)
                walk(child)
        wrapper = self.qml(f'fieldRepeater.itemAt(dialog.fields.findIndex(f => f.name === "{name}"))')
        if wrapper.isVisible():
            walk(wrapper)
        return found

    def open(self, code=Qt.Key_S, modifier=Qt.ShiftModifier):
        seen = len(self.questions)
        self.key(code, modifier)
        assert self.wait(lambda: len(self.questions) > seen and self.qml('dialog.opened')), 'the shortcut did not open Preferences'
        assert self.questions[-1]['categories'] is True
        self.settle()
        return self.questions[-1]

    def settle(self):
        from PySide6.QtTest import QSignalSpy
        painted = QSignalSpy(self.window.frameSwapped)
        self.window.update()
        assert painted.wait(3000)

    def save(self, **expected):
        """Tab to Save and press it; the worker announces the end of the save with the presentation event."""
        seen = len(self.presentation)
        self.press_ok()
        assert self.wait(lambda: len(self.presentation) > seen and not self.qml('dialog.visible')), self.questions[-1].get('error')
        saved = json.loads(self.config.read_text())
        assert {k: saved.get(k) for k in expected} == expected

    def press_ok(self):
        # Enter saves from a one-line field; on a closed list Qt keeps Enter, so the keyboard way there is the button.
        if self.window.activeFocusItem().inherits('QQuickTextField'):
            self.key(Qt.Key_Return)
            return
        for _ in range(30):
            item = self.window.activeFocusItem()
            if item.inherits('QQuickAbstractButton') and item.property('text') == (self.qml('dialog.okText') or 'OK'):
                self.key(Qt.Key_Space)
                return
            self.key(Qt.Key_Tab)
        pytest.fail('Tab never reached the OK button')

    def choose(self, value):
        """Open the focused list with Space, move to the option and take it with Enter."""
        name = self.focus().removeprefix('field-')
        options = [o[0] for o in next(f for f in self.qml('dialog.fields') if f['name'] == name)['options']]
        combo = self.window.activeFocusItem()
        assert combo.inherits('QQuickComboBox'), combo
        self.key(Qt.Key_Space)
        assert self.wait(lambda: combo.property('down'))
        step = options.index(value) - combo.property('highlightedIndex')
        self.key(Qt.Key_Down if step > 0 else Qt.Key_Up, times=abs(step))
        self.key(Qt.Key_Return)
        assert self.wait(lambda: not combo.property('down'))
        assert self.qml('dialog.visible'), 'Enter in an open list takes the option, it does not save'
        assert self.qml(f'dialog.values.{name}') == value

    def category(self, name):
        """Arrows in the category list (focused first with Shift+Tab when needed)."""
        for _ in range(12):
            if self.focus() == 'preferenceCategories':
                break
            self.key(Qt.Key_Backtab, Qt.ShiftModifier)
        names = [f['name'] for f in self.qml('categoryList.model')]
        step = names.index(name) - names.index(self.qml('dialog.category'))
        self.key(Qt.Key_Down if step > 0 else Qt.Key_Up, times=abs(step))
        assert self.qml('dialog.category') == name

    def tab_to(self, name):
        for _ in range(20):
            if self.focus() == 'field-' + name:
                return
            self.key(Qt.Key_Tab)
        pytest.fail(f'Tab never reached {name}; at {self.focus()}')


@pytest.fixture
def ui(app, tmp_path, monkeypatch):
    import gc

    import shiboken6
    from PySide6.QtCore import QTranslator, QUrl
    from PySide6.QtQml import QQmlApplicationEngine

    from dj_digger.gui.backend import Backend
    from dj_digger.gui.bridge import Bridge
    from dj_digger.services.runtime import ApplicationServices
    from dj_digger.state import TrackState

    # Earlier desktop tests leave their Polish catalog installed; these assertions read English.
    for translator in [o for o in gc.get_objects() if issubclass(type(o), QTranslator)]:
        if shiboken6.isValid(translator):
            app.removeTranslator(translator)
    monkeypatch.delenv('SOUNDCLOUD_OAUTH_TOKEN', raising=False)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg-state'))
    # The path a fresh desktop process reads from XDG_CONFIG_HOME, so one config serves both.
    config = tmp_path / 'xdg-config' / 'dj-digger' / 'config.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps(dict(onboarded=True, name_asked=True, scan_directories=[str(tmp_path / 'isolated-scan-root')],
                                      download_directory=str(tmp_path / 'downloads'))))
    monkeypatch.setattr('dj_digger.config.default_config_path', lambda: config)
    (tmp_path / 'home').mkdir()
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda found: warnings.extend(str(w) for w in found))
    services = partial(ApplicationServices, state=TrackState(tmp_path / 'test.sqlite'))
    bridge = Bridge(engine, backend_factory=partial(Backend, services_factory=services), home_path=tmp_path / 'home')
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    window = Window(engine, bridge)
    window.config = config
    try:
        assert window.wait(lambda: bridge.ready)
        window.window.requestActivate()
        assert window.wait(window.window.isActive)
        yield window
        assert not [w for w in warnings if any(e in w for e in ('TypeError', 'ReferenceError', 'recursive rearrange', 'Binding loop'))], warnings
    finally:
        bridge.language('en')
        bridge.backend.close()
        bridge.backend.thread.join(timeout=10)
        shiboken6.delete(engine)


def minimum(ui):
    ui.window.setWidth(760)
    ui.window.setHeight(520)
    assert ui.wait(lambda: (ui.window.width(), ui.window.height()) == (760, 520))


def shown(item, panel):
    """The whole item lies inside the panel's visible area."""
    top, left = item.mapToItem(panel, 0, 0).y(), item.mapToItem(panel, 0, 0).x()
    return top >= -1 and top + item.height() <= panel.height() + 1 and left >= -1 and left + item.width() <= panel.width() + 1


def sections_of(fields):
    """Each field's section, in the order the dialog lists them."""
    owner, result = '', {}
    for f in fields:
        owner = f['name'] if f['kind'] == 'section' else owner
        result[f['name']] = owner
    return result


def visible_in(ui, name):
    found = []
    for category in [f['name'] for f in ui.qml('categoryList.model')]:
        ui.qml(f'dialog.category = "{category}"')
        if ui.controls(name):
            found.append(category)
    return found


def test_every_control_of_the_old_dialog_shows_in_exactly_one_category(ui, tmp_path):
    from PySide6.QtGui import QImage
    question = ui.open()
    assert question['categories'] is True and question['focus'] == ''
    old = [(f['name'], f['kind'], f['label']) for f in BEFORE['fields']]
    assert [(f['name'], f['kind'], f['label']) for f in question['fields']] == old
    for before, now in zip(BEFORE['fields'], question['fields']):
        assert bool(now['hint']) == before['hint'] and now.get('collapsed') == before.get('collapsed'), now['name']
        if before['options'] is not None:
            assert [o[0] for o in now['options']] == before['options'], now['name']
    # The list is the old sections, in order, and opens on the first with the focus in it.
    owner = sections_of(BEFORE['fields'])
    sections = [f['name'] for f in BEFORE['fields'] if f['kind'] == 'section']
    assert [f['name'] for f in ui.qml('categoryList.model')] == sections
    assert ui.qml('dialog.category') == sections[0] and ui.focus() == 'preferenceCategories'
    assert ui.qml('categoryList.visible') is True
    for category in sections:
        ui.qml(f'dialog.category = "{category}"')
        visible = {name for name in owner if ui.controls(name)}
        # The browser status reads inside the Accounts connection rows, not as a row of its own.
        assert visible == {name for name in owner if owner[name] == category and name not in ('artwork_crop', 'browser_status')}
    # Gates and carts keeps its consent text under the heading.
    ui.qml('dialog.category = "section_gates"')
    assert any('follow, like, repost or comment' in c.property('text') for c in ui.controls('section_gates'))
    # The crop shows with a default cover and goes when it is cleared; typed, so the draft is the person's.
    cover = tmp_path / 'cover.png'
    image = QImage(64, 32, QImage.Format_RGB32)
    image.fill(0xff3366)
    assert image.save(str(cover))
    ui.category('section_player')
    ui.tab_to('default_artwork')
    ui.type(str(cover))
    assert visible_in(ui, 'artwork_crop') == ['section_player']
    ui.category('section_player')
    ui.tab_to('default_artwork')
    ui.key(Qt.Key_A, Qt.ControlModifier)
    ui.key(Qt.Key_Delete)
    assert visible_in(ui, 'artwork_crop') == []
    ui.key(Qt.Key_Escape)


def test_both_playlist_sync_variants_and_an_unavailable_browser_survive_saving(ui):
    question = ui.open()
    sync = next(f for f in question['fields'] if f['name'] == 'playlist_sync')
    assert sync['options'][0][0] == '' and visible_in(ui, 'playlist_sync') == ['section_browser']
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    config = ui.bridge.backend.services.config
    config.playlist_sync, config.browser = 'auto', 'netsurf'
    question = ui.open(Qt.Key_Comma, Qt.ControlModifier)
    fields = {f['name']: f for f in question['fields']}
    assert '' not in [o[0] for o in fields['playlist_sync']['options']]
    assert fields['browser']['options'][-1] == ['netsurf', 'netsurf (not available on this computer)']
    assert visible_in(ui, 'playlist_sync') == visible_in(ui, 'browser') == ['section_browser']
    ui.category('section_browser')
    assert ui.item('field-browser') and 'not available' in [c for c in ui.controls('browser') if c.inherits('QQuickComboBox')][0].property('displayText')
    ui.save(browser='netsurf', playlist_sync='auto')


def test_mutual_pause_is_a_checkbox_under_accounts_that_saves_and_republishes(ui):
    question = ui.open()
    pause = next(f for f in question['fields'] if f['name'] == 'mutual_pause')
    assert (pause['kind'], pause['value'], pause['label']) == ('bool', True, 'Mutual pause with SoundCloud in the browser')
    assert 'Neither resumes on its own' in pause['hint'] and visible_in(ui, 'mutual_pause') == ['section_browser']
    ui.category('section_browser')
    ui.tab_to('mutual_pause')
    ui.key(Qt.Key_Space)  # untick
    ui.save(mutual_pause=False)
    assert ui.bridge.backend.services.config.mutual_pause is False
    ui.open()
    ui.category('section_browser')
    ui.tab_to('mutual_pause')
    ui.key(Qt.Key_Space)
    ui.save(mutual_pause=True)


def test_an_account_action_returns_to_accounts_with_the_draft_kept(ui, monkeypatch):
    calls = []
    async def login(values):
        calls.append('login')
    monkeypatch.setattr(ui.bridge.backend, 'action_login', login)
    ui.open()
    ui.category('section_gates')
    ui.tab_to('user_name')
    ui.key(Qt.Key_A, Qt.ControlModifier)
    ui.type('Draft Digger')
    ui.category('section_browser')
    ui.tab_to('connections')
    assert ui.window.activeFocusItem().objectName() == 'soundCloudConnection'
    seen = len(ui.questions)
    ui.key(Qt.Key_Space)
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    assert calls == ['login']
    assert ui.qml('dialog.category') == 'section_browser' and ui.qml('categoryList.currentIndex') == 2
    ui.category('section_gates')
    ui.tab_to('user_name')
    assert ui.window.activeFocusItem().property('text') == 'Draft Digger'
    ui.save(user_name='Draft Digger')


def test_undo_reposts_mode_survives_cancel_save_and_reopen(ui):
    def mode(question):
        return next(f for f in question['fields'] if f['name'] == 'unshare')
    question = ui.open()
    field = mode(question)
    assert (field['kind'], field['value'], [o[0] for o in field['options']]) == ('choice', 'ask', ['ask', 'always', 'never'])
    assert field['options'][1][1] == 'Always, gate-confirmed reposts only' and 'only undone when you tick them' in field['hint']
    assert visible_in(ui, 'unshare') == ['section_gates']
    ui.category('section_gates')
    ui.tab_to('unshare')
    ui.choose('never')
    ui.key(Qt.Key_Escape)  # Cancel keeps the saved mode
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    assert json.loads(ui.config.read_text()).get('unshare', 'ask') == 'ask' and ui.bridge.backend.services.config.unshare == 'ask'
    assert mode(ui.open())['value'] == 'ask'
    ui.category('section_gates')
    ui.tab_to('unshare')
    ui.choose('always')
    ui.save(unshare='always')
    assert ui.bridge.backend.services.config.unshare == 'always'
    assert mode(ui.open())['value'] == 'always'
    ui.category('section_gates')
    ui.tab_to('unshare')
    assert ui.window.activeFocusItem().property('displayText') == 'Always, gate-confirmed reposts only'
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    assert json.loads(ui.config.read_text())['unshare'] == 'always'


def test_escape_leaves_the_config_and_presentation_untouched(ui):
    before = ui.config.read_bytes(), ui.config.stat().st_mtime_ns
    ui.open()
    ui.category('section_appearance')
    ui.tab_to('animations')
    ui.key(Qt.Key_Space)  # untick
    ui.category('section_gates')
    ui.tab_to('user_name')
    ui.type(' changed')
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    ui.settle()
    assert (ui.config.read_bytes(), ui.config.stat().st_mtime_ns) == before
    assert ui.presentation == [] and ui.qml('animations') is True
    assert not (ui.config.parent / 'gui.json').exists()


def test_a_rejected_save_opens_the_field_in_its_category_with_focus_and_keeps_drafts(ui, tmp_path):
    ui.open()
    ui.category('section_gates')
    ui.tab_to('user_email')
    ui.type('not-an-email')
    ui.category('section_folders')
    second = str(tmp_path / 'second-music-folder')
    ui.qml(f'dialog.setLines("scan_directories", dialog.lines("scan_directories").concat(["{second}"]))')  # as Add folder… does
    assert ui.qml('dialog.visible') and ui.item('removeFolder-scan_directories-1').isVisible()
    ui.category('section_diagnostics')
    ui.key(Qt.Key_Return)  # from the list Enter goes into the panel
    assert ui.qml('dialog.visible') and ui.focus() == 'field-check_updates'
    seen = len(ui.questions)
    ui.press_ok()  # saved from Diagnostics; the mistake is in Gates and carts
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    retry = ui.questions[-1]
    assert (retry['error'], retry['focus']) == ('Enter a valid email', 'user_email')
    assert ui.qml('dialog.category') == 'section_gates' and ui.focus() == 'field-user_email'
    focused = ui.window.activeFocusItem()
    assert focused.inherits('QQuickTextField') and focused.property('text') == 'not-an-email'
    assert focused.property('focusReason') == Qt.TabFocusReason  # the visible focus ring
    panel = ui.qml('dialogScroll')
    assert 0 <= focused.mapToItem(panel, 0, 0).y() < panel.height()  # scrolled into view
    assert ui.qml('dialogScroll.contentItem.contentY') == 0, 'the message above stays in view when the field fits'
    ui.category('section_folders')
    assert ui.qml('dialog.lines("scan_directories").slice(-1)[0]') == second
    ui.category('section_gates')
    ui.tab_to('user_email')
    ui.key(Qt.Key_A, Qt.ControlModifier)
    ui.type('dj@example.com')
    ui.save(user_email='dj@example.com')
    assert second in json.loads(ui.config.read_text())['scan_directories']


@pytest.mark.parametrize('name,value,error,category,first', [
    ('log_level', 'TRACE', 'Log level', 'section_diagnostics', 'CRITICAL'),
    ('cart_version', 'remix', 'Track version to add to the cart', 'section_gates', 'extended'),
    ('playlist_sync', 'sometimes', 'SoundCloud playlist sync', 'section_browser', ''),
    ('unshare', 'sometimes', 'Undo reposts after downloads', 'section_gates', 'ask'),
])
def test_a_rejected_list_value_is_replaced_by_choosing_the_option_on_show(ui, name, value, error, category, first):
    minimum(ui)
    ui.open()
    ui.qml(f'dialog.values.{name} = "{value}"')  # a value no option offers
    ui.category('section_downloads')
    seen = len(ui.questions)
    ui.key(Qt.Key_Tab)
    ui.key(Qt.Key_Return)
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    assert (ui.questions[-1]['error'], ui.questions[-1]['focus']) == (error, name)
    assert ui.qml('dialog.category') == category and ui.focus() == 'field-' + name
    # The message and the focused list read together: the message sits above the panel, the list is scrolled fully in.
    message, panel, combo = ui.item('panelError'), ui.qml('dialogScroll'), ui.window.activeFocusItem()
    assert message.isVisible() and message.property('text') == error and shown(combo, panel), (
        combo.mapToItem(panel, 0, 0).y(), combo.height(), panel.height(), ui.qml('dialogScroll.contentItem.contentY'),
        ui.qml('dialogScroll.contentItem.contentHeight'), ui.qml('dialogColumn.implicitHeight'))
    assert message.mapToItem(panel, 0, message.height()).y() <= 0, 'the message is not part of the scrolled panel'
    assert 0 <= message.mapToScene(QPointF(0, 0)).y() and message.mapToScene(QPointF(0, message.height())).y() <= ui.window.height()
    ui.choose(first)  # the option already on show
    ui.save()
    assert json.loads(ui.config.read_text()).get(name, '') == first


def test_keyboard_at_the_minimum_window_size(ui):
    ui.window.setWidth(760)
    ui.window.setHeight(520)
    assert ui.wait(lambda: (ui.window.width(), ui.window.height()) == (760, 520))
    ui.open(Qt.Key_Comma, Qt.ControlModifier)
    assert ui.qml('dialog.x >= 0 && dialog.y >= 0 && dialog.x + dialog.width <= root.width && dialog.y + dialog.height <= root.height')
    ui.key(Qt.Key_Down, times=2)
    assert ui.qml('dialog.category') == 'section_browser' and ui.focus() == 'preferenceCategories'
    ui.key(Qt.Key_Up)
    assert ui.qml('dialog.category') == 'section_player'
    ui.key(Qt.Key_Tab)
    assert ui.focus() == 'field-default_artwork'
    ui.key(Qt.Key_Backtab, Qt.ShiftModifier)
    assert ui.focus() == 'preferenceCategories'
    ui.key(Qt.Key_Down)
    ui.tab_to('playlist_sync')
    ui.choose('auto')  # Enter in the open list takes the option and keeps the dialog
    fits(ui)
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))


@pytest.mark.parametrize('category,last', [('section_appearance', 'animations'), ('section_gates', 'cart_version'),
                                           ('section_folders', 'hidden_directories')])
def test_tab_and_shift_tab_scroll_every_focused_control_fully_into_view(ui, category, last):
    minimum(ui)
    ui.open()
    ui.category(category)
    panel = ui.qml('dialogScroll')
    visited = []
    for _ in range(20):  # Tab from the list to the last field, the list editors included
        ui.key(Qt.Key_Tab)
        visited.append(ui.focus())
        assert shown(ui.window.activeFocusItem(), panel), (visited, ui.qml('dialogScroll.contentItem.contentY'))
        if ui.focus() == 'field-' + last:
            break
    assert visited[-1] == 'field-' + last and ui.qml('dialogScroll.contentItem.contentY') >= 0
    while ui.focus() != 'preferenceCategories':  # and Shift+Tab all the way back
        ui.key(Qt.Key_Backtab, Qt.ShiftModifier)
        if ui.focus() != 'preferenceCategories':
            assert shown(ui.window.activeFocusItem(), panel), ui.focus()
    ui.key(Qt.Key_Escape)


def test_a_long_signed_in_name_keeps_the_german_sign_out_readable_inside_its_button(ui, monkeypatch):
    async def signed_in(values):
        ui.bridge.backend.send('account', dict(signedIn=True, name='W' * 32, browser='Chromium'))
    monkeypatch.setattr(ui.bridge.backend, 'action_account', signed_in)
    ui.bridge.language('de')
    minimum(ui)
    ui.open()
    ui.category('section_browser')
    ui.settle()
    button, panel, label = ui.item('soundCloudConnection'), ui.qml('dialogScroll'), ui.item('soundCloudStatus')
    assert button.property('text') == 'Abmelden…' and label.property('text') == 'Angemeldet als ' + 'W' * 32
    assert shown(button, panel), (button.mapToItem(panel, button.width(), 0).x(), panel.width())
    # The name wraps beside the button, every word on show.
    assert shown(label, panel) and label.property('contentWidth') <= label.width() + 1 and not label.property('truncated')
    ui.tab_to('connections')
    ui.key(Qt.Key_Escape)


def fits(ui):
    """Nothing in the shown category reaches past the panel; the account buttons stay on one row."""
    panel = ui.qml('dialogScroll')
    right = panel.width()
    for f in ui.qml('dialog.fields'):
        for control in ui.controls(f['name']):
            edge = control.mapToItem(panel, control.width(), 0).x()
            assert edge <= right + 1, (f['name'], edge, right)
            label = control.property('contentItem') if control.inherits('QQuickAbstractButton') else None
            if label is not None and label.inherits('QQuickLabel') and label.property('text'):
                assert label.property('contentWidth') <= label.width() + 1, (f['name'], label.property('text'))
    for name in ('section_' + n for n in ('appearance', 'player', 'browser', 'downloads', 'gates', 'folders', 'diagnostics')):
        label = ui.item('category-' + name)
        assert label is None or label.width() <= ui.qml('categoryList.width') + 1


@pytest.mark.parametrize('language', ['de', 'ru', 'pl'])
def test_long_translations_fit_the_minimum_window(ui, language):
    ui.bridge.language(language)
    ui.window.setWidth(760)
    ui.window.setHeight(520)
    assert ui.wait(lambda: (ui.window.width(), ui.window.height()) == (760, 520))
    ui.open()
    for category in [f['name'] for f in ui.qml('categoryList.model')]:
        ui.qml(f'dialog.category = "{category}"')
        ui.settle()
        fits(ui)
        delegate = ui.item('category-' + category)
        label = delegate.property('contentItem')
        assert not label.property('truncated') and delegate.width() <= ui.qml('categoryList.width') + 1
    ui.qml('dialog.category = "section_browser"')
    ui.settle()
    for name in ('soundCloudConnection', 'connectBrowser'):
        button = ui.item(name)
        assert button.mapToItem(ui.qml('dialogScroll'), button.width(), 0).x() <= ui.qml('dialogScroll.width') + 1, name
    ui.key(Qt.Key_Escape)


def test_preferences_and_a_folded_form_do_not_leak_state_either_way(ui, monkeypatch):
    from dj_digger.webext import register

    def unavailable():
        raise register.RegistrationError('synthetic: no registration in tests')
    monkeypatch.setattr(register, 'register', unavailable)
    ui.open()
    ui.category('section_gates')
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    seen = len(ui.questions)
    ui.bridge.backend.submit('connect_browser', {})
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    assert ui.questions[-1]['categories'] is False and ui.qml('dialog.category') == '' and ui.qml('dialog.focusName') == ''
    assert ui.qml('categoryList.visible') is False and ui.qml('dialog.width') <= 760
    assert ui.item('field-status').isVisible() and ui.item('field-folder').isVisible()
    assert ui.item('section-section_developer').isVisible() and not ui.item('field-chrome_page').isVisible()
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    ui.open()
    assert ui.qml('dialog.category') == 'section_appearance' and ui.qml('categoryList.visible') is True
    assert not ui.item('section-section_gates').isVisible()
    ui.key(Qt.Key_Escape)


def test_diagnostics_log_level_saved_in_the_window_reaches_a_fresh_start_and_this_run(ui, tmp_path):
    """Comment #47: WARNING saved here keeps INFO out of a fresh --smoke-test run; DEBUG→INFO here stops library DEBUG."""
    from dj_digger.logging_setup import DiagnosticHandler, configure_logging
    path = configure_logging('INFO', str(tmp_path / 'desktop.log'))
    handler = next(h for h in logging.getLogger().handlers if isinstance(h, DiagnosticHandler))

    def save_level(level):
        ui.open()
        ui.category('section_diagnostics')
        ui.tab_to('log_level')
        ui.choose(level)
        ui.save(log_level=level)
        assert ui.wait(lambda: handler.level == getattr(logging, level))

    def fresh_start(name):
        env, log_dir = test_gui.isolated_desktop_paths(tmp_path / name)
        env['XDG_CONFIG_HOME'] = str(tmp_path / 'xdg-config')
        env.pop('SOUNDCLOUD_OAUTH_TOKEN', None)
        # The fresh run writes a WARNING and an INFO marker of its own, right after it opens its log.
        source = (f'import logging\nfrom dj_digger import logging_setup\nfrom dj_digger.gui import main\n'
                  f'opened = logging_setup.configure_logging\n'
                  f'def configure(*args, **kwargs):\n'
                  f'    path = opened(*args, **kwargs)\n'
                  f'    logging.getLogger("dj_digger.gui").warning("fresh-warning-{name}")\n'
                  f'    logging.getLogger("dj_digger.gui").info("fresh-info-{name}")\n'
                  f'    return path\n'
                  f'logging_setup.configure_logging = configure\nraise SystemExit(main())\n')
        result = subprocess.run([sys.executable, '-c', source, '--smoke-test'], env=env, text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr
        logs = list((log_dir / 'daily').glob('*.log'))
        assert logs, 'the fresh run wrote no log file'
        return ''.join(p.read_text(encoding='utf-8') for p in logs)

    def markers():
        tag = uuid4().hex
        logging.getLogger('urllib3.connectionpool').debug('library-debug-%s', tag)
        logging.getLogger('dj_digger.gui').info('app-info-%s', tag)
        handler.flush()
        return tag, path.read_text(encoding='utf-8')

    save_level('WARNING')
    log = fresh_start('fresh-warning')
    assert 'fresh-warning-fresh-warning' in log, 'positive control: the WARNING record reached the fresh log'
    assert 'Starting dj-digger' not in log and 'fresh-info-fresh-warning' not in log
    save_level('INFO')
    log = fresh_start('fresh-info')
    assert 'Starting dj-digger' in log and 'fresh-info-fresh-info' in log, 'positive control: INFO reaches a fresh log'

    save_level('DEBUG')
    tag, log = markers()
    assert f'library-debug-{tag}' in log and f'app-info-{tag}' in log, 'positive control: DEBUG writes library records'
    save_level('INFO')
    tag, log = markers()
    assert f'library-debug-{tag}' not in log and f'app-info-{tag}' in log
