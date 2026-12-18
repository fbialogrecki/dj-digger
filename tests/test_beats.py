import array

import numpy as np
import pytest
from helpers import BEAT, KICKS, RATE, add, drums, kick_sound, matched, song, stereo

from dj_digger import beats
from dj_digger.beats import GENERIC, KickEnergy
from scripts.evaluate_kicks import peaks


def levels(audio, energy=None, start=0.0, chunk=RATE, keep=1000.):
    """Every 10 ms level from the detector, feeding half-second stereo blocks by default."""
    energy = energy or KickEnergy()
    for offset in range(0, len(audio), chunk):
        energy.feed(audio[offset:offset + chunk], start + offset / 2 / RATE)
    first, step, values = energy.levels(-1., keep)
    return first + np.arange(len(values)) * step, np.array(values)


def at_kicks(times, values, kicks):
    """The level at each kick: its highest within 20 ms before to 30 ms after."""
    return np.array([values[(times >= k - .02) & (times <= k + .03)].max() for k in kicks])


def between_kicks(times, values, kicks):
    """Levels away from every kick and its first 150 ms, from the first kick on."""
    away = times >= kicks[0]
    for k in kicks:
        away &= (times < k - .03) | (times > k + .15)
    return values[away]


@pytest.fixture(autouse=True)
def keep_everything(monkeypatch):
    monkeypatch.setattr(beats, 'KEEP', 1000.)


# The level at the kicks, where it falls short of 0.9: a bass note on every kick
# blurs its fingerprint, and a fast, clicky or a deep kick against a moving bass
# is the hardest to match.
KICK_LEVEL = {('walking', 'punch'): .7, ('walking', 'driven'): .75, ('walking', 'deep'): .85,
              ('reese', 'deep'): .7}
# Low hits between the kicks glow in proportion, at most this bright; a long 808
# over a sidechained sub leaks the most.
LEAK = {('sidechained sub', '808'): .7}


@pytest.mark.parametrize('kick', KICKS)
@pytest.mark.parametrize('bass', ['none', 'offbeat', 'one plucked note', 'walking', 'rolling', 'sidechained sub', 'reese'])
def test_kicks_are_brightest_and_the_bass_between_them_glows_dimmer(bass, kick):
    audio, kicks = song(bass, kick)
    times, values = levels(audio)
    assert np.percentile(at_kicks(times, values, kicks), 10) >= KICK_LEVEL.get((bass, kick), .9)
    between = between_kicks(times, values, kicks).max()
    assert between <= LEAK.get((bass, kick), .45)
    if bass in ('none', 'rolling', 'sidechained sub') and kick != '808':
        assert between <= .15  # Held or quick bass stays near dark.


@pytest.mark.parametrize('bass', ['offbeat', 'one plucked note', 'rolling', 'sidechained sub', 'walking'])
def test_a_bass_louder_than_the_kick_still_leaves_the_kick_brightest(bass):
    audio, kicks = song(bass, gain=1.5)
    times, values = levels(audio)
    assert np.percentile(at_kicks(times, values, kicks), 10) >= (.75 if bass == 'walking' else .9)
    assert between_kicks(times, values, kicks).max() <= .45


@pytest.mark.parametrize('bass', ['kickless stabs', 'kickless one plucked note', 'kickless walking',
                                  'kickless pad', 'kickless held sub'])
def test_a_breakdown_after_the_drop_glows_dimmer_than_its_kicks(bass):
    # The breakdown is measured against the drop's kicks, and a repeated plucked
    # note never becomes the track's kick: it does not drop in pitch.
    drop, _ = song('offbeat', bars=6)
    breakdown, _ = song(bass, bars=6)
    energy = KickEnergy()
    times, values = levels(drop + breakdown, energy)
    after = values[times > len(drop) / 2 / RATE + .2]
    assert np.percentile(after, 95) <= .55
    if bass in ('kickless pad', 'kickless held sub'):
        assert after.max() == 0
    assert energy.kick_print is not None and beats._falls(energy.kick_print)


@pytest.mark.parametrize('bass', ['kickless pad', 'kickless held sub'])
def test_held_sound_alone_never_lights_up(bass):
    energy = KickEnergy()
    assert levels(song(bass)[0], energy)[1].max() == 0
    assert energy.kick_print is None


def test_silence_is_dark():
    assert levels(array.array('h', bytes(4 * RATE * 2)))[1].max() == 0


@pytest.mark.parametrize('bpm', [128, 174, 210])
def test_every_kick_stands_apart_at_any_tempo(bpm):
    beat = 60 / bpm
    kicks = [.25 + i * beat for i in range(24)]
    times, values = levels(drums(kicks, kicks[-1] + .6))
    assert at_kicks(times, values, kicks).min() >= .9
    # The light falls to nothing between kicks, so even 210 BPM pulses, not glows.
    assert max(values[(times > a + .05) & (times < b - .03)].min() for a, b in zip(kicks, kicks[1:])) <= .05


def test_the_level_peaks_on_the_kick():
    audio, kicks = song('offbeat')
    times, values = levels(audio)
    offsets = [times[(times >= k - .05) & (times <= k + .05)][np.argmax(values[(times >= k - .05) & (times <= k + .05)])] - k
               for k in kicks]
    assert np.abs(np.median(offsets)) <= .012 and np.max(np.abs(offsets)) <= .03


def test_a_quieter_section_recovers_within_two_bars():
    loud, kicks = song('offbeat', bars=6)
    quiet = array.array('h', (np.frombuffer(loud, dtype=np.int16) * 10 ** (-9 / 20)).astype(np.int16).tobytes())
    offset = len(loud) / 2 / RATE
    times, values = levels(loud + quiet)
    later = at_kicks(times, values, [offset + k for k in kicks])
    assert later[8:].min() >= .9


def test_a_seek_keeps_the_kick_and_the_loudness_it_learned():
    audio, kicks = song('offbeat')
    energy = KickEnergy()
    levels(audio[:2 * RATE * 6], energy)
    learned = energy.kick_print
    assert learned is not None
    energy.seeked()
    assert energy.levels(0, 100)[2] == []
    start = 13.0
    times, values = levels(audio[2 * int(start * RATE):], energy, start=start)
    assert energy.kick_print is not None
    # Kicks after the fresh analysis' 130 ms warm-up light up at once.
    later = [k for k in kicks if k > start + .15]
    assert at_kicks(times, values, later).min() >= .9


def test_a_level_is_ready_a_fifth_of_a_second_after_its_sound():
    energy = KickEnergy()
    audio = drums([.3], 1)
    ready = None
    for offset in range(0, len(audio), 882):  # 10 ms chunks.
        energy.feed(audio[offset:offset + 882], offset / 2 / RATE)
        first, step, values = energy.levels(.29, .34)
        if ready is None and values and max(values) >= .9:
            ready = (offset + 882) / 2 / RATE
    # Well inside the player's 0.4 s of decoded lookahead.
    assert ready is not None and ready - .3 <= .25


def test_readers_get_a_bounded_window():
    energy = KickEnergy()
    levels(drums([.25, .7], 1.2), energy)
    first, step, values = energy.levels(.5, .8)
    # Levels between dark and full included: Qt cannot pass a numpy float to the window.
    everything = energy.levels(-1, 100)[2]
    assert {type(v) for v in everything} == {float} and any(0 < v < 1 for v in everything)
    assert step == pytest.approx(.01, abs=.001)
    assert .5 - step < first <= .5 + step and len(values) == pytest.approx(30, abs=2)
    assert energy.levels(50, 60)[2] == []


def test_channel_phase_and_callback_boundaries_do_not_change_levels():
    audio = drums([.25, .7, 1.15], 1.6)
    inverted = array.array('h', (-v if i % 2 else v for i, v in enumerate(audio)))
    reference = levels(audio)[1]
    for pcm in (audio, inverted):
        for chunk in (882, 2054, 4410):
            assert levels(pcm, chunk=chunk)[1] == pytest.approx(reference, abs=1e-6)


def modulated_bass(kind, seconds=4):
    """Kickless amplitude wobble, pitch sweeps and a harmonic growl at 4 then 8 Hz."""
    time = np.arange(int(seconds * RATE)) / RATE
    rate = np.where(time < 2, 4, 8)
    modulation = (1 - np.cos(2 * np.pi * rate * time)) / 2
    amplitude = .65 * (.08 + .92 * modulation) if kind == 'wobble' else .5
    frequency = 55 if kind == 'wobble' else 45 + 155 * modulation
    phase = np.cumsum(2 * np.pi * np.broadcast_to(frequency, time.shape) / RATE)
    sound = np.sin(phase)
    if kind == 'growl':
        sound = (sound + .3 * np.sin(3 * phase)) / .9
    return array.array('h', np.repeat(amplitude * sound * 30000, 2).astype(np.int16).tobytes())


@pytest.mark.parametrize('kind', ['sweep', 'growl'])
def test_kicks_still_light_up_over_a_bass_sweeping_through_them(kind):
    kicks = [.25 + i * .45 for i in range(8)]
    bass = np.frombuffer(modulated_bass(kind, 4.5), dtype=np.int16)
    drum = np.frombuffer(drums(kicks, 4.5), dtype=np.int16)
    mixed = array.array('h', np.clip(bass.astype(int) // 2 + drum, -32767, 32767).astype(np.int16).tobytes())
    times, values = levels(mixed)
    assert np.median(at_kicks(times, values, kicks)) >= .5


@pytest.mark.parametrize('gain', [1, 4, 8, 12])
def test_heavy_limiting_does_not_hide_kicks(gain):
    kicks = [.25 + i * .5 for i in range(8)]
    pcm = np.asarray(drums(kicks, 4.5), dtype=float) / 32768
    limited = array.array('h', (np.tanh(pcm * gain) * 28000).astype('int16').tobytes())
    times, values = levels(limited)
    assert at_kicks(times, values, kicks).min() >= .9


def test_a_clap_on_the_kick_does_not_hide_it():
    # A short 200-1500 Hz clap 10 ms ahead of each kick outweighs its bass at the
    # attack, as in DHS - The House of God.
    kicks = [.25 + i * BEAT for i in range(8)]
    drum = np.asarray(drums(kicks, 4.2), dtype=float).reshape(-1, 2)[:, 0] / 32768
    spectrum = np.fft.rfft(np.random.default_rng(1).standard_normal(len(drum)))
    frequencies = np.fft.rfftfreq(len(drum), 1 / RATE)
    spectrum[(frequencies < 200) | (frequencies > 1500)] = 0
    clap = np.fft.irfft(spectrum, len(drum))
    clap /= np.abs(clap).max()
    envelope = np.zeros(len(drum))
    for t in kicks:
        start = int((t - .01) * RATE)
        envelope[start:start + int(.2 * RATE)] = np.exp(-np.arange(int(.2 * RATE)) / RATE * 70)
    mixed = np.clip(.5 * drum + 1.5 * clap * envelope, -1, 1)
    times, values = levels(array.array('h', np.repeat((mixed * 32767).astype('int16'), 2).tobytes()))
    assert at_kicks(times, values, kicks).min() >= .9


def test_the_generic_kick_drops_in_pitch():
    assert GENERIC.shape == (80,) and np.linalg.norm(GENERIC) == pytest.approx(1)
    assert beats._falls(GENERIC)


def sixteenths(kick=None, bass_start=100, gain=.75, offset=.25):
    beat = 60 / 145
    hits = offset + np.arange(32) * beat
    mix = np.zeros(int((hits[-1] + .8) * RATE))
    bass = kick_sound(bass_start, 54, 35, 18, length=.095)
    for hit in hits:
        if kick is not None:
            add(mix, hit, kick, .5)
        for i in range(1 if kick is not None else 0, 4):
            add(mix, hit + i * beat / 4, bass, gain)
    return stereo(mix), hits


@pytest.mark.parametrize('kick', ['driven', 'plain', 'punch'])
def test_falling_sixteenths_do_not_relight_the_kick_tail(kick):
    audio, hits = sixteenths(KICKS[kick])
    times, values = levels(audio)
    pulses = peaks(list(zip(times, values)))
    # Include the first 150 ms, where the next sixteenth can retrigger the light.
    assert not any(.05 < p - k <= .15 for p in pulses for k in hits)
    assert matched(pulses, hits, tolerance=.05)[:3] == (len(hits), 0, 0)


@pytest.mark.parametrize('kick, offset', [('punch', 0.), ('plain', .03), ('punch', .09)])
@pytest.mark.parametrize('frames', [1024, RATE])
def test_opening_kick_stays_bright_without_retriggering_on_sixteenths(kick, offset, frames):
    audio, hits = sixteenths(KICKS[kick], offset=offset)
    times, values = levels(audio[:2 * RATE], chunk=2 * frames)
    assert at_kicks(times, values, hits[:1])[0] > .9
    tail = values[(times > offset + .07) & (times <= offset + .15)]
    assert tail.max() < .15


@pytest.mark.parametrize('kick', [KICKS['punch'], KICKS['808'], KICKS['deep'], kick_sound(130, 52, 40, 15)])
def test_quick_opening_double_before_learning(kick):
    hits = [.035, .155]
    mix = np.zeros(RATE)
    for hit in hits:
        add(mix, hit, kick, .5)
    pulses = peaks(list(zip(*levels(stereo(mix)))))
    assert matched(pulses, hits, tolerance=.05)[:3] == (2, 0, 0)


@pytest.mark.parametrize('start, decay, gain', [(200, 13, .9), (260, 24, .55)])
def test_fast_sweeps_stand_out_before_the_track_is_learned(start, decay, gain):
    kick = kick_sound(start, 58, 65, decay, click=.2)
    audio, hits = sixteenths(kick, bass_start=90, gain=gain, offset=.253)
    pulses = peaks(list(zip(*levels(audio))))
    assert matched(pulses, hits, tolerance=.05)[:3] == (len(hits), 0, 0)


def test_falling_sixteenths_alone_do_not_teach_a_kick():
    energy = KickEnergy()
    times, values = levels(sixteenths()[0], energy)
    assert energy.kick_print is None
    assert values[times > 1].max() < .15


@pytest.mark.parametrize('bass', ['kickless stabs', 'kickless one plucked note', 'kickless walking'])
def test_normalization_does_not_make_standalone_bass_notes_flash(bass):
    times, values = levels(song(bass)[0])
    assert np.percentile(values, 95) < .15
    assert len(peaks(list(zip(times, values)))) < 12


def test_a_softer_kick_gives_a_proportionally_dimmer_pulse():
    hits = [.25, .75, 1.25]
    mix = np.zeros(2 * RATE)
    for hit, gain in zip(hits, [.6, .3, .15]):
        add(mix, hit, KICKS['plain'], gain)
    times, values = levels(stereo(mix))
    loud, medium, soft = at_kicks(times, values, hits)
    assert loud > .9 and .4 < medium < .8 and .1 < soft < .4


def test_kick_on_the_first_sample_at_145_bpm():
    hits = np.arange(12) * 60 / 145
    times, values = levels(drums(hits, hits[-1] + .6))
    assert times[0] >= 0
    assert matched(peaks(list(zip(times, values))), hits, tolerance=.05)[:3] == (len(hits), 0, 0)


def test_quick_repeat_of_the_learned_low_kick():
    hits = np.arange(12) * 60 / 145
    hits = np.append(hits, hits[-1] + .15)
    mix = np.zeros(6 * RATE)
    kick = kick_sound(120, 52, 40, 15)
    for hit in hits:
        add(mix, hit, kick, .5)
    times, values = levels(stereo(mix))
    assert at_kicks(times, values, hits[-1:])[0] > .5


def test_repeated_high_tom_does_not_teach_the_track_kick():
    mix = np.zeros(6 * RATE)
    tom = kick_sound(180, 120, 65, 20)
    for hit in .25 + np.arange(12) * 60 / 145:
        add(mix, hit, tom, .5)
    energy = KickEnergy()
    levels(stereo(mix), energy)
    assert energy.kick_print is None


def test_short_high_attack_with_a_low_tail_teaches_the_kick_over_sixteenths():
    kick = kick_sound(260, 60, 65, 35, click=.2)
    audio, hits = sixteenths(kick, bass_start=90, gain=.55)
    energy = KickEnergy()
    pulses = peaks(list(zip(*levels(audio, energy))))
    assert matched(pulses, hits, tolerance=.05)[:3] == (len(hits), 0, 0)
    assert energy.kick_print is not None


def test_seek_context_cannot_light_silence_or_change_the_next_track_start():
    energy = KickEnergy()
    context = drums([.395], .4)[-2 * beats.SEEK_CONTEXT_FRAMES:]
    energy.prime(context, 2.)
    assert not energy.levels(-1., 3.)[2]
    times, values = levels(array.array('h', [0]) * RATE, energy, 2.)
    assert times.min() >= 2. and values.max() == 0.
    energy.seeked()
    times, _ = levels(drums([0.], .5), energy)
    assert 0. <= times.min() < .001


@pytest.mark.parametrize('bpm', [128, 145, 174, 210])
def test_seek_context_keeps_a_kick_at_the_exact_target(bpm):
    energy = KickEnergy()
    audio = drums([1. - 60 / bpm, 1., 1. + 60 / bpm], 2.)
    energy.prime(audio[2 * (RATE - beats.SEEK_CONTEXT_FRAMES):2 * RATE], 1.)
    times, values = levels(audio[2 * RATE:], energy, 1.)
    assert at_kicks(times, values, [1., 1. + 60 / bpm]).min() > .8
