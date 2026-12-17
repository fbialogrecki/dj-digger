"""Run from the target Git checkout with the dev, gui and analyze extras on Linux.

The desktop harness can live outside that checkout. Analysis uses the target's
existing synthetic controls. Counts use tracked working-tree files, physical
lines including blanks and comments. Binary assets are counted by size only.
"""
import argparse
import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from importlib.metadata import distributions
from pathlib import Path

from desktop_benchmark import stats


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def inventory():
    counts = defaultdict(Counter)
    for name in output('git', 'ls-files', '-z').split('\0'):
        if not name:
            continue
        path = Path(name)
        if path.is_symlink() or not path.is_file():
            continue
        suffix = path.suffix
        if name.startswith('tests/') or path.name.startswith(('selftest.', 'test_')):
            group = 'tests'
        elif 'translations' in path.parts:
            group = 'translations'
        elif 'vendor' in path.parts or '.min.' in name:
            group = 'third_party'
        elif 'generated' in path.parts or name.startswith(('graphify-out/', 'site/public/graph/')):
            group = 'generated'
        elif name.startswith('dj_digger/') or path.name.endswith('_entry.py'):
            group = 'production' if suffix in ('.py', '.qml', '.js') else 'resources'
        elif suffix in ('.py', '.qml', '.js'):
            group = 'website' if name.startswith('site/') else 'tooling'
        else:
            continue
        row = counts[group]
        row['files'] += 1
        row['bytes'] += path.stat().st_size
        if suffix in ('.py', '.qml', '.js', '.ts'):
            row[suffix[1:] + '_lines'] += len(path.read_bytes().splitlines())
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 2:
        parser.error('At least two warm samples required')
    here = Path(__file__).resolve()
    desktop = here.with_name('desktop_benchmark.py')
    target = Path.cwd()
    if not (target / 'dj_digger/gui/qml/Main.qml').is_file():
        parser.error('Run from the target checkout root')
    sys.path[:0] = [str(target), str(target / 'scripts')]
    from benchmark_analysis import analyze_spawned, controls

    import dj_digger

    assert Path(dj_digger.__file__).resolve().parent == target / 'dj_digger'
    report = dict(commit=output('git', 'rev-parse', 'HEAD'),
                  dirty=bool(output('git', 'status', '--porcelain')),
                  harness_sha256=hashlib.sha256(here.read_bytes() + desktop.read_bytes()).hexdigest(),
                  platform=platform.platform(), python=platform.python_version(),
                  ffmpeg=output('ffmpeg', '-version').splitlines()[0],
                  packages={d.name: d.version for d in distributions()}, inventory=inventory())
    report['desktop'] = json.loads(output(sys.executable, str(desktop), '--repeats', str(args.repeats)))
    with tempfile.TemporaryDirectory() as temp:
        files = controls(Path(temp))
        pulse = next(path for path, _ in files if path.stem == 'pulse-120')
        timings = []
        for _ in range(args.repeats + 1):
            start = time.perf_counter()
            result = analyze_spawned(pulse)
            timings.append(1000 * (time.perf_counter() - start))
        report['analysis_20s_pulse120_ms'] = stats(timings)
        report['analysis_parameters'] = result['parameters']
    if output('git', 'rev-parse', 'HEAD') != report['commit']:
        raise RuntimeError('Checkout changed during measurement')
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
