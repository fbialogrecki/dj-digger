"""Read-only contract checks for the Hypeddit pages reported by the user.

Run explicitly with ``uv run pytest -m hypeddit_live tests/test_hypeddit_live.py``.
This module only performs GET requests and parses HTML; it never calls a gate
resolver, submits a profile, performs OAuth, or requests a download.
"""

from urllib.parse import urlparse

import pytest
import requests

from dj_digger import http
from dj_digger.gates import providers as gates

KNOWN_GATE = "https://hypeddit.com/sinexvsylum/starryeyed"
SHOP_HUB = "https://hypeddit.com/duxnbass/epitome"
NESTED_GATE_HUB = "https://hypeddit.com/link/ky9i8z"
PUBLIC_FIXTURES = (
    "https://hypeddit.com/track/xngfus",
    "https://hypeddit.com/track/zrw7vu",
    "https://hypeddit.com/burnarecords/wilfredosempadance4me",
    "https://hypeddit.com/analyst/mrdutty-1",
    "https://hypeddit.com/poskuk/zhufadedposkbootleg",
    "https://hypeddit.com/l87679",
    "https://hypeddit.com/stave/adeleskyfallstaveedit",
    "https://hypeddit.com/crucast/spicesomilikeitburtcopebootleg",
    "https://hypeddit.com/deepnotion/dimensionwhipslapdeepnotion2023bootleg",
    "https://hypeddit.com/dondarkoe/simonsays",
    "https://hypeddit.com/crucast/burtcopeouttamyhead",
    "https://hypeddit.com/dnblab/vektralanotherwayfreedownload",
    "https://hypeddit.com/repair/monolith",
    "https://hypeddit.com/t95dreadmc/hushhushftpolabryson",
    "https://hypeddit.com/corruptedmindsofia/gluevip",
    "https://hypeddit.com/bennie/chasestatussubfocusflashinglightsbennierefix",
    "https://hypeddit.com/crucast/burtcopehotsteppa",
    "https://hypeddit.com/yana069",
    "https://hypeddit.com/documentone/coordinatespt2",
    "https://hypeddit.com/circadiansotamilafalls/mesmer",
    "https://hypeddit.com/corruptedmind/dreamscircuits",
    "https://hypeddit.com/dnblab/adammimmadfreedownload",
    "https://hypeddit.com/burnarecords/tweedhandlethis",
    "https://hypeddit.com/corruptedmind/makeba",
    "https://hypeddit.com/tkmozey/breakmyheart",
    "https://hypeddit.com/dnblab/summertimesadnessjasebootleg",
    "https://hypeddit.com/missyelliot/workitpengoflipfreedownload",
    "https://hypeddit.com/partumaudio/fergielondonbridgechestabootlegfreedl",
    "https://hypeddit.com/fezthekid/fezthekidcucumberjunglefreedownload",
    "https://hypeddit.com/yanasos",
    "https://hypeddit.com/crucast/ac13doiwannaknow",
    "https://hypeddit.com/96k5yr",
    "https://hypeddit.com/jimmyb/limpbizkitbreakstuffjimmybbootleg",
    "https://hypeddit.com/hookedsoundsxscalez/hedexfteksmanmhitrscalezbootlegfreedownload",
    "https://hypeddit.com/freaksgeeks/function",
    "https://hypeddit.com/millbrook-blooom-madishu/ready-to-lose",
    "https://hypeddit.com/bennie/gnarlsbarkleycrazybennieremixfreedownload",
    "https://hypeddit.com/xou004",
    "https://hypeddit.com/bennie/tellemboy",
    "https://hypeddit.com/flxa201a",
    "https://hypeddit.com/stormzy/vossibopjervisbootleg",
    "https://hypeddit.com/jameshiraeth/bbyxlikethatbootleg",
    "https://hypeddit.com/slinkeednb/slinkeebustout",
    "https://hypeddit.com/kadilak/liftmeup",
    "https://hypeddit.com/flxa208",
    "https://hypeddit.com/dubshotta/ablazewahdemahdo",
    "https://hypeddit.com/brigsy/examplechangedthewayyoukissmebrigsybootleg",
    "https://hypeddit.com/rokiau/idacorrfeddelegrandletmethinkaboutitrkibootleg",
    "https://hypeddit.com/primate/riversideprimatebootleg",
    "https://hypeddit.com/crucast/eliminateweeblewobblevipcircadiansvipofthevip",
    "https://hypeddit.com/povaudio/travisscottbutterflyeffectdaymubootleg",
    "https://hypeddit.com/nextgenaudio/falentin-time",
    "https://hypeddit.com/senditt/inmyheadvipfreedownload",
    "https://hypeddit.com/sublmnl/dance-1",
    "https://hypeddit.com/jamezy/jamezyfendinotfilafreedownload",
    "https://hypeddit.com/sustance/vapourep",
    "https://hypeddit.com/jbookey/whitenoisedub",
)

assert len({*PUBLIC_FIXTURES, KNOWN_GATE, SHOP_HUB, NESTED_GATE_HUB}) == len(PUBLIC_FIXTURES) + 3 == 60

pytestmark = pytest.mark.hypeddit_live


@pytest.fixture(scope="module")
def hypeddit_session():
    session = requests.Session()
    session.headers.update(http.REQUEST_HEADERS)
    yield session
    session.close()


def _live_inspection(url, session, *, skip_unavailable=False):
    response = session.get(url, timeout=(10, 20))
    if skip_unavailable and response.status_code in {404, 410, 451}:
        pytest.skip(f"Public fixture unavailable: HTTP {response.status_code}")

    assert response.status_code == 200
    assert (urlparse(response.url).hostname or "").lower() in {
        "hypeddit.com",
        "www.hypeddit.com",
    }
    inspection = gates.inspect_hypeddit_html(response.url, response.text)
    assert inspection.kind in {"gate", "hub", "hybrid", "challenge"}
    if inspection.kind in {"gate", "hybrid"}:
        assert inspection.manifest is not None
        assert inspection.manifest.steps
        assert inspection.manifest.file_id
    return inspection


@pytest.mark.parametrize("url", PUBLIC_FIXTURES)
def test_public_hypeddit_contract_is_still_parseable(url, hypeddit_session):
    _live_inspection(url, hypeddit_session, skip_unavailable=True)


def test_known_gate_has_a_manifest(hypeddit_session):
    inspection = _live_inspection(KNOWN_GATE, hypeddit_session)
    assert inspection.kind in {"gate", "hybrid"}


def test_duxnbass_is_a_shop_hub_despite_the_global_captcha_asset(hypeddit_session):
    inspection = _live_inspection(SHOP_HUB, hypeddit_session)
    assert inspection.kind == "hub"
    assert {gates.store_for_url(url) for url, _label in inspection.shops} >= {
        "bandcamp",
        "beatport",
    }


def test_ky9i8z_keeps_its_nested_gate_and_purchase_stores(hypeddit_session):
    inspection = _live_inspection(NESTED_GATE_HUB, hypeddit_session)
    assert inspection.kind == "hub"
    assert inspection.nested_gates
    assert {gates.store_for_url(url) for url, _label in inspection.shops} >= {
        "bandcamp",
        "beatport",
    }
