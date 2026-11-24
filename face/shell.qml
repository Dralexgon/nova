//@ pragma UseQApplication
// Nova's face: a Wayland overlay (layer shell) driven by the Python backend over a Unix socket.
// Full mode: full-screen HUD that takes the keyboard. Mini mode: a floating orb in the
// top right corner, transparent around it, that never steals focus.
import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root

    property string mode: "full"
    property string state: "idle"
    property string name: "NOVA"
    property string sys: "LINK · CONNECTING"
    property string you: ""
    property bool youDraft: false  // live draft while the user is still talking
    property string ai: ""
    property string tool: ""
    property string err: ""
    property real lastTalk: Date.now()
    readonly property bool mini: mode === "mini"
    readonly property var labels: ({ idle: "STANDBY", listening: "LISTENING", thinking: "PROCESSING",
                                     working: "WORKING", speaking: "SPEAKING" })
    readonly property string mono: "JetBrains Mono"
    readonly property int capH: 92  // mini mode caption area under the orb

    property bool quiet: false  // subtitles fade out after a quiet while

    // desktop colour scheme (see theme.py): {} means Nova's built-in colours
    property var theme: ({})
    function themed(role, fallback) { return Qt.color(theme[role] || fallback); }
    // backdrop: the scheme's darkest tint, pushed further towards black
    readonly property color bg: themed("bg", "#050b16")
    readonly property color bgTop: theme.bg ? Qt.rgba(bg.r * 0.4, bg.g * 0.4, bg.b * 0.4, 0.95) : "#f2050b16"
    readonly property color bgBottom: theme.bg ? Qt.rgba(bg.r * 0.1, bg.g * 0.1, bg.b * 0.1, 0.97) : "#f8010205"
    readonly property color textCol: alpha(themed("text", "#e1f5ff"), 0.95)
    readonly property color youCol: alpha(themed("dim", "#c8d7e6"), 0.45)
    readonly property color draftCol: themed("listening", "#ffd49a")
    readonly property color errCol: themed("err", "#ff7a8a")

    function alpha(c, a) { return Qt.rgba(c.r, c.g, c.b, a); }

    Timer {
        running: true; repeat: true; interval: 500
        onTriggered: root.quiet = root.state === "idle" && Date.now() - root.lastTalk > 9000
    }

    function send(msg) {
        if (link.connected) {
            link.write(JSON.stringify(msg) + "\n");
            link.flush();
        }
    }

    function handle(m) {
        switch (m.t) {
        case "hello":
            name = m.name.toUpperCase();
            sys = "ONLINE · CORE " + m.brain.toUpperCase() + (m.coding ? " · CODE" : "");
            state = m.state;
            if (m.mode) mode = m.mode;
            if (m.theme) theme = m.theme;
            break;
        case "theme": theme = m.v || {}; break;
        case "state":
            state = m.v;
            if (m.v !== "idle") lastTalk = Date.now();
            if (m.v === "idle" || m.v === "listening") tool = "";
            break;
        case "level":
            orb.targetLevel = m.v;
            orb.targetBands = m.b || [];
            break;
        case "user_draft": you = m.text; youDraft = true; ai = ""; lastTalk = Date.now(); break;
        case "user": you = m.text; youDraft = false; ai = ""; break;
        case "ai_start": ai = ""; break;
        case "clear": you = ""; youDraft = false; ai = ""; tool = ""; err = ""; break;  // new conversation
        case "ai_said": ai = m.text; lastTalk = Date.now(); break;  // in step with her voice
        case "tool": tool = "› " + m.name.toUpperCase() + "  " + (m.detail || ""); break;
        case "mode": mode = m.v; break;
        case "error": err = "ERR · " + m.text; break;
        case "quit": Qt.quit(); break;
        }
    }

    Socket {
        id: link
        path: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/nova.sock"
        connected: true
        parser: SplitParser {
            onRead: line => {
                try { root.handle(JSON.parse(line)); } catch (e) { console.warn("bad message", line); }
            }
        }
        onConnectedChanged: {
            if (!connected) { root.sys = "LINK · LOST"; retry.start(); }
        }
    }
    Timer { id: retry; interval: 1000; onTriggered: link.connected = true }

    PanelWindow {
        id: win
        visible: root.mode !== "hidden"

        WlrLayershell.namespace: "nova"
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.keyboardFocus: root.mini ? WlrKeyboardFocus.None : WlrKeyboardFocus.Exclusive
        exclusionMode: ExclusionMode.Ignore

        anchors { top: true; right: true; left: !root.mini; bottom: !root.mini }
        margins { top: root.mini ? 24 : 0; right: root.mini ? 24 : 0 }
        implicitWidth: 300
        implicitHeight: 300 + root.capH
        color: "transparent"

        // in mini mode only the orb itself takes clicks; the rest is click-through
        mask: root.mini ? miniRegion : null
        Region { id: miniRegion; item: hit; shape: RegionShape.Ellipse }

        // full-mode backdrop
        Rectangle {
            anchors.fill: parent
            opacity: root.mini ? 0 : 1
            Behavior on opacity { NumberAnimation { duration: 250 } }
            gradient: Gradient {
                GradientStop { position: 0; color: root.bgTop }
                GradientStop { position: 1; color: root.bgBottom }
            }
        }

        Orb {
            id: orb
            mood: root.state
            theme: root.theme
            anchors.fill: parent
            anchors.bottomMargin: root.mini ? 26 + root.capH : 0
            orbRadius: root.mini ? 0.2 : 0.14
        }

        Item {
            id: hit
            width: Math.min(orb.width, orb.height) * 0.9
            height: width
            anchors.centerIn: orb
        }

        // ---- input
        Item {
            id: keys
            anchors.fill: parent
            focus: true
            Keys.onPressed: e => {
                if (e.isAutoRepeat) return;
                if (e.key === Qt.Key_Space) root.send({ t: "ptt", down: true });
                else if (e.key === Qt.Key_Escape) root.send({ t: "stop" });
                else if (e.key === Qt.Key_M) root.send({ t: "mode", v: "hidden" });
                else if (e.key === Qt.Key_T) root.send({ t: "theme", v: "toggle" });
                else if (e.key === Qt.Key_N) root.send({ t: "new" });
                else if (e.key === Qt.Key_B) root.send({ t: "brain", v: "next" });
                else if (e.key === Qt.Key_Q && (e.modifiers & Qt.ControlModifier)) root.send({ t: "quit" });
                e.accepted = true;
            }
            Keys.onReleased: e => {
                if (!e.isAutoRepeat && e.key === Qt.Key_Space) root.send({ t: "ptt", down: false });
            }
        }
        MouseArea {
            anchors.fill: hit
            onPressed: root.send({ t: "ptt", down: true })
            onReleased: root.send({ t: "ptt", down: false })
            onDoubleClicked: root.send({ t: "mode", v: root.mini ? "full" : "mini" })
        }

        // ---- HUD (full mode)
        Item {
            anchors.fill: parent
            visible: !root.mini

            Column {
                x: 34; y: 28; spacing: 6
                Text { text: root.name; color: root.alpha(orb.tint, 0.95); font { family: root.mono; pixelSize: 22; letterSpacing: 11 } }
                Text { text: root.sys; color: root.alpha(orb.tint, 0.55); font { family: root.mono; pixelSize: 11; letterSpacing: 3 } }
            }
            Column {
                anchors { right: parent.right; rightMargin: 34; top: parent.top; topMargin: 28 }
                spacing: 6
                Text {
                    id: clock
                    anchors.right: parent.right
                    color: root.alpha(orb.tint, 0.55); font { family: root.mono; pixelSize: 11; letterSpacing: 3 }
                    Timer {
                        running: true; repeat: true; interval: 1000; triggeredOnStart: true
                        onTriggered: clock.text = Qt.formatDateTime(new Date(), "hh:mm:ss · yyyy-MM-dd")
                    }
                }
                Repeater {
                    model: ["SPACE · TAP OR HOLD TO TALK", "ESC · SILENCE", "M · HIDE", "T · THEME", "N · NEW CONVERSATION", "CTRL+Q · QUIT"]
                    Text { anchors.right: parent.right; text: modelData; color: root.alpha(orb.tint, 0.45)
                           font { family: root.mono; pixelSize: 11; letterSpacing: 3 } }
                }
            }

            Text {
                id: status
                anchors.horizontalCenter: parent.horizontalCenter
                y: parent.height / 2 + Math.min(parent.width, parent.height) * 0.31
                text: root.labels[root.state] || root.state.toUpperCase()
                color: root.alpha(orb.tint, 0.8); font { family: root.mono; pixelSize: 13; letterSpacing: 8 }
            }
            Text {
                anchors { horizontalCenter: parent.horizontalCenter; top: status.bottom; topMargin: 10 }
                text: root.tool; color: root.alpha(orb.tint, 0.5)
                font { family: root.mono; pixelSize: 11; letterSpacing: 2 }
            }

            Column {
                id: subs
                anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: parent.height * 0.07 }
                width: Math.min(980, parent.width * 0.86)
                spacing: 10
                opacity: root.quiet ? 0 : 1
                Behavior on opacity { NumberAnimation { duration: 1200 } }

                Text {
                    width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                    text: root.you ? "› " + root.you + (root.youDraft ? " …" : "") : ""
                    color: root.youDraft ? root.alpha(root.draftCol, 0.63) : root.youCol; font.pixelSize: 17
                }
                Item {
                    width: parent.width
                    height: Math.min(aiText.implicitHeight, aiText.lineH * 3 + 4)
                    clip: true
                    Text {
                        id: aiText
                        readonly property real lineH: fontMetrics.lineSpacing
                        anchors.bottom: parent.bottom
                        width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                        text: root.ai
                        color: root.textCol; font { pixelSize: 26; weight: Font.Medium }
                        style: Text.Raised; styleColor: root.alpha(orb.tint, 0.35)
                        FontMetrics { id: fontMetrics; font: aiText.font }
                    }
                }
            }
            Text {
                anchors { left: parent.left; leftMargin: 34; bottom: parent.bottom; bottomMargin: 18 }
                text: root.err; color: root.errCol; font { family: root.mono; pixelSize: 11 }
            }
        }

        // ---- mini mode status
        Text {
            visible: root.mini
            anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: root.capH + 6 }
            text: root.labels[root.state] || ""
            color: root.alpha(orb.tint, 0.85); font { family: root.mono; pixelSize: 9; letterSpacing: 4 }
            style: Text.Outline; styleColor: "#aa000000"
        }

        // ---- mini mode caption: your draft while you talk, then her words as she says them
        Rectangle {
            id: cap
            readonly property string line: root.state === "listening" || !root.ai
                ? (root.you ? "› " + root.you : "") : root.ai
            visible: root.mini && line !== ""
            opacity: root.quiet ? 0 : 1
            Behavior on opacity { NumberAnimation { duration: 1200 } }
            anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: 4 }
            width: capText.contentWidth + 20
            height: Math.min(root.capH - 8, capText.contentHeight + 12)
            radius: 10
            color: root.alpha(root.bgTop, 0.8)
            border { width: 1; color: root.alpha(orb.tint, 0.25) }
            clip: true
            Text {
                // newest lines stay visible: anchored to the bottom, older ones clipped above
                id: capText
                anchors { bottom: parent.bottom; bottomMargin: 6; horizontalCenter: parent.horizontalCenter }
                width: win.width - 32
                horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                text: cap.line
                color: root.state === "listening" ? root.alpha(root.draftCol, 0.9) : root.textCol
                font.pixelSize: 13
            }
        }
    }
}
