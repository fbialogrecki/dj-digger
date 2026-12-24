import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts

// The inside of the panel a SoundCloud profile opens from the browser: its playlists and, apart, its likes to tick.
ColumnLayout {
    id: content
    // Main.qml's colours and sizes, and the bridge's snapshot of the profile.
    property var theme
    property var profile: ({})
    readonly property var playlists: profile.playlists ?? []
    readonly property bool loading: profile.loading === true
    // Playlist id -> ticked. Replaced on every change, so bindings follow.
    property var ticks: ({})
    property bool likes: false
    readonly property int ticked: playlists.filter(p => ticks[p.id]).length
    readonly property bool chosen: ticked > 0 || likes
    signal submit()
    spacing: 8

    // Every playlist starts ticked and the likes do not; a panel shown again after a refusal keeps the ticks it had.
    onPlaylistsChanged: {
        let kept = profile.ticked, next = {}
        for (let p of playlists) next[p.id] = !kept || kept.indexOf(String(p.id)) >= 0
        ticks = next; likes = profile.likesTicked === true
    }
    function answer() { return {ids: playlists.filter(p => ticks[p.id]).map(p => String(p.id)), likes: likes} }
    function toggle(index) {
        if (index >= 0 && index < playlists.length) ticks = Object.assign({}, ticks, {[playlists[index].id]: !ticks[playlists[index].id]})
    }
    function tickAll(on) { ticks = Object.fromEntries(playlists.map(p => [p.id, on])) }

    // A tick, a name and a count on one line; the list's rows leave the keyboard to the list.
    component TickRow: CheckBox {
        id: row
        property string count
        property bool locked: false
        implicitHeight: 36; padding: 4; leftPadding: 8; rightPadding: 8; spacing: 10
        Accessible.name: text + (locked ? ", " + qsTr("Private") : "") + (count ? ", " + count : "")
        indicator: Rectangle {
            x: row.leftPadding; y: (row.height - height) / 2
            implicitWidth: 18; implicitHeight: 18; radius: 4
            readonly property bool on: row.checkState !== Qt.Unchecked
            color: on ? content.theme.accent : "transparent"
            border.width: on ? 0 : 1; border.color: content.theme.border
            ColorImage {
                anchors.centerIn: parent; width: 14; height: 14; sourceSize: Qt.size(14, 14)
                source: "icons/check.svg"; visible: row.checkState === Qt.Checked; color: content.theme.onColor(content.theme.accent)
            }
            Rectangle {
                anchors.centerIn: parent; width: 10; height: 2; radius: 1
                visible: row.checkState === Qt.PartiallyChecked; color: content.theme.onColor(content.theme.accent)
            }
        }
        background: Rectangle {
            radius: 6; color: row.hovered ? content.theme.hoverSurface : "transparent"
            border.width: row.visualFocus ? 2 : 0; border.color: content.theme.accent
        }
        contentItem: RowLayout {
            spacing: 8
            Label {
                Layout.leftMargin: row.indicator.width + row.spacing; Layout.fillWidth: true
                text: row.text; textFormat: Text.PlainText; elide: Text.ElideRight; font: row.font; color: content.theme.fg
            }
            Label { visible: row.locked; text: qsTr("Private"); font.pixelSize: content.theme.fontCaption; color: content.theme.muted }
            Label { text: row.count; font.pixelSize: content.theme.fontCaption; color: content.theme.muted }
        }
    }

    Label {
        objectName: "profileError"
        Layout.fillWidth: true; visible: text.length > 0; text: content.profile.error ?? ""
        textFormat: Text.PlainText; wrapMode: Text.Wrap; color: content.theme.danger
        Accessible.role: Accessible.AlertMessage
    }
    RowLayout {
        visible: content.loading; spacing: 10
        Layout.fillWidth: true; Layout.minimumHeight: 120; Layout.alignment: Qt.AlignHCenter
        Item { Layout.fillWidth: true }
        BusyIndicator { running: content.loading; implicitWidth: 24; implicitHeight: 24 }
        Label { text: qsTr("Reading the profile…"); color: content.theme.muted }
        Item { Layout.fillWidth: true }
    }
    TickRow {
        objectName: "profileAll"
        visible: content.playlists.length > 0; Layout.fillWidth: true
        text: qsTr("All playlists"); font.bold: true
        count: qsTr("%1 of %2").arg(content.ticked).arg(content.playlists.length)
        checkState: content.ticked === 0 ? Qt.Unchecked : content.ticked === content.playlists.length ? Qt.Checked : Qt.PartiallyChecked
        checkable: false
        onClicked: content.tickAll(content.ticked < content.playlists.length)
    }
    ListView {
        id: list
        objectName: "profileList"
        visible: count > 0
        Layout.fillWidth: true; Layout.fillHeight: true; Layout.preferredHeight: contentHeight; Layout.minimumHeight: 72
        model: content.playlists
        clip: true; activeFocusOnTab: true; boundsBehavior: Flickable.StopAtBounds; reuseItems: true
        highlightMoveDuration: 0; highlightResizeDuration: 0
        ScrollBar.vertical: ScrollBar { id: bar; policy: list.contentHeight > list.height + 1 ? ScrollBar.AlwaysOn : ScrollBar.AsNeeded }
        Accessible.role: Accessible.List; Accessible.name: qsTr("Playlists")
        // Space ticks here, before the window's Space shortcut for playback.
        Keys.onShortcutOverride: event => event.accepted = event.key === Qt.Key_Space
        Keys.onSpacePressed: event => { if (!event.isAutoRepeat) content.toggle(currentIndex) }
        Keys.onReturnPressed: content.submit()
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Home) currentIndex = 0
            else if (event.key === Qt.Key_End) currentIndex = count - 1
            else return
            event.accepted = true
        }
        delegate: TickRow {
            required property var modelData
            required property int index
            objectName: "profile-" + modelData.id
            width: list.width - (bar.visible ? bar.width : 0)
            focusPolicy: Qt.NoFocus; checkable: false
            checked: content.ticks[modelData.id] === true
            text: modelData.title; count: modelData.count; locked: modelData.private === true
            onClicked: { list.currentIndex = index; content.toggle(index) }
            Rectangle {
                anchors.fill: parent; radius: 6; color: "transparent"; border.width: 2; border.color: content.theme.accent
                visible: list.activeFocus && parent.ListView.isCurrentItem
            }
        }
    }
    Label {
        visible: !content.loading && !content.playlists.length && !content.profile.error
        Layout.fillWidth: true; text: qsTr("This profile has no playlists to show."); color: content.theme.muted; wrapMode: Text.Wrap
    }
    Rectangle { visible: likesRow.visible; Layout.fillWidth: true; implicitHeight: 1; color: content.theme.elevatedBorder }
    TickRow {
        id: likesRow
        objectName: "profileLikes"
        visible: !content.loading && (content.profile.likes ?? 0) > 0; Layout.fillWidth: true
        text: qsTr("Liked tracks"); count: content.profile.likes ?? 0
        checkable: false; checked: content.likes
        onClicked: content.likes = !content.likes
    }
}
