import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts

// The one report of a "Download / add to cart" run (§3.5): a foldable section per outcome, then the steps
// still open. Main.qml gives it the window's look (`theme`) and its buttons, and does what `picked` names.
ColumnLayout {
    id: view
    required property var theme
    required property var report
    // One button of `modelData` ({name, label, key}); it calls pick().
    required property Component button
    signal picked(string name, string key)
    function pick(step) { picked(step.name, step.key) }
    readonly property var sections: report.sections || []
    // Skipped and unconfirmed tracks start folded; a new run folds them again.
    property var folded: ["skipped", "unconfirmed"]
    readonly property string ident: report.id || ""
    onIdentChanged: folded = ["skipped", "unconfirmed"]
    function fold(name) {
        let y = list.contentY
        folded = folded.includes(name) ? folded.filter(n => n !== name) : folded.concat([name])
        list.forceLayout()
        list.contentY = Math.max(0, Math.min(y, list.contentHeight - list.height))
    }
    readonly property var lines: {
        let found = []
        for (let section of sections) {
            found.push({ header: true, name: section.name, label: section.label, count: section.rows.length })
            if (!folded.includes(section.name)) for (let row of section.rows) found.push(row)
        }
        return found
    }
    spacing: 8
    Repeater {
        model: view.report.notes || []
        Label {
            required property string modelData
            objectName: "acquireNote"
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: modelData; color: view.theme.muted
        }
    }
    ListView {
        id: list; objectName: "acquireList"
        Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 120
        implicitHeight: contentHeight
        clip: true; model: view.lines; boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
        Accessible.role: Accessible.List
        delegate: Loader {
            id: line
            required property var modelData
            width: ListView.view.width - 14
            sourceComponent: modelData.header ? headerLine : trackLine
            Component {
                id: headerLine
                AbstractButton {
                    id: header
                    objectName: "acquireSection-" + line.modelData.name
                    readonly property bool open: !view.folded.includes(line.modelData.name)
                    text: line.modelData.label + " (" + line.modelData.count + ")"
                    implicitHeight: 36; hoverEnabled: true
                    onClicked: view.fold(line.modelData.name)
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()
                    Accessible.role: Accessible.Button; Accessible.name: text
                    Accessible.checkable: true; Accessible.checked: open
                    background: Rectangle {
                        radius: 4; color: header.hovered ? view.theme.hoverSurface : "transparent"
                        border.width: header.visualFocus ? 2 : 0; border.color: view.theme.accent
                    }
                    contentItem: RowLayout {
                        spacing: 8
                        ColorImage {
                            Layout.leftMargin: 6
                            width: 12; height: 12; sourceSize: Qt.size(12, 12); rotation: header.open ? 90 : 0
                            source: "icons/chevron.svg"; color: view.theme.muted
                        }
                        Label { Layout.fillWidth: true; text: header.text; textFormat: Text.PlainText; font.bold: true; color: view.theme.fg }
                    }
                }
            }
            Component {
                id: trackLine
                RowLayout {
                    spacing: 8
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.leftMargin: 26
                        Layout.topMargin: 5; Layout.bottomMargin: 5; spacing: 1
                        Label {
                            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                            text: line.modelData.label; color: view.theme.fg
                        }
                        Label {
                            objectName: "acquireReason"
                            visible: text !== ""; Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: line.modelData.reason; color: view.theme.muted; font.pixelSize: view.theme.fontCaption
                        }
                    }
                    Repeater { model: line.modelData.actions; delegate: view.button }
                }
            }
        }
    }
    Flow {
        objectName: "acquireActions"
        visible: (view.report.actions || []).length > 0
        Layout.fillWidth: true; Layout.topMargin: 4; spacing: 8
        Repeater { model: view.report.actions || []; delegate: view.button }
    }
}
