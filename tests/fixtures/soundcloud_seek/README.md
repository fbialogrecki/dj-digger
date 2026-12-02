# Offline sticky seek scenarios

Run `python -m pytest -q tests/test_webext_seek_fixture.py` with the project's dev environment and Chromium on PATH. These are **native baseline** runs, not evidence that SoundCloud selectors or the extension work. The test fulfills the initial SoundCloud URL from `player.html` over a debugging pipe; later page requests fail. No server, audio, login or live capture is needed. A and B are left/right ink markers, not synthesized waveforms. Only the native range updates position; there is no mock extension or simulated seek API.

| Action on a fresh track page or station page | Expected with the content script |
| --- | --- |
| Source A visible, then half visible | Plain native seek both times. |
| Scroll source fully above viewport | A's ink is centered on the existing seek hitbox. Click the midpoint: position 49–51%; ArrowRight advances one fixture step and the elapsed time follows; duration stays fixed. Drag to three quarters. |
| Scroll back to the top, then down again | Plain native seek, same focus, then A again. |
| Change both track IDs to B without replacing or repainting the canvas | No A in the footer while waiting. IDs alone are insufficient. |
| Return to the top, repaint the same canvas with B, scroll down | B, never A. |
| Navigate with `pushState` to a station without a waveform, retaining the player | Plain seek. Midpoint, drag, keyboard and time still work for B's new duration. |

## Hook up the extension after DOM evidence is available

1. Replace **host markup only** with the two sanitized, same-track excerpts (source + owner; sticky player + native seek/time). Preserve the host transitions above. The current `#seek`, `data-track`, fixed geometry, radio path and range step are test assumptions, not SoundCloud selectors, timing or provenance. Adapt test locators and input readback to the observed host, not production code to these IDs. If reliable ownership or clean readable pixels cannot be proved, expect native fallback on that page.
2. Run once without the extension, then in a fresh tab with the real `soundcloud.js` in Chromium's isolated content-script world. Do not add a page bridge or production test API. Use `exercise(page, footer_canvas_art)` from `tests/seek_scenarios.py` in the second run. Omitting the oracle runs the baseline only. For a non-canvas renderer, replace only the test oracle with a rendered-pixel/screenshot check, not an owner attribute. Check the restored native bar against its undecorated appearance at the same position.
3. The offline tab must still record only its single locally fulfilled document navigation. Do not whitelist extra requests. For a red control, run the second scenario without a renderer: the first fully offscreen scroll must fail (`expected 'A', saw None`).
