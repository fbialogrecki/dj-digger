"""How much a kick drum is sounding, every 10 ms, from decoded PCM; nothing is predicted.

The light follows a continuous level instead of yes/no decisions, so it never
stops on a missed hit. The level is the 40-130 Hz energy rising above what holds
there (a sustained bass, its sidechain recovery, a pad), weighted by how much the
onset sounds like a kick: like a generic kick at first, then like the kick this
track keeps repeating. Suppress stationary notes and closely spaced low attacks
even when they dominate the track. The player decodes 0.4 s ahead of the device, so
each level is ready about 0.2 s before it is heard.
"""
import array
from collections import deque

import numpy as np

SAMPLE_RATE = 44100
CHANNELS = 2
DOWNSAMPLE = 4
RATE = SAMPLE_RATE / DOWNSAMPLE
WINDOW = 512  # 46 ms at 11 kHz
STEP = 110  # 10 ms hops
HOP = STEP / RATE
SEEK_HOPS = 40  # Whole hops preserve the level grid after a seek.
SEEK_CONTEXT_FRAMES = SEEK_HOPS * STEP * DOWNSAMPLE
BANDS = slice(1, 11)  # 21-215 Hz in 21.5 Hz bins
FREQUENCIES = np.fft.rfftfreq(WINDOW, 1 / RATE)[BANDS]
KICK_BAND = (FREQUENCIES >= 40) & (FREQUENCIES <= 130)
FLOOR = .003  # Log floor in |FFT|/128 units: silence is not a sound.
# Each bin's median over hops n±SPAN is what holds there. Only what rises above it
# can be a kick.
SPAN = 12
PRINT = 8  # Hops of residual spectrum in an onset's fingerprint.
DELAY = SPAN + PRINT - 1  # Hops between a sound and its level.
OFFSET = -.003  # Seconds from a window's centre to the attack whose level peaks there.
# Kick-likeness of a fingerprint, as similarity ramps to a weight of WEIGHT_FLOOR-1.
# The floor keeps fills, a filtered kick and bass hits visible in proportion.
GENERIC_RAMP = (.45, .8)
TRACK_RAMP = (.6, .85)
ATTACK_RAMP = (97., 113.)  # Hz
WEIGHT_FLOOR = .4
HOLD = 7  # Hops an onset's weight carries through its tail.
# Loudness: a level is the weighted energy against the loudest of the last few
# seconds, never below a share of the loudest of the last half minute (so a
# breakdown stays dark after a drop) or a floor (so silence stays dark).
FAST = 3.  # Seconds
SLOW = 30.
SLOW_SHARE = .35
LEVEL_FLOOR = .05
KNEE = .1
KEEP = 3.  # Seconds of levels kept for readers.
# Learning the track's kick from repeated onsets:
FLUX = 2.6  # Summed log rise of an onset.
PEAK = 3  # An onset is the largest rise within ±3 hops.
WARM_UP = 13  # Hops before learning or trusting onsets after a seek.
SEED = .6  # Similarity to the generic kick for an onset to teach the track's kick.
TWIN = .92  # Similarity between repeats of the same kick.
GROUP = 5  # Repeats that make a kick.
ACCEPT = .85  # Similarity that counts as the track's kick.
ADAPT = .9  # Similarity that lets an onset refine it.
DROP = 10.  # Hz the band's centroid must fall over a kick's first 70 ms.
RESEED = 4.  # Seconds without a match before another kick may take over.
# ponytail: a low hit that sounds like the track's kick lights up like one, and a
# kick without a pitch drop (a flat sine) never teaches the track's kick; it then
# glows like any other low hit, in proportion to its energy.


def _spectra(down):
    """|FFT|/128 in BANDS for every whole window, stepping STEP, over (n, 2) floats."""
    count = (len(down) - WINDOW) // STEP + 1
    if count <= 0:
        return np.zeros((0, BANDS.stop - BANDS.start))
    frames = down[np.arange(WINDOW)[None, :] + (np.arange(count) * STEP)[:, None]] * _HANN
    # Combine channel powers: opposite stereo phases must not cancel bass.
    return np.sqrt(np.mean(abs(np.fft.rfft(frames, axis=1)) ** 2, axis=2))[:, BANDS] / 128


def _residual(spectra):
    """Per hop of ``spectra[SPAN:-SPAN]``: the log rise above what holds, and the residual spectrum."""
    logs = np.log(spectra + FLOOR)
    held = np.median(np.lib.stride_tricks.sliding_window_view(logs, 2 * SPAN + 1, axis=0), axis=2)
    rise = np.maximum(0, logs[SPAN:-SPAN] - held)
    return rise, np.maximum(0, spectra[SPAN:-SPAN] - (np.exp(held) - FLOOR))


def _unit(vector):
    norm = np.linalg.norm(vector)
    return vector / norm if norm > 0 else None


def _centroid(fingerprint):
    energy = fingerprint.reshape(PRINT, -1) ** 2
    return energy @ FREQUENCIES / np.maximum(energy.sum(axis=1), 1e-12)


def _falls(fingerprint) -> bool:
    centroid = _centroid(fingerprint)
    return centroid[:2].mean() - centroid[4:7].mean() >= DROP


def _ramp(similarity, ramp) -> float:
    low, high = ramp
    return min(1., max(0., (similarity - low) / (high - low)))


def _generic_kicks():
    """A mean fingerprint and the highest attack among the same synthetic kicks."""
    prints = []
    for start, end, sweep, decay, click, drive, length in (
            (150, 50, 40, 12, 0, 1, .5), (110, 45, 25, 3, 0, 1, .9), (220, 55, 60, 18, .3, 1, .5),
            (160, 52, 45, 10, 0, 3, .5), (90, 42, 30, 7, 0, 1, .5)):
        t = np.arange(int(length * SAMPLE_RATE)) / SAMPLE_RATE
        kick = np.exp(-t * decay) * np.sin(2 * np.pi * (end * t + (start - end) * (1 - np.exp(-t * sweep)) / sweep))
        kick += click * np.random.default_rng(7).standard_normal(len(t)) * np.exp(-t * 400)
        kick = np.tanh(drive * kick) / np.tanh(drive)
        audio = np.zeros(2 * SAMPLE_RATE)
        audio[SAMPLE_RATE // 2:SAMPLE_RATE // 2 + len(kick)] = .5 * kick
        down = audio.reshape(-1, DOWNSAMPLE).mean(axis=1)[:, None].repeat(CHANNELS, axis=1)
        spectra = _spectra(down)
        rise, residual = _residual(np.concatenate((spectra[:1].repeat(SPAN, axis=0), spectra, spectra[-1:].repeat(SPAN, axis=0))))
        flux = np.r_[0, np.maximum(0, np.diff(rise, axis=0)).sum(axis=1)]
        onset = int(np.argmax(flux))
        prints.append(_unit(residual[onset:onset + PRINT].ravel()))
    # The mean blurs fast sweeps enough to miss short kicks until the track is learned.
    return _unit(np.mean(prints, axis=0)), max(prints, key=lambda p: _centroid(p)[:2].mean())


_HANN = np.hanning(WINDOW)[None, :, None]
GENERIC, HIGH_ATTACK = _generic_kicks()


class KickEnergy:
    """Per track: a kick level of 0-1 every HOP seconds, written from the audio thread.

    ``feed`` takes contiguous stereo s16 PCM; the first call after ``seeked``
    sets the track time of its first frame. A seek restarts the analysis but
    keeps what the track has taught it: its kick and its loudness.
    """

    def __init__(self):
        self.kick_print = None  # The track's kick fingerprint, once learned.
        self.matched = 0.  # When an onset last matched it.
        self.pool: list = []  # Recent kick-like onset fingerprints to learn from.
        self._fast = self._slow = 0.
        self._series = (0., ())  # (time of the first level, levels): one immutable snapshot.
        self.seeked()

    def seeked(self) -> None:
        self._primed = False
        self._start = None  # Track time of the first fed frame.
        self._rest = array.array("h")
        self._down = np.zeros((0, CHANNELS))
        self._hops = 0  # Next spectrum index relative to the first PCM frame.
        self._spectra = None  # Spectra of the last 2·SPAN hops, edge-padded at the start.
        self._rise = None  # Log rise of the last analysed hop.
        self._pending = deque()  # (hop, flux, residual, motion) awaiting the hops after them.
        self._last_onset = -1.
        self._opening = False  # Most recent substantial onset was during warm-up.
        self._strength = 1.
        self._weights = deque([0.] * HOLD, maxlen=HOLD)
        self._series = (0., ())

    def prime(self, context, target: float) -> None:
        """Use retained history for spacing, never publish a window overlapping it."""
        self._primed = True
        self.feed(context, target - SEEK_CONTEXT_FRAMES / SAMPLE_RATE)

    def levels(self, start: float, end: float) -> tuple[float, float, list[float]]:
        """(time of the first level, seconds per level, levels) within start..end."""
        first, levels = self._series
        low = max(0, int(np.ceil((start - first) / HOP)))
        high = min(len(levels), int((end - first) / HOP) + 1)
        return first + low * HOP, HOP, list(levels[low:high]) if high > low else []

    def feed(self, chunk, start: float) -> None:
        if self._start is None:
            self._start = start
            if start == 0:
                # The strongest rise can precede the opening level by one hop.
                # Supply its left neighbours too. A seek has no silent lead-in.
                padding = PEAK + WINDOW // (2 * STEP) + 1
                self._down = np.zeros((padding * STEP, CHANNELS))
                self._hops = -padding
        data = self._rest
        data.extend(chunk)
        whole = len(data) - len(data) % (DOWNSAMPLE * CHANNELS)
        self._rest = data[whole:]
        if not whole:
            return
        pcm = np.frombuffer(data, dtype=np.int16, count=whole) / 32768
        self._down = np.concatenate((self._down, pcm.reshape(-1, DOWNSAMPLE, CHANNELS).mean(axis=1)))
        spectra = _spectra(self._down)
        if not len(spectra):
            return
        self._down = self._down[len(spectra) * STEP:]
        if self._spectra is None:  # The first hop stands in for the hops before it.
            self._spectra = spectra[:1].repeat(SPAN, axis=0)
        self._spectra = np.concatenate((self._spectra, spectra))
        self._hops += len(spectra)
        if len(self._spectra) <= 2 * SPAN:
            return
        rise, residual = _residual(self._spectra)
        previous = self._rise if self._rise is not None else rise[:1]
        flux = np.maximum(0, np.diff(np.concatenate((previous, rise)), axis=0)).sum(axis=1)
        first = self._hops - len(self._spectra) + SPAN  # Hop of rise[0].
        # Compare raw spectra 40 ms apart on either side of the attack (+1 hop).
        # A steady pitch can leave sharp residuals at both edges of a bass note.
        window = self._spectra[SPAN - 3:5 - SPAN]
        unit = window / np.maximum(np.linalg.norm(window, axis=1, keepdims=True), 1e-12)
        similarity = (unit[:-4] * unit[4:]).sum(axis=1)
        motion = np.clip((.995 - np.maximum(similarity[:-4], similarity[4:])) / .025, 0, 1)
        self._pending.extend((first + i, flux[i], residual[i], motion[i]) for i in range(len(rise)))
        self._rise = rise[-1:]
        self._spectra = self._spectra[-2 * SPAN:]
        self._weigh()

    def _weigh(self) -> None:
        pending, added = self._pending, []
        fast = np.exp(-HOP / FAST)
        slow = np.exp(-HOP / SLOW)
        while len(pending) >= PEAK + max(PEAK + 1, PRINT):
            hop, flux, residual, motion = pending[PEAK]
            audible = not self._primed or hop >= SEEK_HOPS
            time = self._start + hop * HOP + WINDOW / 2 / RATE + OFFSET
            tail = np.array([r for _, _, r, _ in list(pending)[PEAK:PEAK + PRINT]])
            fingerprint = _unit(tail.ravel())
            weight = 0.
            if fingerprint is not None:
                mean_match = float(fingerprint @ GENERIC)
                generic = max(mean_match, float(fingerprint @ HIGH_ATTACK))
                track = float(fingerprint @ self.kick_print) if self.kick_print is not None else None
                weight = max(WEIGHT_FLOOR, _ramp(track, TRACK_RAMP) if track is not None else _ramp(generic, GENERIC_RAMP))
                if (flux >= FLUX and (hop >= WARM_UP or self._start == 0)
                        and flux >= max(f for _, f, _, _ in list(pending)[:2 * PEAK + 1])):
                    # Falling bass can also match GENERIC. When hits crowd together,
                    # favour a high attack or a close repeat of the learned kick.
                    spacing = _ramp(time - self._last_onset, (.11, .20))
                    centroid = _centroid(fingerprint)
                    attack = _ramp(centroid[1:3].mean(), ATTACK_RAMP)
                    # A clear high attack can start spacing before the median has
                    # full history. Give a similar quick repeat the same credit.
                    opening_attack = 0.
                    if (hop < WARM_UP or self._opening) and generic >= GENERIC_RAMP[1]:
                        opening_attack = _ramp(centroid[:2].mean(), ATTACK_RAMP)
                    self._strength = max(spacing, attack, opening_attack, _ramp(track or 0., (TWIN, 1.)))
                    peak = tail[:, KICK_BAND].sum(axis=1).max()
                    if ((hop >= WARM_UP or self._opening or opening_attack == 1.)
                            and generic >= GENERIC_RAMP[0] and peak >= max(.3 * self._fast, LEVEL_FLOOR)):
                        self._last_onset = time
                        self._opening = hop < WARM_UP
                    if hop >= WARM_UP and self._strength >= .8 and audible:
                        # A short kick can match HIGH_ATTACK alone. A tom can too,
                        # but its tail stays in the full-strength attack band.
                        seed = generic if centroid[4:7].mean() < ATTACK_RAMP[1] else mean_match
                        self._onset(fingerprint, seed, track, time)
            if time < 0:  # Use the opening rise for spacing only.
                pending.popleft()
                continue
            if time - self._last_onset > .08:
                self._strength = 1.
            self._weights.append(weight)
            energy = float(residual[KICK_BAND].sum()) * max(self._weights)
            self._fast = max(energy, self._fast * fast)
            self._slow = max(energy, self._slow * slow)
            reference = max(self._fast, SLOW_SHARE * self._slow, LEVEL_FLOOR)
            # Apply attenuation after normalizing so bass alone cannot undo it.
            relative = energy / reference * self._strength * motion
            # A plain float: the window cannot read a numpy one, and showed only 0 and 1.
            level = float(min(1., max(0., (relative - KNEE) / (1 - KNEE))))
            if audible:
                added.append((time, level))
            pending.popleft()
        if added:
            first, levels = self._series
            if not levels:
                first = added[0][0]
            levels = levels + tuple(level for _, level in added)
            drop = max(0, len(levels) - int(KEEP / HOP))
            self._series = (first + drop * HOP, levels[drop:])

    def _onset(self, fingerprint, generic: float, track: float | None, time: float) -> None:
        """Learn and refine the track's kick from onsets that resemble a kick."""
        if track is not None and track >= ACCEPT:
            self.matched = time
            if track >= ADAPT:
                self.kick_print = _unit(.9 * self.kick_print + .1 * fingerprint)
        if generic < SEED:
            return
        self.pool = (self.pool + [fingerprint])[-16:]
        if (self.kick_print is None or time - self.matched >= RESEED) and len(self.pool) > GROUP:
            prints = np.array(self.pool)
            twins = prints @ prints.T >= TWIN
            best = int(np.argmax(twins.sum(axis=1)))
            if twins[best].sum() >= GROUP:
                kick = _unit(prints[twins[best]].mean(axis=0))
                if kick is not None and _falls(kick):
                    self.kick_print, self.matched, self.pool = kick, time, []
