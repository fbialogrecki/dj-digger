"""Preferences in the real window: categories at the side, one panel, drafts, validation focus and the keyboard.

The real Backend runs behind the real Bridge and Main.qml; only the keyboard drives the dialog.
"""
import json
from functools import partial
from pathlib import Path

import pytest
import qt
from PySide6.QtCore import QPointF, Qt

# Every preference and its choices, so none gets lost (browser options are machine-dependent).
BEFORE = json.loads((Path(__file__).parent / 'fixtures' / 'preferences_before.json').read_text(encoding='utf-8'))
CONTROLS = ('QQuickTextField', 'QQuickComboBox', 'QQuickCheckBox', 'QQuickTextArea', 'QQuickTextEdit',
            'QQuickButton', 'QQuickLoader')


class Window(qt.Window):
    def __init__(self, window, bridge):
        super().__init__(window, bridge)
        self.presentation = []
        bridge.presentationChanged.connect(self.presentation.append)

    def type(self, text):
        # QTest.keyClicks takes only widgets in PySide6; these are the same key events, sent to the window.
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QGuiApplication, QKeyEvent
        for character in text:
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                QGuiApplication.sendEvent(self.window, QKeyEvent(kind, 0, Qt.NoModifier, character))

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

    def save(self, **expected):
        """Tab to Save and press it; the worker announces the end of the save with the presentation event."""
        seen = len(self.presentation)
        self.press_ok()
        assert self.wait(lambda: len(self.presentation) > seen and not self.qml('dialog.visible')), self.questions[-1].get('error')
        saved = json.loads(self.config.read_text())
        assert {k: saved.get(k) for k in expected} == expected

    def escape(self):
        self.key(Qt.Key_Escape)
        assert self.wait(lambda: not self.qml('dialog.visible'))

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

    import shiboken6
    from PySide6.QtQml import QQmlApplicationEngine

    from dj_digger.gui.backend import Backend
    from dj_digger.gui.bridge import Bridge
    from dj_digger.services.runtime import ApplicationServices
    from dj_digger.state import TrackState

    qt.untranslated(app)
    monkeypatch.delenv('SOUNDCLOUD_OAUTH_TOKEN', raising=False)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg-state'))
    # The path a fresh desktop process reads from XDG_CONFIG_HOME, so one config serves both.
    config = tmp_path / 'xdg-config' / 'dj-digger' / 'config.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps(dict(onboarded=True, scan_directories=[str(tmp_path / 'isolated-scan-root')],
                                      download_directory=str(tmp_path / 'downloads'))))
    monkeypatch.setattr('dj_digger.config.default_config_path', lambda: config)
    (tmp_path / 'home').mkdir()
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda found: warnings.extend(str(w) for w in found))
    services = partial(ApplicationServices, state=TrackState(tmp_path / 'test.sqlite'))
    bridge = Bridge(engine, backend_factory=partial(Backend, services_factory=services), home_path=tmp_path / 'home')
    window = Window(qt.load(engine, bridge), bridge)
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


def test_every_preference_shows_in_exactly_one_category(ui, tmp_path):
    from PySide6.QtGui import QImage

    def visible(category, names):
        ui.qml(f'dialog.category = "{category}"')
        return {name for name in names if ui.controls(name)}

    question = ui.open()
    assert {f['name']: f['kind'] for f in question['fields']} == {f['name']: f['kind'] for f in BEFORE['fields']}
    for before, now in zip(BEFORE['fields'], question['fields']):
        assert before['options'] is None or [o[0] for o in now['options']] == before['options'], now['name']
    # The list is the sections in order, and opens on the first with the focus in it.
    owner = sections_of(question['fields'])
    sections = [f['name'] for f in question['fields'] if f['kind'] == 'section']
    assert [f['name'] for f in ui.qml('categoryList.model')] == sections and ui.qml('categoryList.visible')
    assert [f['label'] for f in question['fields'] if f['kind'] == 'section'] == [
        'Appearance', 'Playback', 'Accounts', 'Downloads and gates', 'Carts and stores', 'Folders', 'BPM and key',
        'Updates and diagnostics']
    assert question['focus'] == '' and ui.qml('dialog.category') == sections[0] and ui.focus() == 'preferenceCategories'
    for category in sections:
        # The browser status reads inside the Accounts connection rows, not as a row of its own.
        assert visible(category, owner) == {name for name in owner if owner[name] == category and name not in ('artwork_crop', 'browser_status')}
    # Downloads and gates keeps its consent text under the heading.
    ui.qml('dialog.category = "section_gates"')
    assert any('follow, like, repost or comment' in c.property('text') for c in ui.controls('section_gates'))
    # The crop shows with a default cover and goes when it is cleared; typed, so the draft is the person's.
    cover, image = tmp_path / 'cover.png', QImage(64, 32, QImage.Format_RGB32)
    image.fill(0xff3366)
    assert image.save(str(cover))
    ui.category('section_player')
    ui.tab_to('default_artwork')
    ui.type(str(cover))
    assert [category for category in sections if visible(category, ['artwork_crop'])] == ['section_player']
    ui.qml('dialog.category = "section_player"; dialog.setValue("default_artwork", "")')
    assert not ui.controls('artwork_crop')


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


def test_escape_drops_every_edit_and_save_keeps_it(ui):
    ui.bridge.backend.services.config.browser = 'netsurf'

    def edit():
        ui.category('section_appearance')
        ui.tab_to('animations')
        ui.key(Qt.Key_Space)  # untick
        ui.category('section_browser')
        ui.tab_to('playlist_sync')
        ui.choose('auto')
        ui.tab_to('mutual_pause')
        ui.key(Qt.Key_Space)
        ui.category('section_carts')
        ui.tab_to('unshare')
        ui.choose('always')

    def values(question):
        return {f['name']: f['value'] for f in question['fields'] if f['name'] in ('mutual_pause', 'playlist_sync', 'unshare', 'browser')}

    def reads(name):
        """What the closed list of a field shows."""
        return next(c for c in ui.controls(name) if c.inherits('QQuickComboBox')).property('displayText')

    before = ui.config.read_bytes(), ui.config.stat().st_mtime_ns
    old = dict(mutual_pause=True, playlist_sync='', unshare='ask', browser='netsurf')
    assert values(ui.open()) == old
    edit()
    ui.escape()
    assert (ui.config.read_bytes(), ui.config.stat().st_mtime_ns) == before
    assert ui.presentation == [] and ui.qml('animations') is True and not (ui.config.parent / 'gui.json').exists()
    assert values(ui.open()) == old
    edit()
    new = dict(mutual_pause=False, playlist_sync='auto', unshare='always', browser='netsurf')  # this computer lacks the browser, and keeps it
    ui.save(**new)
    assert ui.wait(lambda: ui.qml('animations') is False)
    question = ui.open(Qt.Key_Comma, Qt.ControlModifier)
    assert values(question) == new
    # "Ask me later" is offered only until the sync is chosen.
    assert '' not in [option[0] for f in question['fields'] if f['name'] == 'playlist_sync' for option in f['options']]
    ui.qml('dialog.category = "section_browser"')
    assert reads('browser') == 'netsurf (not available on this computer)'
    ui.qml('dialog.category = "section_carts"')
    assert reads('unshare') == 'Always, gate-confirmed reposts only'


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
    ui.press_ok()  # saved from Diagnostics; the mistake is in Downloads and gates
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


def test_a_rejected_list_value_is_replaced_by_choosing_the_option_on_show(ui):
    minimum(ui)
    cases = (('playlist_sync', 'SoundCloud playlist sync', 'section_browser', ''), ('log_level', 'Log level', 'section_diagnostics', 'CRITICAL'),
             ('cart_version', 'Track version to add to the cart', 'section_carts', 'extended'),
             ('unshare', 'Undo reposts after downloads', 'section_carts', 'ask'))
    ui.open()
    for name, *_ in cases:
        ui.qml(f'dialog.values.{name} = "sometimes"')  # a value no option offers
    ui.category('section_player')
    ui.key(Qt.Key_Tab)
    for name, error, category, first in cases:  # one at a time, each where the last correction was saved
        seen = len(ui.questions)
        ui.press_ok()
        assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
        ui.settle()
        assert (ui.questions[-1]['error'], ui.questions[-1]['focus']) == (error, name)
        assert ui.qml('dialog.category') == category and ui.focus() == 'field-' + name
        # The message sits above the panel, not in what scrolls, and the focused list is scrolled fully in.
        message, panel = ui.item('panelError'), ui.qml('dialogScroll')
        assert message.isVisible() and message.property('text') == error and shown(ui.window.activeFocusItem(), panel), name
        assert message.mapToScene(QPointF(0, 0)).y() >= 0 and message.mapToItem(panel, 0, message.height()).y() <= 0
        ui.choose(first)  # the option already on show
    ui.save()
    saved = json.loads(ui.config.read_text())
    assert [saved.get(name, '') for name, *_ in cases] == [first for *_, first in cases]


def test_the_keyboard_reaches_every_control_in_the_smallest_window(ui):
    minimum(ui)
    ui.open(Qt.Key_Comma, Qt.ControlModifier)
    assert ui.qml('dialog.x >= 0 && dialog.y >= 0 && dialog.x + dialog.width <= root.width && dialog.y + dialog.height <= root.height')
    panel = ui.qml('dialogScroll')
    for category, last in (('section_appearance', 'animations'), ('section_carts', 'cart_version'), ('section_folders', 'hidden_directories')):
        ui.category(category)
        visited = []
        while visited[-1:] != ['field-' + last]:  # Tab from the list to the last field, the list editors included
            assert len(visited) < 20, visited
            ui.key(Qt.Key_Tab)
            visited.append(ui.focus())
            assert shown(ui.window.activeFocusItem(), panel), visited
        while ui.focus() != 'preferenceCategories':  # and Shift+Tab all the way back
            assert shown(ui.window.activeFocusItem(), panel), ui.focus()
            ui.key(Qt.Key_Backtab, Qt.ShiftModifier)


def fits(ui, category):
    """Nothing in the shown category reaches past the panel, and its name reads whole in the list."""
    panel = ui.qml('dialogScroll')
    for name in (name for name, section in sections_of(ui.questions[-1]['fields']).items() if section == category):
        for control in ui.controls(name):
            assert control.mapToItem(panel, control.width(), 0).x() <= panel.width() + 1, name
            label = control.property('contentItem') if control.inherits('QQuickAbstractButton') else None
            if label is not None and label.inherits('QQuickLabel') and label.property('text'):
                assert label.property('contentWidth') <= label.width() + 1, (name, label.property('text'))
    entry = ui.item('category-' + category)
    assert not entry.property('contentItem').property('truncated') and entry.width() <= ui.qml('categoryList.width') + 1


def test_long_translations_and_a_long_account_name_fit_the_smallest_window(ui, monkeypatch):
    async def signed_in(values):
        ui.bridge.backend.send('account', dict(signedIn=True, name='W' * 32, browser='Chromium'))
    monkeypatch.setattr(ui.bridge.backend, 'action_account', signed_in)
    minimum(ui)
    for language in ('de', 'ru', 'pl'):
        ui.bridge.language(language)
        ui.open()
        for category in [f['name'] for f in ui.qml('categoryList.model')]:
            ui.qml(f'dialog.category = "{category}"')
            ui.settle()
            fits(ui, category)
        ui.qml('dialog.category = "section_browser"')
        ui.settle()
        # The name wraps beside the button, every word on show.
        button, name, panel = ui.item('soundCloudConnection'), ui.item('soundCloudStatus'), ui.qml('dialogScroll')
        assert 'W' * 32 in name.property('text') and shown(button, panel) and shown(name, panel), language
        assert name.property('contentWidth') <= name.width() + 1 and not name.property('truncated'), language
        assert language != 'de' or button.property('text') == 'Abmelden…'
        ui.escape()


def test_preferences_and_a_folded_form_do_not_leak_state_either_way(ui, monkeypatch):
    from dj_digger.webext import register

    def unavailable():
        raise register.RegistrationError('synthetic: no registration in tests')
    monkeypatch.setattr(register, 'register', unavailable)
    ui.open()
    ui.category('section_gates')
    ui.escape()
    seen = len(ui.questions)
    ui.bridge.backend.submit('connect_browser', {})
    assert ui.wait(lambda: len(ui.questions) > seen and ui.qml('dialog.opened'))
    ui.settle()
    assert ui.questions[-1]['categories'] is False and ui.qml('dialog.category') == '' and ui.qml('dialog.focusName') == ''
    assert ui.qml('categoryList.visible') is False and ui.qml('dialog.width') <= 760
    assert ui.item('field-status').isVisible() and ui.item('field-folder').isVisible()
    assert ui.item('section-section_developer').isVisible() and not ui.item('field-chrome_page').isVisible()
    ui.escape()
    ui.open()
    assert ui.qml('dialog.category') == 'section_appearance' and ui.qml('categoryList.visible') is True
    assert not ui.item('section-section_gates').isVisible()
    ui.key(Qt.Key_Escape)
