"""MV3 worker wake before the native relay has replayed the app snapshot."""
from test_webext_soundcloud_extension import extension  # noqa: F401


def test_playing_desktop_keeps_priority_while_reconnecting(extension):  # noqa: F811
    browser, worker = extension
    outcome = browser.evaluate(worker, """(async () => {
        await api.storage.session.set({djdPlayer: {playing:true}});
        const state = {playing:true, target:"fixture"};
        players = async () => [{tab:{id:42}, state}];
        let calls = 0;
        inspectPlayer = async () => { calls++; return true; };
        const toggle = {action:"toggle", target:state.target};
        const read = await browserPlaying();
        const command = await browserPlaying(toggle);
        onMessage({event:"app-offline"});
        const offline = await browserPlaying(toggle);
        return {read, command, offline, calls};
    })()""")
    assert outcome == {"read": None, "command": None, "offline": True, "calls": 1}
