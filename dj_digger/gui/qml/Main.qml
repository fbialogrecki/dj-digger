import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import QtQuick.Dialogs
import QtQuick.Effects

ApplicationWindow {
    id: root
    width: 1200; height: 800
    minimumWidth: 760; minimumHeight: 520
    visible: true
    title: "dj-digger" + (desktop.view.title ? " — " + desktop.view.title : "")
    property string languageCode: systemLanguage
    property string themeChoice: "system"
    // High contrast is the dark theme with black surfaces, white text and brighter outlines.
    readonly property bool highContrast: themeChoice === "contrast"
    property bool dark: highContrast || themeChoice === "dark" || (themeChoice === "system" && Application.styleHints.colorScheme === Qt.Dark)
    // Club palette: near-black surfaces, electric blue and bordeaux accents, metallic silver text.
    property color bg: highContrast ? "#000000" : dark ? "#0b0b0e" : "#eceef1"
    property color panel: highContrast ? "#0d0d0f" : dark ? "#141418" : "#fafafb"
    property color fg: highContrast ? "#ffffff" : dark ? "#ececef" : "#111217"
    property color muted: highContrast ? "#e2e3e6" : dark ? "#a3a6ad" : "#50535c"
    property color alternate: dark ? "#1e1e24" : "#dfe2e7"
    property color hoverSurface: dark ? "#26262e" : "#d6dae1"
    property color pressedSurface: dark ? "#35353f" : "#c1c6cf"
    // Clearly dimmer than muted: disabled controls must not read as merely secondary.
    property color disabledFg: highContrast ? "#8b8e96" : dark ? "#5f626b" : "#9a9da5"
    // Selection and accent follow the colour pair (View → Colours). The selection is the pair's
    // first colour faded into the panel, so a whole list selected does not glare; the accent is
    // its neon on the dark theme and a darker shade on the light one, at least 5:1 against both
    // surfaces for every pair.
    property color selection: Qt.tint(panel, Qt.rgba(waveRestFoot.r, waveRestFoot.g, waveRestFoot.b, dark ? .4 : .3))
    property color selectionText: dark ? "#ffffff" : "#111217"
    // Selected tracks, playlists and folders fill with the accent; their text and icons read on it.
    property color rowSelection: accent
    property color rowSelectionText: onColor(rowSelection)
    property color accent: dark ? waveNeonFoot : Qt.darker(waveRestFoot, 1.45)
    property color accent2: dark ? "#c02a4e" : "#8c1a36"
    // Secondary text, the artist, holds 4.5:1 on every row surface in both themes, hover and playing tint included.
    property color silver: highContrast ? "#e2e3e6" : dark ? "#c9ccd3" : "#5a5e67"
    property color success: dark ? "#6fd08c" : "#1c7a3c"
    property color warning: dark ? "#e3b85c" : "#8a5a00"
    property color danger: dark ? "#ff7088" : "#a3122f"
    // Field outlines, checkbox frames and scroll handles: 3:1 against both surfaces.
    property color border: highContrast ? "#a0a3ab" : dark ? "#6a6d76" : "#7d818b"
    // Menus, popups and dialogs sit a step above the window: a lighter fill, a quiet outline and a shadow.
    property color elevated: highContrast ? "#0d0d0f" : dark ? "#1b1b21" : "#ffffff"
    property color elevatedBorder: highContrast ? border : dark ? "#2e2e36" : "#d0d3da"
    // Text on a filled colour: near-black or white, whichever reads better (WCAG crossover luminance .179).
    function onColor(fill) { return luminance(fill) > .179 ? "#0b0b0e" : "#ffffff" }
    // One type scale from the system font, so its size and DPI scaling apply everywhere; at the
    // 14 px desktop default these are the sizes the window was drawn with.
    readonly property int fontBody: Qt.application.font.pixelSize > 0 ? Qt.application.font.pixelSize : Math.round(Qt.application.font.pointSize * 4 / 3)
    readonly property int fontSmall: Math.round(fontBody * .8)
    readonly property int fontCaption: Math.round(fontBody * .86)
    readonly property int fontTitle: Math.round(fontBody * 1.2)
    // Icon buttons come in two sizes: 16 px in toolbars, lists and banners, 20 px in the transport.
    readonly property int iconSmall: 16
    readonly property int iconLarge: 20
    // Hover tooltips wait a moment, so passing the pointer over controls does not flash them.
    readonly property int tipDelay: 500
    // Tabular digits keep times, BPM and counts from jittering as they change.
    readonly property var tabular: ({ "tnum": 1 })
    property string keyNotation: "camelot"
    onKeyNotationChanged: desktop.model.setKeyNotation(keyNotation)
    property bool animations: true
    // Every transition checks this, so one switch turns motion off everywhere.
    readonly property bool motion: animations && !shuttingDown
    // Rows whose status just changed flash once; delegates created or reused in
    // this short window (after a sort or filter reset) still catch the flash.
    property var flashKeys: ({})
    readonly property int viewGeneration: desktop.view.generation
    function clearFlash() {
        flashTimer.stop()
        flashKeys = ({})
    }
    onViewGenerationChanged: clearFlash()
    onMotionChanged: if (!motion) clearFlash()
    Timer { id: flashTimer; interval: 700; onTriggered: root.flashKeys = ({}) }
    Connections {
        target: desktop.model
        function onStatusFlashed(keys) { if (root.motion) { root.flashKeys = keys; flashTimer.restart() } }
    }
    // Normal colours remain visible at rest; only kicks light them up.
    readonly property bool live: desktop.playing
    // The light follows the kick level the player computes ahead of the speaker,
    // sampled at the heard time: it jumps up with a kick at once and dies away like
    // a lamp, quickly at first and then more slowly (time constant 75 ms), under the
    // gate within 150 ms, so every kick shows in proportion, none is missed, and the
    // light goes out between kicks even at 174 BPM. Below 15 % nothing shows: even a
    // faint neon tint reads as light.
    readonly property real decay: 75
    readonly property real gate: .15
    // A frame reaches the eye two or three frames after it is computed (scene graph,
    // compositor, monitor), so the light samples the level that much ahead.
    readonly property real displayLead: .04
    property real flash: 0
    readonly property real glow: Math.max(0, (flash - gate) / (1 - gate))
    // Levels are copied once per change; the frame loop reads these, not the Python property.
    property string kickKey: ""
    property real kickStart: 0
    property real kickStep: .01
    property var kickLevels: []
    Connections {
        target: desktop
        function onKicksChanged() {
            root.kickKey = desktop.kicks.key || ""
            root.kickStart = desktop.kicks.start || 0
            root.kickStep = desktop.kicks.step || .01
            root.kickLevels = desktop.kicks.levels || []
        }
    }
    readonly property bool pulsing: live && motion
    // The track time reaching the speaker at clockAt, from the player's own
    // measurement of what it has queued; -1 until the first snapshot.
    property real audioClock: -1
    property real clockAt: 0
    property real lastPosition: 0
    property string clockKey: ""
    // Seeks the backend has served; a change is a real jump, a position step alone may be lag.
    property int clockSeeks: 0
    property real lastTick: 0
    // Heard audio time, interpolated every frame while pulsing; -1 falls back to the snapshot position.
    property real playhead: -1
    onPulsingChanged: if (!pulsing) { flash = 0; audioClock = -1; playhead = -1 }
    Connections {
        target: desktop
        function onAudioChanged() {
            let audio = desktop.audio
            if (root.pulsing) root.syncClock(audio.heard === undefined ? audio.position : audio.heard, audio.at ? audio.at * 1000 : Date.now(), audio.position)
        }
    }
    FrameAnimation {
        running: root.pulsing && root.visibility !== Window.Minimized
        onTriggered: root.pulseTick(Date.now())
    }
    // ``heard`` was the speaker's track time at ``at`` (ms since the epoch).
    function syncClock(heard, at, position, now) {
        now = now === undefined ? Date.now() : now
        let begins = heard
        heard += (now - at) / 1000
        let predicted = audioClock + (now - clockAt) / 1000
        let key = desktop.audioKey, seeks = desktop.audio.seeks || 0
        // Another track or a seek the backend served starts over; small differences ease in,
        // and a late snapshot after an audio hiccup only re-anchors the clock.
        let jumped = key !== clockKey || seeks !== clockSeeks
        clockSeeks = seeks
        if (audioClock < 0 || jumped || Math.abs(heard - predicted) > .15) {
            audioClock = heard
            // A new track or a served seek starts the light's look-back where its audio begins.
            if (jumped) { flash = 0; lastSample = begins }
        } else {
            audioClock = predicted + .25 * (heard - predicted)
        }
        playhead = Math.max(0, Math.min(position, audioClock))
        clockKey = key
        lastPosition = position
        clockAt = now
    }
    // The kick level at a track time, between the 10 ms levels; 0 outside them.
    function kickLevel(time) {
        if (kickKey !== clockKey) return 0
        let x = (time - kickStart) / kickStep, i = Math.floor(x), levels = kickLevels
        if (i < 0 || i >= levels.length) return 0
        return i + 1 < levels.length ? levels[i] + (levels[i + 1] - levels[i]) * (x - i) : levels[i]
    }
    // The highest level a frame passed over since the last one, so a kick peaking between two
    // frames still shows at full strength. At most 50 ms back: after a stall or a seek the light
    // shows the sound now, not one already heard.
    property real lastSample: 0
    function kickPeak(from, to) {
        if (kickKey !== clockKey) return 0
        let peak = kickLevel(to), levels = kickLevels
        let last = Math.min(Math.floor((to - kickStart) / kickStep), levels.length - 1)
        for (let i = Math.max(0, Math.ceil((Math.max(from, to - .05) - kickStart) / kickStep)); i <= last; i++)
            peak = Math.max(peak, levels[i])
        return peak
    }
    function pulseTick(now) {
        if (!pulsing || audioClock < 0) return
        let heard = Math.min(lastPosition, audioClock + (now - clockAt) / 1000)
        playhead = Math.max(0, heard)
        let elapsed = Math.max(0, now - lastTick)
        lastTick = now
        let sample = heard + displayLead
        flash = Math.max(kickPeak(lastSample, sample), flash * Math.exp(-elapsed / decay))
        lastSample = sample
        if (flash < .005) flash = 0
    }
    // One shared sweep for every download fill, running only while something is busy.
    property real shimmerPhase: 0
    NumberAnimation on shimmerPhase {
        from: 0; to: 1; duration: 1400; loops: Animation.Infinite
        running: root.motion && desktop.busy && root.visibility !== Window.Minimized
    }
    // One right margin for the player, search, toolbar and table, so their edges line up.
    readonly property int edge: 8
    property real sidebarWidth: 220
    property real sidebarSplit: .5
    property bool sidebarVisible: true
    // Where F11 returns to: windowed or maximized.
    property int windowedVisibility: Window.Windowed
    // Last opened playlists and folders, newest first; playlists gone from the sidebar drop out.
    property var recent: []
    readonly property var recentEntries: recent.map(r => ({kind: r.kind, target: r.target,
        title: r.kind === "folder" ? r.target.split(/[\\/]/).filter(Boolean).pop() || r.target
                                   : (desktop.playlists.find(p => p.source === r.target) || {}).title}))
        .filter(r => r.title)
    readonly property string recentKey: folderView ? "folder\n" + desktop.folder.path : desktop.view.source ? "playlist\n" + desktop.view.source : ""
    onRecentKeyChanged: if (recentKey) {
        let [kind, target] = recentKey.split("\n")
        recent = [{kind: kind, target: target}].concat(recent.filter(r => r.kind !== kind || r.target !== target)).slice(0, 8)
    }
    // Sidebar sections folded away from their headers ("playlists", "folders"); saved in gui.json.
    property var sidebarCollapsed: []
    function sectionOpen(section) { return sidebarCollapsed.indexOf(section) < 0 }
    function toggleSection(section) { sidebarCollapsed = toggled(sidebarCollapsed, section) }
    // A copy of a list without the item, or with it added at the end; lists may be Qt sequences, so filter comes first.
    function toggled(list, item) {
        let rest = list.filter(x => x !== item)
        return rest.length < list.length ? rest : rest.concat([item])
    }
    // The sidebar filter, lower case; playlists and folders whose names hold it stay listed.
    readonly property string sidebarQuery: sidebarFilter.text.trim().toLowerCase()
    function sidebarMatch(name) { return !sidebarQuery || String(name).toLowerCase().indexOf(sidebarQuery) >= 0 }
    // Folder rows are rebuilt on every sidebar update (a device plugged in or out): unfolding and the
    // keyboard focus follow each row's key, not its delegate.
    property var expandedFolders: ({})
    property string folderFocusKey: ""
    // Focus a rebuilt row left behind falls back to the folders pane (or the window).
    function folderFocusDropped() { return !activeFocusItem || activeFocusItem === contentItem || activeFocusItem === foldersScroll }
    onActiveFocusItemChanged: if (!folderFocusDropped() && !String(activeFocusItem.objectName).startsWith("root-")) folderFocusKey = ""
    // Keyboard moves inside the sidebar keep the focused row in view.
    function revealInSidebar(item, flick) {
        let y = item.mapToItem(flick.contentItem, 0, 0).y
        if (y < flick.contentY) flick.contentY = y
        else if (y + item.height > flick.contentY + flick.height) flick.contentY = y + item.height - flick.height
    }
    // What selected tracks dragged from the table carry; only local playlists accept it.
    readonly property string trackDragKey: "application/x-dj-digger-tracks"
    // Files dragged out of this window come back over it: only a sidebar playlist takes them.
    function ownDrag(drag) { return drag.formats.indexOf(trackDragKey) >= 0 }
    property bool shuttingDown: false
    property real volume: desktop.volume
    // Where a newly started track begins: "" at its start, "30" at 30 %.
    property string previewStart: ""
    // The artwork on the record's label; off, the plain square picture fills the cover.
    property bool vinylArtwork: true
    // Hot cues per track key for this session: four track times, or null where none is set.
    // ponytail: kept in memory only; the library has no place for them yet.
    property var cues: ({})
    readonly property var trackCues: cues[desktop.audioKey] || [null, null, null, null]
    property var pendingQuestions: []
    property var messages: []
    property string errorMessage: ""
    // Space and the Play button only pause or resume the loaded track; Enter starts the selected one.
    readonly property bool pauseTarget: desktop.playing
    // Format (10) and Comment (11) came later: appended, so saved widths, order and hidden columns keep their meaning.
    readonly property var allColumns: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    // Statuses, numbers and times are never cut short, whatever width was saved or dragged.
    readonly property var minimumColumnWidths: [104, 0, 0, 0, 56, 56, 58, 0, 70, 0, 0, 0, 40]
    property var measuredWidths: []
    property var hiddenColumns: [10, 11]
    // Logical column per visual position; TableView keeps delegates and widths logical.
    property var columnOrder: allColumns.slice()
    readonly property int titleColumn: 2
    readonly property int titleFitLimit: 240
    property bool compactRows: false
    readonly property int rowHeight: compactRows ? 24 : 28
    function applyColumnOrder(order) {
        for (let visual = 0; visual < order.length; visual++) {
            let current = columnOrder.indexOf(order[visual])
            if (current !== visual) table.moveColumn(current, visual)
        }
    }
    function resetColumnOrder() {
        table.clearColumnReordering()
        columnOrder = allColumns.slice()
    }
    function resetLayout() {
        resetColumnWidths(); resetColumnOrder()
        sidebarWidth = 220; sidebar.SplitView.preferredWidth = sidebarWidth
        sidebarSplit = .5
    }
    // BPM, key, format and comment come from local files; genre, year and label from SoundCloud or a file's tags.
    function columnAvailable(column) { return column === 12 || (column !== 4 && column !== 5 && column < 10) || !!desktop.view.local }
    // The outermost visible columns, in on-screen order, close the keyboard row's outline.
    readonly property int firstVisibleColumn: columnOrder.find(c => columnVisible(c)) ?? 0
    readonly property int lastVisibleColumn: columnOrder.slice().reverse().find(c => columnVisible(c)) ?? 0
    function columnVisible(column) { return columnAvailable(column) && hiddenColumns.indexOf(column) < 0 }
    // Text widths measured for the table's current rows, one table per FontMetrics below, so a filter, a sort or another
    // language measures only texts it has not seen. Every change to the rows drops them in the same call (onRowsChanged
    // below), so they never hold a title the rows no longer carry, from a YouTube session or any other, and they hold
    // no more than the rows' texts and the headers. A font or the screen's scale starts afresh too.
    // Objects without a prototype, so a title like "constructor" finds nothing inherited (a Map here searches entry by entry).
    property var textWidths: null
    function knownWidths() {
        if (!textWidths || textWidths.scale !== Screen.devicePixelRatio)
            textWidths = { scale: Screen.devicePixelRatio, fit: Object.create(null), cell: Object.create(null), badge: Object.create(null), chip: Object.create(null) }
        return textWidths
    }
    function textWidth(known, kind, metrics, text) {
        let width = known[kind][text]
        if (width === undefined) known[kind][text] = width = metrics.advanceWidth(text)
        return width
    }
    // Verify digit widths and pair spacing in the current font before measuring just the largest position.
    function tabularDigits() {
        let digits = "0123456789", width = cellMetrics.advanceWidth("0")
        for (let a of digits) {
            if (cellMetrics.advanceWidth(a) !== width) return false
            for (let b of digits) if (cellMetrics.advanceWidth(a + b) !== 2 * width) return false
        }
        return true
    }
    // Width of the widest visible value (or the header) in a column, in cell pixels.
    function contentWidth(column, automatic) {
        // Header and cell text sit 7 px from both edges, past the 25 px icon slot in Status and the title.
        let inset = column === 0 || column === titleColumn ? 32 : 14
        let known = knownWidths()
        let width = Math.max(40, textWidth(known, "fit", fitMetrics, desktop.model.headerName(column) + " ▲") + inset)
        if (column === 12 && automatic && known.tabular === undefined) known.tabular = tabularDigits()
        let texts = column === 12 && automatic && known.tabular
                  ? [desktop.model.longestPosition()] : desktop.model.columnTexts(column)
        for (let text of texts) {
            let needed
            if (column === 9) {
                let badges = text ? text.split(", ") : []
                needed = 14 + Math.max(0, badges.length - 1) * 4
                for (let badge of badges) needed += textWidth(known, "badge", badgeMetrics, badge) + 30
            } else if (column === 4 || column === 5) {
                needed = textWidth(known, "chip", chipMetrics, text) + 26
            } else {
                needed = textWidth(known, "cell", cellMetrics, text) + (column === titleColumn ? 52 : inset)
            }
            width = Math.max(width, needed)
            // Wider titles only affect an explicit fit. The automatic column fills the remaining space.
            if (automatic && column === titleColumn && width >= titleFitLimit) return titleFitLimit
        }
        return Math.ceil(width)
    }
    function measureColumns(missing) {
        measuredWidths = allColumns.map(c => {
            if (!columnVisible(c) || table.explicitColumnWidth(columnOrder.indexOf(c)) >= 0) return 0
            return missing && measuredWidths[c] ? measuredWidths[c] : contentWidth(c, true)
        })
        table.forceLayout()
    }
    function measureStatus() {
        if (!columnVisible(0) || table.explicitColumnWidth(columnOrder.indexOf(0)) >= 0) return
        let width = contentWidth(0, true)
        if (measuredWidths[0] !== width) {
            measuredWidths[0] = width
            table.forceLayout()
        }
    }
    onHiddenColumnsChanged: measureColumns(true)
    function fitColumns(columns) {
        for (let column of columns)
            if (columnVisible(column)) table.setColumnWidth(columnOrder.indexOf(column), contentWidth(column))
        table.forceLayout()
    }
    function fitColumn(column) { fitColumns([column]) }
    function fitAllColumns() { fitColumns(allColumns) }
    function resetColumnWidths() {
        table.clearColumnWidths()
        measureColumns()
    }
    function toggleColumn(column) {
        if (column === titleColumn) return
        hiddenColumns = toggled(hiddenColumns, column)
        table.forceLayout()
    }
    function canSendToPlaylist(p) {
        return !desktop.busy && !p.pending && !p.source.startsWith("sc-snapshot:")
    }
    readonly property bool hasSelection: desktop.model.counts.selected > 0
    readonly property bool hasRows: desktop.model.counts.visible > 0
    readonly property bool loaded: !!desktop.audio.title
    readonly property bool snapshotView: String(desktop.view.source || "").startsWith("sc-snapshot:")
    readonly property bool remoteView: !!desktop.view.source && !desktop.view.local && !desktop.view.localPlaylist && !snapshotView
    readonly property bool removableView: remoteView || !!desktop.view.localPlaylist
    readonly property bool selectionLocal: desktop.view.mixedPlaylist ? hasSelection && desktop.model.selectionKinds.files === desktop.model.counts.selected : !!desktop.view.local
    readonly property bool selectionRemote: desktop.view.mixedPlaylist ? hasSelection && desktop.model.selectionKinds.files === 0 : !desktop.view.local
    readonly property bool mixedSelection: !!desktop.view.mixedPlaylist && hasSelection && !selectionLocal && !selectionRemote
    // YouTube API videos keep their titles and links inside the app: no opening of saved links, downloads, carts,
    // searches by name or exports for them (§10.5); Open in YouTube takes the single video to its page instead.
    readonly property bool selectionApi: hasSelection && desktop.model.selectionKinds.api > 0
    readonly property bool selectionShareable: selectionRemote && !selectionApi
    readonly property bool viewShareable: !desktop.view.local && !desktop.view.youtubeApi && desktop.model.selectionKinds.visibleApi === 0
    readonly property var providerNames: ({ spotify: "Spotify", tidal: "TIDAL", youtube: "YouTube", youtube_music: "YouTube Music" })
    // Playlist tracks with a linked or found file act on it like local files do: analysis, audio export, reveal.
    readonly property bool selectionWithFiles: selectionLocal || hasSelection && desktop.model.selectionKinds.withFile === desktop.model.selectionKinds.tracks
    readonly property bool selectionAnalyzable: selectionLocal || hasSelection && desktop.model.selectionKinds.analyzable === desktop.model.selectionKinds.tracks
    // Owning and linking files belong to playlist tracks; a folder's files are their own file.
    readonly property bool selectionSources: hasSelection && !desktop.view.local && desktop.model.selectionKinds.sources > 0
    readonly property bool folderView: !!desktop.folder.path && desktop.view.title === desktop.folder.path
    readonly property bool dialogOpen: dialog.visible || helpDialog.visible || messageLog.visible || profileDialog.visible
    color: bg
    palette.window: bg
    palette.windowText: fg
    palette.base: panel
    palette.text: fg
    palette.button: panel
    palette.buttonText: fg
    palette.highlight: selection
    palette.highlightedText: selectionText
    // Basic controls use these roles for alternate rows, placeholders, arrows,
    // popup states and tooltips. Never inherit the host's opposite-theme colors.
    palette.alternateBase: alternate
    palette.placeholderText: muted
    palette.light: hoverSurface
    palette.midlight: hoverSurface
    palette.mid: border
    // Basic draws primary buttons, progress fills, spinners and combo arrows in this role.
    palette.dark: accent
    palette.brightText: selectionText
    palette.shadow: "#000000"
    palette.toolTipBase: panel
    palette.toolTipText: fg
    palette.accent: accent
    palette.link: accent
    palette.linkVisited: accent
    palette.disabled.text: disabledFg
    palette.disabled.windowText: disabledFg
    palette.disabled.buttonText: disabledFg
    palette.disabled.placeholderText: disabledFg

    // m:ss, or h:mm:ss from an hour: a two-hour mix reads 2:20:08, not 140:08.
    function clock(seconds) {
        let s = Math.max(0, Math.floor(seconds || 0)), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60)
        let two = n => (n < 10 ? "0" : "") + n
        return (h ? h + ":" + two(m) : m) + ":" + two(s % 60)
    }
    // Store search words (§3.8): the offer, the outcome of a search, and each result's state.
    function storeOfferText(count) {
        return qsTr("Look up %n tracks without a store link on Beatport and Bandcamp? The search runs in your browser and adds nothing to a cart.", "", count)
    }
    function storeReportText(report) {
        let found = (report.certain || 0) + (report.manual || 0), missing = (report.none || 0) + (report.rejected || 0)
        let unchecked = (report.blocked || 0) + (report.unverified || 0)
        let counts = qsTr("Found: %1. To choose: %2. Not found: %3. Not checked: %4.").arg(found).arg(report.choose || 0).arg(missing).arg(unchecked)
        if (report.code === "missing") return qsTr("Connect the dj-digger browser extension to look tracks up in the stores, then Resume.") + (found + missing + (report.choose || 0) ? " " + counts : "")
        if (report.code === "cancelled") return qsTr("Store search stopped. Resume looks up the rest.") + " " + counts
        return qsTr("Store search finished.") + " " + counts + (report.blocked ? " " + qsTr("A store stopped answering, so its remaining tracks were not checked. Find in still opens its search.") : "")
    }
    function storeLine(artist, title) { return [artist, title].filter(Boolean).join(" – ") }
    function storeStatusText(status) {
        return ({ certain: qsTr("Matched"), manual: qsTr("Your choice"), choose: qsTr("Choose the right track"), none: qsTr("Not found"),
                  rejected: qsTr("None of these"), blocked: qsTr("Stopped by the store"), unverified: qsTr("Not checked") })[status] || ""
    }
    function storeStatusHint(entry) {
        if (entry.pending) return qsTr("Saving…")
        if (entry.decided === "manual") return qsTr("Saved. It now counts as a %1 link.").arg(entry.storeName)
        if (entry.decided === "rejected") return qsTr("Saved: none of these. Remembered for 30 days. Search again looks now.")
        if (entry.decided === "forgotten") return qsTr("Forgotten. The track shows its own links again.")
        return ({
            certain: qsTr("Exactly one track with the same artist, title, version and length. It counts as a %1 link.").arg(entry.storeName),
            manual: qsTr("You picked this track. It comes before automatic results and the artist's links."),
            choose: qsTr("Several tracks fit, or too little is known to be sure. Pick the right one, or None of these."),
            none: qsTr("The store answered without a matching track. Remembered for 30 days. Search again looks now."),
            rejected: qsTr("You said none of these. Remembered for 30 days. Search again looks now."),
            blocked: qsTr("The store asked for a sign-in or a CAPTCHA, or limited searches, so it was not searched further. Nothing was saved. Look it up yourself with Find in."),
            unverified: qsTr("The page did not load completely, so nothing is known yet. Nothing was saved. Search again or look it up yourself.")
        })[entry.status] || ""
    }
    // Every store badge looks the same; only a download gate, which asks something of you, stands out.
    function storeColor(name) { return name === "gate" || name === "↓gate" ? warning : fg }
    // Provider marks in the colours their brand rules allow for a single-colour mark: white on dark, near-black on light.
    function brandMono(onSelection, provider) {
        let darkGround = onSelection ? luminance(rowSelection) <= .179 : dark
        return darkGround ? "#ffffff" : provider.startsWith("youtube") ? "#212121" : "#000000"
    }
    // The sidebar's words for an imported playlist: its service, and whether it is a file or a YouTube link.
    function providerKind(item) {
        let name = providerNames[item.provider] || ""
        return item.youtubeApi ? qsTr("%1 playlist, titles from YouTube while connected").arg(name)
             : item.csv ? qsTr("%1 playlist from a CSV file").arg(name) : qsTr("%1 playlist").arg(name)
    }
    // Each store wears its own logo on its own colour, so it reads at a glance; Juno has a letter.
    readonly property var storeBrands: ({
        soundcloud: { fill: "#ff5500", ink: "#ffffff" }, bandcamp: { fill: "#408294", ink: "#ffffff" },
        beatport: { fill: "#01ff95", ink: "#0b0b0e" }, traxsource: { fill: "#40a0ff", ink: "#ffffff" },
        apple: { fill: "#fa243c", ink: "#ffffff" }, junodownload: { fill: "#2f2f37", ink: "#ffffff", letter: "J" }
    })
    // Links that are not one store get a plain icon in the muted colour (a gate in the warning colour).
    function storeIcon(category) {
        return category === "gate" ? "icons/download.svg" : category === "streaming" ? "icons/play.svg" : category === "no-link" ? "" : "icons/link.svg"
    }
    component StoreMark: Rectangle {
        id: storeMark
        property string category
        readonly property var brand: root.storeBrands[category]
        implicitWidth: 16; implicitHeight: 16; radius: 4
        color: brand ? brand.fill : "transparent"
        ColorImage {
            anchors.centerIn: parent
            width: storeMark.brand ? 11 : 14; height: width; sourceSize: Qt.size(width, height)
            visible: source != ""
            source: !storeMark.brand ? root.storeIcon(storeMark.category) : storeMark.brand.letter ? "" : "icons/store-" + storeMark.category + ".svg"
            color: storeMark.brand ? storeMark.brand.ink : storeMark.category === "gate" ? root.warning : root.muted
        }
        Label {
            anchors.centerIn: parent; visible: !!storeMark.brand && !!storeMark.brand.letter
            text: storeMark.brand && storeMark.brand.letter ? storeMark.brand.letter : ""
            font.pixelSize: 10; font.bold: true; color: storeMark.brand ? storeMark.brand.ink : root.fg
        }
    }
    // Keys go around the Camelot wheel in twelve hues a step of 30° apart in OKLCH, so no two
    // neighbours look alike (HSL bunched four keys into green); B (major) is a lighter shade than A.
    readonly property var keyHues: ["#00bca2", "#00b6d1", "#26a9f1", "#7a97fb", "#ad87ed", "#d179ca",
                                    "#e7729b", "#ed7665", "#e18528", "#c39900", "#93ab2c", "#4cb86a"]
    function keyTint(code, alpha) {
        if (!code) return Qt.rgba(0, 0, 0, 0)
        let hue = Qt.color(keyHues[((parseInt(code) || 1) - 1) % 12])
        if (code.endsWith("B")) hue = Qt.lighter(hue, 1.2)
        return Qt.rgba(hue.r, hue.g, hue.b, alpha)
    }
    // Mixable with the playing track: same key, a step around the wheel, or its relative major/minor.
    function harmonic(a, b) {
        if (!a || !b) return false
        let na = parseInt(a), nb = parseInt(b)
        if (a.slice(-1) !== b.slice(-1)) return na === nb
        let d = Math.abs(na - nb)
        return d <= 1 || d === 11
    }
    function tempoMatch(bpm, other) { return bpm > 0 && other > 0 && Math.abs(bpm - other) <= other * .03 }
    function statusColor(status) {
        // New and played stay quiet; decided tracks take a fixed colour whatever the pair, at least 4.5:1 on every row surface.
        return status === "got" ? (dark ? "#6fd08c" : "#176634") : status === "skip" ? (dark ? "#ffa04d" : "#984207") : status === "opened" ? (dark ? "#5db2ff" : "#1d4ed8")
             : status === "played" || status === "new" ? muted : fg
    }
    function note(text, level) {
        messages = [(new Date()).toLocaleTimeString(Qt.locale(), Locale.ShortFormat) + (level === "error" ? " ! " : "   ") + text].concat(messages).slice(0, 50)
    }
    // Pause or resume the loaded track; with nothing loaded (at startup, after Stop) start the selected one.
    function playPause() {
        if (loaded) desktop.transport("toggle", 0)
        else if (hasSelection) desktop.action("play")
    }
    function nudge(seconds) { if (loaded) desktop.transport("nudge", seconds) }
    function seekTo(seconds) {
        // The key, not ``loaded``: a new track's handlers run before the bindings on its snapshot.
        if (!desktop.audioKey) return
        let duration = desktop.audio.duration || 0
        waveform.pending = duration > 0 ? Math.max(0, Math.min(1, seconds / duration)) : -1; pendingTimer.restart()
        desktop.transport("seek", Math.max(0, seconds))
    }
    function jumpTo(fraction) { seekTo(fraction * (desktop.audio.duration || 0)) }
    function setCue(index) {
        if (!loaded) return
        let list = trackCues.slice()
        list[index] = waveform.heard
        cues = Object.assign({}, cues, {[desktop.audioKey]: list})
    }
    function jumpCue(index) { if (typeof trackCues[index] === "number") seekTo(trackCues[index]) }
    // A newly started track begins where View → Start previews says, once, unless the listener seeks first.
    property string previewKey: ""
    property int previewSeeks: 0
    property bool previewDone: false
    function applyPreviewStart() {
        let key = desktop.audioKey, duration = desktop.audio.duration || 0
        if (key !== previewKey) { previewKey = key; previewSeeks = desktop.audio.seeks || 0; previewDone = !key }
        if (previewDone || !previewStart || duration <= 0) return
        if ((desktop.audio.seeks || 0) !== previewSeeks) { previewDone = true; return }
        previewDone = true
        seekTo(.3 * duration)
    }
    Connections {
        target: desktop
        function onPlayingChanged() { root.applyPreviewStart() }
        function onWaveformChanged() { root.applyPreviewStart() }
    }
    function changeVolume(delta) {
        volume = Math.max(0, Math.min(1, volume + delta))
        desktop.transport("volume", volume)
    }
    // The backend owns mute; the button shows what it reports.
    function toggleMute() { desktop.transport("mute", 0) }
    // A dragged slider sends at most one level every 50 ms, the latest.
    Timer { id: volumeSend; interval: 50; onTriggered: desktop.transport("volume", root.volume) }
    function clearFilters() {
        if (hasSelection) desktop.model.clearSelection()
        else if (search.text) search.text = ""
        else resetFilters(true)
        table.forceActiveFocus()
    }
    // Filters live here and reach the model through applyFilters; the toolbar only shows them.
    property var storeFilter: []
    property string statusFilter: ""
    property int bpmMin: 0
    property int bpmMax: 0
    property bool keyMatch: false
    property string genreFilter: ""
    readonly property var statusSets: ({ unhandled: ["new", "played", "opened"], new: ["new", "played"], opened: ["opened"], got: ["got"], skip: ["skip"] })
    readonly property bool extraFilters: bpmMin > 0 || bpmMax > 0 || keyMatch || genreFilter !== ""
    readonly property bool filtersActive: search.text !== "" || storeFilter.length > 0 || statusFilter !== "" || extraFilters
    property bool deferredFilter: false
    function resumeFilter() {
        if (deferredFilter && !filterTimer.running) applyFilters()
    }
    function applyFilters() {
        deferredFilter = table.gesture !== null || table.activeEditor !== null || columnDrag.source >= 0
        if (deferredFilter) return
        let playing = desktop.nowPlaying.camelot || "", codes = []
        if (keyMatch && playing)
            for (let n = 1; n <= 12; n++) for (let mode of ["A", "B"]) if (harmonic(n + mode, playing)) codes.push(n + mode)
        desktop.model.filter(search.text, { stores: storeFilter, statuses: statusSets[statusFilter] || [], bpmMin: bpmMin, bpmMax: bpmMax, keys: codes, genre: genreFilter })
    }
    function setStatusFilter(value) { statusFilter = value; filterTimer.restart() }
    function toggleStore(name) {
        storeFilter = toggled(storeFilter, name)
        filterTimer.restart()
    }
    // Esc and "Clear filters" clear everything; another view keeps only the status filter, a way of working.
    function resetFilters(everything) {
        search.text = ""
        storeFilter = []; bpmMin = 0; bpmMax = 0; keyMatch = false; genreFilter = ""
        if (everything) statusFilter = ""
        filterTimer.stop()
        applyFilters()
    }
    readonly property string viewIdentity: desktop.view.source || desktop.view.title || ""
    // Another view starts with its filters cleared.
    onViewIdentityChanged: { resetFilters(false); if (acquireAfterOpening) Qt.callLater(acquireOpened) }
    Connections {
        target: desktop.model
        // A store that left the view leaves the filter too; counts changing never shift it.
        function onStoresChanged() {
            let present = desktop.model.stores.map(s => s.name)
            let kept = root.storeFilter.filter(name => present.indexOf(name) >= 0)
            if (kept.length !== root.storeFilter.length) { root.storeFilter = kept; filterTimer.restart() }
        }
    }
    Connections {
        target: desktop
        function onNowPlayingChanged() { if (root.keyMatch) filterTimer.restart() }
    }
    function shortcutList() {
        let lines = []
        let line = (keys, text) => lines.push("  " + keys + "\t" + text)
        // Entries of a menu and its submenus; separators and section titles have no shortcutText.
        let entries = menu => {
            let found = []
            for (let i = 0; i < menu.count; i++) {
                let sub = menu.menuAt(i), item = menu.itemAt(i)
                if (sub) found = found.concat(entries(sub))
                else if (item && item.shortcutText) found.push(item)
            }
            return found
        }
        for (let m = 0; m < menuBar.count; m++) {
            let menu = menuBar.menuAt(m)
            lines.push("\n" + menu.title)
            for (let item of entries(menu)) line(item.shortcutText, item.text)
        }
        // Actions the toolbar and the sidebar already show keep their keys here.
        let section = (title, actions) => {
            lines.push("\n" + title)
            for (let action of actions) if (action && action.shortcut) line(action.shortcut, action.text)
        }
        section(qsTr("Selected tracks"), [acquireAction, openAction, ownedAction, skipAction, resetAction, resetGlobalAction,
                                          assignFileAction, detachFileAction, analyzeAction, editAction, removeAction])
        section(qsTr("Other"), [analyzeFolderAction, deletePlaylistAction, searchAction, hideAction, exportLinksAction])
        lines.push("\n" + qsTr("Track list"))
        lines.push("  Enter\t" + qsTr("Play the selected track"), "  Delete\t" + qsTr("Remove from playlist"),
                   "  Esc\t" + qsTr("Clear selection, then search, then filters"), "  Ctrl+C\t" + qsTr("Copy artist and title"),
                   "  Shift+↑/↓\t" + qsTr("Extend selection"), "  Ctrl+Shift+↑/↓\t" + qsTr("Add a range to the selection"),
                   "  " + qsTr("Drag across rows") + "\t" + qsTr("Select a range"), "  " + qsTr("Double click") + "\t" + qsTr("Play"),
                   "  F2\t" + qsTr("Rename file (folder views)"),
                   "  " + qsTr("Click a selected name again") + "\t" + qsTr("Edit artist or track name (folder views)"))
        lines.push("\n" + qsTr("Waveform"))
        lines.push("  1–9, 0\t" + qsTr("Jump to 10–90 % of the track, 0 to its start"),
                   "  Ctrl+1–4\t" + qsTr("Set hot cue 1–4 at the playhead"), "  Alt+1–4\t" + qsTr("Jump to hot cue 1–4"),
                   "  " + qsTr("Mouse wheel over the waveform") + "\t" + qsTr("Seek 5 s"))
        return lines.join("\n")
    }

    // gui.json is read off the Qt thread. A window that opens first shows the defaults and takes the saved
    // values once they arrive, unless it is already closing. Shutdown saves only after they were applied.
    property bool settingsApplied: false
    // The stored window size and the size this screen allowed, so a smaller screen does not shrink what is saved.
    property var storedSize: [0, 0, 0, 0]
    Connections {
        target: desktop
        function onSettingsLoaded() { if (!root.settingsApplied && !root.shuttingDown) root.applySettings() }
    }
    Component.onCompleted: {
        applySettings()
        table.forceActiveFocus()
    }
    function applySettings() {
        let stored = desktop.settings()
        settingsApplied = !!stored
        let s = stored || {}
        width = Math.min(Screen.width, Math.max(760, Number(s.width) || 1200))
        height = Math.min(Screen.height, Math.max(520, Number(s.height) || 800))
        storedSize = [Number(s.width) || 0, Number(s.height) || 0, width, height]
        languageCode = ["en", "de", "es", "fr", "it", "pl", "ru"].indexOf(s.language) >= 0 ? s.language : systemLanguage
        themeChoice = ["system", "light", "dark", "contrast"].indexOf(s.theme) >= 0 ? s.theme : "system"
        // Lists arrive as Qt sequences, which Array.isArray rejects; copied, they restore at last.
        let list = v => v && typeof v === "object" && typeof v.length === "number" ? Array.from(v) : null
        let hidden = list(s.hiddenColumns), saved = list(s.columnOrder)
        // Settings saved with ten columns get Format and Comment appended, hidden.
        let legacy = !!saved && saved.length === 10
        if (hidden)
            hiddenColumns = hidden.map(Number).filter(v => Number.isInteger(v) && v >= 0 && v < allColumns.length && v !== titleColumn)
                .concat(legacy ? [10, 11] : [])
        let order = saved ? saved.map(Number).concat(allColumns.slice(saved.length)) : []
        if (order.length === allColumns.length && allColumns.every(i => order.indexOf(i) >= 0))
            applyColumnOrder(order)
        // Older columnWidths mixed calculated sizes, visual slots and -1 for unloaded cells.
        // Only explicit divider widths are restored, keyed by the logical column.
        for (let i of allColumns) {
            let width = s.columnWidthOverrides?.[i]
            if (Number.isFinite(width) && width > 0) table.setColumnWidth(columnOrder.indexOf(i), width)
        }
        if (Number.isInteger(s.sortColumn)) desktop.model.setSort(s.sortColumn, s.sortReverse === true)
        if (s.compactRows === true) compactRows = true
        // The sidebar keeps the chosen width and the split view fits it to the window it is shown in.
        sidebarWidth = Math.max(160, Number(s.sidebarWidth) || 220); sidebar.SplitView.preferredWidth = sidebarWidth
        if (typeof s.sidebarSplit === "number" && s.sidebarSplit > 0 && s.sidebarSplit < 1) sidebarSplit = s.sidebarSplit
        if (s.sidebarVisible === false) sidebarVisible = false
        if (list(s.sidebarCollapsed)) sidebarCollapsed = list(s.sidebarCollapsed).filter(v => v === "playlists" || v === "folders")
        if (s.animations === false) animations = false
        keyNotation = s.keyNotation === "classic" ? "classic" : "camelot"
        if (typeof s.colors === "string" && colorPairs.hasOwnProperty(s.colors)) colorPair = s.colors
        if (list(s.recent))
            recent = list(s.recent).filter(r => r && (r.kind === "folder" || r.kind === "playlist") && typeof r.target === "string" && r.target)
                             .slice(0, 8).map(r => ({kind: r.kind, target: r.target}))
        previewStart = s.previewStart === "30" ? "30" : ""
        vinylArtwork = s.vinyl !== false
        desktop.browserLook(pairColors, dark)
        desktop.language(languageCode)
    }
    onClosing: function(event) {
        event.accepted = false
        if (!shuttingDown) {
            columnDrag.cancel()
            shuttingDown = true
            let overrides = {}
            for (let i of allColumns) {
                let width = table.explicitColumnWidth(columnOrder.indexOf(i))
                if (width > 0) overrides[i] = width
            }
            // A hidden or squeezed sidebar keeps its chosen width. A window fitted to a smaller screen keeps the stored size.
            let kept = (now, stored, fitted) => now === fitted && stored > now ? stored : now
            desktop.saveSettings({sidebarWidth: sidebar.SplitView.preferredWidth, sidebarSplit: sidebarSplit, sidebarVisible: sidebarVisible,
                                  sidebarCollapsed: sidebarCollapsed, width: kept(width, storedSize[0], storedSize[2]),
                                  height: kept(height, storedSize[1], storedSize[3]), language: languageCode,
                                  theme: themeChoice, columnWidthOverrides: overrides, hiddenColumns: hiddenColumns, columnOrder: columnOrder,
                                  keyNotation: keyNotation, animations: animations, colors: colorPair, recent: recent,
                                  sortColumn: desktop.model.sortColumn, sortReverse: desktop.model.sortReverse, compactRows: compactRows,
                                  previewStart: previewStart, vinyl: vinylArtwork})
            desktop.close()
        }
    }
    function nextQuestion() {
        if (dialog.visible || pendingQuestions.length === 0) return
        let q = pendingQuestions.shift()
        dialog.ident = q.id; dialog.title = q.title; dialog.body = q.body; dialog.error = q.error || ""
        // Read-only rows and section headers are not answers; a folded section starts folded.
        let values = {}, collapsed = {}
        for (let f of q.fields) {
            // A pick's starting ticks come apart from its value, which every field's controls read as text.
            if (f.kind === "picks") {
                let ticks = {}
                for (let v of f.ticked) ticks[v] = true
                values[f.name] = ticks
            }
            else if (["note", "path", "copy", "section", "connections", "link"].indexOf(f.kind) < 0) values[f.name] = f.value
            if (f.kind === "section" && f.collapsed === true && !f.expanded) collapsed[f.name] = true
        }
        dialog.categories = q.categories === true; dialog.focusName = q.focus || ""
        dialog.values = values; dialog.collapsed = collapsed; dialog.fields = q.fields
        // Categories open on the field to correct, else the section an account action came back to, else the first.
        let sections = q.fields.filter(f => f.kind === "section"), index = q.fields.findIndex(f => f.name === dialog.focusName)
        dialog.category = !dialog.categories ? "" : index >= 0 ? dialog.fieldSection(index)
            : (sections.find(f => f.expanded) ?? sections[0] ?? {name: ""}).name
        dialog.pickRevision++
        dialog.okText = q.ok || ""; dialog.cancelText = q.cancel || ""; dialog.info = !!q.info
        dialogScroll.contentItem.contentY = 0  // a new question starts at its top, not where the last one was left
        dialog.open()
    }
    function openPreferences() {
        let choice = (name, label, value, options) => ({name, label, value, options, kind: "choice"})
        desktop.preferences({
            appearance: [
                choice("language", qsTr("Language"), languageCode, [["de", "Deutsch"], ["en", "English"], ["es", "Español"],
                    ["fr", "Français"], ["it", "Italiano"], ["pl", "Polski"], ["ru", "Русский"]]),
                choice("theme", qsTr("Theme"), themeChoice, [["system", qsTr("System")], ["dark", qsTr("Dark")],
                    ["light", qsTr("Light")], ["contrast", qsTr("High contrast")]]),
                choice("colors", qsTr("Colours"), colorPair, [
                    ["magenta-blue", qsTr("Magenta and blue")], ["crimson-ice", qsTr("Crimson and ice blue")],
                    ["rose-mint", qsTr("Rose and mint")], ["purple-orange", qsTr("Purple and orange")],
                    ["violet-gold", qsTr("Violet and gold")], ["indigo-lime", qsTr("Indigo and lime")],
                    ["cyan-magenta", qsTr("Cyan and magenta")], ["blue-orange", qsTr("Blue and orange")],
                    ["sky-lemon", qsTr("Sky and lemon")], ["teal-coral", qsTr("Teal and coral")],
                    ["green-yellow", qsTr("Green and yellow")], ["emerald-pink", qsTr("Emerald and pink")],
                    ["jade-raspberry", qsTr("Jade and raspberry")], ["lime-violet", qsTr("Lime and violet")],
                    ["acid-ultraviolet", qsTr("Acid and ultraviolet")], ["gold-chrome", qsTr("Gold and chrome")],
                    ["amber-teal", qsTr("Amber and teal")], ["copper-cyan", qsTr("Copper and cyan")]]),
                choice("keyNotation", qsTr("Key notation"), keyNotation, [["camelot", qsTr("Camelot (8A)")], ["classic", qsTr("Classic (Am)")]]),
                {name: "vinyl", label: qsTr("Vinyl artwork"), kind: "bool", value: vinylArtwork},
                {name: "animations", label: qsTr("Animations"), kind: "bool", value: animations}
            ],
            previewThirty: previewStart === "30"
        })
    }
    Connections {
        target: desktop
        function onPresentationChanged(p) {
            if (p.language && p.language !== root.languageCode) {
                root.languageCode = p.language
                desktop.language(p.language)
            }
            root.themeChoice = p.theme ?? root.themeChoice
            root.colorPair = p.colors ?? root.colorPair
            root.keyNotation = p.keyNotation ?? root.keyNotation
            root.vinylArtwork = p.vinyl ?? root.vinylArtwork
            root.animations = p.animations ?? root.animations
            // Analysis settings send only the notation; the preview start stays as it is.
            if (p.previewThirty !== undefined) root.previewStart = p.previewThirty ? "30" : ""
        }
        function onQuestion(q) { root.pendingQuestions.push(q); root.nextQuestion() }
        // A file or folder for Mark owned / Choose file; no kind closes a picker whose view went away.
        function onOwnedPick(kind, folder) {
            if (!kind) { ownedFile.close(); ownedFolder.close(); return }
            let picker = kind === "file" ? ownedFile : ownedFolder
            if (folder) picker.currentFolder = folder
            picker.open()
        }
        function onDismiss(id) {
            root.pendingQuestions = root.pendingQuestions.filter(q => q.id !== id)
            if (dialog.ident === id) dialog.close()
            Qt.callLater(root.nextQuestion)
        }
        // Errors stay in the banner until dismissed; everything else is confirmed in a toast.
        function onNotice(text, level) {
            root.note(text, level)
            if (level === "error") root.errorMessage = text
            else root.toast(text)
        }
        // The dragged tracks have files. The system takes the drag over, so they can be dropped in another program;
        // over this window it still carries the tracks to a sidebar playlist.
        function onFilesReady() {
            if (!trackDrag.Drag.active) return
            table.cancelInput()
            Qt.callLater(desktop.dragOut, root)
        }
        function onNoted(text) { root.note(text, "info") }
        function onActionNotice(text, action, token) { root.note(text, "info"); root.toast(text, action, token) }
    }

    // Actions shown by the toolbar, the player or the sidebar live here, outside the menus,
    // so their shortcuts work everywhere without a second copy in the menu bar.
    // Store links, downloads, owning and carts belong to playlists; local files have none of them.
    // Opening runs as an operation of its own, so it waits for the running one like Download.
    Action { id: openAction; text: qsTr("Open saved link"); shortcut: "O"; enabled: root.hasSelection && !desktop.busy && root.selectionShareable; onTriggered: desktop.action("open") }
    // The one way to get tracks: free downloads and gates, store carts or both, as the selection or the ticked
    // stores say. The key and the menus need a selection; the toolbar button also takes every pending track.
    Action { id: acquireAction; text: root.acquireLabel(desktop.model.acquire.routes); shortcut: "D"; enabled: root.hasSelection && !desktop.busy && root.selectionShareable; onTriggered: desktop.action("acquire") }
    function acquireLabel(routes) {
        return routes === "download" ? qsTr("Download") : routes === "cart" ? qsTr("Add to cart") : qsTr("Download / add to cart")
    }
    // A sidebar playlist opens first, with every track in view, then its pending tracks start.
    property string acquireAfterOpening: ""
    function acquirePlaylist(source) {
        acquireAfterOpening = source
        if (desktop.view.source === source) acquireOpened(); else desktop.load(source)
    }
    function acquireOpened() {
        let source = acquireAfterOpening
        acquireAfterOpening = ""
        if (!source || desktop.view.source !== source || desktop.busy || !viewShareable) return
        resetFilters(true)
        if (desktop.model.acquire.pending > 0) desktop.action("acquire", true)
        else toast(qsTr("Nothing left to get in this playlist."))
    }
    // Tracks without a file ask for one first (or a folder to look in); with files they are marked at once.
    Action { id: ownedAction; text: qsTr("Mark owned"); shortcut: "G"; enabled: root.selectionSources; onTriggered: desktop.markOwned() }
    Action { id: skipAction; text: qsTr("Skip"); shortcut: "K"; enabled: root.hasSelection; onTriggered: desktop.mark("skip") }
    // U resets in this view without asking; resetting everywhere and detaching a file are separate, confirmed actions.
    Action { id: resetAction; text: qsTr("Reset status"); shortcut: "U"; enabled: root.hasSelection; onTriggered: desktop.mark("new")
             property string tip: qsTr("Removes this playlist's Skip; without one, sets the track back to New. The linked file stays.") }
    Action { id: resetGlobalAction; text: qsTr("Reset status in all playlists…"); shortcut: "Shift+U"; enabled: root.hasSelection && !desktop.view.local; onTriggered: desktop.resetGlobal()
             property string tip: qsTr("Sets the tracks back to New everywhere; Skip marks and linked files stay") }
    Action { id: assignFileAction; shortcut: "F"; enabled: root.selectionSources && desktop.model.selectionKinds.tracks === 1 && !desktop.busy; onTriggered: desktop.assignFile()
             text: desktop.model.selectionKinds.withFile ? qsTr("Change file…") : qsTr("Choose file…")
             property string tip: qsTr("Link the audio file you have, so the track plays, analyzes and exports from here") }
    Action { id: detachFileAction; text: qsTr("Detach file…"); shortcut: "Shift+F"; enabled: root.selectionSources && desktop.model.selectionKinds.assigned > 0; onTriggered: desktop.detachFile()
             property string tip: qsTr("Unlinks the file; it stays on your disk") }
    Action { id: analyzeAction; text: qsTr("Analyze BPM / key"); shortcut: "J"; enabled: root.hasSelection && !desktop.busy && root.selectionAnalyzable; onTriggered: desktop.action("analyze") }
    Action { id: analyzeFolderAction; text: qsTr("Analyze folder"); shortcut: "Shift+J"; enabled: root.folderView && !desktop.busy; onTriggered: desktop.action("analyze_folder") }
    Action { id: editAction; text: qsTr("Edit BPM / key…"); shortcut: "E"; enabled: desktop.model.counts.selected === 1 && root.selectionLocal; onTriggered: desktop.action("edit") }
    // SoundCloud's own repost list decides which of them are undone. The count is the guard against a stray Ctrl+A.
    Action { id: unshareAction; text: qsTr("Undo reposts (%1)").arg(desktop.model.selectionKinds.tracks); enabled: root.hasSelection && !desktop.busy && desktop.model.selectionKinds.soundcloud; onTriggered: desktop.action("unshare") }
    Action { id: removeAction; text: qsTr("Remove from playlist…"); shortcut: "X"; enabled: root.hasSelection && root.removableView; onTriggered: desktop.action("remove") }
    // Space always belongs to playback: it pauses or resumes the loaded track, whatever is selected;
    // only with nothing loaded does it start the selected track. Enter starts the selected track.
    Action { id: playAction; text: qsTr("Play / pause"); shortcut: "Space"; enabled: root.loaded || root.hasSelection; onTriggered: root.playPause() }
    Action { id: stopAction; text: qsTr("Stop"); shortcut: "S"; enabled: root.loaded || !!desktop.loadingTrackKey; onTriggered: desktop.transport("stop", 0) }
    Action { id: previousAction; text: qsTr("Previous track"); shortcut: "P"; enabled: root.loaded; onTriggered: desktop.step(-1) }
    Action { id: nextAction; text: qsTr("Next track"); shortcut: "N"; enabled: root.loaded; onTriggered: desktop.step(1) }
    Action { id: seekBackAction; text: qsTr("Seek backward 10 s"); shortcut: "["; enabled: root.loaded; onTriggered: root.nudge(-10) }
    Action { id: seekForwardAction; text: qsTr("Seek forward 10 s"); shortcut: "]"; enabled: root.loaded; onTriggered: root.nudge(10) }
    Action { id: volumeDownAction; text: qsTr("Volume down"); shortcut: "-"; onTriggered: root.changeVolume(-.05) }
    Action { id: volumeUpAction; text: qsTr("Volume up"); shortcut: "="; onTriggered: root.changeVolume(.05) }
    Action { id: muteAction; text: qsTr("Mute"); shortcut: "M"; onTriggered: root.toggleMute() }
    // Shift+[ and Shift+] type { and } on most layouts, which is what a shortcut sees.
    Action { id: seekBackLongAction; text: qsTr("Seek backward 30 s"); shortcut: "{"; enabled: root.loaded; onTriggered: root.nudge(-30) }
    Action { id: seekForwardLongAction; text: qsTr("Seek forward 30 s"); shortcut: "}"; enabled: root.loaded; onTriggered: root.nudge(30) }
    // 1-9 jump to 10-90 % of the track and 0 to its start; Ctrl+1-4 set hot cues, Alt+1-4 jump to them.
    readonly property bool seekKeys: loaded && !dialogOpen
    Instantiator {
        model: 10
        Shortcut { required property int index; sequence: String(index); enabled: root.seekKeys; onActivated: root.jumpTo(index / 10) }
    }
    Instantiator {
        model: 4
        Shortcut { required property int index; sequence: "Ctrl+" + (index + 1); enabled: root.seekKeys; onActivated: root.setCue(index) }
    }
    Instantiator {
        model: 4
        Shortcut { required property int index; sequence: "Alt+" + (index + 1); enabled: root.seekKeys; onActivated: root.jumpCue(index) }
    }
    Action { id: addPlaylistAction; text: qsTr("Import playlist from link…"); shortcut: "A"; onTriggered: desktop.action("dig") }
    Action { id: addFolderAction; text: qsTr("Add folder…"); shortcut: "Ctrl+O"; onTriggered: folderDialog.open() }
    Action { id: deletePlaylistAction; text: root.deleteSources.length > 1 ? qsTr("Delete playlists…") : qsTr("Delete playlist…"); shortcut: "Shift+X"; enabled: root.deleteSources.length > 0; onTriggered: desktop.deletePlaylists(root.deleteSources) }
    Action { id: searchAction; text: qsTr("Search"); shortcut: "Ctrl+F"; onTriggered: { search.forceActiveFocus(); search.selectAll() } }
    // H switches the status filter between every track and the unhandled ones.
    Action { id: hideAction; text: qsTr("Hide handled"); shortcut: "H"; onTriggered: root.setStatusFilter(root.statusFilter === "unhandled" ? "" : "unhandled") }
    // Local or linked files: the selection, else everything in view (a whole folder across its pages, with its filters).
    Action { id: exportAudioAction; shortcut: "Ctrl+E"; onTriggered: desktop.action("export", !root.hasSelection)
             text: desktop.model.counts.selected > 1 ? qsTr("Export %n tracks…", "", desktop.model.counts.selected) : qsTr("Export audio…")
             enabled: !desktop.busy && (root.hasSelection ? desktop.model.selectionKinds.exportable > 0 : root.folderView || desktop.model.selectionKinds.visibleExportable > 0)
             property string tip: qsTr("Copies or converts the audio files for your decks; with nothing selected, every file in view") }
    Action { id: exportLinksAction; text: qsTr("Export links…"); shortcut: "Shift+E"; enabled: root.hasRows && root.viewShareable; onTriggered: desktop.action("summary", !root.hasSelection) }

    // The menu bar holds what has no button elsewhere, grouped by what it acts on, plus the
    // transport, so every playback key can be found from the menus.
    menuBar: MenuBar {
        AppMenu {
            title: qsTr("Library")
            AppMenuItem { action: addPlaylistAction }
            Action { objectName: "importCsv"; text: qsTr("Import playlist from CSV file…"); shortcut: "Shift+A"
                     property string tip: qsTr("A playlist exported from Spotify, TIDAL, YouTube or YouTube Music")
                     onTriggered: desktop.importCsv() }
            AppMenuItem { action: addFolderAction }
            Action { text: qsTr("Import profile playlists…"); property string tip: qsTr("Add every playlist of a SoundCloud profile to the sidebar")
                     onTriggered: desktop.action("profile") }
            Action { text: qsTr("Import saved summary…"); property string tip: qsTr("Show the tracks of a JSON or CSV link summary exported earlier")
                     enabled: !desktop.busy; onTriggered: desktop.action("import_summary") }
            Action { objectName: "youtubeConnection"; text: desktop.youtubeConnected ? qsTr("Disconnect YouTube") : qsTr("Connect YouTube…")
                     property string tip: desktop.youtubeConnected ? qsTr("Clears video titles and channels from DJ Digger and removes the access at Google")
                                                                   : qsTr("Read-only access for importing YouTube playlists, for this session")
                     enabled: !desktop.busy; onTriggered: desktop.youtubeConnected ? desktop.disconnectYouTube() : desktop.connectYouTube() }
            // Readable at any time, also during sign-in; it only shows the notice and never connects.
            Action { objectName: "youtubePrivacy"; text: qsTr("YouTube privacy notice…")
                     property string tip: qsTr("What DJ Digger sends, keeps and never does with YouTube data")
                     onTriggered: desktop.youtubePrivacy() }
            AppSeparator {}
            AppMenu {
                id: recentMenu
                title: qsTr("Open recent")
                AppMenuItem { text: qsTr("No recent items"); enabled: false; visible: root.recentEntries.length === 0 }
                MenuEntries {
                    menu: recentMenu; model: root.recentEntries
                    delegate: AppMenuItem {
                        required property var modelData
                        text: modelData.title; tip: modelData.kind === "folder" ? modelData.target : ""
                        onTriggered: modelData.kind === "folder" ? desktop.openFolder(modelData.target, 0) : desktop.load(modelData.target)
                    }
                }
            }
            Action { text: qsTr("Refresh"); shortcut: "R"; enabled: !desktop.busy && (root.remoteView || root.folderView); onTriggered: desktop.action("refresh") }
            Action { text: qsTr("Scan local library"); property string tip: qsTr("Find these tracks among the files in your scan folders")
                     enabled: !desktop.busy; onTriggered: desktop.action("scan") }
            Action { objectName: "checkFiles"; text: qsTr("Check found files (%1)…").arg(desktop.fileSuggestions)
                     property string tip: qsTr("Files that may be your tracks: the name or the version differs")
                     enabled: desktop.fileSuggestions > 0 && !desktop.busy; onTriggered: desktop.action("check_files") }
            Action { text: qsTr("Resume interrupted export…"); property string tip: qsTr("Finish an audio export to a folder that was cut short")
                     enabled: !desktop.busy; onTriggered: desktop.action("resume") }
            AppSeparator {}
            Action { text: qsTr("Quit"); shortcut: "Ctrl+Q"; onTriggered: root.close() }
        }
        AppMenu {
            title: qsTr("Tracks")
            Action { text: qsTr("Select all"); shortcut: "Ctrl+A"; onTriggered: { if (playlistList.activeFocus) root.selectedPlaylists = playlistList.model.filter(p => !p.pending).map(p => p.source); else desktop.model.selectAll() } }
            Action { text: qsTr("Select none"); shortcut: "Ctrl+Shift+A"; enabled: root.hasSelection; onTriggered: desktop.model.clearSelection() }
            Action { text: qsTr("Invert selection"); shortcut: "Ctrl+I"; enabled: root.hasRows; onTriggered: desktop.model.invertSelection() }
            Action { text: qsTr("Undo status or file change"); shortcut: "Ctrl+Z"; onTriggered: desktop.action("undo") }
            AppSeparator {}
            Action { text: qsTr("Open saved links for all visible tracks (%1)").arg(desktop.model.counts.visible); shortcut: "Shift+O"; enabled: root.hasRows && !desktop.busy && root.viewShareable && desktop.model.selectionKinds.visibleFiles === 0; onTriggered: desktop.action("open", true) }
            AppSeparator {}
            AppMenuItem { action: exportAudioAction }
            AppMenu {
                title: qsTr("Export links…")
                enabled: exportLinksAction.enabled
                AppMenuItem { text: qsTr("Selected tracks (%1)…").arg(desktop.model.counts.selected); enabled: root.hasSelection && root.selectionShareable; onTriggered: desktop.action("summary") }
                AppMenuItem { text: qsTr("All visible tracks (%1)…").arg(desktop.model.counts.visible); onTriggered: desktop.action("summary", true) }
            }
        }
        // The player's own Actions: one shortcut each, wherever it is shown.
        AppMenu {
            title: qsTr("Playback")
            AppMenuItem { action: playAction }
            AppMenuItem { action: stopAction }
            AppSeparator {}
            AppMenuItem { action: previousAction }
            AppMenuItem { action: nextAction }
            AppSeparator {}
            AppMenuItem { action: seekBackAction }
            AppMenuItem { action: seekForwardAction }
            AppMenuItem { action: seekBackLongAction }
            AppMenuItem { action: seekForwardLongAction }
            AppSeparator {}
            AppMenuItem { action: volumeDownAction }
            AppMenuItem { action: volumeUpAction }
            AppMenuItem { action: muteAction }
        }
        AppMenu {
            title: qsTr("View")
            // Checked follows the state; a trigger sets the state from the new check, never toggles it again.
            Action { id: sidebarAction; text: qsTr("Show sidebar"); shortcut: "Ctrl+B"; checkable: true; checked: root.sidebarVisible; onTriggered: root.sidebarVisible = checked }
            Action { text: qsTr("Full screen"); shortcut: "F11"; checkable: true; checked: root.visibility === Window.FullScreen
                     onTriggered: if (checked) { root.windowedVisibility = root.visibility; root.visibility = Window.FullScreen } else root.visibility = root.windowedVisibility }
            AppMenu {
                id: viewColumnMenu
                title: qsTr("Columns")
                ColumnEntries { menu: viewColumnMenu; prefix: "viewColumn-" }
            }
            Action { text: qsTr("Compact rows"); checkable: true; checked: root.compactRows; onTriggered: root.compactRows = checked }
            Action { text: qsTr("Reset layout"); onTriggered: root.resetLayout() }
        }
        AppMenu {
            title: qsTr("Settings")
            Action { id: preferencesAction; text: qsTr("Preferences…"); shortcut: "Shift+S"; property string keys: "Shift+S, Ctrl+,"; onTriggered: root.openPreferences() }
        }
        AppMenu {
            title: qsTr("Help")
            Action { id: helpAction; text: qsTr("Keyboard shortcuts"); shortcut: "?"; property string keys: "F1, ?"; onTriggered: { helpText.text = root.shortcutList(); helpDialog.open() } }
            Action { text: qsTr("Messages"); onTriggered: messageLog.open() }
            Action { text: qsTr("Diagnostics"); onTriggered: desktop.action("logs") }
            AppSeparator {}
            Action { text: qsTr("Open data folder"); property string tip: qsTr("The library database and import reports"); onTriggered: desktop.revealFolder("data") }
            Action { text: qsTr("Open log folder"); property string tip: qsTr("Attach the log to a bug report"); onTriggered: desktop.revealFolder("logs") }
            Action { text: qsTr("Check for updates"); property string tip: qsTr("Check for a newer stable desktop version"); onTriggered: desktop.checkForUpdates() }
            AppSeparator {}
            Action { text: qsTr("About dj-digger…"); onTriggered: desktop.action("about") }
        }
    }
    Shortcut { sequence: "F1"; onActivated: helpAction.trigger() }
    Shortcut { sequence: "Ctrl+,"; onActivated: preferencesAction.trigger() }
    Shortcut { sequence: "/"; enabled: !root.dialogOpen; onActivated: { search.forceActiveFocus(); search.selectAll() } }
    Shortcut { sequence: "Escape"; enabled: !root.dialogOpen; onActivated: columnDrag.dragging ? columnDrag.cancel() : root.clearFilters() }

    // Every menu shares one row layout: a fixed check column, the label, the
    // shortcut in the muted color and a submenu arrow. Basic never shows
    // shortcuts and indents only checkable items, which misaligned the labels.
    component AppMenuItem: MenuItem {
        id: menuItem
        property string keys: ""
        // Why a disabled entry is disabled, shown after its label; destructive entries use the danger colour.
        property string reason: ""
        property bool destructive: false
        // The highlight already marks the keyboard's entry; the window's focus ring stays off menus.
        readonly property bool focusRing: false
        // An Action may carry extra keys for display and a tooltip.
        readonly property string shortcutText: keys || (action && action.keys ? action.keys : "") || (action && action.shortcut ? String(action.shortcut) : "")
        property string tip: action && action.tip ? action.tip : ""
        readonly property real trailingWidth: shortcutLabel.visible ? shortcutLabel.implicitWidth : 0
        // Plain Text measures synchronously, so the menu can size itself before it opens.
        implicitWidth: leftPadding + labelText.implicitWidth + (trailingWidth ? 28 + trailingWidth : 0) + rightPadding
        ToolTip.visible: hovered && tip.length > 0; ToolTip.text: tip; ToolTip.delay: root.tipDelay
        implicitHeight: 30
        // Menus do not collapse invisible entries on their own.
        height: visible ? implicitHeight : 0
        padding: 4; leftPadding: 32; rightPadding: subMenu ? 28 : 14; spacing: 0
        indicator: ColorImage {
            x: 10; y: (menuItem.height - height) / 2; width: 14; height: 14; sourceSize: Qt.size(14, 14)
            source: "icons/check.svg"; visible: menuItem.checkable && menuItem.checked
            color: menuItem.enabled ? root.fg : root.disabledFg
        }
        arrow: ColorImage {
            x: menuItem.width - width - 10; y: (menuItem.height - height) / 2; width: 12; height: 12; sourceSize: Qt.size(12, 12)
            source: "icons/chevron.svg"; visible: menuItem.subMenu; color: menuItem.enabled ? root.muted : root.disabledFg
        }
        contentItem: Item {
            implicitHeight: labelText.implicitHeight
            Text {
                id: labelText
                anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, parent.width - (menuItem.trailingWidth ? menuItem.trailingWidth + 28 : 0))
                text: menuItem.text + (!menuItem.enabled && menuItem.reason ? " (" + menuItem.reason + ")" : "")
                textFormat: Text.PlainText; elide: Text.ElideRight; font: menuItem.font
                // A disabled entry that says why stays readable: the reason is the point of it.
                color: !menuItem.enabled ? (menuItem.reason ? root.muted : root.disabledFg) : menuItem.destructive ? root.danger : root.fg
            }
            Text {
                id: shortcutLabel
                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                visible: text.length > 0; text: menuItem.shortcutText; textFormat: Text.PlainText
                font.pixelSize: root.fontCaption; color: menuItem.enabled ? root.muted : root.disabledFg
            }
        }
        background: Rectangle { x: 4; width: menuItem.width - 8; height: menuItem.height; radius: 4; color: menuItem.highlighted ? root.hoverSurface : "transparent" }
    }
    // Separators stay quiet: the stronger border colour is for controls, not for dividing lists.
    component AppSeparator: MenuSeparator {
        height: visible ? implicitHeight : 0
        contentItem: Rectangle { implicitWidth: 188; implicitHeight: 1; color: root.alternate }
    }
    // A quiet heading inside a menu; not an entry, so it cannot be picked.
    component AppMenuSection: MenuSeparator {
        id: menuSection
        property string title
        height: visible ? implicitHeight : 0
        leftPadding: 14; topPadding: 8; bottomPadding: 2
        contentItem: Text {
            text: menuSection.title; textFormat: Text.PlainText
            font.bold: true; font.pixelSize: root.fontSmall; font.letterSpacing: 1; font.capitalization: Font.AllUppercase; color: root.muted
        }
    }
    component AppMenu: Menu {
        // Long entries (playlist names) elide at this width instead of stretching the menu.
        property real maximumWidth: Infinity
        delegate: AppMenuItem {}
        topPadding: 4; bottomPadding: 4
        background: Elevation { implicitWidth: 200 }
        // Retranslation can change label widths after the menu measured itself.
        onAboutToShow: {
            let widest = 200
            for (let i = 0; i < count; i++) { let item = itemAt(i); if (item) widest = Math.max(widest, item.implicitWidth) }
            width = Math.min(maximumWidth, widest + leftPadding + rightPadding)
        }
    }
    // Entries made from a model, kept in order from position `at` of their menu.
    component MenuEntries: Instantiator {
        property Menu menu
        property int at: 0
        onObjectAdded: (index, object) => menu.insertItem(at + index, object)
        onObjectRemoved: (index, object) => menu.removeItem(object)
    }
    // A ticked entry per table column, for View → Columns and the header's menu.
    component ColumnEntries: MenuEntries {
        id: columnEntries
        property string prefix
        model: root.allColumns.length
        delegate: AppMenuItem {
            required property int index
            objectName: columnEntries.prefix + index
            // desktop.ready is notified again after every retranslation.
            text: (desktop.ready, desktop.model.headerName(index))
            checkable: true; checked: root.hiddenColumns.indexOf(index) < 0
            enabled: index !== root.titleColumn && root.columnAvailable(index)
            onTriggered: root.toggleColumn(index)
        }
    }
    // The surface of menus, popups and dialogs: lighter than the window, outlined, with a soft shadow.
    component Elevation: Item {
        property real radius: 8
        RectangularShadow {
            anchors.fill: parent; radius: parent.radius; offset.y: 12; blur: 40
            color: Qt.rgba(0, 0, 0, root.dark ? .6 : .18)
        }
        Rectangle { anchors.fill: parent; radius: parent.radius; color: root.elevated; border.color: root.elevatedBorder }
    }
    // One button system: primary (highlighted, filled accent; danger fills red), secondary (outlined)
    // and quiet (text only). The keyboard focus ring shows only for Tab focus, never after a click.
    component AppButton: Button {
        id: appButton
        property bool danger: false
        property bool quiet: false
        // Primary without `highlighted`, which a dialog's button box resets when it re-creates its buttons.
        property bool primary: false
        readonly property bool filled: highlighted || danger || primary
        readonly property color fill: danger ? root.danger : root.accent
        property color labelColor: !enabled ? root.disabledFg : filled ? root.onColor(fill) : quiet ? root.muted : root.fg
        implicitHeight: 32
        implicitWidth: Math.max(display === AbstractButton.IconOnly ? 32 : 72, implicitContentWidth + leftPadding + rightPadding)
        padding: 6; leftPadding: display === AbstractButton.IconOnly ? 6 : 14; rightPadding: leftPadding
        icon.width: root.iconSmall; icon.height: root.iconSmall; icon.color: labelColor
        contentItem: IconLabel {
            spacing: 6; display: appButton.display; icon: appButton.icon; text: appButton.text
            font: appButton.font; color: appButton.labelColor
        }
        background: Rectangle {
            radius: 6
            color: appButton.filled ? (appButton.enabled ? (appButton.down ? Qt.darker(appButton.fill, 1.15) : appButton.hovered ? Qt.lighter(appButton.fill, 1.08) : appButton.fill) : root.alternate)
                 : appButton.down ? root.pressedSurface : appButton.hovered ? root.hoverSurface : "transparent"
            border.width: appButton.filled || appButton.quiet ? 0 : 1
            border.color: appButton.enabled ? root.border : root.alternate
            FocusRing { visible: appButton.visualFocus }
        }
        Accessible.name: text
    }
    // A 2 px accent ring just outside its parent, for keyboard focus only.
    component FocusRing: Rectangle {
        anchors.fill: parent; anchors.margins: -3; radius: parent.radius ? parent.radius + 3 : 3
        color: "transparent"; border.width: 2; border.color: root.accent
    }
    // A select: outlined like a field, one muted chevron next to the value.
    component AppCombo: ComboBox {
        id: appCombo
        implicitHeight: 32
        indicator: ColorImage {
            x: appCombo.width - width - 10; y: (appCombo.height - height) / 2
            width: 12; height: 12; sourceSize: Qt.size(12, 12); rotation: 90
            source: "icons/chevron.svg"; color: appCombo.enabled ? root.muted : root.disabledFg
        }
        rightPadding: 30
        background: Rectangle {
            radius: 6; color: appCombo.down ? root.pressedSurface : appCombo.hovered ? root.hoverSurface : root.bg
            border.color: appCombo.visualFocus ? root.accent : root.border
            border.width: appCombo.visualFocus ? 2 : 1
        }
        popup.background: Elevation { radius: 6 }
        // Colours shown after an option's name.
        property var swatches: index => []
        delegate: ItemDelegate {
            id: comboOption
            required property int index
            required property string modelData
            width: ListView.view.width
            text: modelData; highlighted: appCombo.highlightedIndex === index
            contentItem: RowLayout {
                Label { Layout.fillWidth: true; text: comboOption.text; textFormat: Text.PlainText; elide: Text.ElideRight; color: comboOption.highlighted ? root.selectionText : root.fg }
                Repeater {
                    model: appCombo.swatches(comboOption.index)
                    Rectangle { required property color modelData; width: 12; height: 12; radius: 2; color: modelData }
                }
            }
            background: Rectangle { radius: 4; color: comboOption.highlighted ? root.selection : "transparent" }
        }
    }
    // A tick box: an 18 px square flush with the labels above it, the accent with a dark tick when on.
    component AppCheck: CheckBox {
        id: appCheck
        padding: 4; leftPadding: 0; spacing: 8
        indicator: Rectangle {
            x: appCheck.leftPadding; y: (appCheck.height - height) / 2
            implicitWidth: 18; implicitHeight: 18; radius: 4
            color: appCheck.checked ? (appCheck.enabled ? root.accent : root.alternate) : "transparent"
            border.width: appCheck.checked ? 0 : 1; border.color: appCheck.enabled ? root.border : root.alternate
            ColorImage {
                anchors.centerIn: parent; width: 14; height: 14; sourceSize: Qt.size(14, 14)
                source: "icons/check.svg"; visible: appCheck.checked; color: root.onColor(root.accent)
            }
            FocusRing { visible: appCheck.visualFocus }
        }
        contentItem: Label {
            leftPadding: appCheck.indicator.width + appCheck.spacing
            text: appCheck.text; textFormat: Text.PlainText; wrapMode: Text.Wrap
            verticalAlignment: Text.AlignVCenter; color: appCheck.enabled ? root.fg : root.disabledFg
        }
    }
    // A text field outlined in the control border colour; the accent while typing.
    component AppField: TextField {
        id: appField
        background: Rectangle {
            implicitHeight: 32; implicitWidth: 120; radius: 6; color: root.bg
            border.color: appField.activeFocus ? root.accent : appField.enabled ? root.border : root.alternate
        }
    }
    // Icon buttons share one flat look: no frame at rest, a soft hover surface.
    component FlatButton: ToolButton {
        id: flatButton
        property string keys: action && action.shortcut ? String(action.shortcut) : ""
        display: AbstractButton.IconOnly
        icon.width: root.iconSmall; icon.height: root.iconSmall; icon.color: enabled ? root.fg : root.disabledFg
        padding: 4
        background: Rectangle { radius: 4; color: flatButton.down ? root.pressedSurface : flatButton.hovered ? root.hoverSurface : "transparent" }
        Accessible.name: text
        ToolTip.visible: hovered; ToolTip.delay: root.tipDelay; ToolTip.text: text + (keys ? " (" + keys + ")" : "")
    }
    // A sidebar section's uppercase name, right after its chevron: a click folds the section away or back,
    // the button on the right (or a right click) opens the section's menu.
    component SidebarHeader: ItemDelegate {
        id: sidebarHeader
        property string section
        property Menu menu
        readonly property bool open: root.sectionOpen(section)
        width: parent ? parent.width : 0; height: 30
        padding: 0; leftPadding: 6; rightPadding: 6
        focusPolicy: Qt.StrongFocus
        background: Rectangle { color: sidebarHeader.hovered ? root.hoverSurface : "transparent" }
        contentItem: RowLayout {
            spacing: 4
            Item {
                implicitWidth: 20; implicitHeight: 20
                ColorImage {
                    anchors.centerIn: parent; width: 10; height: 10; sourceSize: Qt.size(10, 10)
                    source: "icons/chevron.svg"; rotation: sidebarHeader.open ? 90 : 0; color: root.muted
                }
            }
            Label {
                Layout.fillWidth: true; text: sidebarHeader.text
                horizontalAlignment: Text.AlignLeft; textFormat: Text.PlainText; elide: Text.ElideRight
                font.bold: true; font.pixelSize: root.fontSmall; font.letterSpacing: 1; font.capitalization: Font.AllUppercase; color: root.muted
            }
            FlatButton {
                implicitWidth: 20; implicitHeight: 20; padding: 0; focusPolicy: Qt.NoFocus
                icon.source: "icons/more.svg"; icon.color: root.muted
                text: qsTr("%1 menu").arg(sidebarHeader.text)
                onClicked: sidebarHeader.menu.popup(this, 0, height)
            }
        }
        Accessible.name: text
        Accessible.description: open ? qsTr("Expanded") : qsTr("Collapsed")
        onClicked: root.toggleSection(section)
        Keys.onMenuPressed: menu.popup(this, 0, height)
        TapHandler { acceptedButtons: Qt.RightButton; onTapped: sidebarHeader.menu.popup() }
    }
    // Tracks in the open folder: known only for the folder whose page is loaded.
    component FolderCount: Label {
        text: desktop.folder.total || ""
        font.pixelSize: root.fontCaption; font.features: root.tabular; color: root.rowSelectionText
    }
    // Marks a folder the user pinned (Add folder…, Pin folder).
    component PinMark: ColorImage {
        property bool selected: false
        width: 12; height: 12; sourceSize: Qt.size(12, 12); source: "icons/pin.svg"
        color: selected ? root.rowSelectionText : root.muted
        Accessible.name: qsTr("Pinned")
    }
    // A quiet full-width "+ Import playlist from link…" row right under the last entry of a sidebar
    // list, lined up with the names above it and only lit on hover.
    component AddButton: Item {
        id: addButton
        property alias text: addControl.text
        property alias buttonName: addControl.objectName
        signal add()
        width: parent ? parent.width : 0; implicitHeight: 32
        FlatButton {
            id: addControl
            anchors.fill: parent; anchors.topMargin: 2; anchors.bottomMargin: 2
            display: AbstractButton.TextBesideIcon; leftPadding: 10; rightPadding: 8; spacing: 6
            icon.source: "icons/plus.svg"; icon.width: 14; icon.height: 14; icon.color: hovered ? root.fg : root.muted
            contentItem: IconLabel {
                spacing: addControl.spacing; display: addControl.display; icon: addControl.icon; text: addControl.text
                alignment: Qt.AlignLeft | Qt.AlignVCenter; font: addControl.font; color: addControl.hovered ? root.fg : root.muted
            }
            background: Rectangle { color: addControl.down ? root.pressedSurface : addControl.hovered ? root.hoverSurface : "transparent" }
            onClicked: addButton.add()
        }
    }
    component FooterButton: AppButton { implicitWidth: Math.max(88, implicitContentWidth + 28) }
    component DialogFooter: DialogButtonBox {
        visible: count > 0
        alignment: Qt.AlignRight; spacing: 8
        padding: 16; topPadding: 8
        background: null
        delegate: FooterButton {}
    }
    // Dialogs share the panel surface, a compact title and right-aligned, normal-sized buttons.
    component AppDialog: Dialog {
        id: appDialog
        modal: true
        padding: 16; topPadding: 8
        background: Elevation {}
        header: Label {
            text: appDialog.title; visible: appDialog.title.length > 0
            textFormat: Text.PlainText; elide: Text.ElideRight
            font.bold: true; font.pixelSize: root.fontTitle; color: root.fg
            padding: 16; topPadding: 16; bottomPadding: 8
        }
        footer: DialogFooter {}
        onAboutToShow: {
            let cancel = standardButton(Dialog.Cancel); if (cancel) cancel.text = qsTr("Cancel")
            let close = standardButton(Dialog.Close); if (close) close.text = qsTr("Close")
        }
    }
    // The resting bars' gradient behind the moving ones, foot at the bottom, at paintBars' own stops.
    component RestGradient: Gradient {
        id: restGradient
        // The share of the height it runs over, from the foot; the second colour fills the rest.
        property real span: 1
        GradientStop { position: 1 - restGradient.span * root.stopAt(64); color: root.restRamp[64] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(56); color: root.restRamp[56] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(48); color: root.restRamp[48] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(40); color: root.restRamp[40] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(32); color: root.restRamp[32] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(24); color: root.restRamp[24] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(16); color: root.restRamp[16] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(8); color: root.restRamp[8] }
        GradientStop { position: 1 - restGradient.span * root.stopAt(0); color: root.restRamp[0] }
    }
    // One layer of waveform bars; the played layer is the same painting clipped to the progress.
    component WaveformBars: Canvas {
        smooth: false
        property bool played: false
        // The same bars in the pair's neon colours, for the kick light.
        property bool neon: false
        onPaint: waveform.paintBars(getContext("2d"), width, height, played, neon)
        // Keep a resize from stretching the previous raster across the new width.
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onVisibleChanged: requestPaint()
        Connections { target: waveform; function onRepaint() { requestPaint() } }
        Connections { target: root; function onPairColorsChanged() { requestPaint() } }
    }
    // A rounded label for BPM and key; a key takes its Camelot hue, a match with the playing track gets a ring.
    component Chip: Rectangle {
        id: chip
        property alias text: chipLabel.text
        property string code: ""
        property bool match: false
        property bool selected: false
        implicitWidth: chipLabel.implicitWidth + 14; implicitHeight: root.compactRows ? 18 : 20; radius: height / 2
        color: selected ? root.panel : code ? root.keyTint(code, root.dark ? .3 : .22) : root.alternate
        // The ring is the text colour, never a key hue, so it cannot be mistaken for a key's tint.
        border.width: match ? 2 : code ? 1 : 0
        border.color: match ? root.fg : root.keyTint(code, .8)
        Label {
            id: chipLabel
            anchors.centerIn: parent; textFormat: Text.PlainText; font.pixelSize: root.fontCaption; font.features: root.tabular
            font.bold: chip.match; color: root.fg
        }
        ToolTip.visible: match && chipHover.hovered; ToolTip.delay: root.tipDelay; ToolTip.text: qsTr("Mixes with the playing track")
        HoverHandler { id: chipHover }
    }
    // Two colours, half of the square each, meeting across its centre at an angle from the track hash.
    // Only the loading layer turns.
    component Backdrop: Canvas {
        property int code: 0
        property real phase: 0
        property color first
        property color second
        readonly property var ramp: root.ramp(first, second)
        readonly property var look: [code, phase, ramp, width, height]
        onLookChanged: requestPaint()
        onPaint: {
            let ctx = getContext("2d"), random = root.seeded(code)
            ctx.reset()
            ctx.beginPath(); ctx.roundedRect(0, 0, width, height, 6, 6); ctx.clip()
            let angle = phase + random() * Math.PI * 2, dx = Math.cos(angle) * width / 2, dy = Math.sin(angle) * height / 2
            let line = ctx.createLinearGradient(width / 2 - dx, height / 2 - dy, width / 2 + dx, height / 2 + dy)
            // Read once: every read of the property copies the whole list.
            let colors = ramp
            for (let i = 0; i <= 64; i += 8) line.addColorStop(root.stopAt(i), colors[i])
            ctx.fillStyle = line
            ctx.fillRect(0, 0, width, height)
        }
    }
    // A record on a backdrop laid out from the track key; the label carries the track's
    // artwork (or the default cover) when there is one, turning with the record while it plays.
    // Until the track is ready the backdrop turns behind a record with a white label.
    component Cover: Rectangle {
        id: cover
        property string seed: ""
        property bool spinning: false
        property bool ready: true
        property string artwork: ""
        // The same picture as a plain square, shown over the whole cover instead of the record.
        property string square: ""
        property bool vinyl: true
        // The label's share of the record: large enough to make the artwork out.
        readonly property real labelSize: .42
        // Nothing loaded: the pair's colours behind a plain record with a white label and no code.
        property bool idle: false
        // A binding at first; the handler takes over from the first change.
        property real reveal: ready ? 1 : 0
        onReadyChanged: {
            revealAnimation.stop()
            if (ready && root.motion) revealAnimation.restart(); else reveal = ready ? 1 : 0
        }
        NumberAnimation { id: revealAnimation; target: cover; property: "reveal"; from: 0; to: 1; duration: 600; easing.type: Easing.InOutQuad }
        readonly property int hash: {
            let h = 7
            for (let i = 0; i < seed.length; i++) h = (h * 31 + seed.charCodeAt(i)) | 0
            return Math.abs(h)
        }
        radius: 6; clip: true; color: "transparent"
        // Always the two colours of the chosen pair; only their layout comes from the track.
        Backdrop { objectName: "coverBackdrop"; anchors.fill: parent; code: cover.hash; first: root.waveRestFoot; second: root.waveRestTop }
        // The backdrop glows on each kick.
        Backdrop {
            objectName: "coverGlow"
            anchors.fill: parent; opacity: root.glow
            code: cover.hash; first: root.peakColor(root.waveRestFoot); second: root.peakColor(root.waveRestTop)
        }
        Backdrop {
            id: loadingBackdrop; objectName: "loadingBackdrop"
            anchors.fill: parent; opacity: cover.idle ? 0 : 1 - cover.reveal
            code: cover.hash; first: root.waveRestFoot; second: root.waveRestTop
            NumberAnimation on phase {
                from: 0; to: Math.PI * 2; duration: 5000; loops: Animation.Infinite
                running: loadingBackdrop.opacity > 0 && loadingBackdrop.visible && root.motion && root.visibility !== Window.Minimized
            }
        }
        Item {
            id: disc
            width: parent.width * .84; height: width; anchors.centerIn: parent
            // Near-black vinyl; the label is darkened so it does not outshine the record.
            Rectangle { anchors.fill: parent; radius: width / 2; color: "#0c0c0e" }
            Rectangle { anchors.centerIn: parent; width: disc.width * cover.labelSize; height: width; radius: width / 2; color: Qt.darker((cover.hash >> 5) % 2 ? root.waveRestFoot : root.waveRestTop, 1.25) }
            // Already cut to a circle by the backend, shown as it is: no tint, no overlay.
            Image {
                objectName: "labelArtwork"
                anchors.centerIn: parent; width: disc.width * cover.labelSize; height: width
                source: cover.artwork; asynchronous: true; mipmap: true
                opacity: status === Image.Ready ? 1 : 0
                Behavior on opacity { enabled: root.motion; NumberAnimation { duration: 300 } }
            }
            Rectangle { objectName: "whiteLabel"; anchors.centerIn: parent; width: disc.width * cover.labelSize; height: width; radius: width / 2; color: "white"; opacity: cover.idle ? 1 : 1 - cover.reveal }
            // A barcode of the track: radial strokes and dots from the label to the rim, laid out
            // from the key hash. Painted once per track; turning the record costs no repaint.
            Canvas {
                objectName: "trackCode"
                anchors.fill: parent
                opacity: cover.idle ? 0 : cover.reveal
                property int code: cover.hash
                onCodeChanged: requestPaint()
                onWidthChanged: requestPaint()
                onPaint: {
                    let ctx = getContext("2d")
                    ctx.reset()
                    let random = root.seeded(code)
                    let centre = width / 2, inner = width * (cover.labelSize / 2 + .02), outer = width * .48
                    // Spans along the radius, 0 at the label and 1 at the rim; the empty one is dots only.
                    let patterns = [[[0, 1]], [[0, .5]], [[.5, 1]], [[.3, .7]], [[0, 1 / 3], [2 / 3, 1]], []]
                    ctx.strokeStyle = ctx.fillStyle = Qt.rgba(1, 1, 1, .6)
                    ctx.lineWidth = Math.max(1, width / 110); ctx.lineCap = "round"
                    // Evenly spread around the record, each nudged within its own slot, so no part
                    // of it is left bare while no two tracks share a layout.
                    let count = 18 + Math.floor(random() * 10), turn = random() * Math.PI * 2
                    for (let i = 0; i < count; i++) {
                        let angle = turn + (i + .15 + random() * .7) / count * Math.PI * 2, dx = Math.cos(angle), dy = Math.sin(angle)
                        let pattern = patterns[Math.floor(random() * patterns.length)]
                        for (let span of pattern) {
                            let from = inner + span[0] * (outer - inner), to = inner + span[1] * (outer - inner)
                            ctx.beginPath(); ctx.moveTo(centre + dx * from, centre + dy * from); ctx.lineTo(centre + dx * to, centre + dy * to); ctx.stroke()
                        }
                        if (pattern.length === 0 || random() < .3) {
                            for (let dots = 1 + Math.floor(random() * 3); dots > 0; dots--) {
                                let radius = inner + random() * (outer - inner)
                                ctx.beginPath(); ctx.arc(centre + dx * radius, centre + dy * radius, ctx.lineWidth * 1.2, 0, Math.PI * 2); ctx.fill()
                            }
                        }
                    }
                }
            }
            NumberAnimation on rotation {
                from: 0; to: 360; duration: 4000; loops: Animation.Infinite
                running: root.motion; paused: running && !cover.spinning
            }
        }
        // View → Vinyl artwork off: the picture itself, square and still, over the record.
        Image {
            objectName: "squareArtwork"
            anchors.fill: parent; fillMode: Image.PreserveAspectCrop
            visible: !cover.vinyl && !cover.idle
            source: visible ? cover.square : ""; asynchronous: true; mipmap: true
            opacity: status === Image.Ready ? 1 : 0
            Behavior on opacity { enabled: root.motion; NumberAnimation { duration: 300 } }
        }
    }
    // The waveform rests in deep, saturated tones and lights up in neon on a kick,
    // foot (raspberry side) to top (blue side). On the dark theme the neon is over
    // twice as bright as the rest, so a kick reads as light, not as a change of hue
    // (a light pastel rest looked lit and the kick looked like it went out), and
    // neither is pastel. On the light theme the kick is the more vivid. No colour is
    // a saturated red, and the rest colours keep 3:1 against the panel. The whole
    // played side lights up, so it is the small luminance step, not a small area,
    // that keeps a kick under the flash thresholds.
    // The pair chosen in View → Colours paints the waveform and the artwork backdrop:
    // rest foot, rest top, neon foot, neon top, per theme.
    property string colorPair: "magenta-blue"
    readonly property var colorPairs: ({
        "magenta-blue": { dark: ["#b8286a", "#3a5fd6", "#ff2fa8", "#1e9bff"], light: ["#ff2187", "#4d77ff", "#ff0094", "#42b1ff"] },
        "green-yellow": { dark: ["#1a8f45", "#a88d0a", "#2bff6e", "#ffe000"], light: ["#069d3e", "#a18606", "#00c43e", "#c1a900"] },
        "purple-orange": { dark: ["#8a2be2", "#b0660e", "#e52eff", "#ffa30a"], light: ["#a94dff", "#ca7208", "#e845ff", "#ef9500"] },
        "cyan-magenta": { dark: ["#0e8597", "#b8286a", "#00e5ff", "#ff2fa8"], light: ["#0795ab", "#ff2187", "#00bacf", "#ff0094"] },
        "crimson-ice": { dark: ["#b52f5c", "#067299", "#ff3399", "#00bbff"], light: ["#f83c7b", "#0892c4", "#ff369a", "#00b5f7"] },
        "gold-chrome": { dark: ["#997206", "#0863bf", "#ffbb00", "#0091ff"], light: ["#ad8107", "#0f86ff", "#d9a002", "#03b4ff"] },
        "violet-gold": { dark: ["#a708c7", "#997706", "#f700ff", "#ffc300"], light: ["#d60aff", "#a98307", "#ff00fe", "#d4a200"] },
        "teal-coral": { dark: ["#068a78", "#a14b27", "#00ffdd", "#ff8533"], light: ["#069985", "#d86738", "#00bfa5", "#ff8a3b"] },
        "emerald-pink": { dark: ["#068c49", "#bd176f", "#00ff80", "#ff14c8"], light: ["#069c51", "#ff0a8c", "#00c362", "#ff00c3"] },
        "jade-raspberry": { dark: ["#068c68", "#b22e6c", "#00ffbb", "#ff3392"], light: ["#069a72", "#ff1c87", "#00c08d", "#ff1288"] },
        "rose-mint": { dark: ["#b82862", "#068c5f", "#ff2ea4", "#00ffaa"], light: ["#fe2e82", "#069b69", "#ff0090", "#00c181"] },
        "lime-violet": { dark: ["#4c8a06", "#a109d9", "#88ff00", "#f700ff"], light: ["#549906", "#cd45ff", "#65be00", "#f93dff"] },
        "acid-ultraviolet": { dark: ["#718205", "#ac0fb8", "#ddff00", "#ef0aff"], light: ["#7e9106", "#ea0afb", "#9cb400", "#ff00ff"] },
        "amber-teal": { dark: ["#995906", "#058787", "#ff9000", "#00ffff"], light: ["#c77408", "#069797", "#fb8e00", "#00bcbc"] },
        "copper-cyan": { dark: ["#9c4f22", "#068599", "#ff822e", "#00ddff"], light: ["#d56a2b", "#0795ac", "#ff872b", "#00bad6"] },
        "blue-orange": { dark: ["#1354ed", "#9c5313", "#0a8dff", "#ff8a14"], light: ["#4c81fe", "#d06d17", "#45afff", "#ff8912"] },
        "sky-lemon": { dark: ["#066a9c", "#857c05", "#00aaff", "#ffee00"], light: ["#0890d3", "#948a06", "#00b3ff", "#b9ac00"] },
        "indigo-lime": { dark: ["#3556db", "#538705", "#338bff", "#99ff00"], light: ["#4d70ff", "#5d9706", "#3db1ff", "#71bd00"] }
    })
    readonly property var pairColors: colorPairs[colorPair][dark ? "dark" : "light"]
    // The browser extension's player panel wears the same pair and theme.
    onPairColorsChanged: desktop.browserLook(pairColors, dark)
    readonly property color waveRestFoot: pairColors[0]
    readonly property color waveRestTop: pairColors[1]
    readonly property color waveNeonFoot: pairColors[2]
    readonly property color waveNeonTop: pairColors[3]
    readonly property var restRamp: ramp(waveRestFoot, waveRestTop)
    readonly property var neonRamp: ramp(waveNeonFoot, waveNeonTop)
    function linear(c) { return c <= .04045 ? c / 12.92 : Math.pow((c + .055) / 1.055, 2.4) }
    function luminance(color) {
        return .2126 * linear(color.r) + .7152 * linear(color.g) + .0722 * linear(color.b)
    }
    function oklch(color) {
        let r = linear(color.r), g = linear(color.g), b = linear(color.b)
        let l = Math.cbrt(.4122214708 * r + .5363325363 * g + .0514459929 * b)
        let m = Math.cbrt(.2119034982 * r + .6806995451 * g + .1073969566 * b)
        let s = Math.cbrt(.0883024619 * r + .2817188376 * g + .6299787005 * b)
        let A = 1.9779984951 * l - 2.428592205 * m + .4505937099 * s, B = .0259040371 * l + .7827717662 * m - .808675766 * s
        return {light: .2104542553 * l + .793617785 * m - .0040720468 * s, chroma: Math.hypot(A, B), hue: Math.atan2(B, A), luminance: luminance(color)}
    }
    // The way from one colour to the other in 65 steps, blended in OKLCH instead of RGB, which greys
    // between far hues. It turns through a middle hue: the nearer one, or for nearly opposite colours the
    // one closer to violet-blue, so green and pink do not meet in mustard. The farther the hues, the
    // calmer the middle. Luminance runs straight between the ends, so whatever contrast and flash
    // limits both ends keep, every step keeps. popup.js has the same function.
    function ramp(first, second) {
        function encode(c) {
            c = Math.max(0, Math.min(1, c))
            return c <= .0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - .055
        }
        const full = Math.PI * 2
        function wrap(angle) { return angle - full * Math.round(angle / full) }
        let from = oklch(first), to = oklch(second), turn = wrap(to.hue - from.hue)
        if (Math.abs(turn) > full * 140 / 360 && Math.abs(wrap(from.hue + turn / 2 - full * .75)) > full / 4) turn -= full * Math.sign(turn)
        let dip = .5 * Math.min(1, Math.abs(turn) / Math.PI) ** 2, steps = []
        for (let i = 0; i <= 64; i++) {
            let t = i / 64, hue = from.hue + turn * t, L = from.light + (to.light - from.light) * t, Y = from.luminance + (to.luminance - from.luminance) * t
            let C = (from.chroma + (to.chroma - from.chroma) * t) * (1 - dip * 4 * t * (1 - t)), A = C * Math.cos(hue), B = C * Math.sin(hue)
            let l = (L + .3963377774 * A + .2158037573 * B) ** 3, m = (L - .1055613458 * A - .0638541728 * B) ** 3, s = (L - .0894841775 * A - 1.291485548 * B) ** 3
            let r = 4.0767416621 * l - 3.3077115913 * m + .2309699292 * s, g = -1.2684380046 * l + 2.6097574011 * m - .3413193965 * s
            let b = -.0041960863 * l - .7034186147 * m + 1.707614701 * s, scale = Y / (.2126 * r + .7152 * g + .0722 * b)
            r *= scale; g *= scale; b *= scale
            // Outside sRGB: towards the grey of the same luminance until it fits.
            let low = Math.min(r, g, b), high = Math.max(r, g, b), fit = Math.min(1, low < 0 ? Y / (Y - low) : 1, high > 1 ? (1 - Y) / (high - Y) : 1)
            steps.push(Qt.rgba(encode(Y + (r - Y) * fit), encode(Y + (g - Y) * fit), encode(Y + (b - Y) * fit), 1))
        }
        return steps
    }
    // Where step i of a ramp sits along a gradient: the two colours stay pure on 27 % at each end and turn
    // in the 45 % between, fastest through the middle hue, which only joins them. popup.js has the same function.
    function stopAt(i) {
        let u = i / 32 - 1
        return .5 + .1125 * (u + u ** 5)
    }
    // The same hue, more saturated and lighter: a kick makes a colour glow without
    // washing it out. A red (from 70 % of linear R+G+B) only lightens, and less, so
    // the bordeaux end stays under the WCAG 2.3.1 red-flash threshold. Bright hues
    // (green, yellow, cyan) gain luminance fast, so their step is scaled back to keep
    // the change under the 0.1 general-flash threshold.
    function peakColor(value) {
        let color = Qt.color(value)  // Artwork tones may be colour names as text.
        let r = linear(color.r), g = linear(color.g), b = linear(color.b)
        if (r / Math.max(1e-6, r + g + b) >= .7)
            return Qt.hsla(color.hslHue, color.hslSaturation, Math.min(1, color.hslLightness + (dark ? .02 : .03)), 1)
        let saturation = Math.min(1, color.hslSaturation + .3), lightness = Math.min(1, color.hslLightness + (dark ? .06 : .08))
        let gain = luminance(Qt.hsla(color.hslHue, saturation, lightness, 1)) - luminance(color), t = gain > .08 ? .08 / gain : 1
        return Qt.hsla(color.hslHue, color.hslSaturation + (saturation - color.hslSaturation) * t,
                       color.hslLightness + (lightness - color.hslLightness) * t, 1)
    }
    // mulberry32: the same seed always gives the same sequence, so a track always draws the same.
    function seeded(state) {
        state |= 0
        return function() {
            state = (state + 0x6D2B79F5) | 0
            let t = Math.imul(state ^ (state >>> 15), 1 | state)
            t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
            return ((t ^ (t >>> 14)) >>> 0) / 4294967296
        }
    }
    function bpmText(bpm) { return String(Math.round(bpm * 10) / 10) }
    component FolderIcon: ColorImage {
        property bool selected: false
        width: 16; height: 16; sourceSize: Qt.size(16, 16); source: "icons/folder.svg"
        color: selected ? root.rowSelectionText : root.muted
    }

    ColumnLayout {
        anchors.fill: parent; spacing: 0
        enabled: desktop.ready && !root.shuttingDown
        SplitView {
            Layout.fillWidth: true; Layout.fillHeight: true
            orientation: Qt.Horizontal
            // A thin line between the sidebar and the tracks, lit while dragged or hovered;
            // a double click puts the sidebar back to its default width.
            handle: Item {
                objectName: "sidebarWidthHandle"
                implicitWidth: 6; implicitHeight: 6
                Rectangle {
                    anchors.horizontalCenter: parent.horizontalCenter; width: 1; height: parent.height
                    color: parent.SplitHandle.pressed || parent.SplitHandle.hovered ? root.accent : root.alternate
                }
                TapHandler { onDoubleTapped: sidebar.SplitView.preferredWidth = 220 }
            }
            ColumnLayout {
                id: sidebar
                visible: root.sidebarVisible
                spacing: 0
                SplitView.preferredWidth: root.sidebarWidth; SplitView.minimumWidth: 160
                SplitView.maximumWidth: Math.max(160, root.width - 520)
                TextField {
                    id: sidebarFilter; objectName: "sidebarFilter"
                    Layout.fillWidth: true; Layout.margins: 6; Layout.bottomMargin: 2
                    placeholderText: qsTr("Filter playlists and folders")
                    background: Rectangle {
                        implicitHeight: 30; radius: 6; color: root.bg
                        border.color: sidebarFilter.activeFocus ? root.accent : root.alternate
                    }
                    Keys.onEscapePressed: event => { text = ""; event.accepted = true }
                    Keys.onDownPressed: playlistList.forceActiveFocus()
                    Accessible.name: placeholderText
                }
                SplitView {
                    id: sidebarSections
                    Layout.fillWidth: true; Layout.fillHeight: true
                    orientation: Qt.Vertical
                    readonly property int handleSize: 6
                    readonly property int headerSize: 30
                    readonly property real available: Math.max(0, height - handleSize)
                    readonly property bool bothOpen: root.sectionOpen("playlists") && root.sectionOpen("folders")
                    readonly property real playlistHeight: bothOpen ? Math.round(available * root.sidebarSplit)
                        : root.sectionOpen("playlists") ? available - headerSize : headerSize
                    function applyRatio() {
                        if (!resizing && playlistsPane) playlistsPane.SplitView.preferredHeight = playlistHeight
                    }
                    onPlaylistHeightChanged: applyRatio()
                    onResizingChanged: if (!resizing && bothOpen && available > 0) root.sidebarSplit = playlistsPane.height / available
                    Component.onCompleted: applyRatio()
                    handle: Item {
                        objectName: "sidebarSectionHandle"
                        implicitHeight: sidebarSections.handleSize
                        enabled: sidebarSections.bothOpen
                        Rectangle {
                            anchors.verticalCenter: parent.verticalCenter; height: 1; width: parent.width
                            color: parent.enabled && (parent.SplitHandle.pressed || parent.SplitHandle.hovered) ? root.accent : root.alternate
                        }
                        TapHandler { onDoubleTapped: root.sidebarSplit = .5 }
                    }
                    ColumnLayout {
                        id: playlistsPane
                        spacing: 0
                        SplitView.minimumHeight: sidebarSections.headerSize
                        SplitView.maximumHeight: root.sectionOpen("playlists") ? Infinity : sidebarSections.headerSize
                        SidebarHeader { Layout.fillWidth: true; Layout.preferredHeight: sidebarSections.headerSize; objectName: "playlistsHeader"; section: "playlists"; text: qsTr("Playlists"); menu: playlistsSectionMenu }
                        ListView {
                            id: playlistList; objectName: "playlistList"
                            visible: root.sectionOpen("playlists")
                            Layout.fillWidth: true; Layout.fillHeight: true
                            clip: true; keyNavigationEnabled: true; activeFocusOnTab: true
                            currentIndex: -1
                            // The outline marks the keyboard's row only while the keyboard moves in the list, not after a click.
                            property bool keyboardFocus: false
                            onActiveFocusChanged: if (!activeFocus) keyboardFocus = false
                            model: desktop.playlists.filter(p => root.sidebarMatch(p.title))
                            onModelChanged: root.selectedPlaylists = root.selectedPlaylists.filter(s => model.some(p => p.source === s && !p.pending))
                            ScrollBar.vertical: ScrollBar {}
                            Keys.onReturnPressed: if (currentItem) currentItem.open()
                            Keys.onEnterPressed: if (currentItem) currentItem.open()
                            Keys.onSpacePressed: if (currentItem) root.selectPlaylist(currentItem.modelData.source, Qt.ControlModifier)
                            Keys.onPressed: event => {
                                keyboardFocus = true
                                if (!(event.modifiers & Qt.ShiftModifier) || ![Qt.Key_Up, Qt.Key_Down].includes(event.key)) return
                                const start = Math.max(0, currentIndex)
                                if (!root.playlistAnchor && model[start]) root.playlistAnchor = model[start].source
                                currentIndex = Math.max(0, Math.min(count - 1, start + (event.key === Qt.Key_Up ? -1 : 1)))
                                if (currentItem) root.selectPlaylist(currentItem.modelData.source, event.modifiers)
                                event.accepted = true
                            }
                            Keys.onMenuPressed: if (currentItem) root.playlistMenuAt(currentItem.modelData.source)
                            delegate: ItemDelegate {
                                id: playlistItem
                                objectName: "playlist-" + modelData.source
                                required property var modelData
                                required property int index
                                readonly property bool local: modelData.source.startsWith("local-playlist:")
                                // A playlist still importing is listed at once, with a spinner; it opens when saved.
                                readonly property bool pending: !!modelData.pending
                                // Spotify, TIDAL, YouTube or YouTube Music: its own mark; SoundCloud and local keep theirs.
                                readonly property string provider: !local && !pending && root.providerNames[modelData.provider] ? modelData.provider : ""
                                readonly property string kindName: provider ? root.providerKind(modelData)
                                    : local ? qsTr("Local playlist") : qsTr("SoundCloud playlist")
                                // A press held long enough on a touch screen opens the menu, never the playlist too.
                                property bool held: false
                                width: ListView.view.width; height: 28
                                padding: 0; leftPadding: 10; rightPadding: 8
                                highlighted: root.selectedPlaylists.length ? root.selectedPlaylists.includes(modelData.source) : modelData.source === desktop.view.source
                                background: Rectangle {
                                    color: playlistItem.highlighted ? root.rowSelection : playlistItem.hovered ? root.hoverSurface : "transparent"
                                    border.width: playlistDrop.containsDrag || (playlistItem.ListView.isCurrentItem && playlistList.activeFocus && playlistList.keyboardFocus) ? 2 : 0
                                    border.color: playlistItem.highlighted ? root.rowSelectionText : root.accent
                                }
                                contentItem: RowLayout {
                                    spacing: 6
                                    // One 21 px slot for every mark, the smallest Spotify allows, so names line up.
                                    Item {
                                        objectName: "playlistMark"
                                        visible: !playlistItem.pending
                                        Layout.preferredWidth: 21; Layout.preferredHeight: 21
                                        ColorImage {
                                            anchors.centerIn: parent
                                            readonly property int size: playlistItem.provider ? 21 : 14
                                            width: size; height: size; sourceSize: Qt.size(size, size)
                                            source: playlistItem.provider ? "icons/provider-" + playlistItem.provider + ".svg"
                                                  : playlistItem.local ? "icons/playlist.svg" : "icons/cloud.svg"
                                            color: playlistItem.provider ? root.brandMono(playlistItem.highlighted, playlistItem.provider)
                                                 : playlistItem.highlighted ? root.rowSelectionText : root.muted
                                        }
                                        HoverHandler { id: markHover }
                                        ToolTip.visible: markHover.hovered; ToolTip.delay: root.tipDelay; ToolTip.text: playlistItem.kindName
                                        Accessible.role: Accessible.Graphic; Accessible.name: playlistItem.kindName
                                    }
                                    // TIDAL's mark is always shown with its name.
                                    Label {
                                        visible: playlistItem.provider === "tidal"
                                        text: "TIDAL"; font.pixelSize: root.fontSmall; font.weight: Font.Bold; font.letterSpacing: 1
                                        color: root.brandMono(playlistItem.highlighted, "tidal")
                                    }
                                    BusyIndicator {
                                        visible: playlistItem.pending && !modelData.waiting; running: visible
                                        implicitWidth: 16; implicitHeight: 16; padding: 0
                                        palette.dark: playlistItem.highlighted ? root.rowSelectionText : root.accent
                                    }
                                    Label { Layout.fillWidth: true; text: modelData.title; textFormat: Text.PlainText; elide: Text.ElideRight; color: playlistItem.highlighted ? root.rowSelectionText : root.fg }
                                    Label {
                                        visible: !!modelData.waiting; text: qsTr("waiting"); font.pixelSize: root.fontCaption; color: root.muted
                                    }
                                    Label {
                                        objectName: "playlistCount"
                                        visible: !playlistItem.pending && modelData.count !== undefined
                                        text: modelData.count !== undefined ? modelData.count : ""
                                        font.pixelSize: root.fontCaption; font.features: root.tabular
                                        color: playlistItem.highlighted ? root.rowSelectionText : root.muted
                                    }
                                }
                                Accessible.name: modelData.title + ", " + (modelData.waiting ? qsTr("waiting") : kindName)
                                function open() { if (!pending) root.selectPlaylist(modelData.source, 0) }
                                property int modifiers: 0
                                TapHandler {
                                    onPressedChanged: if (pressed) playlistItem.modifiers = point.modifiers
                                }
                                onPressed: held = false
                                onClicked: {
                                    playlistList.currentIndex = index
                                    playlistList.forceActiveFocus()
                                    playlistList.keyboardFocus = false
                                    if (held) held = false
                                    else if (!pending) root.selectPlaylist(modelData.source, modifiers)
                                }
                                onPressAndHold: { held = true; root.playlistMenuAt(modelData.source) }
                                TapHandler { acceptedButtons: Qt.RightButton; onTapped: root.playlistMenuAt(playlistItem.modelData.source) }
                                // The same local-first action serves the context menu and a drop.
                                DropArea {
                                    id: playlistDrop
                                    anchors.fill: parent; keys: [root.trackDragKey]
                                    enabled: root.canSendToPlaylist(playlistItem.modelData)
                                    onDropped: drop => { desktop.addToPlaylist(playlistItem.modelData.source); drop.accept(Qt.CopyAction) }
                                }
                            }
                            footer: Column {
                                width: playlistList.width
                                AddButton { buttonName: "addPlaylist"; text: addPlaylistAction.text; onAdd: desktop.action("dig") }
                                Label {
                                    width: parent.width; padding: 8
                                    visible: playlistList.count === 0
                                    wrapMode: Text.WordWrap; horizontalAlignment: Text.AlignHCenter; color: root.muted
                                    text: desktop.playlists.length > 0 ? qsTr("No playlists match the filter.") : qsTr("No playlists yet. Add a SoundCloud or YouTube link, or a playlist CSV file, to start digging.")
                                }
                            }
                        }
                    }
                    Item {
                        SplitView.fillHeight: true; SplitView.minimumHeight: sidebarSections.headerSize
                        SplitView.maximumHeight: root.sectionOpen("folders") ? Infinity : sidebarSections.headerSize
                        ColumnLayout {
                            anchors.fill: parent; spacing: 0
                            SidebarHeader { Layout.fillWidth: true; Layout.preferredHeight: sidebarSections.headerSize; objectName: "foldersHeader"; section: "folders"; text: qsTr("Folders"); menu: foldersSectionMenu }
                            ScrollView {
                                id: foldersScroll; objectName: "foldersScroll"
                                visible: root.sectionOpen("folders")
                                Layout.fillWidth: true; Layout.fillHeight: true
                                clip: true; contentWidth: availableWidth
                                Column {
                                    width: foldersScroll.availableWidth
                                    Repeater {
                                        model: desktop.directoryRoots
                                        Column {
                                            id: folderRoot
                                            required property var modelData
                                            width: parent.width
                                            // Device rows, live device pins and pins on a device carry a route token: their tree
                                            // is read only on request, one level at a time. Detached pins and roots on a missing
                                            // device are never read at all.
                                            readonly property string token: modelData.token || ""
                                            readonly property string rowState: modelData.state || ""
                                            readonly property bool inactive: rowState === "detached" || rowState === "unavailable"
                                            readonly property bool managed: token !== "" && !inactive
                                            // Every sidebar update rebuilds these rows; the key carries a row's unfolding and focus over.
                                            readonly property string key: modelData.key || modelData.kind + ":" + modelData.path
                                            readonly property string rowName: modelData.kind === "custom" ? modelData.path
                                                : modelData.kind === "device" ? "device-" + modelData.path : modelData.kind
                                            property int branches: 0
                                            property bool awaiting: false
                                            property bool expanded: false
                                            readonly property var treeModel: managed ? (branches, desktop.directoryModelFor(token)) : desktop.directoryModel
                                            readonly property bool loaded: !managed || (branches, desktop.directoryLoaded(modelData.path, token))
                                            readonly property bool expandable: {
                                                if (inactive) return false
                                                // An unread device folder may have subfolders until its listing says otherwise.
                                                if (managed) return !loaded || (branches, desktop.directoryHasChildren(modelData.path, token))
                                                // Refresh after Qt's background directory enumeration.
                                                const revision = desktop.directoryModel.revision
                                                return desktop.directoryHasChildren(modelData.path)
                                            }
                                            readonly property string name: modelData.kind === "downloads" ? qsTr("Downloads")
                                                : modelData.kind === "music" ? qsTr("Music")
                                                : modelData.kind === "device" && modelData.name ? modelData.name
                                                : modelData.path.split(/[\\/]/).filter(p => p).pop() || modelData.path
                                            visible: {
                                                if (root.sidebarMatch(name)) return true
                                                if (inactive) return false
                                                if (managed) return (branches, desktop.folderMatches(desktop.directoryIndex(modelData.path, token), root.sidebarQuery))
                                                const revision = desktop.directoryModel.revision
                                                return desktop.folderMatches(desktop.directoryIndex(modelData.path), root.sidebarQuery)
                                            }
                                            Component.onCompleted: {
                                                expanded = !!root.expandedFolders[key] && loaded && expandable
                                                if (root.folderFocusKey === key && root.folderFocusDropped())
                                                    Qt.callLater(() => rootItem.forceActiveFocus(Qt.TabFocusReason))
                                            }
                                            onExpandedChanged: root.expandedFolders[key] = expanded
                                            onExpandableChanged: if (!expandable) expanded = false
                                            function unfold() {
                                                if (!loaded) { awaiting = true; desktop.expandDirectory(modelData.path, token) }
                                                else if (expandable) expanded = true
                                            }
                                            Connections {
                                                target: desktop
                                                enabled: folderRoot.managed
                                                function onDirectoryBranchLoaded(path, token) {
                                                    if (token !== folderRoot.token) return
                                                    folderRoot.branches++
                                                    if (path === folderRoot.modelData.path) {
                                                        if (folderRoot.awaiting) folderRoot.expanded = folderRoot.expandable
                                                        folderRoot.awaiting = false
                                                    } else directoryTree.branchLoaded(path)
                                                }
                                            }
                                            // The name opens the folder; one whose music is all in folders below also unfolds them.
                                            function open() {
                                                if (inactive) return
                                                desktop.openFolder(modelData.path, 0, token)
                                                if (!managed && expandable && desktop.folderNeedsExpand(modelData.path)) expanded = true
                                            }
                                            ItemDelegate {
                                                id: rootItem
                                                objectName: "root-" + folderRoot.rowName
                                                property bool held: false
                                                width: parent.width; height: 28
                                                padding: 0; leftPadding: 6; rightPadding: 8
                                                focusPolicy: Qt.StrongFocus
                                                // The same path can be a detached pin and a live foreign device: only the opened route lights.
                                                highlighted: !folderRoot.inactive && root.folderView && desktop.samePath(desktop.folder.path, folderRoot.modelData.path)
                                                    && (desktop.folder.token || "") === folderRoot.token
                                                readonly property color focusRingColor: highlighted ? root.rowSelectionText : root.accent
                                                background: Rectangle {
                                                    color: rootItem.highlighted ? root.rowSelection : rootItem.hovered ? root.hoverSurface : "transparent"
                                                }
                                                contentItem: RowLayout {
                                                    spacing: 4
                                                    // The chevron's place stays empty without subfolders, so every name lines up.
                                                    Item {
                                                        implicitWidth: 20; implicitHeight: 20
                                                        FlatButton {
                                                            objectName: "expand-" + folderRoot.modelData.kind
                                                            anchors.fill: parent; padding: 0
                                                            enabled: folderRoot.expandable; visible: enabled
                                                            text: folderRoot.expanded ? qsTr("Collapse") : qsTr("Expand")
                                                            icon.source: "icons/chevron.svg"; icon.width: 10; icon.height: 10
                                                            icon.color: rootItem.highlighted ? root.rowSelectionText : root.muted
                                                            rotation: folderRoot.expanded ? 90 : 0
                                                            focusPolicy: Qt.NoFocus
                                                            Accessible.name: text + " " + folderRoot.name
                                                            onClicked: if (folderRoot.expanded) folderRoot.expanded = false; else folderRoot.unfold()
                                                        }
                                                    }
                                                    FolderIcon {
                                                        objectName: "rootIcon"
                                                        source: folderRoot.modelData.kind === "device" ? "icons/drive.svg" : "icons/folder.svg"
                                                        selected: rootItem.highlighted
                                                        color: folderRoot.inactive ? root.disabledFg : selected ? root.rowSelectionText : root.muted
                                                    }
                                                    Label {
                                                        Layout.fillWidth: true; text: folderRoot.name
                                                        textFormat: Text.PlainText; elide: Text.ElideMiddle
                                                        color: folderRoot.inactive ? root.disabledFg : rootItem.highlighted ? root.rowSelectionText : root.fg
                                                    }
                                                    Label {
                                                        objectName: "rootStatus"
                                                        visible: folderRoot.inactive; text: rootItem.status
                                                        textFormat: Text.PlainText; font.pixelSize: root.fontSmall; color: root.muted
                                                    }
                                                    FolderCount { visible: rootItem.highlighted }
                                                    PinMark {
                                                        visible: folderRoot.modelData.kind === "custom"; selected: rootItem.highlighted
                                                        color: folderRoot.inactive ? root.disabledFg : selected ? root.rowSelectionText : root.muted
                                                    }
                                                }
                                                readonly property string status: folderRoot.modelData.kind === "device" ? qsTr("Device")
                                                    : folderRoot.inactive ? qsTr("Not connected") : ""
                                                ToolTip.visible: hovered; ToolTip.delay: root.tipDelay
                                                ToolTip.text: folderRoot.modelData.path + (folderRoot.inactive ? " — " + status : "")
                                                Accessible.name: folderRoot.name + (status ? ", " + status : "")
                                                Accessible.description: folderRoot.modelData.path
                                                onActiveFocusChanged: if (activeFocus) { root.folderFocusKey = folderRoot.key; root.revealInSidebar(rootItem, foldersScroll.contentItem) }
                                                onPressed: held = false
                                                onClicked: {
                                                    if (held) held = false
                                                    else folderRoot.open()
                                                }
                                                onPressAndHold: { held = true; root.folderMenuAt(folderRoot.modelData.path, folderRoot.modelData) }
                                                Keys.onReturnPressed: folderRoot.open()
                                                Keys.onEnterPressed: folderRoot.open()
                                                Keys.onRightPressed: folderRoot.unfold()
                                                Keys.onLeftPressed: folderRoot.expanded = false
                                                // A keyboard move, so the focus ring shows on the row it reaches.
                                                Keys.onDownPressed: nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                                                Keys.onUpPressed: nextItemInFocusChain(false).forceActiveFocus(Qt.TabFocusReason)
                                                Keys.onMenuPressed: root.folderMenuAt(folderRoot.modelData.path, folderRoot.modelData)
                                                TapHandler { acceptedButtons: Qt.RightButton; onTapped: root.folderMenuAt(folderRoot.modelData.path, folderRoot.modelData) }
                                            }
                                            TreeView {
                                                id: directoryTree
                                                objectName: "directoryTree-" + folderRoot.rowName
                                                width: parent.width
                                                // Like the playlist list: the outline shows while the keyboard moves, not after a click.
                                                property bool keyboardFocus: false
                                                onActiveFocusChanged: if (!activeFocus) keyboardFocus = false
                                                Keys.onPressed: event => { keyboardFocus = true; event.accepted = false }
                                                // As tall as its rows: the Folders pane scrolls, never the tree inside it.
                                                height: visible ? contentHeight : 0
                                                visible: folderRoot.expanded && folderRoot.expandable && !!model
                                                interactive: false; activeFocusOnTab: true
                                                clip: true; model: folderRoot.treeModel
                                                rootIndex: folderRoot.managed ? (folderRoot.branches, desktop.directoryIndex(folderRoot.modelData.path, folderRoot.token))
                                                    : (desktop.directoryModel.revision, desktop.directoryIndex(folderRoot.modelData.path))
                                                editTriggers: TableView.NoEditTriggers
                                                selectionBehavior: TableView.SelectRows
                                                selectionModel: ItemSelectionModel { model: directoryTree.model }
                                                // Unfold requested branches when their children become available.
                                                property var requested: ({})
                                                function request(path) {
                                                    requested[path] = true
                                                    desktop.expandDirectory(path, folderRoot.token)
                                                }
                                                function branchLoaded(path) {
                                                    if (!requested[path]) return
                                                    delete requested[path]
                                                    const row = rowAtIndex(desktop.directoryIndex(path, folderRoot.token))
                                                    if (row >= 0) expand(row)
                                                }
                                                columnWidthProvider: column => column === 0 ? width : 0
                                                // The sidebar filter hides folders whose names (and those below, as far as read) miss it.
                                                rowHeightProvider: row => !root.sidebarQuery || desktop.folderMatches(index(row, 0), root.sidebarQuery) ? 28 : 0
                                                Connections { target: root; function onSidebarQueryChanged() { directoryTree.forceLayout() } }
                                                onCurrentRowChanged: if (activeFocus && currentDelegate()) root.revealInSidebar(currentDelegate(), foldersScroll.contentItem)
                                                delegate: TreeViewDelegate {
                                                    id: directoryDelegate
                                                    objectName: "directory-" + filePath
                                                    required property string fileName
                                                    required property string filePath
                                                    property bool held: false
                                                    implicitWidth: directoryTree.width; implicitHeight: 28
                                                    // Highlight follows the loaded view, not the tree's own selection,
                                                    // so opening a playlist clears the folder highlight.
                                                    highlighted: root.folderView && desktop.samePath(desktop.folder.path, filePath)
                                                        && (desktop.folder.token || "") === folderRoot.token
                                                    readonly property bool loaded: !folderRoot.managed || (folderRoot.branches, desktop.directoryLoaded(filePath, folderRoot.token))
                                                    // Children sit one step right of the root row's chevron and share its icon.
                                                    leftMargin: 24; indentation: 16; spacing: 4
                                                    indicator: Item {
                                                        x: directoryDelegate.leftMargin + directoryDelegate.depth * directoryDelegate.indentation
                                                        y: (directoryDelegate.height - height) / 2
                                                        implicitWidth: 16; implicitHeight: 28
                                                        ColorImage {
                                                            anchors.centerIn: parent; width: 10; height: 10; sourceSize: Qt.size(10, 10)
                                                            source: "icons/chevron.svg"; rotation: directoryDelegate.expanded ? 90 : 0
                                                            color: directoryDelegate.highlighted ? root.rowSelectionText : root.muted
                                                        }
                                                    }
                                                    // An unread device folder may have subfolders: in the indicator's place (which the
                                                    // delegate hides without children) a chevron asks for its listing.
                                                    Item {
                                                        objectName: "pendingIndicator"
                                                        visible: !directoryDelegate.loaded
                                                        x: directoryDelegate.leftMargin + directoryDelegate.depth * directoryDelegate.indentation
                                                        width: 16; height: 28
                                                        TapHandler { gesturePolicy: TapHandler.WithinBounds; onTapped: directoryTree.request(directoryDelegate.filePath) }
                                                        ColorImage {
                                                            anchors.centerIn: parent; width: 10; height: 10; sourceSize: Qt.size(10, 10)
                                                            source: "icons/chevron.svg"
                                                            color: directoryDelegate.highlighted ? root.rowSelectionText : root.muted
                                                        }
                                                    }
                                                    background: Rectangle {
                                                        color: directoryDelegate.highlighted ? root.rowSelection : directoryDelegate.hovered ? root.hoverSurface : root.bg
                                                        border.width: directoryDelegate.current && directoryTree.activeFocus && directoryTree.keyboardFocus ? 2 : 0
                                                        border.color: directoryDelegate.highlighted ? root.rowSelectionText : root.accent
                                                    }
                                                    contentItem: RowLayout {
                                                        spacing: 6
                                                        FolderIcon { selected: directoryDelegate.highlighted }
                                                        Label { Layout.fillWidth: true; text: directoryDelegate.fileName; textFormat: Text.PlainText; elide: Text.ElideRight; color: directoryDelegate.highlighted ? root.rowSelectionText : root.fg }
                                                        FolderCount { visible: directoryDelegate.highlighted }
                                                        PinMark {
                                                            visible: (desktop.pinnedFolders, desktop.isPinned(directoryDelegate.filePath))
                                                            selected: directoryDelegate.highlighted
                                                        }
                                                    }
                                                    palette.windowText: highlighted ? root.rowSelectionText : root.fg
                                                    onExpandedChanged: if (expanded && !folderRoot.managed) Qt.callLater(() => { if (expanded) desktop.expandDirectory(filePath) })
                                                    onHasChildrenChanged: if (!folderRoot.managed && hasChildren && directoryTree.requested[filePath])
                                                        Qt.callLater(directoryTree.branchLoaded, filePath)
                                                    Accessible.name: fileName
                                                    Accessible.description: filePath
                                                    // The chevron unfolds (TreeViewDelegate handles it); the name opens, and a folder
                                                    // whose music is all in folders below also unfolds them.
                                                    function open() {
                                                        desktop.openFolder(filePath, 0, folderRoot.token)
                                                        if (!expanded && desktop.folderNeedsExpand(filePath, folderRoot.token)) {
                                                            if (hasChildren) directoryTree.expand(row)
                                                            else directoryTree.request(filePath)
                                                        }
                                                    }
                                                    onPressed: held = false
                                                    onClicked: {
                                                        directoryTree.selectionModel.setCurrentIndex(directoryTree.index(row, 0), ItemSelectionModel.NoUpdate)
                                                        directoryTree.forceActiveFocus()
                                                        if (held) held = false
                                                        else open()
                                                    }
                                                    onPressAndHold: { held = true; root.folderMenuAt(filePath, null, folderRoot.token) }
                                                    TapHandler { acceptedButtons: Qt.RightButton; onTapped: root.folderMenuAt(directoryDelegate.filePath, null, folderRoot.token) }
                                                }
                                                function currentDelegate() { return currentRow >= 0 ? itemAtCell(Qt.point(0, currentRow)) : null }
                                                Keys.onReturnPressed: if (currentDelegate()) currentDelegate().open()
                                                Keys.onEnterPressed: if (currentDelegate()) currentDelegate().open()
                                                Keys.onRightPressed: event => {
                                                    const item = currentDelegate()
                                                    if (item && !item.loaded) request(item.filePath)
                                                    else event.accepted = false
                                                }
                                                Keys.onMenuPressed: if (currentDelegate()) root.folderMenuAt(currentDelegate().filePath, null, folderRoot.token)
                                            }
                                        }
                                    }
                                    AddButton { buttonName: "addFolder"; text: qsTr("Add folder…"); onAdd: folderDialog.open() }
                                }
                            }
                        }
                        // Folders dropped here from the file manager are added like Add folder… does.
                        DropArea {
                            id: folderDrop; objectName: "folderDrop"
                            anchors.fill: parent; keys: ["text/uri-list"]
                            onEntered: drag => {
                                if (root.ownDrag(drag) || !drag.urls.every(url => url.toString().startsWith("file:"))) drag.accepted = false
                            }
                            onDropped: drop => {
                                for (let url of drop.urls) desktop.addFolder(url.toString())
                                drop.acceptProposedAction()
                            }
                            Rectangle { anchors.fill: parent; color: "transparent"; border.color: root.accent; border.width: 2; visible: folderDrop.containsDrag }
                        }
                    }
                }
                RowLayout {
                    visible: root.folderView && desktop.folder.total > 250
                    Layout.leftMargin: 6; Layout.rightMargin: 6; spacing: 0
                    FlatButton { icon.source: "icons/chevron.svg"; icon.width: 10; icon.height: 10; icon.color: enabled ? root.muted : root.disabledFg; rotation: 180; implicitWidth: 24; implicitHeight: 24; text: qsTr("Previous page"); enabled: desktop.folder.offset > 0; onClicked: desktop.openFolder(desktop.folder.path, Math.max(0, desktop.folder.offset-250), desktop.folder.token || "") }
                    Label { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; color: root.muted; font.pixelSize: root.fontCaption; text: (desktop.folder.offset + 1) + "–" + Math.min(desktop.folder.offset + 250, desktop.folder.total) + " / " + desktop.folder.total }
                    FlatButton { icon.source: "icons/chevron.svg"; icon.width: 10; icon.height: 10; icon.color: enabled ? root.muted : root.disabledFg; implicitWidth: 24; implicitHeight: 24; text: qsTr("Next page"); enabled: desktop.folder.offset + 250 < desktop.folder.total; onClicked: desktop.openFolder(desktop.folder.path, desktop.folder.offset+250, desktop.folder.token || "") }
                }
            }
            ColumnLayout {
                SplitView.fillWidth: true; SplitView.minimumWidth: 0
            Rectangle {
                id: player
                // Low until the first playback, so the track list has the room; then it grows once and keeps
                // its height and its lines, also after Stop. A little taller on tall windows, so the waveform
                // is not squashed flat.
                property bool grown: false
                readonly property bool wanted: root.loaded || !!desktop.loadingTrackKey
                onWantedChanged: grown = true
                property real growth: grown ? 1 : 0
                Behavior on growth { enabled: root.motion; NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                readonly property int fullHeight: Math.round(Math.max(184, Math.min(300, root.height * .3)))
                Layout.fillWidth: true; Layout.preferredHeight: Math.round(96 + (fullHeight - 96) * growth)
                Layout.rightMargin: root.edge
                color: root.panel; radius: 6
                RowLayout {
                    anchors.fill: parent; anchors.margins: 10; spacing: 12
                    Cover {
                        objectName: "cover"
                        // Transport controls come first; the artwork shrinks to the room the panel can spare,
                        // down to 72 px, and goes only below a 480 px panel.
                        visible: player.width >= 480
                        idle: !root.loaded && !desktop.loadingTrackKey
                        readonly property real side: Math.min(player.height - 20, Math.max(72, (player.width - 440) * .8))
                        Layout.preferredWidth: side; Layout.preferredHeight: side; Layout.alignment: Qt.AlignVCenter
                        seed: desktop.loadingTrackKey || desktop.audioKey
                        spinning: desktop.playing && !desktop.loadingTrackKey
                        ready: !desktop.loadingTrackKey && waveform.ready
                        artwork: desktop.artwork
                        square: desktop.loadingTrackKey ? "" : desktop.artworkSquare
                        vinyl: root.vinylArtwork
                    }
                ColumnLayout {
                    Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumWidth: 0; spacing: 6
                    ColumnLayout {
                        visible: player.grown; spacing: 2; Layout.fillWidth: true; Layout.minimumWidth: 0
                        Label {
                            objectName: "nowPlayingTitle"
                            Layout.fillWidth: true; Layout.minimumWidth: 0
                            text: desktop.nowPlaying.name || desktop.audio.title || ""
                            textFormat: Text.PlainText; elide: Text.ElideRight; font.pixelSize: root.fontTitle; font.bold: true
                        }
                        // BPM and key sit right after the artist, where the eye already is.
                        RowLayout {
                            objectName: "nowPlayingDetails"
                            Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredHeight: keyChip.implicitHeight; spacing: 6
                            Label {
                                // Up to its own width, giving way (elided) before the chips do.
                                Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.maximumWidth: Math.ceil(implicitWidth)
                                visible: text.length > 0; text: desktop.nowPlaying.artist || ""
                                textFormat: Text.PlainText; elide: Text.ElideRight; color: root.silver
                            }
                            Chip { objectName: "nowPlayingBpm"; visible: (desktop.nowPlaying.bpm || 0) > 0; text: root.bpmText(desktop.nowPlaying.bpm || 0) + " BPM" }
                            Chip {
                                id: keyChip
                                visible: !!desktop.nowPlaying.camelot
                                code: desktop.nowPlaying.camelot || ""
                                text: (root.keyNotation === "camelot" ? desktop.nowPlaying.camelot : desktop.nowPlaying.classicKey) || ""
                            }
                            Item { Layout.fillWidth: true }
                        }
                    }
                    Item {
                        id: waveform; objectName: "waveform"
                        Layout.fillWidth: true; Layout.fillHeight: true
                        property real position: desktop.audio.position || 0
                        readonly property real duration: desktop.audio.duration || 0
                        readonly property int columns: Math.max(1, Math.floor(width / 3))
                        // Levels per bar, read from the waveform the bridge holds.
                        readonly property var levels: desktop.waveformColumns(columns, desktop.waveformKey)
                        // The backend sends the waveform for every track, empty when there is none.
                        readonly property bool ready: !!desktop.audioKey && desktop.waveformKey === desktop.audioKey
                        // Until then the bars flicker as noise. A new track scatters the old waveform into the
                        // noise, and the noise settles into the waveform once it lands: blend runs 0 → 1 from
                        // the bars last painted (shown) to the new target.
                        property real wander: 0
                        property real blend: 1
                        property var blendFrom: []
                        property var shown: []
                        // How much of the height the gradient runs over: the colours meet where they halve the
                        // painted area, since most bars are low and a middle at half the height left them mostly
                        // the first colour. It glides with the blend.
                        property real spanFrom: 1
                        readonly property real spanTo: balance(ready ? levels : noiseShape.map(s => s[4] / 2))
                        readonly property real span: spanFrom + (spanTo - spanFrom) * blend
                        onSpanChanged: if (!moving) repaint()
                        // Twice the height that has as much bar under it as over it.
                        function balance(values) {
                            let low = 0, high = 1, half = 0
                            for (let i = 0; i < values.length; i++) half += values[i] / 2
                            if (!(half > 0)) return 1
                            for (let step = 0; step < 12; step++) {
                                let middle = (low + high) / 2, under = 0
                                for (let i = 0; i < values.length; i++) under += Math.min(values[i], middle)
                                if (under < half) low = middle; else high = middle
                            }
                            return 2 * high
                        }
                        // While the bars move (noise, or blending into or out of it) they are drawn by noiseBars,
                        // plain rectangles the GPU batches; the canvas only paints the settled waveform. Repainting
                        // the gradient canvas every frame kept a whole CPU core busy at 60 fps.
                        readonly property bool moving: !ready || blend < 1
                        // The software renderer redraws every rectangle that changes, so a cover per bar held the
                        // loading noise near 10 frames a second there. It paints the covers onto the mask canvas
                        // each frame instead. With a GPU that repaint would cost more CPU than the rectangles.
                        property bool paintCovers: GraphicsInfo.api === GraphicsInfo.Software
                        onPaintCoversChanged: { noiseRepeater.model = paintCovers ? 0 : columns; refreshNoise() }
                        signal repaint()
                        onLevelsChanged: repaint()
                        // The played and neon canvases are hidden while bars move; once they settle they are
                        // painted again, or they would keep the first frame of the blend (noise over the waveform).
                        onMovingChanged: if (!moving) repaint()
                        onColumnsChanged: { if (noiseBars.visible && !paintCovers) noiseRepeater.model = columns; refreshNoise() }
                        Component.onCompleted: { noiseRepeater.model = paintCovers ? 0 : columns; refreshNoise() }
                        onReadyChanged: {
                            // Leaving the noise, take the bars from the noise as it stands now: the frame loop
                            // that records them rests while minimized or inactive, and left them stale.
                            if (ready) {
                                let now = []
                                for (let i = 0; i < columns; i++) now.push(level(i, noiseShape, false))
                                shown = now
                            }
                            blendAnimation.stop()
                            blendFrom = shown
                            spanFrom = balance(shown)
                            if (root.motion) {
                                blendAnimation.duration = ready ? 700 : 450
                                blendAnimation.restart()
                            } else blend = 1
                            refreshNoise()
                        }
                        NumberAnimation { id: blendAnimation; target: waveform; property: "blend"; from: 0; to: 1; easing.type: Easing.InOutCubic }
                        // Sets each moving bar's height directly: a binding per bar reading one shared array
                        // copied that array for every bar on every frame.
                        // Heights move in whole device pixels, so a slow drift touches only the bars that moved.
                        function refreshNoise() {
                            let values = [], height = noiseBars.height, pixel = Screen.devicePixelRatio || 1, shape = noiseShape, items = noiseRepeater.bars
                            for (let i = 0; i < columns; i++) {
                                let value = level(i, shape), item = items[i]
                                values.push(value)
                                if (!item) continue
                                let cover = Math.round((height - Math.max(1, value * (height - 2))) * pixel) / pixel
                                if (item.height !== cover) item.height = cover
                            }
                            // What is on screen, for the next track change to scatter from. Read live, since inside
                            // onReadyChanged the moving binding has not caught up yet.
                            let live = !ready || blend < 1
                            if (live) shown = values
                            if (paintCovers && live) noiseMask.requestPaint()
                        }
                        // Loading flickers; with nothing loaded the noise rests once the old waveform has
                        // scattered into it (an idle drift every frame cost a fifth of a core at idle).
                        // It moves on every frame the display shows, by the time that frame took, so it glides
                        // instead of stepping (a 15 fps timer stuttered visibly).
                        FrameAnimation {
                            objectName: "noiseAnimation"
                            running: waveform.moving && waveform.visible && root.motion && root.visibility !== Window.Minimized
                                     && (root.loaded || waveform.blend < 1)
                            onTriggered: {
                                if (!waveform.ready) waveform.wander += Math.min(frameTime, .1) * (root.loaded ? 1 : .12)
                                waveform.refreshNoise()
                            }
                        }
                        // Noise, not a wave: every bar has its own random height range, speeds and phases,
                        // unrelated to its neighbours, so the bars rise and fall scattered.
                        function noise(i, k) { let x = Math.sin(i * 12.9898 + k * 78.233) * 43758.5453; return x - Math.floor(x) }
                        // Each bar's speeds, phases and range, worked out once per bar count, not per frame.
                        readonly property var noiseShape: {
                            let shape = []
                            for (let i = 0; i < columns; i++)
                                shape.push([2 + 6 * noise(i, 1), 6.283 * noise(i, 2), 5 + 9 * noise(i, 3), 6.283 * noise(i, 4), .35 + .65 * noise(i, 5)])
                            return shape
                        }
                        function placeholder(i, shape) {
                            let s = (shape || noiseShape)[i]
                            if (!s) return .04
                            let v = .5 + .32 * Math.sin(wander * s[0] + s[1]) + .18 * Math.sin(wander * s[2] + s[3])
                            return Math.max(.04, Math.min(.95, v * s[4]))
                        }
                        function level(i, shape, settled) {
                            let target = (settled === undefined ? ready : settled) ? levels[i] || 0 : placeholder(i, shape)
                            if (blend >= 1 || i >= blendFrom.length) return target
                            return blendFrom[i] + (target - blendFrom[i]) * blend
                        }
                        // The bars are painted once per waveform; progress only moves a clip edge and the cursor, so
                        // position ticks and a drag cost no repaint. While scrubbing, the pointer's time
                        // shows; after release the target shows until the backend confirms it (or 1.5 s pass).
                        property real scrub: -1
                        property real pending: -1
                        // While audio plays with motion on, the playhead follows the interpolated clock of heard audio.
                        readonly property real heard: root.playhead >= 0 ? root.playhead : position
                        // Without a known length there is no position to show, not even the pointer's.
                        readonly property real fraction: duration <= 0 ? 0 : scrub >= 0 ? scrub : pending >= 0 ? pending : Math.min(1, heard / duration)
                        onPositionChanged: if (pending >= 0 && Math.abs(position / Math.max(1, duration) - pending) < 0.02) pending = -1
                        // A seek target belongs to its track.
                        readonly property string track: desktop.audioKey
                        onTrackChanged: pending = -1
                        Timer { id: pendingTimer; interval: 1500; onTriggered: waveform.pending = -1 }
                        function paintBars(ctx, width, height, played, neon) {
                            ctx.reset()
                            // The first colour at the foot of every bar, rising into the second.
                            let rise = ctx.createLinearGradient(0, height, 0, height * (1 - span)), ramp = neon ? root.neonRamp : root.restRamp
                            for (let i = 0; i <= 64; i += 8) rise.addColorStop(root.stopAt(i), ramp[i])
                            ctx.fillStyle = rise
                            ctx.globalAlpha = played ? 1 : root.dark ? .38 : .45
                            let count = ready && levels.length ? levels.length : columns, step = width / count
                            let pixel = Screen.devicePixelRatio || 1
                            let values = []
                            for (let i = 0; i < count; i++) values.push(level(i))
                            // What is on screen, for the next track change to scatter from.
                            if (!played && !neon && !moving) shown = values
                            for (let i = 0; i < count; i++) {
                                let barHeight = Math.max(1, values[i] * (height - 2))
                                let x = Math.round(i * step * pixel) / pixel
                                let end = Math.round((i + 1) * step * pixel) / pixel
                                ctx.fillRect(x, height - barHeight, Math.max(1 / pixel, end - x - 1), barHeight)
                            }
                        }
                        // The unplayed region stays in shadow and never pulses.
                        WaveformBars { objectName: "unplayedBars"; anchors.fill: parent; visible: !waveform.moving }
                        // The same bars while they move: the rest gradient at the unplayed opacity, covered in the
                        // panel colour above each bar and in the one-pixel gap after it.
                        Item {
                            id: noiseBars; objectName: "noiseBars"
                            anchors.fill: parent; clip: true
                            visible: waveform.moving
                            onHeightChanged: waveform.refreshNoise()
                            onVisibleChanged: if (visible && !waveform.paintCovers && noiseRepeater.count !== waveform.columns) {
                                noiseRepeater.model = waveform.columns
                                waveform.refreshNoise()  // new covers start closed
                            }
                            Rectangle {
                                anchors.fill: parent; opacity: root.dark ? .38 : .45
                                gradient: RestGradient { span: waveform.span }
                            }
                            // Left of the playhead the moving bars are lit like the settled played side; the
                            // covers below mask both layers, so the edge moves with no extra work per bar.
                            Item {
                                objectName: "noisePlayed"
                                width: waveform.fraction * waveform.width; height: parent.height; clip: true
                                visible: root.loaded && width > 0
                                Rectangle {
                                    width: noiseBars.width; height: parent.height
                                    gradient: RestGradient { span: waveform.span }
                                }
                            }
                            // The covers outlive the settled waveform, so a track change reuses them. Building a few
                            // hundred again blocked the window just as the next track's first kick played. Their
                            // count follows the width only while they show, since a new count rebuilds them all.
                            Repeater {
                                id: noiseRepeater
                                model: 0
                                // The bar items by index, so a frame does not ask the Repeater for each one.
                                property var bars: []
                                onItemAdded: (index, item) => { bars[index] = item; Qt.callLater(waveform.refreshNoise) }
                                onItemRemoved: (index, item) => { if (bars[index] === item) bars[index] = null }
                                // Panel colour above the bar, its height set by refreshNoise.
                                Rectangle {
                                    objectName: "noiseBar"
                                    required property int index
                                    readonly property real step: noiseBars.width / waveform.columns
                                    x: index * step; width: step; height: noiseBars.height; color: root.panel
                                }
                            }
                            // The gap after each bar at the settled waveform's pixels, painted once per size and
                            // theme, since a rectangle per gap doubled what the software renderer redraws each frame.
                            // With paintCovers it also paints the covers, from the bars on screen.
                            Canvas {
                                id: noiseMask; objectName: "noiseMask"
                                anchors.fill: parent
                                readonly property var look: [width, height, waveform.columns, root.panel, Screen.devicePixelRatio, waveform.paintCovers]
                                onLookChanged: requestPaint()
                                onPaint: {
                                    let ctx = getContext("2d"), pixel = Screen.devicePixelRatio || 1, step = width / waveform.columns
                                    let covers = waveform.paintCovers ? waveform.shown : []
                                    ctx.reset()
                                    ctx.fillStyle = root.panel
                                    for (let i = 0; i < waveform.columns; i++) {
                                        let x = Math.round(i * step * pixel) / pixel, end = Math.round((i + 1) * step * pixel) / pixel
                                        let bar = Math.max(1 / pixel, end - x - 1)
                                        if (i < covers.length)
                                            ctx.fillRect(x, 0, bar, Math.round((height - Math.max(1, covers[i] * (height - 2))) * pixel) / pixel)
                                        ctx.fillRect(x + bar, 0, end - x - bar, height)
                                    }
                                }
                            }
                        }
                        // On a kick the whole played side, everything left of the cursor, lights up in neon.
                        Item {
                            clip: true; visible: waveform.ready && !waveform.moving
                            anchors { top: parent.top; bottom: parent.bottom; left: parent.left }
                            width: waveform.fraction * waveform.width
                            WaveformBars { objectName: "playedBars"; width: waveform.width; height: waveform.height; played: true }
                            // Painted once per waveform like the bars under it; the light only fades it in and
                            // out, and the clip above keeps it to the played side.
                            WaveformBars {
                                id: neonBars; objectName: "kickBars"
                                width: waveform.width; height: waveform.height; played: true; neon: true
                                // Drawn by the glow effect when there is one, which fades it itself.
                                opacity: kickGlow.active ? 1 : root.glow
                                visible: !kickGlow.active
                            }
                            // A real glow where the GPU draws it; the software renderer runs no shaders,
                            // so there the neon colour alone carries the kick.
                            Loader {
                                id: kickGlow; objectName: "kickGlow"
                                active: GraphicsInfo.api !== GraphicsInfo.Software && GraphicsInfo.api !== GraphicsInfo.Unknown
                                x: neonBars.x; width: neonBars.width; height: neonBars.height
                                sourceComponent: MultiEffect {
                                    source: neonBars
                                    visible: root.glow > .01; opacity: root.glow
                                    autoPaddingEnabled: true; blurMax: 16
                                    shadowEnabled: true; shadowColor: root.waveNeonTop; shadowBlur: .6
                                    shadowHorizontalOffset: 0; shadowVerticalOffset: 0
                                }
                            }
                        }
                        // Hot cues, numbered, over the bars.
                        Repeater {
                            model: 4
                            Rectangle {
                                required property int index
                                readonly property var time: root.trackCues[index]
                                objectName: "cue" + (index + 1)
                                visible: root.loaded && typeof time === "number" && waveform.duration > 0
                                x: (time || 0) / Math.max(1, waveform.duration) * waveform.width; width: 2; height: waveform.height
                                color: root.accent
                                Label { x: 3; text: index + 1; font.pixelSize: root.fontSmall; font.bold: true; color: root.accent }
                            }
                        }
                        // Subpixel position: the playhead slides instead of stepping a pixel at a time.
                        Rectangle {
                            objectName: "cursor"; antialiasing: true; visible: root.loaded && waveform.duration > 0
                            x: Math.min(waveform.width - 2, waveform.fraction * waveform.width); width: 2; height: parent.height
                            color: Qt.tint(root.fg, Qt.rgba(root.waveNeonTop.r, root.waveNeonTop.g, root.waveNeonTop.b, root.glow))
                        }
                        MouseArea {
                            // Nothing to seek in until a track is loaded.
                            enabled: root.loaded
                            anchors.fill: parent
                            function fractionAt(x) { return Math.max(0, Math.min(1, x / width)) }
                            onPressed: mouse => waveform.scrub = fractionAt(mouse.x)
                            onPositionChanged: mouse => { if (pressed) waveform.scrub = fractionAt(mouse.x) }
                            onCanceled: waveform.scrub = -1
                            onReleased: mouse => {
                                let target = fractionAt(mouse.x)
                                waveform.scrub = -1
                                root.seekTo(target * waveform.duration)
                            }
                            // The wheel seeks 5 s a notch, forward when turned up; touchpads add up to whole notches.
                            property real wheelRest: 0
                            onWheel: wheel => {
                                wheelRest += wheel.angleDelta.y || -wheel.angleDelta.x
                                while (Math.abs(wheelRest) >= 120) {
                                    let step = wheelRest > 0 ? 1 : -1
                                    wheelRest -= step * 120
                                    root.nudge(5 * step)
                                }
                            }
                        }
                        Accessible.role: Accessible.Slider
                        Accessible.name: qsTr("Waveform")
                    }
                    RowLayout {
                        component TransportButton: Button {
                            property string keys
                            display: AbstractButton.IconOnly; implicitWidth: 40
                            icon.color: palette.buttonText; icon.width: root.iconLarge; icon.height: root.iconLarge
                            Accessible.name: text; ToolTip.visible: hovered; ToolTip.delay: root.tipDelay; ToolTip.text: text + " (" + keys + ")"
                        }
                        TransportButton { text: qsTr("Previous track"); enabled: root.loaded; icon.source: "icons/previous.svg"; keys: "P"; onClicked: desktop.step(-1) }
                        TransportButton {
                            id: playButton
                            objectName: "playPause"
                            enabled: root.loaded || root.hasSelection
                            text: root.pauseTarget ? qsTr("Pause") : qsTr("Play"); keys: "Space"
                            icon.source: root.pauseTarget ? "icons/pause.svg" : "icons/play.svg"
                            onIconChanged: if (root.motion) playPop.restart()
                            SequentialAnimation {
                                id: playPop
                                NumberAnimation { target: playButton; property: "scale"; to: .82; duration: 70 }
                                NumberAnimation { target: playButton; property: "scale"; to: 1; duration: 180; easing.type: Easing.OutBack }
                            }
                            onClicked: root.playPause()
                        }
                        TransportButton { text: qsTr("Next track"); enabled: root.loaded; icon.source: "icons/next.svg"; keys: "N"; onClicked: desktop.step(1) }
                        TransportButton { text: qsTr("Stop"); enabled: stopAction.enabled; icon.source: "icons/stop.svg"; keys: stopAction.shortcut; onClicked: stopAction.trigger() }
                        Label { visible: root.loaded; text: root.clock(desktop.audio.position) + " / " + root.clock(desktop.audio.duration); color: root.muted; font.features: root.tabular }
                        Item { visible: root.loaded; Layout.fillWidth: true; Layout.minimumWidth: 0 }
                        Label { visible: !root.loaded; text: root.hasSelection ? qsTr("Press Space to play the selected track") : qsTr("Select a track to play"); color: root.muted; elide: Text.ElideRight; Layout.fillWidth: true; Layout.minimumWidth: 0
                                opacity: truncated ? 0 : 1 }  // half a hint helps nobody
                        // A speaker, struck through while muted; the words stay for tooltips and screen readers.
                        ToolButton {
                            objectName: "muteButton"
                            text: desktop.muted ? qsTr("Unmute") : qsTr("Mute")
                            display: AbstractButton.IconOnly
                            icon.source: desktop.muted ? "icons/volume-muted.svg" : "icons/volume.svg"
                            icon.color: palette.buttonText; icon.width: root.iconLarge; icon.height: root.iconLarge
                            implicitWidth: 40
                            Accessible.name: text; ToolTip.visible: hovered; ToolTip.delay: root.tipDelay; ToolTip.text: text + " (M)"
                            onClicked: root.toggleMute()
                        }
                        Slider {
                            id: volumeSlider
                            objectName: "volumeSlider"
                            from: 0; to: 1; value: root.volume
                            // The level fills in the waveform's colour pair, foot to top across the whole track,
                            // so the colour under the knob shows how loud it is; the knob is a small dot.
                            background: Rectangle {
                                x: volumeSlider.leftPadding; y: volumeSlider.topPadding + (volumeSlider.availableHeight - height) / 2
                                width: volumeSlider.availableWidth; height: 4; radius: 2; color: root.alternate
                                Item {
                                    width: volumeSlider.visualPosition * parent.width; height: parent.height; clip: true
                                    Rectangle {
                                        // The bars' gradient lying on its side: foot at the left.
                                        x: height; width: parent.height; height: volumeSlider.availableWidth; radius: 2
                                        transformOrigin: Item.TopLeft; rotation: 90; gradient: RestGradient {}
                                    }
                                }
                            }
                            handle: Rectangle {
                                x: volumeSlider.leftPadding + volumeSlider.visualPosition * (volumeSlider.availableWidth - width)
                                y: volumeSlider.topPadding + (volumeSlider.availableHeight - height) / 2
                                width: volumeSlider.pressed || volumeSlider.hovered ? 14 : 12; height: width; radius: width / 2
                                color: root.fg; border.color: root.panel
                            }
                            // A tall track around the thin line, so it is easy to grab.
                            implicitHeight: 32
                            Layout.fillWidth: true; Layout.minimumWidth: 50; Layout.preferredWidth: 110; Layout.maximumWidth: 140
                            onMoved: { root.volume = value; volumeSend.start() }
                            Accessible.name: qsTr("Volume")
                            ToolTip.visible: hovered || pressed; ToolTip.delay: pressed ? 0 : root.tipDelay; ToolTip.text: qsTr("Volume") + " " + Math.round(value * 100) + "%"
                        }
                    }
                }
                }
            }
                // The search across the whole width; below it the actions on the selection at the left and
                // the store, status and other filters at the right.
                ColumnLayout {
                    id: toolbar
                    Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.rightMargin: root.edge
                    spacing: 8
                    // What the filters at the right leave for the actions.
                    readonly property real actionsWidth: width - statusBox.implicitWidth - moreFilters.implicitWidth - (storeFilterButton.visible ? storeFilterButton.implicitWidth : 0)
                                                         - (clearAllFilters.visible ? clearAllFilters.implicitWidth + 6 : 0) - 24
                    // What the icons and the short count need; with less only the main button and the menu stay.
                    readonly property real iconsWidth: localActions && remoteActions ? 266 : 224
                    readonly property bool compactActions: actionsWidth < iconsWidth
                    readonly property bool localActions: root.hasSelection ? root.selectionAnalyzable : !!desktop.view.local || !!desktop.view.mixedPlaylist
                    readonly property bool remoteActions: root.hasSelection ? root.selectionShareable : root.viewShareable
                    // The main button and the count, then Mark owned and Skip say their names where those fit whole; narrower, only icons.
                    // The count's room is kept while nothing is selected, so selecting never takes a name away.
                    FontMetrics { id: nameMetrics; font: root.font }
                    function nameWidth(text) { return Math.ceil(nameMetrics.advanceWidth(text)) + 6 }
                    readonly property real namedWidth: iconsWidth + nameWidth(selectionCount.name(9999)) + (remoteActions ? nameWidth(acquireButton.text) : 0)
                    readonly property bool labelledMain: actionsWidth >= namedWidth
                    readonly property bool labelledActions: actionsWidth >= namedWidth + nameWidth(ownedAction.text) + nameWidth(skipAction.text)
                    // Every control of the toolbar is 32 px high with the same faint outline; a filter
                    // that is on takes the selection colour and an accent outline.
                    component Toggle: ToolButton {
                        id: toggle
                        implicitHeight: 32; padding: 6; leftPadding: 10; rightPadding: 10
                        background: Rectangle {
                            radius: 6; border.color: toggle.checked ? root.accent : root.alternate
                            color: toggle.checked ? root.selection : toggle.down ? root.pressedSurface : toggle.hovered ? root.hoverSurface : "transparent"
                        }
                        contentItem: Label {
                            text: toggle.text; textFormat: Text.PlainText; font.features: root.tabular; verticalAlignment: Text.AlignVCenter
                            color: toggle.checked ? root.selectionText : toggle.enabled ? root.fg : root.disabledFg
                        }
                        Accessible.name: text; Accessible.checkable: true; Accessible.checked: checked
                    }
                    TextField {
                        id: search; objectName: "trackSearch"; placeholderText: qsTr("Search artist, title, genre, tag or label")
                        Layout.fillWidth: true; Layout.minimumWidth: 0
                        rightPadding: (slashKey.visible ? slashKey.width : clearSearch.visible ? clearSearch.width : 0) + 18
                        // Framed like the toolbar buttons: a faint outline, the accent only while typing.
                        background: Rectangle {
                            implicitHeight: 32; radius: 6; color: root.bg
                            border.color: search.activeFocus ? root.accent : root.alternate
                        }
                        // The key that jumps here, shown as a key rather than as part of the hint.
                        Rectangle {
                            id: slashKey
                            visible: !search.activeFocus && !search.text
                            anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                            width: 22; height: 22; radius: 4; color: "transparent"; border.color: root.alternate
                            Label { anchors.centerIn: parent; text: "/"; color: root.muted; font.pixelSize: root.fontCaption }
                        }
                        FlatButton {
                            id: clearSearch; objectName: "clearSearch"
                            visible: search.text.length > 0
                            anchors.right: parent.right; anchors.rightMargin: 4; anchors.verticalCenter: parent.verticalCenter
                            text: qsTr("Clear search"); icon.source: "icons/close.svg"
                            focusPolicy: Qt.NoFocus
                            onClicked: search.text = ""
                        }
                        onTextChanged: filterTimer.restart()
                        Keys.onReturnPressed: table.forceActiveFocus()
                        Keys.onDownPressed: table.forceActiveFocus()
                        Accessible.name: qsTr("Search tracks")
                    }
                    RowLayout {
                        // Nothing open: no filters to offer yet.
                        visible: !!desktop.view.title
                        Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 6
                        // The actions on the selected tracks, with how many are selected.
                        RowLayout {
                            id: trackActions
                            objectName: "trackActions"
                            // Present as soon as a view is loaded; entries that need a selection are disabled without one.
                            // Never narrower than its buttons.
                            visible: !!desktop.view.title
                            spacing: 6
                            // Each button is its own outlined tile with room around it, so the row never
                            // reads as one run of text.
                            component ActionButton: FlatButton {
                                id: actionButton
                                property bool labelled: false
                                display: labelled && toolbar.labelledActions ? AbstractButton.TextBesideIcon : AbstractButton.IconOnly
                                implicitHeight: 32; padding: 6; leftPadding: 10; rightPadding: 10; spacing: 6
                                // Only a faint outline at rest; the surface appears on hover.
                                background: Rectangle {
                                    radius: 6; border.color: root.alternate
                                    color: actionButton.down ? root.pressedSurface : actionButton.hovered ? root.hoverSurface : "transparent"
                                }
                            }
                            // The same actions as the shortcuts, so a tooltip always names the key that works.
                            // Playlist actions show in playlist views, file actions in local views.
                            ActionButton {
                                id: acquireButton; objectName: "acquireButton"
                                // Its name is the longest: it shows first, the others only with more room.
                                display: toolbar.labelledMain ? AbstractButton.TextBesideIcon : AbstractButton.IconOnly
                                readonly property var plan: desktop.model.acquire
                                text: root.acquireLabel(plan.routes) + (root.hasSelection || !plan.count ? "" : " (" + plan.count + ")")
                                keys: root.hasSelection ? acquireAction.shortcut : ""
                                enabled: plan.count > 0 && !desktop.busy && toolbar.remoteActions
                                icon.source: "icons/download.svg"; visible: toolbar.remoteActions
                                onClicked: desktop.action("acquire")
                            }
                            ActionButton { id: ownedButton; objectName: "ownedButton"; labelled: true; action: ownedAction; icon.source: "icons/owned.svg"; visible: !toolbar.compactActions && (toolbar.remoteActions || root.mixedSelection) }
                            ActionButton { id: skipButton; objectName: "skipButton"; labelled: true; action: skipAction; icon.source: "icons/skip.svg"; visible: !toolbar.compactActions }
                            ActionButton { id: analyzeButton; objectName: "analyzeButton"; action: analyzeAction; icon.source: "icons/analyze.svg"; visible: !toolbar.compactActions && toolbar.localActions }
                            ActionButton {
                                id: moreActions; objectName: "moreActions"
                                text: qsTr("More actions"); icon.source: "icons/more.svg"; display: AbstractButton.IconOnly
                                onClicked: contextMenu.popup(moreActions, 0, moreActions.height)
                            }
                            // How many tracks the actions apply to; a click lets them go.
                            ActionButton {
                                id: selectionCount; objectName: "selectionCount"
                                function name(count) { return qsTr("%1 selected").arg(count) }
                                visible: root.hasSelection
                                text: toolbar.labelledMain ? name(desktop.model.counts.selected) : desktop.model.counts.selected
                                display: AbstractButton.TextBesideIcon; LayoutMirroring.enabled: true  // the cross after the words
                                icon.source: "icons/close.svg"; icon.width: 12; icon.height: 12; icon.color: root.muted
                                font.features: root.tabular
                                Accessible.name: name(desktop.model.counts.selected) + ", " + qsTr("Select none")
                                ToolTip.text: qsTr("Select none") + " (Esc)"
                                onClicked: { desktop.model.clearSelection(); table.forceActiveFocus() }
                            }
                        }
                        // The stores in the view as one list of ticks: several at once, none ticked shows every store.
                        component StoreOption: AppCheck {
                            id: storeOption
                            property string category
                            property int count: 0
                            // The tick follows the filter; a click changes the filter, not the box.
                            checkable: false
                            Layout.fillWidth: true; leftPadding: 8; rightPadding: 10; topPadding: 6; bottomPadding: 6
                            background: Rectangle { radius: 4; color: storeOption.hovered ? root.hoverSurface : "transparent" }
                            contentItem: RowLayout {
                                spacing: 8
                                Item { implicitWidth: storeOption.indicator.width }
                                StoreMark { visible: !!storeOption.category; category: storeOption.category }
                                Label { Layout.fillWidth: true; text: storeOption.text; textFormat: Text.PlainText; elide: Text.ElideRight; color: root.fg }
                                Label { text: storeOption.count; font.features: root.tabular; color: root.muted }
                            }
                            Accessible.role: Accessible.CheckBox; Accessible.checked: checked
                            Keys.onDownPressed: nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                            Keys.onUpPressed: nextItemInFocusChain(false).forceActiveFocus(Qt.TabFocusReason)
                            // Space belongs to playback while a track is loaded; Return always ticks.
                            Keys.onReturnPressed: clicked()
                            Keys.onEnterPressed: clicked()
                        }
                        Item { Layout.fillWidth: true; Layout.minimumWidth: 0 }
                        // One click back to every track; left of the filters so they never shift when it appears.
                        ActionButton {
                            id: clearAllFilters; objectName: "clearAllFilters"
                            visible: root.filtersActive
                            text: qsTr("Clear filters"); icon.source: "icons/close.svg"
                            onClicked: { root.resetFilters(true); table.forceActiveFocus() }
                            Keys.onReturnPressed: clicked()
                            Keys.onEnterPressed: clicked()
                        }
                        Toggle {
                            id: storeFilterButton; objectName: "storeFilter"
                            visible: !desktop.view.local && desktop.model.stores.length > 0
                            readonly property var chosen: desktop.model.stores.filter(s => root.storeFilter.indexOf(s.name) >= 0)
                            readonly property string names: chosen.map(s => s.label).join(", ")
                            checked: root.storeFilter.length > 0
                            // The name for screen readers; the button itself shows the chosen marks.
                            text: qsTranslate("TrackModel", "Stores") + (chosen.length ? ": " + names : "")
                            rightPadding: 30
                            // Nothing ticked reads "Stores"; ticked stores show their marks, three at most, then +N.
                            contentItem: RowLayout {
                                spacing: 4
                                Label {
                                    visible: !storeFilterButton.chosen.length
                                    text: qsTranslate("TrackModel", "Stores"); textFormat: Text.PlainText
                                    color: storeFilterButton.enabled ? root.fg : root.disabledFg
                                }
                                Repeater {
                                    model: storeFilterButton.chosen.slice(0, 3)
                                    StoreMark { required property var modelData; objectName: "storeFilterMark"; category: modelData.category }
                                }
                                Label {
                                    objectName: "storeFilterMore"
                                    visible: storeFilterButton.chosen.length > 3
                                    text: "+" + (storeFilterButton.chosen.length - 3); font.features: root.tabular; color: root.selectionText
                                }
                            }
                            ColorImage {
                                x: parent.width - width - 12; anchors.verticalCenter: parent.verticalCenter
                                width: 12; height: 12; sourceSize: Qt.size(12, 12); rotation: storePopup.visible ? -90 : 90
                                source: "icons/chevron.svg"; color: storeFilterButton.checked ? root.selectionText : root.muted
                            }
                            // Opening takes focus from the button, so whether a key opened it is read first.
                            function toggleList(byKeyboard) { storePopup.byKeyboard = byKeyboard; storePopup.visible ? storePopup.close() : storePopup.open() }
                            onClicked: toggleList(visualFocus)
                            Keys.onReturnPressed: toggleList(true)
                            Keys.onEnterPressed: toggleList(true)
                            ToolTip.visible: hovered && !storePopup.visible; ToolTip.delay: root.tipDelay
                            ToolTip.text: qsTr("Show tracks by store") + (chosen.length ? ": " + names : "")
                            Accessible.role: Accessible.ButtonDropDown
                            Popup {
                                id: storePopup; objectName: "storePopup"
                                focus: true
                                // The first store takes focus; the ring shows only when opened by keyboard. The popup
                                // may already have focused it for its own reason, which only the property overrides.
                                property bool byKeyboard: false
                                // Esc hands focus back with the popup's reason; a keyboard user keeps the ring.
                                onClosed: if (byKeyboard && storeFilterButton.activeFocus) storeFilterButton.focusReason = Qt.TabFocusReason
                                onOpened: if (storeOptions.count) {
                                    let first = storeOptions.itemAt(0)
                                    first.forceActiveFocus()
                                    first.focusReason = byKeyboard ? Qt.TabFocusReason : Qt.PopupFocusReason
                                }
                                y: parent.height + 4; x: parent.width - width; padding: 4
                                width: Math.max(240, storeColumn.implicitWidth + leftPadding + rightPadding)
                                // Never past the window's bottom edge: the rest scrolls. Measured again on each opening.
                                readonly property real room: visible ? root.height - storeFilterButton.mapToItem(null, 0, storeFilterButton.height).y - 12 : 0
                                height: Math.min(implicitHeight, Math.max(120, room))
                                background: Elevation {}
                                contentItem: ScrollView {
                                    id: storeScroll
                                    clip: true; contentWidth: availableWidth; contentHeight: storeColumn.implicitHeight
                                    ScrollBar.vertical.policy: contentHeight > height ? ScrollBar.AlwaysOn : ScrollBar.AsNeeded
                                    ColumnLayout {
                                        id: storeColumn
                                        // Clear of the scroll bar, so the counts stay readable.
                                        width: storeScroll.availableWidth - (storeScroll.ScrollBar.vertical.policy === ScrollBar.AlwaysOn ? storeScroll.ScrollBar.vertical.width + 4 : 0)
                                        spacing: 0
                                        Repeater {
                                            id: storeOptions
                                            model: desktop.model.stores
                                            StoreOption {
                                                required property var modelData
                                                objectName: "storeOption-" + modelData.name
                                                text: modelData.label; category: modelData.category; count: modelData.count
                                                checked: root.storeFilter.indexOf(modelData.name) >= 0
                                                onClicked: root.toggleStore(modelData.name)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        AppCombo {
                            id: statusBox; objectName: "statusFilter"
                            // As wide as its longest option in the current language.
                            implicitContentWidthPolicy: ComboBox.WidestText
                            readonly property var values: ["", "unhandled", "new", "opened", "got", "skip"]
                            model: [qsTr("All statuses"), qsTr("Unhandled"), qsTr("New"), qsTr("Opened"), qsTr("Owned"), qsTr("Skipped")]
                            Binding on currentIndex { value: Math.max(0, statusBox.values.indexOf(root.statusFilter)) }
                            onActivated: index => root.setStatusFilter(values[index])
                            ToolTip.visible: hovered; ToolTip.delay: root.tipDelay; ToolTip.text: qsTr("Show tracks by status; H switches between all and unhandled")
                            Accessible.name: qsTr("Status filter")
                        }
                        Toggle {
                            id: moreFilters; objectName: "moreFilters"
                            text: qsTr("Filters"); checked: root.extraFilters
                            onClicked: filterPopup.open()
                            ToolTip.visible: hovered; ToolTip.delay: root.tipDelay; ToolTip.text: desktop.view.local ? qsTr("BPM, key and genre") : qsTr("Genre")
                            Popup {
                                id: filterPopup
                                y: parent.height + 4; x: parent.width - width
                                padding: 12
                                background: Elevation {}
                                contentItem: GridLayout {
                                    columns: 2; columnSpacing: 10; rowSpacing: 8
                                    Label { text: qsTr("BPM"); visible: !!desktop.view.local }
                                    RowLayout {
                                        visible: !!desktop.view.local; spacing: 6
                                        AppField {
                                            objectName: "bpmMin"; implicitWidth: 64; placeholderText: qsTr("min")
                                            validator: IntValidator { bottom: 0; top: 999 }
                                            text: root.bpmMin ? String(root.bpmMin) : ""
                                            onTextEdited: { root.bpmMin = Number(text) || 0; filterTimer.restart() }
                                            Accessible.name: qsTr("Lowest BPM")
                                        }
                                        Label { text: "–" }
                                        AppField {
                                            objectName: "bpmMax"; implicitWidth: 64; placeholderText: qsTr("max")
                                            validator: IntValidator { bottom: 0; top: 999 }
                                            text: root.bpmMax ? String(root.bpmMax) : ""
                                            onTextEdited: { root.bpmMax = Number(text) || 0; filterTimer.restart() }
                                            Accessible.name: qsTr("Highest BPM")
                                        }
                                    }
                                    Label { text: qsTr("Key"); visible: !!desktop.view.local }
                                    AppCheck {
                                        visible: !!desktop.view.local
                                        text: qsTr("Mixes with the playing track")
                                        enabled: !!desktop.nowPlaying.camelot || checked
                                        checked: root.keyMatch
                                        onToggled: { root.keyMatch = checked; filterTimer.restart() }
                                    }
                                    Label { text: qsTr("Genre") }
                                    AppField {
                                        objectName: "genreFilter"; Layout.preferredWidth: 180; placeholderText: qsTr("any")
                                        text: root.genreFilter
                                        onTextEdited: { root.genreFilter = text; filterTimer.restart() }
                                        Accessible.name: qsTr("Genre")
                                    }
                                    AppButton {
                                        Layout.columnSpan: 2; Layout.alignment: Qt.AlignRight
                                        text: qsTr("Clear filters"); enabled: root.filtersActive
                                        onClicked: root.resetFilters(true)
                                    }
                                }
                            }
                        }
                    }
                }
                Timer { id: filterTimer; interval: 120; onTriggered: root.applyFilters() }
                // The frame of the YouTube and store banners: one row on the panel surface.
                component Banner: Rectangle {
                    default property alias content: bannerRow.data
                    Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.rightMargin: root.edge
                    implicitHeight: bannerRow.implicitHeight + 12
                    color: root.panel; border.color: root.elevatedBorder; radius: 6
                    RowLayout { id: bannerRow; anchors.fill: parent; anchors.margins: 6; anchors.leftMargin: 10; spacing: 10 }
                }
                // YouTube API data shows where it comes from (§10.5): the mark, what is YouTube's and what is the
                // person's own, and the way to connect or disconnect.
                Banner {
                    objectName: "youtubeBanner"
                    visible: !!desktop.view.youtubeApi || desktop.model.selectionKinds.visibleApi > 0
                    ColorImage {
                        objectName: "youtubeBannerMark"
                        Layout.preferredWidth: 21; Layout.preferredHeight: 21; sourceSize: Qt.size(21, 21)
                        source: "icons/provider-youtube.svg"; color: root.brandMono(false, "youtube")
                        Accessible.role: Accessible.Graphic; Accessible.name: "YouTube"
                    }
                    Label {
                        objectName: "youtubeAttribution"
                        Layout.fillWidth: true; Layout.minimumWidth: 0; wrapMode: Text.Wrap; textFormat: Text.PlainText; color: root.fg
                        text: desktop.youtubeConnected
                            ? qsTr("Video titles, channels and links come from YouTube and stay only while you are connected. Statuses, linked files and names are your own in DJ Digger.")
                            : qsTr("Not connected to YouTube, so video titles and channels are not shown. Connect and refresh to see them. Statuses, linked files and names are your own in DJ Digger.")
                    }
                    AppButton {
                        objectName: "youtubeBannerAction"; enabled: !desktop.busy
                        text: desktop.youtubeConnected ? qsTr("Disconnect YouTube") : qsTr("Connect YouTube…")
                        onClicked: desktop.youtubeConnected ? desktop.disconnectYouTube() : desktop.connectYouTube()
                    }
                    AppButton {
                        objectName: "youtubeBannerPrivacy"; quiet: true
                        text: qsTr("Privacy notice"); Accessible.name: qsTr("YouTube privacy notice")
                        onClicked: desktop.youtubePrivacy()
                    }
                }
                // Store search (§3.8): the offer after a complete import, then how the search went. Never a dialog,
                // so it cannot cover an import's own questions; Not now sends nothing and the offer is not asked again.
                Banner {
                    id: storeBanner; objectName: "storeBanner"
                    readonly property var offer: desktop.storeOffer
                    readonly property var report: desktop.storeReport
                    readonly property bool offering: !!offer.count
                    visible: offering || !!report.code && !report.review
                    Accessible.role: Accessible.Pane; Accessible.name: storeBannerText.text
                    Row {
                        spacing: 4; Accessible.ignored: true
                        StoreMark { category: "beatport" }
                        StoreMark { category: "bandcamp" }
                    }
                    Label {
                        id: storeBannerText; objectName: "storeBannerText"
                        Layout.fillWidth: true; Layout.minimumWidth: 0; wrapMode: Text.Wrap; textFormat: Text.PlainText; color: root.fg
                        text: storeBanner.offering ? root.storeOfferText(storeBanner.offer.count) : root.storeReportText(storeBanner.report)
                    }
                    AppButton {
                        objectName: "storeBannerSearch"; visible: storeBanner.offering; primary: true; enabled: !desktop.busy
                        text: qsTr("Search stores"); onClicked: desktop.acceptStoreOffer()
                    }
                    AppButton {
                        objectName: "storeBannerConnect"; visible: !storeBanner.offering && storeBanner.report.code === "missing"
                        text: qsTr("Connect browser…"); onClicked: desktop.connectStoreBrowser()
                    }
                    AppButton {
                        objectName: "storeBannerResume"; visible: !storeBanner.offering && !!storeBanner.report.resume; enabled: !desktop.busy
                        text: qsTr("Resume"); onClicked: desktop.resumeStoreSearch()
                    }
                    AppButton {
                        objectName: "storeBannerReview"; visible: !storeBanner.offering && storeBanner.report.total > 0
                        primary: storeBanner.report.choose > 0; text: qsTr("Review…"); onClicked: storeDialog.open()
                    }
                    AppButton {
                        objectName: "storeBannerDismiss"; quiet: true
                        text: storeBanner.offering ? qsTr("Not now") : qsTr("Dismiss"); onClicked: desktop.dismissStore()
                    }
                }
                HorizontalHeaderView {
                    id: header; syncView: table; Layout.fillWidth: true; Layout.rightMargin: root.edge; clip: true
                    visible: !!desktop.view.title
                    resizableColumns: true
                    MouseArea {
                        id: columnDrag
                        parent: header
                        anchors.fill: parent
                        z: 5
                        preventStealing: true
                        property real startX
                        property int source: -1
                        onSourceChanged: if (source < 0 && root.deferredFilter) Qt.callLater(root.resumeFilter)
                        property int originalSlot: -1
                        property bool dragging: false
                        property var slots: []
                        function cancel() {
                            if (dragging) table.moveColumn(root.columnOrder.indexOf(source), originalSlot)
                            source = -1
                            dragging = false
                        }
                        onPressed: mouse => {
                            // Commit the original edit before sorting can remove its delegate.
                            if (table.activeEditor) table.activeEditor.finish(true)
                            startX = mouse.x
                            // Keep hit targets fixed while differently sized columns trade places.
                            slots = []
                            for (let item of header.contentItem.children) {
                                if (!item.visible || item.index === undefined) continue
                                let left = item.x - header.contentX, right = left + item.width
                                slots.push({ left: left, right: right, slot: root.columnOrder.indexOf(item.index) })
                                if (mouse.x >= left + 5 && mouse.x < right - 10) {
                                    source = item.index
                                    originalSlot = root.columnOrder.indexOf(source)
                                }
                            }
                            mouse.accepted = source >= 0
                        }
                        onPositionChanged: mouse => {
                            if (source < 0) return
                            if (!dragging && Math.abs(mouse.x - startX) < Application.styleHints.startDragDistance) return
                            dragging = true
                            let x = Math.max(0, Math.min(width - 1, mouse.x))
                            let target = slots.find(s => x >= s.left && x < s.right)
                            let current = root.columnOrder.indexOf(source)
                            if (target && target.slot !== current) table.moveColumn(current, target.slot)
                        }
                        onReleased: mouse => {
                            if (source >= 0 && !dragging && contains(Qt.point(mouse.x, mouse.y))) desktop.model.sortBy(source)
                            source = -1
                            dragging = false
                        }
                        onCanceled: cancel()
                    }
                    delegate: Rectangle {
                        required property string display
                        required property int index
                        implicitHeight: 32; color: columnDrag.dragging && columnDrag.source === index ? root.selection : root.panel
                        // Each header sits exactly over its cells' text: past the icon slot in Status and the title, numbers right.
                        Label {
                            anchors.fill: parent; anchors.leftMargin: index === root.titleColumn || index === 0 ? 25 : 7; anchors.rightMargin: 7
                            textFormat: Text.PlainText; color: root.muted; elide: Text.ElideRight; verticalAlignment: Text.AlignVCenter
                            horizontalAlignment: [4, 6, 8, 12].indexOf(index) >= 0 ? Text.AlignRight : Text.AlignLeft
                            // A YouTube playlist's second column holds each video's channel, as YouTube names it.
                            text: (index === 1 && desktop.view.youtubeApi ? qsTr("Channel") : display) + (desktop.model.sortColumn === index ? (desktop.model.sortReverse ? " ▼" : " ▲") : "")
                        }
                        Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: root.alternate }
                        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: root.alternate }
                        TapHandler { acceptedButtons: Qt.RightButton; onTapped: { columnMenu.column = index; columnMenu.popup() } }
                        Item {
                            anchors.right: parent.right; width: 10; height: parent.height
                            HoverHandler { cursorShape: Qt.SplitHCursor }
                            TapHandler { acceptedButtons: Qt.LeftButton; onDoubleTapped: root.fitColumn(index) }
                        }
                    }
                }
                Item {
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.rightMargin: root.edge
                // Below the last row a right click keeps the selection and opens the same menu, with Select all.
                MouseArea {
                    objectName: "tableBackground"
                    anchors.fill: parent; acceptedButtons: Qt.RightButton; enabled: !!desktop.view.title
                    onClicked: { table.forceActiveFocus(); contextMenu.popup() }
                }
                TableView {
                    id: table; objectName: "trackTable"
                    // The model keeps the keyboard row as a track key, so a sort or filter never moves it to another track.
                    readonly property int keyboardRow: desktop.model.cursorRow
                    // Another list, folder or link summary opens at its top. A refresh of the open one keeps its place.
                    readonly property string openedKey: root.recentKey || (desktop.view.title ? "file\n" + desktop.view.title : "")
                    onOpenedKeyChanged: if (openedKey) contentY = originY
                    // The selection follows the queue to the next track; the list scrolls with it only while the finished row was in sight.
                    Connections {
                        target: desktop
                        function onQueueFollowed(previousRow, row) {
                            if (previousRow >= table.topRow && previousRow <= table.bottomRow) table.positionViewAtRow(row, TableView.Contain)
                        }
                    }
                    anchors.fill: parent
                    rowHeightProvider: () => root.rowHeight
                    property int rowHeight: root.rowHeight
                    onRowHeightChanged: forceLayout()
                    clip: true; model: desktop.model; reuseItems: true
                    function chosenWidth(slot) {
                        let column = root.columnOrder[slot]
                        let explicit = explicitColumnWidth(slot)
                        return Math.max(root.minimumColumnWidths[column], explicit >= 0 ? explicit : (root.measuredWidths[column] || 40))
                    }
                    columnWidthProvider: function(slot) {
                        let column = root.columnOrder[slot]
                        if (!root.columnVisible(column)) return 0
                        let needed = chosenWidth(slot)
                        if (column !== root.titleColumn || explicitColumnWidth(slot) >= 0) return needed
                        let other = 0
                        for (let i = 0; i < root.columnOrder.length; i++)
                            if (i !== slot && root.columnVisible(root.columnOrder[i])) other += chosenWidth(i)
                        // The title takes what the other columns leave, down to 240 px, and elides; past
                        // that the table scrolls sideways rather than pushing Stores, Time and Label away.
                        return Math.max(Math.min(needed, root.titleFitLimit), width - other)
                    }
                    property bool localView: !!desktop.view.local
                    onLocalViewChanged: forceLayout()
                    // Emitted once per column whose visual slot changed, so slots can be assigned directly.
                    onColumnMoved: (logicalIndex, oldVisualIndex, newVisualIndex) => {
                        desktop.model.noteColumnMove()
                        let order = root.columnOrder.slice()
                        order[newVisualIndex] = logicalIndex
                        root.columnOrder = order
                    }
                    onWidthChanged: forceLayout()
                    resizableColumns: true
                    Connections {
                        target: desktop.model
                        function onColumnContentsChanged() { Qt.callLater(root.measureColumns) }
                        function onStatusContentsChanged() { Qt.callLater(root.measureStatus) }
                        function onRowsChanged() { root.textWidths = null }
                        function onModelAboutToBeReset() { table.cancelInput() }
                        function onRowsAboutToBeRemoved() { table.cancelInput() }
                        function onRowsAboutToBeInserted() { table.cancelInput() }
                        function onModelReset() {
                            // Qt 6.11: moving a column also freezes a row mapping sized to the rows of that
                            // moment, and the next larger view aborted the app in getRowHeight. Rows are
                            // never reordered here, so the mapping is dropped; the column order stays.
                            table.clearRowReordering()
                        }
                    }
                    // Declared inside the Flickable, the handler sits on its contentItem, so the point
                    // already includes the scroll offset; mapping it again lit a row further down.
                    HoverHandler { id: tableHover }
                    readonly property int hoverRow: tableHover.hovered ? cellAtPosition(tableHover.point.position, true).y : -1
                    delegate: Rectangle {
                        id: cell
                        required property string display
                        required property bool chosen
                        required property string status
                        required property real progress
                        required property bool local
                        required property bool manual
                        required property string trackKey
                        required property string camelot
                        required property string stores
                        required property int row
                        required property int column
                        // The loaded track, playing or paused.
                        readonly property bool playing: desktop.audioKey === trackKey
                        readonly property bool titleCell: column === root.titleColumn
                        implicitHeight: root.rowHeight; implicitWidth: 100
                        color: chosen ? root.rowSelection : (row % 2 ? root.panel : root.bg)
                        // Only the hover layer fades; theme and selection colours switch at once.
                        // A delegate taken from the pool shows its new row's state without fading into it.
                        property bool recycled: false
                        TableView.onPooled: {
                            recycled = true
                            resetFlash()
                            // A range drag keeps its mouse grab when scrolling past the first row.
                            if ((table.gesture === cellMouse && cellMouse.deferred) || editorLoader.active) table.cancelInput()
                        }
                        TableView.onReused: {
                            Qt.callLater(() => recycled = false)
                            if (flashStatus) flash.restart()
                        }
                        Rectangle {
                            objectName: "hoverShade"
                            anchors.fill: parent; color: root.hoverSurface
                            // Never under the playing tint, which with it would take muted words below 4.5:1.
                            opacity: !cell.chosen && !cell.playing && cell.row === table.hoverRow ? 1 : 0
                            Behavior on opacity { enabled: root.motion && !cell.recycled; NumberAnimation { duration: 120 } }
                        }
                        Rectangle {
                            objectName: "columnDragShade"
                            z: 5; anchors.fill: parent; color: root.accent; opacity: .23
                            visible: columnDrag.dragging && columnDrag.source === cell.column
                        }
                        // The loaded track's row: an accent tint and a bar at its left edge, both quieter while paused.
                        Rectangle {
                            objectName: "playingTint"
                            visible: cell.playing; anchors.fill: parent; color: root.accent
                            // Kept faint in the light theme so it never reads as the selection colour, and in the dark one so muted words keep 4.5:1 on it.
                            opacity: desktop.playing ? (root.dark ? .18 : .09) : (root.dark ? .08 : .04)
                        }
                        Rectangle {
                            objectName: "nowPlayingBar"
                            visible: cell.playing && cell.column === root.firstVisibleColumn
                            width: 3; height: parent.height
                            color: cell.chosen ? root.rowSelectionText : desktop.playing ? root.accent : root.muted
                            opacity: cell.chosen && !desktop.playing ? .5 : 1
                        }
                        readonly property string flashStatus: root.flashKeys[trackKey] === status ? status : ""
                        function resetFlash() {
                            flash.stop()
                            flashOverlay.opacity = 0
                            cellText.scale = 1
                        }
                        onFlashStatusChanged: {
                            if (flashStatus && !recycled) flash.restart()
                            else resetFlash()
                        }
                        Component.onCompleted: if (flashStatus) flash.restart()
                        ParallelAnimation {
                            id: flash
                            NumberAnimation { target: flashOverlay; property: "opacity"; from: .45; to: 0; duration: 650; easing.type: Easing.OutQuad }
                            NumberAnimation { target: cellText; property: "scale"; from: cell.column === 0 ? 1.3 : 1; to: 1; duration: 350; easing.type: Easing.OutBack }
                        }
                        Rectangle {
                            id: flashOverlay
                            anchors.fill: parent; opacity: 0
                            color: ["got", "skip", "opened"].indexOf(cell.flashStatus) >= 0 ? root.statusColor(cell.flashStatus) : cell.chosen ? root.rowSelectionText : root.accent
                        }
                        Rectangle {
                            visible: cell.progress >= 0
                            // Each cell paints its slice of one continuous row-wide fill.
                            width: Math.max(0, Math.min(cell.width,
                                table.contentWidth * Math.max(0, Math.min(1, cell.progress)) - cell.x))
                            height: parent.height
                            color: cell.chosen ? root.rowSelectionText : root.accent
                            opacity: cell.chosen ? 0.2 : root.dark ? 0.28 : 0.20
                            clip: true
                            // The sweep binding lives inside the loaded item, so idle cells never evaluate it.
                            Loader {
                                active: cell.progress >= 0 && cell.progress < 1 && root.motion
                                height: parent.height
                                sourceComponent: Rectangle {
                                    x: root.shimmerPhase * (table.contentWidth * cell.progress + 160) - 160 - cell.x
                                    width: 160; height: parent ? parent.height : 0
                                    gradient: Gradient {
                                        orientation: Gradient.Horizontal
                                        GradientStop { position: 0; color: "transparent" }
                                        GradientStop { position: .5; color: Qt.rgba(1, 1, 1, .9) }
                                        GradientStop { position: 1; color: "transparent" }
                                    }
                                }
                            }
                        }
                        // One outline around the whole keyboard row: each cell draws its top and bottom edge,
                        // and only the outermost visible columns draw the sides.
                        Item {
                            objectName: "keyboardRow"
                            visible: row === table.keyboardRow && table.activeFocus; anchors.fill: parent
                            readonly property color edge: cell.chosen ? root.rowSelectionText : root.accent
                            Rectangle { width: parent.width; height: 1; color: parent.edge }
                            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: parent.edge }
                            Rectangle { visible: cell.column === root.firstVisibleColumn; width: 1; height: parent.height; color: parent.edge }
                            Rectangle { visible: cell.column === root.lastVisibleColumn; anchors.right: parent.right; width: 1; height: parent.height; color: parent.edge }
                        }
                        // In a playlist, a folder before the name says the track is on this computer.
                        readonly property bool found: cell.titleCell && cell.local && !table.localView
                        // A YouTube API video carries the YouTube mark before its title, as YouTube published it.
                        required property bool youtubeApi
                        readonly property bool fromYouTube: cell.titleCell && cell.youtubeApi
                        readonly property bool chipColumn: cell.column === 4 || cell.column === 5
                        Loader {
                            anchors.fill: parent
                            sourceComponent: cell.titleCell ? titleIcons : cell.column === 0 ? statusBadge
                                           : cell.chipColumn ? musicChip : cell.column === 9 ? storeBadges : null
                        }
                        Component {
                            id: titleIcons
                            Item {
                                ColorImage {
                                    objectName: "youtubeMark"
                                    visible: cell.fromYouTube
                                    x: 25; anchors.verticalCenter: parent.verticalCenter
                                    width: 18; height: 18; sourceSize: Qt.size(18, 18); source: "icons/provider-youtube.svg"
                                    color: root.brandMono(cell.chosen, "youtube")
                                    HoverHandler { id: youtubeHover }
                                    ToolTip.visible: youtubeHover.hovered; ToolTip.delay: root.tipDelay
                                    ToolTip.text: qsTr("From YouTube: the video title and channel as published")
                                    Accessible.role: Accessible.Graphic; Accessible.name: qsTr("From YouTube")
                                }
                                // The name keeps a fixed slot for the play state, so it never shifts when a track starts or stops.
                                ColorImage {
                                    objectName: "playState"
                                    visible: cell.playing
                                    x: 7; anchors.verticalCenter: parent.verticalCenter
                                    width: 12; height: 12; sourceSize: Qt.size(12, 12)
                                    source: desktop.playing ? "icons/play.svg" : "icons/pause.svg"
                                    color: cell.chosen ? root.rowSelectionText : desktop.playing ? root.accent : root.muted
                                }
                                ColorImage {
                                    objectName: "foundLocally"
                                    visible: cell.found
                                    x: cell.fromYouTube ? 47 : 25; anchors.verticalCenter: parent.verticalCenter
                                    width: 14; height: 14; sourceSize: Qt.size(14, 14); source: "icons/folder.svg"
                                    color: cell.chosen ? root.rowSelectionText : root.silver
                                    HoverHandler { id: foundHover }
                                    ToolTip.visible: foundHover.hovered; ToolTip.delay: root.tipDelay; ToolTip.text: cell.manual ? qsTr("A file you linked") : qsTr("Found in your local files")
                                }
                            }
                        }
                        Component {
                            id: statusBadge
                            Item {
                                // On a selected row the status keeps its colour on a panel pill, like the chips and store badges.
                                Rectangle {
                                    objectName: "statusPill"
                                    visible: cell.chosen && cell.progress < 0 && cell.display !== ""
                                    // Clear of the loaded-track bar, which takes the same colour family on a selected row.
                                    readonly property real inset: (statusIcon.visible ? 3 : 21) + (cell.playing && cell.column === root.firstVisibleColumn ? 2 : 0)
                                    x: inset; anchors.verticalCenter: parent.verticalCenter
                                    width: cellText.x + Math.min(cellText.contentWidth, cellText.width) + 4 - inset
                                    height: root.compactRows ? 18 : 20; radius: 4; color: root.panel
                                }
                                // The status as a small icon before its word; New has none, so decided tracks stand out.
                                ColorImage {
                                    id: statusIcon
                                    objectName: "statusIcon"
                                    readonly property string icon: cell.progress >= 0 ? "" : ({ got: "owned", skip: "skip", opened: "link", played: "play" })[cell.status] || ""
                                    visible: icon !== ""
                                    x: 7; anchors.verticalCenter: parent.verticalCenter
                                    width: 12; height: 12; sourceSize: Qt.size(12, 12)
                                    source: icon ? "icons/" + icon + ".svg" : ""
                                    color: root.statusColor(cell.status)
                                }
                            }
                        }
                        Component {
                            id: musicChip
                            Item {
                                Chip {
                                    visible: cell.display !== ""
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.right: cell.column === 4 ? parent.right : undefined
                                    anchors.left: cell.column === 5 ? parent.left : undefined
                                    anchors.margins: 6
                                    text: cell.display
                                    code: cell.column === 5 ? cell.camelot : ""
                                    selected: cell.chosen
                                    match: !cell.playing && (cell.column === 5 ? root.harmonic(cell.camelot, desktop.nowPlaying.camelot || "")
                                                                                 : cell.column === 4 && root.tempoMatch(parseFloat(cell.display), desktop.nowPlaying.bpm || 0))
                                }
                            }
                        }
                        Component {
                            id: storeBadges
                            Item {
                                Row {
                                    anchors.fill: parent; anchors.leftMargin: 7; anchors.rightMargin: 4; spacing: 4; clip: true
                                    Repeater {
                                        // "no-link" is the absence of a store, so it leaves the cell empty.
                                        // A gate badge names its site; its category (same position) picks the colour.
                                        model: cell.display.split(", ").map((name, i) => ({ name: name, category: cell.stores.split(", ")[i] }))
                                                                   .filter(s => s.name && s.category !== "no-link")
                                        Rectangle {
                                            required property var modelData
                                            width: badge.implicitWidth + 30; height: root.compactRows ? 18 : 20; radius: 4
                                            anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                                            color: cell.chosen ? root.panel : root.alternate
                                            StoreMark { x: 3; anchors.verticalCenter: parent.verticalCenter; category: parent.modelData.category || ""; scale: root.compactRows ? .875 : 1 }
                                            Label { id: badge; x: 23; anchors.verticalCenter: parent.verticalCenter; text: parent.modelData.name; textFormat: Text.PlainText; font.pixelSize: root.fontCaption; color: root.storeColor(parent.modelData.category) }
                                        }
                                    }
                                }
                            }
                        }
                        Label {
                            id: cellText
                            transformOrigin: Item.Left
                            visible: cell.column !== 9 && !cell.chipColumn
                            anchors.fill: parent; anchors.rightMargin: 7; anchors.leftMargin: cell.titleCell ? 25 + (cell.fromYouTube ? 22 : 0) + (cell.found ? 20 : 0) : cell.column === 0 ? 25 : 7
                            verticalAlignment: Text.AlignVCenter; textFormat: Text.PlainText; elide: Text.ElideRight
                            horizontalAlignment: [4, 6, 8, 12].indexOf(cell.column) >= 0 ? Text.AlignRight : Text.AlignLeft
                            font.features: root.tabular
                            text: cell.display
                            color: cell.column === 0 && cell.progress < 0 ? root.statusColor(cell.status) : cell.chosen ? root.rowSelectionText
                                 : cell.progress >= 0 ? root.fg : [3, 7, 8, 10, 11].indexOf(cell.column) >= 0 ? root.muted : root.fg
                        }
                        MouseArea {
                            id: cellMouse
                            anchors.fill: parent; acceptedButtons: Qt.LeftButton | Qt.RightButton
                            // Dragging across rows selects them, so the view never takes the press over to flick.
                            preventStealing: true
                            property int dragRow: -1
                            // Choose once per gesture: selected tracks travel together. From an unselected
                            // row, drag sideways to a playlist or vertically to select a range.
                            property bool decidingDrag: false
                            property bool deferred: false
                            property point pressedAt
                            onPressed: function(mouse) {
                                // Taking focus first saves an open in-place edit (its editor saves on focus loss)
                                // before the selection or the menu change anything.
                                table.forceActiveFocus()
                                table.gesture = cellMouse
                                slowClick.stop()
                                dragRow = row
                                pressedAt = Qt.point(mouse.x, mouse.y)
                                let toggle = (mouse.modifiers & Qt.ControlModifier) !== 0, extend = (mouse.modifiers & Qt.ShiftModifier) !== 0
                                deferred = mouse.button === Qt.LeftButton && chosen && !toggle && !extend
                                decidingDrag = mouse.button === Qt.LeftButton && !toggle && !extend
                                if (mouse.button === Qt.RightButton ? !chosen : !deferred) desktop.model.select(row, toggle, extend)
                            }
                            onPositionChanged: function(mouse) {
                                if (!(mouse.buttons & Qt.LeftButton) || dragRow < 0) return
                                if (trackDrag.Drag.active) { trackDrag.follow(mapToItem(null, mouse.x, mouse.y)); return }
                                if (decidingDrag) {
                                    let dx = mouse.x - pressedAt.x, dy = mouse.y - pressedAt.y
                                    if (Math.hypot(dx, dy) < Application.styleHints.startDragDistance) return
                                    decidingDrag = false
                                    if (deferred || Math.abs(dx) > Math.abs(dy)) {
                                        deferred = false
                                        slowClick.stop()
                                        trackDrag.start(mapToItem(null, mouse.x, mouse.y))
                                        return
                                    }
                                }
                                // The row under the pointer; past the top or bottom edge the view scrolls a row per move.
                                let y = mapToItem(table.contentItem, mouse.x, mouse.y).y
                                let top = table.contentY, bottom = table.contentY + table.height - 1
                                let target = table.cellAtPosition(Qt.point(cell.x + 1, Math.max(top, Math.min(bottom, y))), true).y
                                if (target < 0) return
                                if (y < top) target = Math.max(0, target - 1)
                                else if (y > bottom) target = Math.min(table.rows - 1, target + 1)
                                if (target === dragRow) return
                                dragRow = target
                                desktop.model.select(target, (mouse.modifiers & Qt.ControlModifier) !== 0, true)
                                table.positionViewAtRow(target, TableView.Contain)
                            }
                            onReleased: {
                                if (table.gesture !== cellMouse) return
                                table.gesture = null
                                dragRow = -1
                                if (trackDrag.Drag.active) { trackDrag.Drag.drop(); return }
                                if (!deferred) return
                                deferred = false
                                let only = desktop.model.counts.selected === 1
                                desktop.model.select(row, false, false)
                                if (only && cell.editable) { slowClick.key = cell.trackKey; slowClick.column = cell.column; slowClick.restart() }
                            }
                            onCanceled: if (table.gesture === cellMouse) table.cancelInput()
                            function cancelGesture() {
                                dragRow = -1
                                deferred = false
                                trackDrag.Drag.cancel()
                            }
                            onClicked: function(mouse) { if (mouse.button === Qt.RightButton) contextMenu.popup() }
                            // A double click always plays; renaming is F2 or a slow second click on a selected name.
                            onDoubleClicked: function(mouse) {
                                if (mouse.button !== Qt.LeftButton) return
                                if (table.gesture === cellMouse) table.gesture = null
                                deferred = false
                                slowClick.stop()
                                desktop.action("play")
                            }
                        }
                        // In folder views the artist and the file's name are edited in place;
                        // a new name renames the file on disk.
                        readonly property bool editable: table.localView && (cell.column === 1 || cell.column === root.titleColumn)
                        Loader {
                            id: editorLoader
                            active: cell.editable && table.editKey === cell.trackKey && table.editColumn === cell.column
                            anchors.fill: parent; anchors.margins: 2; z: 2
                            sourceComponent: TextField {
                                objectName: "cellEditor"
                                property var owner
                                leftPadding: 5; rightPadding: 5; topPadding: 0; bottomPadding: 0
                                background: Rectangle { color: root.panel; border.color: root.accent; border.width: 2; radius: 3 }
                                property bool done: false
                                function finish(save) {
                                    if (done) return
                                    done = true
                                    if (save && owner && owner.generation === desktop.view.generation && text.trim() !== owner.text)
                                        desktop.rename(owner.key, owner.field, text)
                                    Qt.callLater(table.stopEditing, owner)
                                }
                                Component.onCompleted: {
                                    owner = table.editTarget
                                    table.activeEditor = this
                                    owner.text = cell.display
                                    text = owner.text
                                    forceActiveFocus()
                                    selectAll()
                                }
                                // Handled here: the field would let Enter on to the table, where it opens links.
                                Keys.onReturnPressed: event => { finish(true); event.accepted = true }
                                Keys.onEnterPressed: event => { finish(true); event.accepted = true }
                                onActiveFocusChanged: if (!activeFocus) finish(true)
                                Keys.onEscapePressed: event => { finish(false); event.accepted = true }
                                // Every key belongs to the editor: no single-key shortcut fires while typing.
                                Keys.onShortcutOverride: event => event.accepted = true
                                Keys.onUpPressed: event => event.accepted = true
                                Keys.onDownPressed: event => event.accepted = true
                                Accessible.name: cell.column === root.titleColumn ? qsTr("Track name") : qsTr("Artist")
                            }
                        }
                    }
                    property Item gesture: null
                    property var editTarget: null
                    property Item activeEditor: null
                    readonly property string editKey: editTarget ? editTarget.key : ""
                    readonly property int editColumn: editTarget ? editTarget.column : -1
                    onGestureChanged: if (!gesture && root.deferredFilter) Qt.callLater(root.resumeFilter)
                    onActiveEditorChanged: if (!activeEditor && root.deferredFilter) Qt.callLater(root.resumeFilter)
                    function cancelInput() {
                        slowClick.stop()
                        if (gesture) {
                            gesture.cancelGesture()
                            gesture = null
                        }
                        if (activeEditor) activeEditor.finish(false)
                        activeEditor = null
                        editTarget = null
                    }
                    function startEditing(key, column) {
                        editTarget = {key, column, generation: root.viewGeneration, field: column === root.titleColumn ? "title" : "artist"}
                    }
                    // A menu opened by the click that ended the edit keeps the keyboard; focus comes back when it closes.
                    function stopEditing(owner) {
                        if (editTarget !== owner) return
                        activeEditor = null
                        editTarget = null
                        if (!contextMenu.visible) forceActiveFocus()
                    }
                    function popupMenu() {
                        if (keyboardRow >= 0) positionViewAtRow(keyboardRow, TableView.Contain)
                        let item = keyboardRow >= 0 ? itemAtCell(Qt.point(root.titleColumn, keyboardRow)) : null
                        if (item) contextMenu.popup(item, 0, item.height); else contextMenu.popup(table, 0, 0)
                    }
                    // A second click on the only selected name renames it once a double click is ruled out.
                    Timer {
                        id: slowClick
                        property string key: ""
                        property int column: -1
                        interval: Qt.styleHints.mouseDoubleClickInterval + 100
                        onTriggered: if (desktop.model.counts.selected === 1 && desktop.model.firstSelectedKey === key) table.startEditing(key, column)
                    }
                    // Shift extends from the anchor; Ctrl+Shift adds the range to the selection.
                    // Without a keyboard row, moving down starts at the first row and moving up at the last.
                    function moveCursor(delta, event) {
                        if (rows === 0) return
                        let extend = (event.modifiers & Qt.ShiftModifier) !== 0, add = extend && (event.modifiers & Qt.ControlModifier) !== 0
                        let target = Math.max(0, Math.min(rows - 1, (keyboardRow >= 0 ? keyboardRow : delta > 0 ? -1 : rows) + delta))
                        desktop.model.select(target, add, extend)
                        positionViewAtRow(target, TableView.Contain)
                    }
                    readonly property int pageRows: Math.max(1, Math.floor(height / root.rowHeight) - 1)
                    Keys.onUpPressed: event => moveCursor(-1, event)
                    Keys.onDownPressed: event => moveCursor(1, event)
                    Keys.onPressed: function(event) {
                        event.accepted = true
                        if (event.matches(StandardKey.Copy)) root.copied(desktop.copy())
                        else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) { if (root.hasSelection) desktop.action("play") }
                        else if (event.key === Qt.Key_F2) {
                            if (desktop.view.local && desktop.model.counts.selected === 1) {
                                if (keyboardRow >= 0) positionViewAtRow(keyboardRow, TableView.Contain)
                                startEditing(desktop.model.firstSelectedKey, root.titleColumn)
                            }
                        }
                        else if (event.key === Qt.Key_Menu || (event.key === Qt.Key_F10 && (event.modifiers & Qt.ShiftModifier))) popupMenu()
                        else if (event.key === Qt.Key_Delete) { if (root.hasSelection && root.removableView) desktop.action("remove") }
                        else if (event.key === Qt.Key_Home) moveCursor(-rows, event)
                        else if (event.key === Qt.Key_End) moveCursor(rows, event)
                        else if (event.key === Qt.Key_PageUp) moveCursor(-pageRows, event)
                        else if (event.key === Qt.Key_PageDown) moveCursor(pageRows, event)
                        else event.accepted = false
                    }
                    ScrollBar.vertical: ScrollBar {}
                    ScrollBar.horizontal: ScrollBar {}
                    Accessible.name: qsTr("Tracks")
                    // The rows are drawn cells, so screen readers learn the keyboard row from here.
                    Accessible.description: {
                        void desktop.model.selectionKinds  // read again when the selection changes
                        if (keyboardRow < 0 || keyboardRow >= rows) return ""
                        let index = column => desktop.model.index(keyboardRow, column)
                        let words = [1, 2, 0].map(column => desktop.model.data(index(column)) || "").filter(text => text)
                        if (desktop.model.data(index(0), Qt.UserRole + 1)) words.push(qsTr("selected"))
                        return words.concat(qsTr("%1 of %2").arg(keyboardRow + 1).arg(rows)).join(", ")
                    }
                }
                ColumnLayout {
                    id: emptyState; objectName: "emptyState"
                    // As wide as the buttons in the languages that need more: past the column they would hang off to the right.
                    anchors.centerIn: parent; width: Math.min(parent.width - 40, Math.max(520, start ? startButtons.implicitWidth : 0)); spacing: 12
                    visible: !root.hasRows && desktop.ready
                    // Nothing open yet: what to do first, as buttons, with the keys underneath.
                    readonly property bool start: !desktop.view.title
                    // Left out when the buttons need a second row, so the block stays no taller than in one row.
                    ColorImage {
                        visible: emptyState.start && startButtons.columns === 3; Layout.alignment: Qt.AlignHCenter
                        Layout.preferredWidth: 40; Layout.preferredHeight: 40; sourceSize: Qt.size(40, 40)
                        source: "icons/playlist.svg"; color: root.muted
                    }
                    Label {
                        visible: emptyState.start; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter
                        text: qsTr("Start digging"); font.pixelSize: root.fontTitle; font.bold: true; color: root.fg
                        Accessible.role: Accessible.Heading
                    }
                    Label {
                        Layout.fillWidth: true; wrapMode: Text.WordWrap; horizontalAlignment: Text.AlignHCenter; color: root.muted
                        text: desktop.model.counts.total > 0 ? qsTr("No tracks match the search or filters. Press Esc to clear them.")
                            : desktop.view.title ? qsTr("This view has no tracks.")
                            : qsTr("Pick a playlist or folder in the sidebar, or add one.")
                    }
                    // One row while the buttons fit the table area, else two rows (most languages at 760 px), else one per row.
                    GridLayout {
                        id: startButtons
                        visible: emptyState.start; Layout.alignment: Qt.AlignHCenter; columnSpacing: 8; rowSpacing: 8
                        readonly property real room: emptyState.parent.width - 40
                        readonly property real pair: emptyAddPlaylist.implicitWidth + emptyAddFolder.implicitWidth + 8
                        columns: pair + emptyImportProfile.implicitWidth + 8 <= room ? 3 : pair <= room ? 2 : 1
                        AppButton { id: emptyAddPlaylist; objectName: "emptyAddPlaylist"; action: addPlaylistAction; highlighted: true; Layout.fillWidth: startButtons.columns === 1 }
                        AppButton { id: emptyAddFolder; objectName: "emptyAddFolder"; action: addFolderAction; Layout.fillWidth: startButtons.columns === 1 }
                        AppButton {
                            id: emptyImportProfile; objectName: "emptyImportProfile"
                            Layout.columnSpan: startButtons.columns === 2 ? 2 : 1; Layout.alignment: Qt.AlignHCenter; Layout.fillWidth: startButtons.columns === 1
                            text: qsTr("Import profile playlists…"); onClicked: desktop.action("profile")
                        }
                    }
                    Label {
                        visible: emptyState.start; Layout.fillWidth: true; wrapMode: Text.WordWrap; horizontalAlignment: Text.AlignHCenter
                        text: qsTr("Shortcuts: A adds a playlist, Ctrl+O a folder; F1 lists every key.")
                        color: root.muted; font.pixelSize: root.fontCaption
                    }
                    AppButton {
                        objectName: "clearFilters"; Layout.alignment: Qt.AlignHCenter
                        visible: desktop.model.counts.total > 0 && root.filtersActive
                        text: qsTr("Clear filters"); onClicked: { root.resetFilters(true); table.forceActiveFocus() }
                    }
                }
                }
                Rectangle {
                    id: errorBanner; objectName: "errorBanner"
                    visible: root.errorMessage.length > 0
                    Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.rightMargin: root.edge
                    implicitHeight: errorContent.implicitHeight + 16
                    color: root.panel; border.color: root.danger; radius: 4
                    // Screen readers announce it as an alert when it appears.
                    Accessible.role: Accessible.AlertMessage
                    Accessible.name: root.errorMessage
                    RowLayout {
                        id: errorContent
                        anchors.fill: parent; anchors.margins: 8
                        Label {
                            id: errorText
                            Layout.fillWidth: true; Layout.minimumWidth: 0
                            text: root.errorMessage; textFormat: Text.PlainText
                            wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
                            color: root.danger; Accessible.name: text
                        }
                        // Three lines at most: a longer message ends in "…" and its button says the rest is there.
                        AppButton { objectName: "errorDetails"; text: errorText.truncated ? qsTr("Show full error") : qsTr("Details"); onClicked: messageLog.open() }
                        FlatButton { objectName: "dismissError"; text: qsTr("Dismiss error"); icon.source: "icons/close.svg"; onClicked: root.errorMessage = "" }
                    }
                }
            }
        }
        // Status spans the whole window below the sidebar and the table.
        Rectangle {
            id: statusBar; objectName: "statusBar"
            Layout.fillWidth: true; Layout.minimumWidth: 0
            implicitHeight: 28; color: root.panel
            // The worker's visible operation (§3.8): a main job first, the background scan when none runs.
            readonly property var op: desktop.operation
            readonly property bool operating: op.busy === true
            readonly property bool narrow: width < 900
            readonly property string opText: op.text || qsTr("Working…")
            readonly property string opCounts: operating ? root.operationCounts(op) : ""
            Rectangle { width: parent.width; height: 1; color: root.alternate }
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 8; spacing: 8
                Label {
                    // Counts keep their width; the message beside them gives way first. A narrow window
                    // running an operation leaves the room to it and its Cancel.
                    Layout.maximumWidth: parent.width * 0.7; Layout.minimumWidth: 0
                    objectName: "statusCounts"
                    visible: !(statusBar.operating && statusBar.narrow)
                    color: root.muted; elide: Text.ElideRight; font.features: root.tabular
                    property var c: desktop.model.counts
                    text: root.hasRows || c.total > 0 ? qsTr("%1 / %2 tracks · owned %3 · skipped %4").arg(c.visible).arg(c.total).arg(c.got).arg(c.skipped) : ""
                    Accessible.name: text
                    Accessible.description: qsTr("Tracks shown of all tracks in this view, and how many are owned or skipped")
                }
                BusyIndicator {
                    running: (desktop.busy || root.shuttingDown || !desktop.ready) && !operationBar.visible
                    visible: running; implicitHeight: 22; implicitWidth: 22
                    Accessible.name: qsTr("Working")
                }
                // A known total fills the bar; an unknown one animates it, with no share made up.
                ProgressBar {
                    id: operationBar; objectName: "operationProgress"
                    visible: statusBar.operating && !root.shuttingDown
                    indeterminate: !(statusBar.op.total > 0)
                    value: statusBar.op.total > 0 ? Math.min(statusBar.op.done / statusBar.op.total, 1) : 0
                    // Narrow, the bar makes room for the operation's words.
                    Layout.preferredWidth: statusBar.narrow ? 96 : 160; Layout.minimumWidth: 60
                    Accessible.name: statusBar.opText
                    Accessible.description: statusBar.opCounts
                }
                // Cancels the operation on screen, by its id; a job that cannot stop (signing out, a background
                // refresh) or a moment with no job named shows none.
                FlatButton {
                    objectName: "operationCancel"
                    readonly property bool cancelling: statusBar.operating && statusBar.op.state === "cancelling"
                    // The job an interaction began on (press, key-down or an accessible press), kept to its end:
                    // a job that takes the bar meanwhile is never cancelled in its place.
                    property bool armed: false
                    property string armedId: ""
                    function arm() {
                        armed = true
                        armedId = statusBar.operating && statusBar.op.cancellable ? statusBar.op.id : ""
                    }
                    text: cancelling ? qsTr("Cancelling…") : qsTr("Cancel")
                    display: AbstractButton.TextOnly; implicitHeight: 24
                    visible: !root.shuttingDown && statusBar.operating && (statusBar.op.cancellable || cancelling)
                    onVisibleChanged: {
                        armed = false
                        if (!visible && activeFocus) table.forceActiveFocus()
                    }
                    focusPolicy: Qt.StrongFocus
                    // While cancelling it stays where it is, focused and inert, in the disabled colour.
                    palette.buttonText: cancelling ? root.disabledFg : root.fg
                    ToolTip.text: statusBar.operating ? qsTr("Cancel: %1").arg(statusBar.opText) : text
                    Accessible.name: cancelling ? text : ToolTip.text
                    onPressed: if (!armed) arm()  // a held Space presses again; the first job stays
                    onCanceled: armed = false
                    onClicked: {
                        if (!armed) arm()
                        armed = false
                        if (armedId) desktop.cancelOperation(armedId)  // '' while cancelling or unnamed: nothing
                    }
                    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) clicked() }
                    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) clicked() }
                    // A held Space repeats as release + press pairs; only the real release may click.
                    Keys.onPressed: event => { event.accepted = event.key === Qt.Key_Space && event.isAutoRepeat }
                    Keys.onReleased: event => { event.accepted = event.key === Qt.Key_Space && event.isAutoRepeat }
                }
                Label {
                    objectName: "statusMessage"
                    // During an operation its counts follow the words directly and the spacer after them takes the rest;
                    // short of room the words give way first.
                    Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.maximumWidth: statusBar.operating ? Math.ceil(implicitWidth) : -1
                    textFormat: Text.PlainText; elide: Text.ElideRight
                    readonly property var importing: desktop.importProgress
                    text: root.shuttingDown ? qsTr("Closing…") : !desktop.ready ? qsTr("Loading library…")
                        : statusBar.operating ? statusBar.opText
                        : importing.stage ? importing.stage + (importing.total ? " " + importing.done + " / " + importing.total : "")
                        : desktop.level === "error" ? (root.errorMessage ? qsTr("Error — see the message above") : "") : desktop.message
                    font.features: root.tabular
                    readonly property bool error: desktop.level === "error" && !statusBar.operating
                    color: error ? root.danger : root.muted
                    font.bold: error
                    ToolTip.visible: hovered && text.length > 0; ToolTip.delay: root.tipDelay; ToolTip.text: text
                    HoverHandler { id: messageHover }
                    property bool hovered: messageHover.hovered
                    TapHandler { onTapped: messageLog.open() }
                    Accessible.name: text
                }
                // Done of total in the operation's unit and a whole percentage, or only the count when the total is unknown.
                Label {
                    objectName: "operationCounts"
                    visible: text.length > 0
                    text: root.shuttingDown ? "" : statusBar.opCounts
                    Layout.fillWidth: true; Layout.minimumWidth: Math.min(implicitWidth, 120); Layout.maximumWidth: Math.ceil(implicitWidth)
                    textFormat: Text.PlainText; elide: Text.ElideRight; font.features: root.tabular; color: root.muted
                    Accessible.name: text
                }
                Item { visible: statusBar.operating; Layout.fillWidth: true }
                FlatButton {
                    objectName: "statusUpdate"
                    visible: desktop.updateVersion.length > 0
                    enabled: desktop.ready && !root.shuttingDown
                    focusPolicy: Qt.StrongFocus
                    implicitWidth: 26; implicitHeight: 24
                    icon.source: "icons/download.svg"; icon.color: enabled ? root.accent : root.disabledFg
                    text: qsTranslate("Bridge", "Desktop update available") + " · " + desktop.updateVersion
                    onClicked: desktop.checkForUpdates()
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()
                }
                Label {
                    objectName: "statusVersion"
                    text: desktop.version
                    color: root.muted
                    font.features: root.tabular
                    Accessible.name: qsTranslate("Bridge", "Version") + " " + text
                }
                // The author's signature opens Peregrin's Instagram; a narrow window keeps only the icon, none while busy.
                FlatButton {
                    objectName: "signature"
                    // Narrow and busy, the operation and Cancel need the room.
                    visible: !((desktop.busy || statusBar.operating) && parent.width < 900)
                    onVisibleChanged: if (!visible && activeFocus) table.forceActiveFocus()
                    focusPolicy: Qt.StrongFocus
                    implicitHeight: 24
                    display: parent.width < 900 ? AbstractButton.IconOnly : AbstractButton.TextBesideIcon
                    text: "Peregrin"
                    icon.source: "icons/instagram.svg"; icon.color: root.muted
                    // Basic paints a focused label in the highlight role, too faint here; focus brightens it instead.
                    palette.buttonText: root.muted; palette.highlight: root.fg
                    ToolTip.text: qsTr("Peregrin on Instagram")
                    Accessible.name: ToolTip.text
                    onClicked: desktop.openProfile()
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()
                }
            }
        }
    }
    FolderDialog { id: folderDialog; title: qsTr("Add folder"); onAccepted: desktop.addFolder(selectedFolder.toString()) }
    // One keyboard focus ring for every control: 2 px in the accent colour inside whichever control
    // Tab, an arrow move or a shortcut gave focus to; a click never shows it (visualFocus).
    Rectangle {
        id: focusRing; objectName: "focusRing"
        readonly property Item target: root.activeFocusItem
        readonly property bool shown: !!target && target.visualFocus === true && target.focusRing !== false
        parent: shown ? target : root.contentItem
        visible: shown
        anchors.fill: parent; z: 1000
        // A control filled with the accent (a selected folder root) names the colour that reads on it.
        color: "transparent"; border.width: 2
        border.color: shown && target.focusRingColor !== undefined ? target.focusRingColor : root.accent
        radius: shown && target.background && typeof target.background.radius === "number" ? target.background.radius : 0
    }
    // Short confirmations (copied, added, downloaded, imported…) in the bottom-right corner: three at
    // most, each for 3 s, newest at the bottom; a click dismisses one. They never take focus. One with a
    // button (Undo) stays 10 s, waits under the pointer and while its button has the focus, and Tab reaches it.
    ListModel { id: toastModel }
    property int toastSerial: 0
    function toast(text, action, token) {
        if (!text || shuttingDown) return
        toastModel.append({text: String(text), ident: ++toastSerial, action: action || "", token: token || ""})
        while (toastModel.count > 3) {
            let old = 0  // a plain confirmation makes room before one that still offers its button
            while (old < 2 && toastModel.get(old).action) ++old
            toastModel.remove(old)
        }
    }
    // By identity: an evicted toast's delegate outlives its row briefly (index -1), and a late timer or
    // click from it must neither warn nor take a newer toast with it.
    function dismissToast(ident) {
        for (let i = 0; i < toastModel.count; ++i)
            if (toastModel.get(i).ident === ident) return toastModel.remove(i)
    }
    // A popup is outside the window's Tab order. This last stop of it passes the focus on to the first button
    // of a shown confirmation, and past the buttons Tab goes on where it would have.
    Item {
        id: toastStop
        parent: root.contentItem
        activeFocusOnTab: { for (let i = 0; i < toastModel.count; ++i) if (toastModel.get(i).action) return true; return false }
        function walk(from, step) {
            for (let i = from; i >= 0 && i < toastModel.count; i += step)
                if (toastModel.get(i).action) return toastList.itemAtIndex(i).button.forceActiveFocus(step > 0 ? Qt.TabFocusReason : Qt.BacktabFocusReason)
            nextItemInFocusChain(step > 0).forceActiveFocus(step > 0 ? Qt.TabFocusReason : Qt.BacktabFocusReason)
        }
        onActiveFocusChanged: if (activeFocus) walk(0, 1)
    }
    function copied(count) { if (count > 0) toast(qsTr("Copied to the clipboard")) }
    // Counts up to 2^53 − 1, grouped for the chosen language. qsTr's %n is 32-bit, so it only picks the plural
    // form, from a stand-in with the same last two digits (all six catalogs' rules read only those).
    function grouped(n) { return Number(n).toLocaleString(Qt.locale(languageCode), "f", 0) }
    function unitWord(unit, n) {
        const k = n < 100 ? n : 100 + n % 100
        const words = {tracks: qsTr("tracks", "", k), files: qsTr("files", "", k), playlists: qsTr("playlists", "", k),
                       items: qsTr("items", "", k), links: qsTr("links", "", k), gates: qsTr("gates", "", k)}
        const word = words[unit] || ""
        // English has no catalog: qsTr returns the plural source, so one is the singular.
        return k === 1 && word === unit ? unit.slice(0, -1) : word
    }
    function operationCounts(op) {
        const known = op.total > 0
        if (!known && !(op.done > 0)) return ""
        const size = n => Qt.locale(languageCode).formattedDataSize(n, 1, Locale.DataSizeSIFormat)
        // As the track counts beside it: "1 234 / 5 000 tracks", the word agreeing with the last number.
        const shown = op.unit === "bytes" ? (known ? size(op.done) + " / " + size(op.total) : size(op.done))
            : ((known ? grouped(op.done) + " / " + grouped(op.total) : grouped(op.done))
               + " " + unitWord(op.unit, known ? op.total : op.done)).trim()
        if (!known) return shown
        // Whole percent, never 100 before the end however close a huge count rounds.
        const percent = op.done >= op.total ? 100 : Math.min(99, Math.floor(op.done / op.total * 100))
        return shown + " · " + qsTr("%1%").arg(percent)
    }
    Popup {
        id: toasts; objectName: "toasts"
        parent: Overlay.overlay
        // Above the status bar and the error banner, clear of the window edge.
        x: parent.width - width - 16; y: parent.height - height - 36 - (errorBanner.visible ? errorBanner.height + 8 : 0)
        width: Math.min(360, root.width - 32); height: toastList.contentHeight
        padding: 0; modal: false; dim: false; focus: false
        closePolicy: Popup.NoAutoClose
        background: null
        visible: toastModel.count > 0
        contentItem: ListView {
            id: toastList; objectName: "toastList"
            interactive: false; spacing: 6; model: toastModel
            add: Transition { enabled: root.motion; NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 150 } }
            displaced: Transition { enabled: root.motion; NumberAnimation { property: "y"; duration: 150 } }
            delegate: Rectangle {
                id: toastItem
                required property int index
                required property int ident
                required property string text
                readonly property Item button: toastButton
                required property string action
                required property string token
                width: ListView.view.width; height: Math.max(toastLabel.implicitHeight, toastButton.visible ? toastButton.height : 0) + 20
                radius: 6; color: root.panel; border.color: root.border
                Label {
                    id: toastLabel
                    anchors.fill: parent; anchors.margins: 10; anchors.rightMargin: toastButton.visible ? toastButton.width + 18 : 10
                    verticalAlignment: Text.AlignVCenter
                    text: toastItem.text; textFormat: Text.PlainText; wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
                    color: root.fg
                }
                HoverHandler { id: toastHover }
                Timer {
                    running: !toastHover.hovered && !toastButton.activeFocus
                    interval: toastItem.action ? 10000 : 3000; onTriggered: root.dismissToast(toastItem.ident)
                }
                TapHandler { onTapped: root.dismissToast(toastItem.ident) }
                AppButton {
                    id: toastButton
                    objectName: "toastAction"
                    visible: toastItem.action.length > 0
                    anchors.right: parent.right; anchors.rightMargin: 10; anchors.verticalCenter: parent.verticalCenter
                    text: toastItem.action === "undo" ? qsTr("Undo") : qsTr("Check…")
                    Accessible.name: text + ": " + toastItem.text
                    onClicked: {
                        // The focus would leave with the toast: hand it back to the tracks first.
                        if (activeFocus) table.forceActiveFocus()
                        if (toastItem.action === "undo") desktop.undoChange(toastItem.token)
                        else desktop.action(toastItem.action)
                        root.dismissToast(toastItem.ident)
                    }
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()
                    Keys.onTabPressed: toastStop.walk(toastItem.index + 1, 1)
                    Keys.onBacktabPressed: toastStop.walk(toastItem.index - 1, -1)
                }
                Accessible.role: Accessible.AlertMessage
                Accessible.name: text
            }
        }
    }
    // Follows the pointer while selected tracks are dragged from the table.
    Rectangle {
        id: trackDrag; objectName: "trackDrag"
        property point at
        function follow(scenePoint) { at = root.contentItem.mapFromItem(null, scenePoint) }
        function start(scenePoint) { follow(scenePoint); Drag.active = true; desktop.dragFiles() }
        x: at.x + 12; y: at.y + 12; z: 100
        visible: Drag.active
        width: dragLabel.implicitWidth + 16; height: 24; radius: 4
        color: root.panel; border.color: root.accent
        Drag.keys: [root.trackDragKey]
        Drag.hotSpot: Qt.point(-12, -12)
        Label { id: dragLabel; anchors.centerIn: parent; text: desktop.model.counts.selected === 1 ? qsTr("1 track") : qsTr("%n tracks", "", desktop.model.counts.selected); color: root.fg; font.pixelSize: root.fontCaption }
    }
    // The sidebar menus act on the row they were opened on, not on the view that is loaded.
    // A root row passes its own row; a tree row passes the route token of the root it lies under.
    function folderMenuAt(path, row, token) {
        folderMenu.path = path
        folderMenu.token = row ? row.token || "" : token || ""
        folderMenu.inactive = !!row && (row.state === "detached" || row.state === "unavailable")
        // A pin row is unpinned through its own route; a pinned tree row through the pin it is.
        folderMenu.pinToken = row ? (row.pin ? row.token || "" : "") : desktop.pinnedFolderToken(path)
        folderMenu.pinned = row && row.kind === "device" && folderMenu.inactive
            ? false : (!!row && !!row.pin || desktop.isPinned(path))
        folderMenu.canBind = !!row && row.canBind === true
        folderMenu.popup()
    }
    AppMenu {
        id: folderMenu
        objectName: "folderMenu"
        property string path
        property string token
        property string pinToken
        property bool pinned: false
        property bool inactive: false
        property bool canBind: false
        // A device lost or swapped since the menu opened retires its tokens; nothing is sent for it.
        function live() {
            return (!token || desktop.directoryRouteCurrent(token)) && (!pinToken || desktop.directoryRouteCurrent(pinToken))
        }
        Connections { target: desktop; function onDirectoryRoutesChanged() { if (folderMenu.visible && !folderMenu.live()) folderMenu.close() } }
        AppMenuItem { objectName: "folderOpen"; text: qsTr("Open"); visible: !folderMenu.inactive; onTriggered: if (folderMenu.live()) desktop.openFolder(folderMenu.path, 0, folderMenu.token) }
        AppMenuItem { text: qsTr("Analyze folder"); visible: !folderMenu.inactive; enabled: !desktop.busy; onTriggered: if (folderMenu.live()) desktop.folderAction("analyze_folder", folderMenu.path, folderMenu.token) }
        AppMenuItem {
            text: qsTr("Rescan"); visible: !folderMenu.inactive
            onTriggered: {
                if (!folderMenu.live()) return
                desktop.rescanFolder(folderMenu.path, folderMenu.token)
                // A device folder's rescan reloads the open folder itself.
                if (!folderMenu.token && root.folderView && desktop.samePath(desktop.folder.path, folderMenu.path)) desktop.openFolder(desktop.folder.path, desktop.folder.offset)
            }
        }
        AppSeparator { visible: !folderMenu.inactive }
        AppMenuItem { text: qsTr("Show in file manager"); visible: !folderMenu.inactive; onTriggered: if (folderMenu.live()) desktop.showFolder(folderMenu.path, folderMenu.token) }
        AppMenuItem { objectName: "folderCopyPath"; text: qsTr("Copy path"); onTriggered: root.copied(desktop.copyText(folderMenu.path)) }
        AppSeparator {}
        // A pinned folder is a root of its own; unpinning takes it off the list.
        AppMenuItem { objectName: "folderPin"; text: qsTr("Pin folder"); visible: !folderMenu.pinned && !folderMenu.inactive; onTriggered: if (folderMenu.live()) desktop.folderAction("pin", folderMenu.path, folderMenu.token) }
        AppMenuItem { objectName: "folderUnpin"; text: qsTr("Unpin folder"); visible: folderMenu.pinned; onTriggered: if (folderMenu.live()) desktop.folderAction("unpin", folderMenu.path, folderMenu.pinToken) }
        // Brought back from the Folders menu, Hidden folders.
        AppMenuItem { objectName: "folderHide"; text: qsTr("Hide folder"); visible: !folderMenu.inactive; onTriggered: if (folderMenu.live()) desktop.folderAction("hide_folder", folderMenu.path, folderMenu.token) }
        // A pin saved by path alone, on a device that can be recognised again after a remount.
        AppMenuItem { objectName: "folderBind"; text: qsTr("Pin to this device"); visible: folderMenu.canBind; onTriggered: if (folderMenu.live()) desktop.folderAction("pin", folderMenu.path, folderMenu.token) }
    }
    property var selectedPlaylists: []
    readonly property var deleteSources: playlistList.activeFocus ? selectedPlaylists : (desktop.view.source ? [desktop.view.source] : [])
    property string playlistAnchor: ""
    function selectPlaylist(source, modifiers) {
        const sources = playlistList.model.filter(p => !p.pending).map(p => p.source)
        if (!sources.includes(source)) return
        const toggle = !!(modifiers & (Qt.ControlModifier | Qt.MetaModifier))
        if ((modifiers & Qt.ShiftModifier) && sources.includes(playlistAnchor)) {
            const a = sources.indexOf(playlistAnchor), b = sources.indexOf(source)
            selectedPlaylists = sources.slice(Math.min(a, b), Math.max(a, b) + 1)
        } else {
            playlistAnchor = source
            selectedPlaylists = toggle ? toggled(selectedPlaylists, source) : [source]
            if (!toggle) desktop.load(source)
        }
    }
    function playlistMenuAt(source) {
        if (!selectedPlaylists.includes(source)) {
            selectedPlaylists = [source]
            playlistAnchor = source
        }
        playlistMenu.source = source
        playlistMenu.local = source.startsWith("local-playlist:")
        playlistMenu.pending = desktop.playlists.some(p => p.source === source && p.pending)
        playlistMenu.popup()
    }
    AppMenu {
        id: playlistMenu
        objectName: "playlistMenu"
        property string source
        property bool local: false
        property bool pending: false
        readonly property var playlistEntry: {
            const target = playlistMenu.source
            return desktop.playlists.find(item => item.source === target)
        }
        readonly property int trackCount: playlistEntry?.count ?? 0
        readonly property int localFileCount: playlistEntry?.mediaCount ?? 0
        AppMenuItem { text: qsTr("Open"); enabled: !playlistMenu.pending; onTriggered: desktop.load(playlistMenu.source) }
        AppMenuItem { objectName: "acquirePlaylist"; text: root.acquireLabel("both"); enabled: !desktop.busy && !playlistMenu.pending; onTriggered: root.acquirePlaylist(playlistMenu.source) }
        // SoundCloud playlists import again from SoundCloud; local ones have nothing to fetch.
        AppMenuItem { text: qsTr("Refresh"); visible: !playlistMenu.local && !playlistMenu.source.startsWith("sc-snapshot:"); enabled: !desktop.busy && !playlistMenu.pending; onTriggered: desktop.playlistAction("refresh", playlistMenu.source) }
        AppMenuItem { text: qsTr("Restore removed tracks…"); enabled: !desktop.busy && !playlistMenu.pending && !playlistMenu.source.startsWith("sc-snapshot:"); onTriggered: desktop.playlistAction("restore", playlistMenu.source) }
        AppMenuItem { text: qsTr("Rename…"); enabled: !playlistMenu.pending; onTriggered: desktop.playlistAction("rename_playlist", playlistMenu.source) }
        AppMenuItem { text: qsTr("Duplicate…"); visible: playlistMenu.local; onTriggered: desktop.playlistAction("duplicate_playlist", playlistMenu.source) }
        // Every file of a local playlist, without opening it and selecting them all.
        AppMenuItem {
            text: playlistMenu.local && playlistMenu.localFileCount < playlistMenu.trackCount
                  ? qsTr("Export local files (%1)…").arg(playlistMenu.localFileCount) : qsTr("Export audio…")
            visible: playlistMenu.local; enabled: playlistMenu.localFileCount > 0 && !desktop.busy
            reason: playlistMenu.localFileCount === 0 ? qsTr("No local files in this playlist")
                  : desktop.busy ? qsTr("wait for the current task") : ""
            onTriggered: desktop.playlistAction("export", playlistMenu.source)
        }
        // Owned SoundCloud sets: review what this copy and SoundCloud still differ in, then push the ticked side.
        AppMenuItem { text: qsTr("Sync with SoundCloud…"); visible: playlistMenu.playlistEntry?.owned === true; enabled: !desktop.busy && !playlistMenu.pending; onTriggered: desktop.playlistAction("sync_soundcloud", playlistMenu.source) }
        AppSeparator {}
        AppMenuItem { text: root.selectedPlaylists.length > 1 ? qsTr("Delete playlists…") : qsTr("Delete playlist…"); enabled: !playlistMenu.pending; onTriggered: desktop.deletePlaylists(root.selectedPlaylists) }
    }
    AppMenu {
        id: playlistsSectionMenu
        AppMenuItem { action: addPlaylistAction }
        AppMenuItem { text: qsTr("Import profile playlists…"); onTriggered: desktop.action("profile") }
    }
    AppMenu {
        id: foldersSectionMenu
        objectName: "foldersSectionMenu"
        AppMenuItem { text: qsTr("Add folder…"); onTriggered: folderDialog.open() }
        AppSeparator {}
        // Hidden folders are listed here; choosing one shows it in the tree again.
        AppMenu {
            id: hiddenFoldersMenu
            objectName: "hiddenFoldersMenu"
            title: qsTr("Hidden folders")
            AppMenuItem { text: qsTr("None"); enabled: false; visible: desktop.hiddenFolders.length === 0 }
            MenuEntries {
                menu: hiddenFoldersMenu; at: 1; model: desktop.hiddenFolders
                delegate: AppMenuItem {
                    required property string modelData
                    text: modelData
                    onTriggered: desktop.folderAction("unhide_folder", modelData)
                }
            }
        }
    }
    // A new font forgets the widths measured with the old one and measures the columns again.
    component ColumnMetrics: FontMetrics { onFontChanged: { root.textWidths = null; Qt.callLater(root.measureColumns) } }
    ColumnMetrics { id: fitMetrics; font: root.font }
    ColumnMetrics { id: cellMetrics; font.features: root.tabular }
    ColumnMetrics { id: badgeMetrics; font.pixelSize: root.fontCaption }
    ColumnMetrics { id: chipMetrics; font.pixelSize: root.fontCaption; font.bold: true; font.features: root.tabular }
    AppMenu {
        id: columnMenu
        property int column: 0
        AppMenuItem { text: qsTr("Fit column to contents"); onTriggered: root.fitColumn(columnMenu.column) }
        AppMenuItem { text: qsTr("Fit all columns"); onTriggered: root.fitAllColumns() }
        AppMenuItem { text: qsTr("Reset column widths"); onTriggered: root.resetColumnWidths() }
        AppMenuItem { text: qsTr("Reset column order"); onTriggered: root.resetColumnOrder() }
        AppSeparator {}
        ColumnEntries { menu: columnMenu; at: 5; prefix: "column-" }
    }
    AppMenu {
        id: contextMenu
        objectName: "trackMenu"
        // One menu for a right click, the Menu key / Shift+F10 and the toolbar's "More actions", built from the
        // toolbar's own actions so labels, keys and enabled states match. Store and SoundCloud entries are hidden in
        // local views and local-file entries in online views; within a view an entry that does not apply is disabled.
        readonly property bool local: root.selectionWithFiles
        // Choose, change or detach the file of playlist tracks.
        readonly property bool files: !desktop.view.local && (root.selectionRemote || root.mixedSelection)
        readonly property int selected: desktop.model.counts.selected
        readonly property string busyReason: root.hasSelection && desktop.busy ? qsTr("wait for the current task") : ""
        // An in-place edit that the opening click ended leaves nothing focused; the table takes the keyboard back.
        onClosed: if (!root.activeFocusItem || root.activeFocusItem === root.contentItem) table.forceActiveFocus()
        AppMenuItem { objectName: "play"; text: qsTr("Play"); keys: "Enter"; onTriggered: desktop.action("play")
                      enabled: root.hasSelection && desktop.model.selectionKinds.playable > 0
                      reason: root.hasSelection && !desktop.model.selectionKinds.playable ? qsTr("no audio here: choose a file for it") : "" }
        AppMenuSection { visible: root.mixedSelection; title: qsTr("Files and SoundCloud tracks selected") }
        AppMenuItem { objectName: "acquire"; action: acquireAction; visible: root.selectionShareable; reason: contextMenu.busyReason }
        AppMenuItem { objectName: "owned"; action: ownedAction; visible: root.selectionRemote || root.mixedSelection }
        AppMenuItem { objectName: "skip"; action: skipAction }
        AppSeparator {}
        AppMenu {
            id: sendToMenu
            title: qsTr("Add to playlist")
            enabled: root.hasSelection && !desktop.busy
            maximumWidth: 360
            readonly property var targets: desktop.playlists.filter(p => !p.pending)
            readonly property var onSoundCloud: targets.filter(p => p.owned || p.verifyOwner)
            readonly property var onlyHere: targets.filter(p => !(p.owned || p.verifyOwner))
            AppMenuItem { text: qsTr("Create playlist from selection…"); onTriggered: desktop.action("save_playlist") }
            // Playlists grouped by where they live, under a heading each, instead of a suffix on every row.
            AppMenuSection { objectName: "sendToSoundCloud"; title: "SoundCloud"; visible: sendToMenu.onSoundCloud.length > 0 }
            AppMenuSection { objectName: "sendToLocal"; title: "DJ Digger"; visible: sendToMenu.onlyHere.length > 0 }
            component SendTarget: AppMenuItem {
                required property var modelData
                text: modelData.title
                enabled: root.canSendToPlaylist(modelData)
                reason: modelData.source.startsWith("sc-snapshot:") ? qsTranslate("Bridge", "Recommendation snapshots are read-only") : ""
                onTriggered: desktop.addToPlaylist(modelData.source)
            }
            // Right after the SoundCloud heading (the first entry and the heading come before).
            MenuEntries { menu: sendToMenu; at: 2; model: sendToMenu.onSoundCloud; delegate: SendTarget {} }
            Instantiator {
                model: sendToMenu.onlyHere
                delegate: SendTarget {}
                // Under their own heading, the last in the menu.
                onObjectAdded: (index, object) => sendToMenu.insertItem(sendToMenu.count, object)
                onObjectRemoved: (index, object) => sendToMenu.removeItem(object)
            }
        }
        AppMenu {
            id: storesMenu
            title: qsTr("Find in stores")
            enabled: root.hasSelection
            // The extension looks the selection up on Beatport and Bandcamp; results come back in a banner, never a cart.
            AppMenuItem {
                objectName: "findInStores"; text: qsTr("Search automatically")
                enabled: desktop.model.selectionKinds.storeSearch > 0 && !desktop.busy
                reason: !root.hasSelection ? "" : desktop.busy ? contextMenu.busyReason
                      : root.selectionApi ? qsTr("YouTube titles stay in DJ Digger")
                      : !desktop.model.selectionKinds.storeSearch ? qsTr("no title to look up") : ""
                onTriggered: desktop.action("store_search")
            }
            AppMenuItem {
                objectName: "storeResults"; text: qsTr("Store results…")
                visible: desktop.model.selectionKinds.storeSaved > 0
                enabled: !desktop.busy; reason: contextMenu.busyReason
                onTriggered: desktop.action("store_review")
            }
            // The website's own search in the browser, for one track at a time.
            component WebSearch: AppMenuItem { visible: contextMenu.selected === 1 && !root.selectionApi; onTriggered: desktop.trackLink(text) }
            AppMenuSection { title: qsTr("Find in"); visible: contextMenu.selected === 1 && !root.selectionApi }
            WebSearch { text: "Beatport" }
            WebSearch { text: "Bandcamp" }
            WebSearch { text: "YouTube" }
            WebSearch { text: "YouTube Music" }
            WebSearch { text: "Spotify" }
        }
        AppMenuItem {
            objectName: "reveal"; text: qsTr("Show file"); visible: contextMenu.local
            enabled: contextMenu.selected === 1; reason: contextMenu.selected > 1 ? qsTr("select one track") : ""
            onTriggered: desktop.reveal()
        }
        AppSeparator {}
        AppMenuItem {
            objectName: "remove"; action: removeAction; visible: root.removableView; destructive: true
            text: contextMenu.selected > 1 ? qsTr("Remove %n from playlist…", "", contextMenu.selected) : removeAction.text
        }
        // Everything needed less often, so the menu itself stays short.
        AppMenu {
            id: moreMenu
            title: qsTr("More")
            AppMenuItem { objectName: "open"; action: openAction; visible: root.selectionShareable; reason: contextMenu.busyReason }
            AppMenuItem {
                objectName: "openProvider"; visible: !!desktop.model.selectionKinds.provider
                text: qsTr("Open in %1").arg(root.providerNames[desktop.model.selectionKinds.provider] || "")
                onTriggered: desktop.openInProvider()
            }
            AppMenuItem {
                objectName: "openSoundCloud"; text: qsTr("Open track in SoundCloud")
                visible: desktop.model.selectionKinds.soundcloud && contextMenu.selected === 1
                onTriggered: desktop.trackLink("SoundCloud")
            }
            AppSeparator { visible: !desktop.view.local }
            AppMenuItem { objectName: "reset"; action: resetAction }
            AppMenuItem { objectName: "resetGlobal"; action: resetGlobalAction; visible: !desktop.view.local }
            AppMenuItem {
                objectName: "unshare"; action: unshareAction; visible: !desktop.view.local
                reason: !root.hasSelection ? "" : desktop.busy ? contextMenu.busyReason
                      : !desktop.model.selectionKinds.soundcloud ? qsTr("select SoundCloud tracks only") : ""
            }
            AppSeparator { visible: contextMenu.files }
            AppMenuItem {
                objectName: "assignFile"; action: assignFileAction; visible: contextMenu.files
                reason: desktop.model.selectionKinds.tracks > 1 ? qsTr("select one track") : contextMenu.busyReason
            }
            AppMenuItem { objectName: "detachFile"; action: detachFileAction; visible: contextMenu.files; reason: root.hasSelection ? qsTr("no linked file") : "" }
            AppSeparator { visible: contextMenu.local || root.selectionAnalyzable }
            AppMenuItem { objectName: "edit"; action: editAction; visible: contextMenu.local
                          reason: contextMenu.selected > 1 ? qsTr("select one track") : !root.selectionLocal ? qsTr("open the file's folder to edit it") : "" }
            AppMenuItem { objectName: "analyze"; action: analyzeAction; visible: root.selectionAnalyzable; reason: contextMenu.busyReason }
            AppMenuItem {
                objectName: "export"; visible: contextMenu.local; enabled: root.hasSelection && !desktop.busy; reason: contextMenu.busyReason
                text: contextMenu.selected > 1 ? qsTr("Export %n tracks…", "", contextMenu.selected) : qsTr("Export audio…")
                onTriggered: desktop.action("export")
            }
            AppSeparator {}
            AppMenuItem { objectName: "copy"; text: qsTr("Copy artist and title"); keys: "Ctrl+C"; enabled: root.hasSelection && desktop.model.selectionKinds.api < desktop.model.selectionKinds.tracks
                          reason: root.selectionApi ? qsTr("YouTube titles stay in DJ Digger") : ""; onTriggered: root.copied(desktop.copy()) }
            AppMenuItem { objectName: "copyLink"; text: qsTr("Copy link"); visible: root.selectionShareable; enabled: root.hasSelection; onTriggered: root.copied(desktop.copyLinks()) }
            AppSeparator { visible: contextMenu.local && desktop.view.local && !desktop.view.localPlaylist }
            AppMenuItem {
                objectName: "deleteFiles"; visible: contextMenu.local && desktop.view.local && !desktop.view.localPlaylist; destructive: true
                enabled: root.hasSelection && !desktop.busy; reason: contextMenu.busyReason
                text: contextMenu.selected > 1 ? qsTr("Delete %n files…", "", contextMenu.selected) : qsTr("Delete files…")
                onTriggered: desktop.action("delete_files")
            }
        }
    }
    FolderDialog {
        id: fieldFolder
        property string targetName
        // A folder list gains the folder; a folder field takes it.
        property bool append: false
        onAccepted: {
            let path = desktop.localPath(selectedFolder.toString())
            if (append) { let list = dialog.lines(targetName); if (list.indexOf(path) < 0) dialog.setLines(targetName, list.concat([path])) }
            else dialog.setValue(targetName, path)
        }
    }
    // The pickers of Mark owned and Choose file; the bridge holds which tracks they are for.
    FileDialog {
        id: ownedFile
        objectName: "ownedFile"
        title: qsTr("Choose the audio file")
        nameFilters: [qsTr("Audio files") + " (" + desktop.audioPatterns + ")"]
        onAccepted: desktop.ownedPicked(selectedFile.toString())
        onRejected: desktop.ownedPicked("")
    }
    FolderDialog {
        id: ownedFolder
        objectName: "ownedFolder"
        title: qsTr("Choose the folder with your files")
        onAccepted: desktop.ownedPicked(selectedFolder.toString())
        onRejected: desktop.ownedPicked("")
    }
    FileDialog {
        id: fieldFile
        property string targetName
        nameFilters: ["JSON (*.json)", "All files (*)"]
        onAccepted: {
            let path = desktop.localPath(selectedFile.toString())
            let recentred = targetName === "default_artwork" && path !== dialog.values[targetName] ? {artwork_crop: 0.5} : {}
            dialog.values = Object.assign({}, dialog.values, {[targetName]: path}, recentred)
        }
    }
    AppDialog {
        id: helpDialog
        title: qsTr("Keyboard shortcuts")
        anchors.centerIn: parent; width: Math.min(560, root.width - 50); height: Math.min(root.height - 50, implicitHeight)
        standardButtons: Dialog.Close
        contentItem: ScrollView {
            clip: true; implicitHeight: helpText.implicitHeight + 8
            TextArea { id: helpText; readOnly: true; textFormat: Text.PlainText; font.family: "monospace"; background: null }
        }
    }
    AppDialog {
        id: messageLog
        title: qsTr("Messages")
        anchors.centerIn: parent; width: Math.min(720, root.width - 50); height: Math.min(root.height - 50, implicitHeight)
        standardButtons: Dialog.Close
        contentItem: ScrollView {
            clip: true; implicitHeight: Math.max(120, logText.implicitHeight + 8)
            TextArea { id: logText; readOnly: true; textFormat: Text.PlainText; wrapMode: Text.Wrap; background: null
                       text: root.messages.length ? root.messages.join("\n") : qsTr("No messages yet.") }
        }
    }
    // What one "Download / add to cart" run did, with the steps still open. A step that runs a job closes the
    // window, which comes back with the new report; one track's page or store results open over it.
    AppDialog {
        id: acquireDialog
        objectName: "acquireDialog"
        title: qsTr("Download and cart report")
        anchors.centerIn: parent; width: Math.min(760, root.width - 50); height: Math.min(root.height - 50, implicitHeight)
        standardButtons: Dialog.Close
        Connections {
            target: desktop
            function onAcquireReported() { acquireDialog.open() }
        }
        contentItem: AcquireReport {
            id: acquireView
            theme: root; report: desktop.acquireReport
            button: AppButton {
                required property var modelData
                objectName: "acquire-" + modelData.name
                text: modelData.label; enabled: !desktop.busy
                onClicked: acquireView.pick(modelData)
            }
            onPicked: (name, key) => {
                if (!key) acquireDialog.close()
                desktop.acquireNext(report.id, name, key)
            }
        }
    }
    // Store search results (§3.8): one row per track and store, the ones to choose first. Up and Down move between
    // rows, Tab goes through the current row's buttons only. Titles are plain text; covers are pictures the worker
    // fetched and shrank, asked for only while their row exists. Nothing here adds to a cart.
    // A SoundCloud profile sent by the browser extension: the bridge holds it while the panel is open.
    AppDialog {
        id: profileDialog
        objectName: "profileDialog"
        property string ident
        property var shown: ({}) // the last profile, still there while the dialog fades out
        title: qsTr("Import from %1").arg(shown.name ?? "")
        closePolicy: Popup.CloseOnEscape
        anchors.centerIn: parent; width: Math.min(520, root.width - 50); height: Math.min(root.height - 50, implicitHeight, 640)
        standardButtons: Dialog.Ok | Dialog.Cancel
        function dress() {
            let ok = standardButton(Dialog.Ok)
            if (ok) { ok.text = qsTr("Import"); ok.primary = true; ok.enabled = profilePanel.chosen }
        }
        onOpened: { dress(); profilePanel.forceActiveFocus() }
        onAccepted: desktop.answer(ident, profilePanel.answer(), true)
        onRejected: desktop.answer(ident, {}, false)
        Connections {
            target: desktop
            function onProfileChanged() {
                let id = desktop.profile.id ?? ""
                if (id) profileDialog.shown = desktop.profile
                if (id === profileDialog.ident) return
                profileDialog.ident = id
                if (id) profileDialog.open(); else profileDialog.close()
                if (profileDialog.visible && id) desktop.profileShown() // also when the next profile takes an open panel over
            }
        }
        contentItem: ProfilePanel {
            id: profilePanel
            theme: root; profile: profileDialog.shown
            onChosenChanged: profileDialog.dress()
            onSubmit: if (chosen) profileDialog.accept()
        }
    }
    AppDialog {
        id: storeDialog
        objectName: "storeDialog"
        readonly property var report: desktop.storeReport
        title: report.review ? qsTr("Store results") : qsTr("Store search results")
        anchors.centerIn: parent; width: Math.min(760, root.width - 50); height: Math.min(root.height - 50, 680)
        standardButtons: Dialog.Close
        onOpened: { storeList.currentIndex = 0; storeList.focusCurrent() }
        Connections {
            target: desktop
            function onStoreReview() { if (!storeDialog.visible) storeDialog.open() }
        }
        contentItem: ColumnLayout {
            spacing: 8
            Label {
                objectName: "storeDialogSummary"
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText; color: root.muted
                text: (storeDialog.report.review ? "" : root.storeReportText(storeDialog.report) + " ")
                      + qsTr("Choosing here adds nothing to a cart: Add to cart checks the product, price and cart again.")
            }
            Label {
                visible: storeList.count === 0; Layout.fillWidth: true; color: root.muted
                text: qsTr("No store results to show."); textFormat: Text.PlainText
            }
            ListView {
                id: storeList; objectName: "storeList"
                Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumHeight: 120
                // Rows, and with them cover requests, exist only while the review is open.
                clip: true; spacing: 6; model: storeDialog.visible ? desktop.storeResults : null
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                Accessible.role: Accessible.List; Accessible.name: storeDialog.title
                // A new current row takes the focus to itself; its first button gets it back.
                onCurrentIndexChanged: { positionViewAtIndex(currentIndex, ListView.Contain); if (activeFocus) focusCurrent() }
                function focusCurrent() { Qt.callLater(() => { if (currentItem) currentItem.focusFirst() }) }
                function step(delta) {
                    let next = Math.max(0, Math.min(count - 1, currentIndex + delta))
                    if (next === currentIndex) return
                    // The new row takes the keyboard before the old one's buttons leave the Tab order.
                    positionViewAtIndex(next, ListView.Contain)
                    let item = itemAtIndex(next)
                    if (item) item.focusFirst()
                    currentIndex = next
                }
                delegate: Rectangle {
                    id: storeRow
                    required property var entry
                    required property int index
                    readonly property bool current: ListView.isCurrentItem
                    // The result's token is good for one decision; a busy worker would refuse it.
                    readonly property bool live: !entry.decided && !entry.pending && !desktop.busy
                    readonly property bool found: entry.status === "certain" || entry.status === "manual"
                    readonly property bool unchecked: entry.status === "blocked" || entry.status === "unverified"
                    width: ListView.view.width - 14
                    implicitHeight: rowColumn.implicitHeight + 20
                    radius: 6; color: root.panel
                    border.width: current ? 2 : 1; border.color: current ? root.accent : root.elevatedBorder
                    Accessible.role: Accessible.ListItem
                    Accessible.name: [entry.storeName, root.storeLine(entry.artist, entry.title), root.storeStatusText(entry.status), statusHint.text].join(". ")
                    function focusFirst() {
                        let first = rowColumn.firstButton()
                        if (first) first.forceActiveFocus(Qt.TabFocusReason)
                        else storeRow.forceActiveFocus(Qt.TabFocusReason)
                    }
                    // A decision disables or hides the focused button: the row's next one takes the keyboard.
                    onEntryChanged: if (current && storeDialog.visible) storeList.focusCurrent()
                    Keys.onUpPressed: storeList.step(-1)
                    Keys.onDownPressed: storeList.step(1)
                    Keys.onPressed: event => {
                        if (event.key === Qt.Key_PageUp || event.key === Qt.Key_PageDown) {
                            storeList.step(event.key === Qt.Key_PageUp ? -5 : 5); event.accepted = true
                        } else if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
                            storeList.step(event.key === Qt.Key_Home ? -storeList.count : storeList.count); event.accepted = true
                        }
                    }
                    // A click makes the row current the way Up and Down do, so the keyboard leaves the old row's buttons first.
                    TapHandler { onTapped: storeList.step(storeRow.index - storeList.currentIndex) }
                    // A row's buttons are in the Tab order only while it is the current row.
                    component RowButton: AppButton {
                        activeFocusOnTab: storeRow.current
                        onActiveFocusChanged: if (activeFocus) storeList.currentIndex = storeRow.index
                    }
                    ColumnLayout {
                        id: rowColumn
                        anchors.fill: parent; anchors.margins: 10; spacing: 6
                        function firstButton() {
                            for (let button of [...candidateButtons(), rejectButton, notThisButton, forgetButton, findButton, againButton])
                                if (button && button.visible && button.enabled) return button
                            return null
                        }
                        function candidateButtons() {
                            let list = []
                            for (let i = 0; i < candidates.count; i++) { let item = candidates.itemAt(i); if (item) list.push(item.choose) }
                            return list
                        }
                        RowLayout {
                            spacing: 8; Layout.fillWidth: true
                            StoreMark { category: storeRow.entry.store; Accessible.ignored: true }
                            Label {
                                Layout.fillWidth: true; Layout.minimumWidth: 0; elide: Text.ElideRight
                                text: root.storeLine(storeRow.entry.artist, storeRow.entry.title); textFormat: Text.PlainText
                                font.bold: true; color: root.fg
                            }
                            Label {
                                objectName: "storeStatus"
                                text: root.storeStatusText(storeRow.entry.decided ? (storeRow.entry.decided === "forgotten" ? "" : storeRow.entry.decided) : storeRow.entry.status)
                                visible: text.length > 0; textFormat: Text.PlainText; font.pixelSize: root.fontCaption; font.bold: true
                                color: storeRow.unchecked && !storeRow.entry.decided ? root.warning
                                     : storeRow.found || storeRow.entry.decided === "manual" ? root.success : root.muted
                            }
                        }
                        Label {
                            id: statusHint; objectName: "storeHint"
                            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            font.pixelSize: root.fontCaption; color: root.muted
                            text: root.storeStatusHint(storeRow.entry)
                        }
                        Repeater {
                            id: candidates
                            model: storeRow.entry.candidates
                            delegate: RowLayout {
                                id: candidate
                                required property var modelData
                                required property int index
                                readonly property alias choose: chooseButton
                                property string cover: ""
                                spacing: 10; Layout.fillWidth: true
                                Component.onCompleted: {
                                    cover = desktop.storeCoverFor(storeRow.entry.token, index)
                                    if (!cover && modelData.cover) desktop.requestStoreCover(storeRow.entry.token, index)
                                }
                                Component.onDestruction: desktop.releaseStoreCover(storeRow.entry.token, index)
                                Connections {
                                    target: desktop
                                    function onStoreCover(token, at, image) { if (token === storeRow.entry.token && at === candidate.index) candidate.cover = image }
                                }
                                Rectangle {
                                    Layout.preferredWidth: 48; Layout.preferredHeight: 48; radius: 4; clip: true
                                    color: root.alternate; Accessible.ignored: true
                                    Image {
                                        anchors.fill: parent; visible: candidate.cover !== ""
                                        // Only a data URL the worker made: never an address QML could load itself.
                                        source: candidate.cover.startsWith("data:image/png;base64,") ? candidate.cover : ""
                                        fillMode: Image.PreserveAspectCrop; sourceSize: Qt.size(96, 96)
                                    }
                                    ColorImage {
                                        anchors.centerIn: parent; width: 20; height: 20; sourceSize: Qt.size(20, 20)
                                        visible: candidate.cover === ""; source: "icons/store-" + storeRow.entry.store + ".svg"; color: root.muted
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true; Layout.minimumWidth: 0; spacing: 2
                                    Label {
                                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText; color: root.fg
                                        text: candidate.labelTitle()
                                    }
                                    Label {
                                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                                        font.pixelSize: root.fontCaption; color: root.muted
                                        text: [candidate.modelData.artist, candidate.modelData.isrc ? "ISRC " + candidate.modelData.isrc : ""].filter(Boolean).join(" · ")
                                    }
                                }
                                Label {
                                    text: candidate.modelData.duration > 0 ? root.clock(candidate.modelData.duration / 1000) : "–"
                                    font.features: root.tabular; color: root.muted; textFormat: Text.PlainText
                                    Accessible.ignored: true
                                }
                                RowButton {
                                    id: chooseButton; objectName: "storeChoose"
                                    visible: storeRow.entry.status === "choose" && !storeRow.entry.decided; enabled: storeRow.live
                                    text: qsTr("This one")
                                    Accessible.name: qsTr("This one: %1, %2, %3").arg(root.storeLine(candidate.modelData.artist, candidate.labelTitle())).arg(
                                        candidate.modelData.duration > 0 ? root.clock(candidate.modelData.duration / 1000) : qsTr("length unknown")).arg(storeRow.entry.storeName)
                                    onClicked: desktop.decideStore(storeRow.index, candidate.index)
                                }
                                function labelTitle() { return modelData.title + (modelData.version ? " (" + modelData.version + ")" : "") }
                            }
                        }
                        Flow {
                            Layout.fillWidth: true; spacing: 8
                            RowButton {
                                id: rejectButton; objectName: "storeReject"
                                visible: storeRow.entry.status === "choose" && !storeRow.entry.decided; enabled: storeRow.live
                                text: qsTr("None of these"); onClicked: desktop.decideStore(storeRow.index, "reject")
                            }
                            RowButton {
                                id: notThisButton; objectName: "storeNotThis"
                                visible: storeRow.found && storeRow.entry.candidates.length > 0 && !storeRow.entry.decided; enabled: storeRow.live
                                text: qsTr("Not this track"); onClicked: desktop.decideStore(storeRow.index, "reject")
                            }
                            RowButton {
                                id: forgetButton; objectName: "storeForget"
                                visible: !!storeRow.entry.saved && !storeRow.entry.decided; enabled: storeRow.live
                                text: qsTr("Forget result"); onClicked: desktop.decideStore(storeRow.index, "forget")
                            }
                            RowButton {
                                id: findButton; objectName: "storeFind"
                                visible: storeRow.unchecked || storeRow.entry.status === "none" || storeRow.entry.status === "rejected"
                                text: qsTr("Find in %1").arg(storeRow.entry.storeName); onClicked: desktop.findStoreByHand(storeRow.index)
                            }
                            RowButton {
                                id: againButton; objectName: "storeAgain"
                                visible: storeRow.entry.status !== "choose" || !!storeRow.entry.decided; enabled: !desktop.busy
                                text: qsTr("Search again"); onClicked: desktop.searchStoreAgain(storeRow.index)
                            }
                        }
                    }
                }
            }
        }
    }
    AppDialog {
        id: dialog
        objectName: "questionDialog"
        property string ident: ""
        property string body: ""
        property string error: ""
        property string okText: ""
        property string cancelText: ""
        property bool info: false
        // A pick: the ticks live in a map by id, so a long list costs one lookup per row on show.
        property int pickRevision: 0
        function pick(name, id) {
            let ticks = values[name]
            if (ticks[id]) delete ticks[id]; else ticks[id] = true
            pickRevision++
        }
        function dressOk() { let ok = standardButton(Dialog.Ok); if (ok) ok.text = okText || qsTr("OK") }
        onOkTextChanged: dressOk()
        property var fields: []
        property var values: ({})
        property var collapsed: ({})
        // Preferences: the sections listed at the side, one shown at a time; every row stays alive, so drafts survive.
        property bool categories: false
        property string category: ""
        property string focusName: ""
        onCategoryChanged: {
            categoryList.currentIndex = categoryList.model.findIndex(f => f.name === category)
            dialogScroll.contentItem.contentY = 0
        }
        // After a rejected save: scroll to the field and focus its control once the panel is laid out.
        function focusField() {
            let item = fieldRepeater.itemAt(focusName || categories ? fields.findIndex(f => f.name === focusName) : 0)
            if (!item) { if (categories) categoryList.forceActiveFocus(Qt.TabFocusReason); return }
            let flick = dialogScroll.contentItem
            flick.contentY = Math.max(0, Math.min(item.y, item.y + item.height - dialogScroll.height))
            let control = item.nextItemInFocusChain(true)
            if (control) control.forceActiveFocus(Qt.TabFocusReason)
        }
        // Focus moved with Tab or Shift+Tab (or a click) is scrolled fully into view, only as far as needed.
        function reveal(item) {
            let inside = item
            while (inside && inside !== dialogColumn) inside = inside.parent
            if (!inside) return
            // The ScrollView's own height: its Flickable takes a new height only after heightChanged.
            let flick = dialogScroll.contentItem, view = dialogScroll.height, top = item.mapToItem(dialogColumn, 0, 0).y
            if (top < flick.contentY || item.height > view) flick.contentY = Math.max(0, top)
            else if (top + item.height > flick.contentY + view) flick.contentY = top + item.height - view
        }
        Connections { target: root; function onActiveFocusItemChanged() { if (dialog.opened) dialog.reveal(root.activeFocusItem) } }
        function setValue(name, value) { values = Object.assign({}, values, {[name]: value}) }
        function connectionAction(action) {
            setValue("_connectionAction", action)
            accept()
        }
        // A `buttons` field puts one footer button per option in place of OK.
        readonly property var choiceField: fields.find(f => f.kind === "buttons") ?? null
        // A field whose `danger` value is chosen (Export → Replace originals) turns OK into a red button.
        readonly property bool dangerous: fields.some(f => f.danger !== undefined && String(values[f.name] ?? f.value) === f.danger)
        onDangerousChanged: { let ok = standardButton(Dialog.Ok); if (ok) ok.danger = dangerous }
        // A row shows only while the field it `requires` is ticked, or holds `requiresValue`.
        function shown(field) {
            if (!field.requires) return true
            let value = values[field.requires]
            return field.requiresValue === undefined ? value === true : String(value) === field.requiresValue
        }
        // Folder lists keep one path per line, the same text a person could type.
        function lines(name) { return String(values[name] ?? "").split("\n").filter(line => line.trim()) }
        function setLines(name, list) { setValue(name, list.join("\n")) }
        function fieldSection(index) {
            for (let i = index; i >= 0; i--) if (fields[i].kind === "section") return fields[i].name
            return ""
        }
        // Wider when its footer buttons need it, so none is pushed outside.
        anchors.centerIn: parent; width: Math.min(Math.max(categories ? 860 : 650, footer.implicitWidth), root.width - 50)
        height: Math.min(root.height - 50, implicitHeight)
        standardButtons: info ? Dialog.Ok : choiceField ? Dialog.Cancel : Dialog.Ok | Dialog.Cancel
        function dressCancel() { let cancel = standardButton(Dialog.Cancel); if (cancel) cancel.text = cancelText || qsTr("Cancel") }
        onCancelTextChanged: dressCancel()
        onAccepted: desktop.answer(ident, values, true)
        onRejected: desktop.answer(ident, {}, false)
        onClosed: Qt.callLater(root.nextQuestion)
        function dressButtons() {
            let ok = standardButton(Dialog.Ok)
            dressOk()
            if (ok) { ok.primary = true; ok.danger = dangerous; if (fields.length === 0) ok.forceActiveFocus() }
            dressCancel()
        }
        // Again once settled: a change of standardButtons recreates the buttons after this point.
        // A dialog that starts with a typed value opens with the cursor in it.
        readonly property bool typedFirst: ["text", "number", "folder", "file", "savefile", "image"].indexOf(fields[0]?.kind) >= 0
        onOpened: {
            dressButtons(); Qt.callLater(dressButtons); if (categories || focusName || typedFirst) Qt.callLater(focusField)
        }
        // Return accepts only as OK would: once per real press, and never while OK is disabled.
        function submitKey(event) {
            if (root.activeFocusItem && "textDocument" in root.activeFocusItem) { event.accepted = false; return }
            let ok = standardButton(Dialog.Ok)
            if (!event.isAutoRepeat && (!ok || ok.enabled)) accept()
        }
        footer: DialogFooter {
            // A held key repeats as press and release pairs, and only the real press and release may click.
            delegate: FooterButton {
                function repeated(event) { return event.isAutoRepeat && [Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Select].includes(event.key) }
                Keys.onPressed: event => { event.accepted = repeated(event) }
                Keys.onReleased: event => { event.accepted = repeated(event) }
            }
            Repeater {
                model: dialog.choiceField ? dialog.choiceField.options : []
                FooterButton {
                    required property var modelData
                    objectName: "choice-" + modelData[0]
                    readonly property bool preferred: modelData[0] === dialog.choiceField?.value
                    text: modelData[1]; primary: preferred
                    DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
                    onClicked: { dialog.values[dialog.choiceField.name] = modelData[0]; dialog.accept() }
                }
            }
        }
        component ErrorLabel: Label {
            Layout.fillWidth: true
            text: dialog.error; textFormat: Text.PlainText; wrapMode: Text.WordWrap; color: root.danger; font.bold: true
            Accessible.name: text; Accessible.role: Accessible.AlertMessage
        }
        contentItem: RowLayout {
          spacing: 12
          ListView {
            id: categoryList
            objectName: "preferenceCategories"
            visible: dialog.categories
            Layout.preferredWidth: 200; Layout.fillHeight: true
            clip: true; activeFocusOnTab: true; boundsBehavior: Flickable.StopAtBounds
            spacing: 2
            // The focus ring is for the keyboard: it shows once a key moves in the list, not after a click.
            property bool keyboardFocus: false
            onActiveFocusChanged: if (!activeFocus) keyboardFocus = false
            Keys.onPressed: event => { keyboardFocus = true; event.accepted = false }
            model: dialog.categories ? dialog.fields.filter(f => f.kind === "section") : []
            onCurrentIndexChanged: if (currentIndex >= 0 && model[currentIndex]) dialog.category = model[currentIndex].name
            // Enter goes into the panel; it does not save from the list.
            Keys.onReturnPressed: nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
            Keys.onEnterPressed: nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
            Accessible.role: Accessible.List; Accessible.name: dialog.title
            delegate: ItemDelegate {
                id: categoryItem
                required property var modelData
                required property int index
                objectName: "category-" + modelData.name
                width: ListView.view.width
                highlighted: modelData.name === dialog.category
                focusPolicy: Qt.NoFocus
                text: modelData.label; Accessible.name: text
                leftPadding: 10; rightPadding: 10; topPadding: 7; bottomPadding: 7
                onClicked: { categoryList.keyboardFocus = false; categoryList.currentIndex = index }
                contentItem: Label {
                    text: categoryItem.text; textFormat: Text.PlainText; wrapMode: Text.Wrap; verticalAlignment: Text.AlignVCenter
                    font.weight: categoryItem.highlighted ? Font.DemiBold : Font.Normal; color: categoryItem.highlighted ? root.selectionText : root.fg
                }
                background: Rectangle {
                    color: categoryItem.highlighted ? root.selection : categoryItem.hovered ? root.hoverSurface : "transparent"; radius: 4
                    border.width: categoryItem.highlighted && categoryList.activeFocus && categoryList.keyboardFocus ? 2 : 0; border.color: root.accent
                }
            }
          }
          ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; spacing: 8
            // With categories the message stays above the panel, in view while the panel scrolls to the field.
            ErrorLabel { objectName: "panelError"; visible: dialog.categories && text.length > 0 }
          ScrollView {
            id: dialogScroll
            Layout.fillWidth: true; Layout.fillHeight: true
            // The panel shrinking (a message above, a smaller window) keeps the focus in view.
            onHeightChanged: if (dialog.opened) dialog.reveal(root.activeFocusItem)
            clip: true
            // Enter submits unless a multi-line editor has focus.
            Keys.onReturnPressed: event => dialog.submitKey(event)
            Keys.onEnterPressed: event => dialog.submitKey(event)
            // One height for every category, so the dialog does not jump while switching.
            implicitHeight: Math.min(root.height - 160, dialog.categories ? 560 : dialogColumn.implicitHeight + 8)
            // A page longer than the panel says so with a scroll bar that stays in view.
            ScrollBar.vertical.policy: dialogColumn.implicitHeight > dialogScroll.height ? ScrollBar.AlwaysOn : ScrollBar.AsNeeded
            ColumnLayout {
                id: dialogColumn
                width: dialogScroll.width - 16
                spacing: 16
                ErrorLabel { objectName: "dialogError"; visible: !dialog.categories && text.length > 0 }
                Label { Layout.fillWidth: true; text: dialog.body; textFormat: Text.PlainText; wrapMode: Text.Wrap; visible: text.length > 0 }
                Repeater {
                    id: fieldRepeater
                    model: dialog.fields
                    ColumnLayout {
                        id: fieldItem
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true; spacing: 4
                        readonly property string kind: modelData.kind
                        readonly property string name: modelData.name
                        objectName: "field-" + name
                        // Rows are placed at the next polish, after a scroll to the focus: follow them.
                        onYChanged: if (dialog.opened) dialog.reveal(root.activeFocusItem)
                        onHeightChanged: if (dialog.opened) dialog.reveal(root.activeFocusItem)
                        visible: (!dialog.categories || dialog.fieldSection(index) === dialog.category)
                            && (kind === "section" || (kind !== "buttons" && (dialog.categories || !dialog.collapsed[dialog.fieldSection(index)])
                            && dialog.shown(modelData) && !dialog.fields.some(f => f.kind === "connections" && f.value === name)))
                        // A section header; one that starts folded can be opened and folded again.
                        Label {
                            visible: fieldItem.kind === "section" && (fieldItem.modelData.collapsed !== true || dialog.categories) && text.length > 0
                            Layout.fillWidth: true; Layout.topMargin: fieldItem.index > 0 && !dialog.categories ? 8 : 0
                            text: fieldItem.modelData.label; textFormat: Text.PlainText; font.weight: Font.DemiBold; font.pixelSize: root.fontTitle; color: root.fg
                            Accessible.role: Accessible.Heading
                        }
                        AppButton {
                            quiet: true
                            objectName: "section-" + fieldItem.name
                            visible: fieldItem.kind === "section" && fieldItem.modelData.collapsed === true && !dialog.categories
                            Layout.topMargin: fieldItem.index > 0 ? 8 : 0
                            font.bold: true; leftPadding: 0
                            text: (dialog.collapsed[fieldItem.name] ? "▸ " : "▾ ") + fieldItem.modelData.label
                            Accessible.name: fieldItem.modelData.label
                            onClicked: dialog.collapsed = Object.assign({}, dialog.collapsed, {[fieldItem.name]: !dialog.collapsed[fieldItem.name]})
                        }
                        // The field's name in the text colour, a step above its hint.
                        Label { Layout.fillWidth: true; wrapMode: Text.Wrap; text: modelData.label; textFormat: Text.PlainText; color: root.fg; font.weight: Font.Medium; visible: text.length > 0 && (fieldItem.kind !== "crop" || !!dialog.values.default_artwork) && ["bool", "section", "buttons"].indexOf(fieldItem.kind) < 0 }
                        RowLayout {
                            Layout.fillWidth: true
                            visible: ["text", "folder", "file", "savefile", "image", "number"].indexOf(fieldItem.kind) >= 0
                            AppField {
                                Layout.fillWidth: true
                                text: String(dialog.values[fieldItem.name] ?? fieldItem.modelData.value)
                                onTextEdited: {
                                    if (fieldItem.kind === "image") dialog.values = Object.assign({}, dialog.values, {default_artwork: text, artwork_crop: 0.5})
                                    else dialog.values[fieldItem.name] = text
                                }
                                validator: fieldItem.kind === "number" ? numberValidator : null
                                inputMethodHints: fieldItem.kind === "number" ? Qt.ImhFormattedNumbersOnly : Qt.ImhNone
                                Accessible.name: fieldItem.modelData.label
                                // Its Return reaches the dialog's submitKey, which answers once (the backend checks the value).
                                Component.onCompleted: if (fieldItem.index === 0 && parent.visible) forceActiveFocus()
                            }
                            AppButton {
                                text: qsTr("Browse…")
                                visible: ["folder", "file", "savefile", "image"].indexOf(fieldItem.kind) >= 0
                                onClicked: {
                                    if (fieldItem.kind === "folder") {
                                        fieldFolder.targetName = fieldItem.name; fieldFolder.append = false
                                        fieldFolder.open()
                                    } else {
                                        fieldFile.targetName = fieldItem.name
                                        fieldFile.fileMode = fieldItem.kind === "savefile" ? FileDialog.SaveFile : FileDialog.OpenFile
                                        // A field may name its own choices ([label, patterns]); a typed name outside them still counts.
                                        fieldFile.nameFilters = fieldItem.kind === "image" ? [qsTr("Images") + " (*.png *.jpg *.jpeg *.webp)", qsTr("All files") + " (*)"]
                                            : (fieldItem.modelData.filters || [["JSON", "*.json"]]).map(f => f[0] + " (" + f[1] + ")").concat([qsTr("All files") + " (*)"])
                                        fieldFile.open()
                                    }
                                }
                            }
                        }
                        Rectangle {
                            id: cropPreview
                            objectName: fieldItem.kind === "crop" ? "coverCropPreview" : ""
                            visible: fieldItem.kind === "crop" && !!dialog.values.default_artwork
                            Layout.preferredWidth: 128; Layout.preferredHeight: 128
                            clip: true; color: root.bg
                            activeFocusOnTab: visible
                            Accessible.name: fieldItem.modelData.label
                            readonly property real offset: Number(dialog.values.artwork_crop ?? 0.5)
                            function moveTo(value) { dialog.setValue("artwork_crop", Math.max(0, Math.min(1, value))) }
                            Keys.onLeftPressed: moveTo(offset - 0.05)
                            Keys.onRightPressed: moveTo(offset + 0.05)
                            Keys.onUpPressed: moveTo(offset - 0.05)
                            Keys.onDownPressed: moveTo(offset + 0.05)
                            Image {
                                id: cropImage
                                source: cropPreview.visible ? desktop.coverFileUrl(dialog.values.default_artwork) : ""
                                asynchronous: true; sourceSize: Qt.size(512, 512)
                                readonly property real ratio: implicitHeight > 0 ? implicitWidth / implicitHeight : 1
                                width: parent.width * Math.max(1, ratio)
                                height: parent.height / Math.min(1, ratio)
                                x: (parent.width - width) * cropPreview.offset
                                y: (parent.height - height) * cropPreview.offset
                            }
                            Rectangle {
                                anchors.fill: parent; color: "transparent"; radius: width / 2
                                border.width: cropPreview.activeFocus ? 3 : 1; border.color: "white"
                            }
                            MouseArea {
                                anchors.fill: parent; preventStealing: true
                                property real start
                                property real initial
                                readonly property bool horizontal: cropImage.width > width
                                onPressed: mouse => {
                                    cropPreview.forceActiveFocus()
                                    start = horizontal ? mouse.x : mouse.y
                                    initial = cropPreview.offset
                                }
                                onPositionChanged: mouse => {
                                    let span = horizontal ? cropImage.width - width : cropImage.height - height
                                    if (pressed && span > 0) cropPreview.moveTo(initial - ((horizontal ? mouse.x : mouse.y) - start) / span)
                                }
                            }
                        }
                        // Read-only text the person can select; a path or an address also gets a button that copies it,
                        // a policy page one that opens it (only the fixed pages desktop.openPolicy knows).
                        RowLayout {
                            visible: ["note", "path", "copy", "link"].indexOf(fieldItem.kind) >= 0
                            Layout.fillWidth: true
                            TextEdit {
                                Layout.fillWidth: true
                                text: String(fieldItem.modelData.value); textFormat: TextEdit.PlainText
                                readOnly: true; wrapMode: TextEdit.Wrap
                                color: root.fg; font: Qt.application.font
                                Accessible.name: fieldItem.modelData.label; Accessible.role: Accessible.StaticText
                            }
                            AppButton {
                                objectName: "copy-" + fieldItem.name
                                text: fieldItem.kind === "path" ? qsTr("Copy path") : qsTr("Copy")
                                visible: fieldItem.kind === "path" || fieldItem.kind === "copy"
                                onClicked: root.copied(desktop.copyText(String(fieldItem.modelData.value)))
                            }
                            AppButton {
                                objectName: "open-" + fieldItem.name
                                visible: fieldItem.kind === "link"
                                text: qsTr("Open"); Accessible.name: qsTr("Open %1").arg(fieldItem.modelData.label)
                                onClicked: desktop.openPolicy(fieldItem.name)
                            }
                        }
                        RowLayout {
                            visible: fieldItem.name === "bpm"
                            AppButton { text: "÷2"; onClicked: dialog.setValue("bpm", String(Number(dialog.values.bpm) / 2)) }
                            AppButton { text: "×2"; onClicked: dialog.setValue("bpm", String(Number(dialog.values.bpm) * 2)) }
                            AppButton { quiet: true; text: qsTr("Clear manual values"); onClicked: dialog.values = Object.assign({}, dialog.values, {bpm: "", key: ""}) }
                        }
                        AppCombo {
                            visible: fieldItem.kind === "choice"; Layout.fillWidth: true; Layout.maximumWidth: 360
                            model: fieldItem.modelData.options.map(o => o[1])
                            currentIndex: Math.max(0, fieldItem.modelData.options.findIndex(o => String(o[0]) === String(dialog.values[fieldItem.name] ?? fieldItem.modelData.value)))
                            onActivated: dialog.setValue(fieldItem.name, fieldItem.modelData.options[currentIndex][0])
                            Accessible.name: fieldItem.modelData.label
                            swatches: index => fieldItem.name === "colors"
                                ? root.colorPairs[fieldItem.modelData.options[index][0]][root.dark ? "dark" : "light"].slice(2) : []
                        }
                        Frame {
                            visible: fieldItem.kind === "multiline" || fieldItem.kind === "log"; Layout.fillWidth: true
                            padding: 1
                            background: Rectangle { color: root.bg; border.color: area.activeFocus ? root.accent : root.border; radius: 6 }
                            ScrollView {
                                anchors.fill: parent
                                implicitHeight: fieldItem.kind === "log" ? Math.min(360, Math.max(120, area.contentHeight + 16)) : Math.min(160, Math.max(72, area.contentHeight + 16))
                                TextArea {
                                    id: area
                                    text: String(fieldItem.modelData.value); textFormat: Text.PlainText
                                    readOnly: fieldItem.kind === "log"
                                    wrapMode: Text.Wrap
                                    // Logs too: "monospace" has no fallback for the emoji and scripts in track titles.
                                    font.family: Qt.application.font.family
                                    // Only the person's edits are answers, not the text set when the dialog opens.
                                    onTextChanged: if (!readOnly && activeFocus) dialog.values[fieldItem.name] = text
                                    // In Preferences Tab leaves the list editor (one entry per line) instead of typing a tab.
                                    Keys.onTabPressed: event => { if (dialog.categories) nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason); else event.accepted = false }
                                    Keys.onBacktabPressed: event => { if (dialog.categories) nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason); else event.accepted = false }
                                    Accessible.name: fieldItem.modelData.label
                                }
                            }
                        }
                        // A list of tracks to tick, of any length. Only the rows in view exist, the
                        // list is one tab stop, the arrows, Home, End and the page keys move in it and Space ticks.
                        Loader {
                            active: fieldItem.kind === "picks"
                            visible: active; Layout.fillWidth: true
                            sourceComponent: ListView {
                                id: trackList
                                objectName: "list-" + fieldItem.name
                                readonly property string field: fieldItem.name
                                model: fieldItem.modelData.options
                                implicitHeight: Math.min(contentHeight, Math.max(120, root.height - 380))
                                clip: true; activeFocusOnTab: true; boundsBehavior: Flickable.StopAtBounds; reuseItems: true
                                highlightMoveDuration: 0; highlightResizeDuration: 0
                                ScrollBar.vertical: ScrollBar { id: trackScroll; policy: trackList.contentHeight > trackList.height + 1 ? ScrollBar.AlwaysOn : ScrollBar.AsNeeded }
                                Accessible.role: Accessible.List; Accessible.name: fieldItem.modelData.label
                                highlight: Rectangle { color: "transparent"; radius: 4; border.width: 2; border.color: root.accent; visible: trackList.activeFocus }
                                function toggle(index) { if (index >= 0 && index < count) dialog.pick(field, model[index][0]) }
                                // Space ticks here, before the window's Space shortcut for playback.
                                Keys.onShortcutOverride: event => event.accepted = event.key === Qt.Key_Space
                                Keys.onSpacePressed: event => { toggle(currentIndex); event.accepted = true }
                                Keys.onPressed: event => {
                                    let page = Math.max(1, Math.floor(height / 40))
                                    if (event.key === Qt.Key_Home) currentIndex = 0
                                    else if (event.key === Qt.Key_End) currentIndex = count - 1
                                    else if (event.key === Qt.Key_PageDown) currentIndex = Math.min(count - 1, currentIndex + page)
                                    else if (event.key === Qt.Key_PageUp) currentIndex = Math.max(0, currentIndex - page)
                                    else return
                                    event.accepted = true
                                }
                                delegate: AppCheck {
                                    id: trackRow
                                    required property var modelData
                                    required property int index
                                    objectName: "check-" + trackList.field + "-" + modelData[0]
                                    width: trackList.width - (trackScroll.visible ? trackScroll.width : 0)
                                    focusPolicy: Qt.NoFocus; checkable: false
                                    checked: dialog.pickRevision >= 0 && !!(dialog.values[trackList.field] ?? {})[modelData[0]]
                                    text: modelData[1]
                                    // Same names happen: the row's own path, always whole, tells it apart.
                                    Accessible.name: modelData[1] + ", " + modelData[2]
                                    Accessible.checkable: true; Accessible.checked: checked
                                    onClicked: { trackList.currentIndex = index; trackList.toggle(index) }
                                    // The row is a button and has the keys first. Return submits here as in the rest of the
                                    // dialog (some desktops make it a press key), and a held Space ticks once.
                                    Keys.onPressed: event => {
                                        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) dialog.submitKey(event)
                                        else event.accepted = event.isAutoRepeat && event.key === Qt.Key_Space
                                    }
                                    Keys.onReleased: event => { event.accepted = event.isAutoRepeat && event.key === Qt.Key_Space }
                                    contentItem: Column {
                                        leftPadding: trackRow.indicator.width + trackRow.spacing
                                        spacing: 2
                                        Label {
                                            width: parent.width - parent.leftPadding
                                            text: trackRow.text; textFormat: Text.PlainText; wrapMode: Text.Wrap; maximumLineCount: 2
                                            elide: Text.ElideRight; color: root.fg
                                        }
                                        // Plain text, never a link: nothing opens from here.
                                        Label {
                                            objectName: "link"
                                            width: parent.width - parent.leftPadding
                                            text: trackRow.modelData[2]; textFormat: Text.PlainText; wrapMode: Text.WrapAnywhere
                                            color: root.muted; font.pixelSize: root.fontSmall
                                        }
                                    }
                                }
                            }
                        }
                        // Several ticks under one label, in two columns where the dialog is wide enough.
                        GridLayout {
                            visible: fieldItem.kind === "checks"; Layout.fillWidth: true
                            columns: dialogColumn.width >= 512 ? 2 : 1; columnSpacing: 12; rowSpacing: 0
                            Repeater {
                                model: fieldItem.kind === "checks" ? fieldItem.modelData.options : []
                                AppCheck {
                                    required property var modelData
                                    objectName: "check-" + fieldItem.name + "-" + modelData[0]
                                    Layout.fillWidth: true; Layout.preferredWidth: 1
                                    text: modelData[1]; Accessible.name: text
                                    checked: (dialog.values[fieldItem.name] ?? fieldItem.modelData.value).indexOf(modelData[0]) >= 0
                                    // A new map, so the OK count follows.
                                    onToggled: dialog.setValue(fieldItem.name, root.toggled(dialog.values[fieldItem.name] ?? fieldItem.modelData.value, modelData[0]))
                                }
                            }
                        }
                        AppCheck {
                            objectName: "bool-" + fieldItem.name
                            Layout.fillWidth: true
                            visible: fieldItem.kind === "bool"; text: fieldItem.modelData.label
                            checked: (dialog.values[fieldItem.name] ?? fieldItem.modelData.value) === true
                            onToggled: dialog.setValue(fieldItem.name, checked)
                            Accessible.name: fieldItem.modelData.label
                        }
                        // Accounts: one row per connection with its state and the one action that changes it.
                        Loader {
                            active: fieldItem.kind === "connections"
                            visible: active; Layout.fillWidth: true
                            sourceComponent: ColumnLayout {
                                spacing: 8
                                component StatusRow: RowLayout {
                                    id: statusRow
                                    property string name
                                    property string detail
                                    property bool good: false
                                    default property alias actions: actionRow.data
                                    Layout.fillWidth: true; spacing: 12
                                    Label { text: statusRow.name; textFormat: Text.PlainText; font.weight: Font.Medium; color: root.fg; Layout.preferredWidth: 96 }
                                    Rectangle { width: 8; height: 8; radius: 4; color: statusRow.good ? root.success : root.disabledFg }
                                    Label {
                                        objectName: statusRow.objectName ? statusRow.objectName + "Status" : ""
                                        Layout.fillWidth: true; text: statusRow.detail; textFormat: Text.PlainText
                                        wrapMode: Text.Wrap; color: root.muted
                                    }
                                    RowLayout { id: actionRow; spacing: 8 }
                                }
                                StatusRow {
                                    objectName: "soundCloud"
                                    readonly property bool signedIn: !!desktop.account.signedIn
                                    name: "SoundCloud"; good: signedIn
                                    detail: !signedIn ? qsTr("Not signed in") : desktop.account.name ? qsTr("Signed in as %1").arg(desktop.account.name) : qsTr("Signed in")
                                    AppButton {
                                        objectName: "soundCloudConnection"
                                        highlighted: !parent.parent.signedIn
                                        text: parent.parent.signedIn ? qsTr("Sign out…") : qsTr("Sign in…")
                                        enabled: !desktop.busy
                                        onClicked: dialog.connectionAction(parent.parent.signedIn ? "logout" : "login")
                                    }
                                }
                                StatusRow {
                                    objectName: "browser"
                                    readonly property string browser: desktop.account.browser || ""
                                    readonly property var note: dialog.fields.find(f => f.name === fieldItem.modelData.value)
                                    name: qsTr("Browser"); good: !!browser
                                    detail: note ? note.value : browser
                                    AppButton {
                                        objectName: "disconnectBrowsers"
                                        visible: !!parent.parent.browser
                                        text: qsTr("Disconnect…"); enabled: !desktop.busy
                                        onClicked: dialog.connectionAction("disconnect_browsers")
                                    }
                                }
                                StatusRow {
                                    objectName: "youtube"
                                    name: "YouTube"; good: desktop.youtubeConnected
                                    detail: desktop.youtubeConnected ? qsTr("Connected for this session, read-only")
                                        : qsTr("Not connected. DJ Digger asks first, when you import a YouTube link or choose Connect YouTube in the Library menu.")
                                    AppButton {
                                        objectName: "youtubeDisconnect"
                                        visible: desktop.youtubeConnected
                                        text: qsTr("Disconnect"); enabled: !desktop.busy
                                        onClicked: desktop.disconnectYouTube()
                                    }
                                }
                                AppButton {
                                    objectName: "connectBrowser"
                                    quiet: !!desktop.account.browser; leftPadding: quiet ? 0 : 14
                                    text: desktop.account.browser ? qsTr("Connect another browser…") : qsTr("Connect browser…")
                                    onClicked: dialog.connectionAction("connect_browser")
                                }
                            }
                        }
                        // Two or three choices side by side, one always chosen.
                        RowLayout {
                            objectName: fieldItem.kind === "segment" ? "segment-" + fieldItem.name : ""
                            visible: fieldItem.kind === "segment"; spacing: 0
                            Repeater {
                                model: fieldItem.kind === "segment" ? fieldItem.modelData.options : []
                                AppButton {
                                    required property var modelData
                                    required property int index
                                    readonly property bool chosen: String(dialog.values[fieldItem.name] ?? fieldItem.modelData.value) === String(modelData[0])
                                    objectName: "segment-" + fieldItem.name + "-" + modelData[0]
                                    text: modelData[1]; checkable: true; checked: chosen
                                    background: Rectangle {
                                        radius: 6; color: parent.chosen ? root.selection : parent.hovered ? root.hoverSurface : "transparent"
                                        border.color: parent.chosen ? root.accent : root.border
                                        FocusRing { visible: parent.parent.visualFocus }
                                    }
                                    labelColor: chosen ? root.selectionText : root.fg
                                    Accessible.role: Accessible.RadioButton
                                    onClicked: dialog.setValue(fieldItem.name, modelData[0])
                                }
                            }
                        }
                        // Library folders: one row per folder with a remove button, and Add folder… under them.
                        ColumnLayout {
                            visible: fieldItem.kind === "folders"
                            Layout.fillWidth: true; spacing: 0
                            Repeater {
                                model: fieldItem.kind === "folders" ? dialog.lines(fieldItem.name) : []
                                Rectangle {
                                    id: folderRow
                                    required property string modelData
                                    required property int index
                                    Layout.fillWidth: true; implicitHeight: 32; radius: 4
                                    color: folderHover.hovered ? root.hoverSurface : "transparent"
                                    HoverHandler { id: folderHover }
                                    RowLayout {
                                        anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 2; spacing: 8
                                        FolderIcon {}
                                        Label { Layout.fillWidth: true; text: folderRow.modelData; textFormat: Text.PlainText; elide: Text.ElideMiddle; color: root.fg }
                                        FlatButton {
                                            objectName: "removeFolder-" + fieldItem.name + "-" + folderRow.index
                                            text: qsTr("Remove %1").arg(folderRow.modelData); icon.source: "icons/close.svg"; icon.color: root.muted
                                            onClicked: { let list = dialog.lines(fieldItem.name); list.splice(folderRow.index, 1); dialog.setLines(fieldItem.name, list) }
                                        }
                                    }
                                }
                            }
                            Label {
                                visible: fieldItem.kind === "folders" && dialog.lines(fieldItem.name).length === 0
                                text: qsTr("No folders yet."); color: root.muted; leftPadding: 8; topPadding: 4; bottomPadding: 4
                            }
                            AppButton {
                                objectName: "addFolder-" + fieldItem.name
                                quiet: true; leftPadding: 8; icon.source: "icons/plus.svg"
                                text: qsTr("Add folder…")
                                onClicked: { fieldFolder.targetName = fieldItem.name; fieldFolder.append = true; fieldFolder.open() }
                            }
                        }
                        // Plain-language help under a field or a section header.
                        Label {
                            readonly property bool warns: fieldItem.modelData.danger !== undefined && dialog.dangerous
                            Layout.fillWidth: true; Layout.maximumWidth: 560; visible: text.length > 0
                            text: warns ? fieldItem.modelData.dangerHint : fieldItem.modelData.hint || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap
                            color: warns ? root.danger : root.muted; font.pixelSize: root.fontCaption
                        }
                    }
                }
            }
          }
          }
        }
    }
    DoubleValidator { id: numberValidator; bottom: 0; top: 999; notation: DoubleValidator.StandardNotation; locale: "C" }
    // A CSV or JSON file dropped anywhere in the window: a playlist export or a DJ Digger link summary.
    // Underneath everything, so the Folders section keeps the folders dropped on it.
    DropArea {
        id: fileDrop; objectName: "fileDrop"
        parent: root.contentItem; anchors.fill: parent; z: -1
        keys: ["text/uri-list", "text/plain"]
        onEntered: drag => { if (root.ownDrag(drag)) drag.accepted = false }
        onDropped: drop => { if (drop.hasUrls ? desktop.dropFiles(drop.urls) : desktop.dropLink(drop.text)) drop.accept(Qt.CopyAction) }
    }
    Item {
        parent: root.contentItem; anchors.fill: parent; z: 100; visible: fileDrop.containsDrag
        Rectangle {
            anchors.fill: parent; anchors.margins: root.edge
            color: Qt.rgba(root.bg.r, root.bg.g, root.bg.b, .85); border.color: root.accent; border.width: 2; radius: 8
            Label {
                anchors.centerIn: parent; width: Math.min(parent.width - 40, 520)
                horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; color: root.fg; font.pixelSize: root.fontTitle
                text: qsTr("Drop a playlist link, a music folder, a CSV file or a link summary")
            }
        }
    }
}
