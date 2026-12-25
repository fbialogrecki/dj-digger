# Beatport page states (synthetic)

Hand-written pages that reproduce only the structure the Beatport cart relies on,
as recorded live on 2026-10-07 (release rows, a track page with its own add
control apart from the recommendations, the logged-in cart with one real row and
recommendation rows). Titles, artists, ids and the cart id are invented: real
pages carry session tokens and account data and are never copied here. The
logged-out `/cart` redirect to `/?next=/cart` is modelled by the fake page in
`tests/test_beatport_cart.py`.

`redesign/` holds the same invented track and release on the pages Beatport served
on 2026-12-25: rows without `data-testid` or a release link, marked by
`data-overlayfor="track-<id>"`, and page data with `track_id`, `track_length_ms`,
ISRC and artist types. The signed-in cart page has not been seen in that design.
