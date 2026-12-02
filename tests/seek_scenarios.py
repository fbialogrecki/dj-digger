"""Replay on a fresh, offline Chromium page. No extension control or seek API needed."""


def footer_canvas_art(page):
    """Example oracle for a decorative canvas; never infer bitmap identity from track IDs."""
    return page.evaluate("""(() => {
        const canvases = [...document.querySelectorAll('footer canvas')].filter(c =>
            c.checkVisibility({opacityProperty: true, visibilityProperty: true}) && c.clientWidth && c.clientHeight);
        if (!canvases.length) return null;
        if (canvases.length !== 1) return 'ambiguous';
        const c = canvases[0], ctx = c.getContext('2d');
        const r = c.getBoundingClientRect(), bar = document.querySelector('#seek').getBoundingClientRect();
        if (Math.abs((r.left + r.width/2) - (bar.left + bar.width/2)) > 1 ||
            r.top > bar.top + bar.height/2 || r.bottom < bar.top + bar.height/2) return 'misaligned';
        const alpha = x => ctx.getImageData(Math.floor(x * c.width), Math.floor(c.height / 2), 1, 1).data[3];
        const [a, b] = [alpha(12/64), alpha(52/64)];
        return a && !b ? 'A' : b && !a ? 'B' : 'unrecognized bitmap';
    })()""")


def exercise(page, read_footer_art=None):
    """read_footer_art(page) inspects rendered ink: 'A', 'B', or None for plain seek."""
    js = page.evaluate
    frame = "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))"

    def expect_art(expected):
        js(frame)
        if read_footer_art is not None:
            actual = read_footer_art(page)
            assert actual == expected, f"footer: expected {expected!r}, saw {actual!r}"

    def scroll(y, expected):
        js(f"scrollTo(0, {y})")
        expect_art(expected)
        assert js("document.querySelector('#source').getBoundingClientRect().bottom") == 64 - y

    def click_and_key(maximum, total):
        x, y, width = js("""(() => { const r = document.querySelector('#seek').getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2, r.width]; })()""")
        for kind in ('mousePressed', 'mouseReleased'):
            page.command('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=1)
        position = js("document.querySelector('#seek').valueAsNumber")
        assert abs(position / maximum - 0.50) <= 0.01, position
        assert js("document.activeElement === document.querySelector('#seek')")
        for kind in ('keyDown', 'keyUp'):
            page.command('Input.dispatchKeyEvent', type=kind, key='ArrowRight', code='ArrowRight',
                         windowsVirtualKeyCode=39)
        position_after_key = js("document.querySelector('#seek').valueAsNumber")
        assert position_after_key == position + 1
        minutes, seconds = divmod(position_after_key, 60)
        assert js("document.querySelector('#elapsed').textContent") == f'{minutes}:{seconds:02}'
        assert js("document.querySelector('#duration').textContent") == total
        page.command('Input.dispatchMouseEvent', type='mousePressed', x=x, y=y, button='left', clickCount=1)
        for kind, buttons in [('mouseMoved', 1), ('mouseReleased', 0)]:
            page.command('Input.dispatchMouseEvent', type=kind, x=x + width / 4, y=y, button='left', buttons=buttons)
        assert abs(js("document.querySelector('#seek').valueAsNumber") / maximum - 0.75) <= 0.02
        return position, position_after_key

    scroll(0, None)
    scroll(32, None)  # half the source is still visible
    scroll(160, 'A')
    first = click_and_key(200, '3:20')
    scroll(0, None)
    assert js("document.activeElement === document.querySelector('#seek')")
    scroll(160, 'A')
    js('hostPlayer.next()')  # both identities now B; the actual bitmap is still A
    expect_art(None)
    scroll(0, None)
    js('hostPlayer.repaint()')
    expect_art(None)
    scroll(160, 'B')
    js('hostPlayer.station()')
    expect_art(None)
    assert js('location.pathname') == '/stations/track/fixture/b'
    assert js("!document.querySelector('#source')")
    fallback = click_and_key(240, '4:00')
    return first, fallback
