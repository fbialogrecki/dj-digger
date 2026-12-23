"""Offline desktop benchmark. Run from the checkout being measured with the gui extra.

Each startup uses a fresh process and profile. Other timings separate the first
operation from warm samples. Marks alternate Skip and Reset on the same row. CPU and SQLite counts cover the whole desktop
process during each interval, excluding child processes such as ffmpeg.
"""
import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch


def stats(samples):
    warm = samples[1:]
    return dict(first=round(samples[0], 3), median=round(statistics.median(warm), 3),
                p95=round(statistics.quantiles(warm, n=100, method='inclusive')[94], 3),
                n=len(warm))


class Output:
    """Pull the player's real feed without opening hardware."""
    feed = None

    def start(self, feed):
        self.feed = feed

    def stop(self):
        self.feed = None

    close = stop

    def pcm(self):
        return self.feed is not None and bool(self.feed.send(1024))


def measure(root, repeats, launched):
    import shiboken6
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtTest import QSignalSpy

    from dj_digger.config import AppConfig
    from dj_digger.crate_models import CrateRecord
    from dj_digger.db import database
    from dj_digger.gui.bridge import Bridge
    from dj_digger.gui.model import COLUMNS
    from dj_digger.media import probe
    from dj_digger.models import Track
    from dj_digger.scanner import LocalScanner

    sql = 0

    def trace(statement):
        nonlocal sql
        sql += 1

    samples = defaultdict(lambda: defaultdict(list))

    @contextmanager
    def timing(name):
        before, cpu, start = sql, time.process_time(), time.perf_counter()
        yield
        samples[name]['wall_ms'].append(1000 * (time.perf_counter() - start))
        samples[name]['cpu_ms'].append(1000 * (time.process_time() - cpu))
        samples[name]['sql_statements'].append(sql - before)

    QQuickStyle.setStyle('Basic')
    app = QGuiApplication([])
    app.setQuitOnLastWindowClosed(False)
    config = AppConfig()
    config.onboarded = config.name_asked = True
    config.scan_directories = [str(root)]
    config.save()
    sizes = (100, 1000, 10000)
    db = database()
    if not launched:
        db._executor.submit(db._conn.set_trace_callback, trace).result()
        for size in sizes:
            tracks = [Track(f'Track {i}', f'https://soundcloud.com/artist/track-{i}',
                            artist='Artist', id=i) for i in range(size, 2 * size)]
            random.Random(size).shuffle(tracks)
            db.save_crate(CrateRecord(str(size), f'Fixture {size}', tracks).to_json())
        del tracks
    engine = QQmlApplicationEngine()
    bridge = Bridge(engine, home_path=root)
    engine.rootContext().setContextProperty('desktop', bridge)
    engine.rootContext().setContextProperty('systemLanguage', 'en')
    engine.load(QUrl.fromLocalFile(str(Path('dj_digger/gui/qml/Main.qml').resolve())))
    window = engine.rootObjects()[0]

    def until(predicate):
        start = time.perf_counter()
        while not predicate():
            app.processEvents()
            if time.perf_counter() - start > 20:
                raise TimeoutError(f'Desktop timed out on line {predicate.__code__.co_firstlineno}')
            time.sleep(.001)

    def frame():
        painted = QSignalSpy(window.frameSwapped)
        window.update()
        if not painted.wait(3000):
            raise TimeoutError('Window did not present a frame')

    try:
        until(lambda: bridge._ready)
        frame()
        if launched:
            print(1000 * (time.perf_counter() - launched))
            return
        table = window.findChild(QObject, 'trackTable')
        model = bridge.table
        title_column = COLUMNS.index('title')
        status_column = COLUMNS.index('status')
        status_role = next(role for role, name in model.roleNames().items() if name == b'status')
        for size in sizes:
            sorted_titles = [f'Track {i}' for i in range(size, 2 * size)]
            for iteration in range(repeats + 1):
                generation = bridge.view['generation']
                with timing(f'playlist_{size}_to_frame'):
                    bridge.load(str(size))
                    until(lambda: bridge.view['generation'] > generation and model.rowCount() == size)
                    frame()
                if not iteration:
                    original = [row['title'] for row in model.visible]
                    filtered = [title for title in original if str(size // 10) in title]
                    key = model.visible[0]['key']
                    assert original != sorted_titles
                    assert 0 < len(filtered) < size
                assert model.visible[0]['key'] == key
                assert model.data(model.index(0, title_column)) == original[0]
                model.select(0)
                assert model.keys() == [key]
                before, status = ('skip', 'new') if iteration % 2 else ('new', 'skip')
                assert model.data(model.index(0, status_column), status_role) == before
                with timing(f'mark_{size}_to_frame'):
                    bridge.mark(status)
                    until(lambda: model.visible[0]['status'] == status)
                    frame()
                assert model.visible[0]['key'] == key
                assert model.data(model.index(0, status_column), status_role) == status
                with timing(f'filter_{size}_to_frame'):
                    model.filter(f'Track {size // 10}', {})
                    frame()
                assert table.property('rows') == len(filtered)
                assert [row['title'] for row in model.visible] == filtered
                with timing(f'clear_filter_{size}_to_frame'):
                    model.filter('', {})
                    frame()
                assert table.property('rows') == size
                assert [row['title'] for row in model.visible] == original
                with timing(f'sort_{size}_to_frame'):
                    model.sortBy(title_column)
                    frame()
                assert model.sortColumn == title_column and not model.sortReverse
                assert [row['title'] for row in model.visible] == sorted_titles
                model.setSort(-1, False)
                frame()
                assert model.sortColumn == -1 and not model.sortReverse
                assert [row['title'] for row in model.visible] == original
                top = table.property('originY')
                table.setProperty('contentY', top)
                frame()
                with timing(f'scroll_{size}_frame'):
                    table.setProperty('contentY', top + 240)
                    frame()
                assert table.property('contentY') > top
                table.setProperty('contentY', top)
                frame()

        music = root / 'Music'
        music.mkdir(exist_ok=True)
        for name in ('one.wav', 'two.wav'):
            with wave.open(str(music / name), 'wb') as wav:
                wav.setparams((2, 2, 44100, 0, 'NONE', ''))
                wav.writeframes(bytes(44100 * 4 * 5))
        scan = root / 'scan'
        scan.mkdir()
        for i in range(1000):
            (scan / f'{i}.wav').touch()
        scanner = LocalScanner([scan], db)
        output = Output()
        with patch('miniaudio.PlaybackDevice', return_value=output):
            for iteration in range(repeats + 1):
                with timing('scan_1000'):
                    changed = scanner.scan()
                assert not scanner.errors and changed == (1000 if iteration == 0 else 0)
                with timing('metadata_ffprobe'):
                    metadata = probe(music / 'one.wav')
                assert metadata['duration'] > 0
                generation = bridge.view['generation']
                with timing('folder_to_tags'):
                    with timing('folder_to_rows'):
                        bridge.openFolder(str(music))
                        until(lambda: bridge.view['generation'] > generation and model.rowCount() == 2)
                    until(lambda: all(row['duration'] > 0 for row in model.visible))
                model.select(0)
                with timing('preview_to_pcm'):
                    bridge.action('play')
                    until(output.pcm)
                until(lambda: bridge.audioKey == model.visible[0]['key'])
                with timing('seek_to_pcm'):
                    previous = output.feed
                    bridge.transport('seek', 2)
                    until(lambda: output.feed is not previous and output.pcm())
                with timing('step_to_pcm'):
                    previous = output.feed
                    bridge.step(1)
                    until(lambda: output.feed is not previous and output.pcm())
                until(lambda: bridge.audioKey == model.visible[1]['key'])
                bridge.transport('stop')
                until(lambda: not bridge.audioKey and output.feed is None)
        report = {name: {unit: stats(values) for unit, values in series.items()}
                  for name, series in samples.items()}
        if sys.platform.startswith('linux'):
            import resource
            report['peak_rss_kib'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return report
    finally:
        bridge._folders.stop()
        bridge.backend.close()
        until(lambda: not bridge.backend.thread.is_alive())
        shiboken6.delete(engine)
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, default=20)
    parser.add_argument('--launched', type=float, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.repeats < 2:
        parser.error('At least two warm samples required')
    sys.path.insert(0, str(Path.cwd()))
    os.environ.update(QT_QPA_PLATFORM='offscreen', QT_QUICK_BACKEND='software')
    with tempfile.TemporaryDirectory() as directory:
        for name in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'XDG_RUNTIME_DIR'):
            os.environ[name] = directory
        for name in ('CONFIG', 'DATA', 'CACHE', 'STATE'):
            os.environ[f'XDG_{name}_HOME'] = str(Path(directory) / name)
        os.environ.pop('SOUNDCLOUD_OAUTH_TOKEN', None)
        with patch('dj_digger.auth._keyring', return_value=None):
            report = measure(Path(directory), args.repeats, args.launched)
    if not args.launched:
        report['startup_to_ready_frame_ms'] = stats([
            float(subprocess.check_output([sys.executable, __file__, '--launched', str(time.perf_counter())],
                                          timeout=40)) for _ in range(args.repeats + 1)])
        print(json.dumps(report, indent=2))
