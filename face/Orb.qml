import QtQuick

// Nova's orb, drawn entirely by a GPU shader (shaders/orb.frag).
ShaderEffect {
    id: orb

    // inputs
    property string mood: "idle"
    property real targetLevel: 0
    property var targetBands: []
    property real orbRadius: 0.14   // core radius as a fraction of the smaller side

    // shader uniforms
    property real time: 0
    property real spin: 0
    property real level: 0
    property real energy: 0.1
    property real think: 0
    property real spectrum: 0
    property real radius: orbRadius
    property real aspect: width / Math.max(1, height)
    property color tint: palette[mood] || palette.idle
    property vector4d b0; property vector4d b1; property vector4d b2; property vector4d b3
    property vector4d b4; property vector4d b5; property vector4d b6; property vector4d b7

    // desktop colour scheme from the backend ({mood: "#rrggbb"}); built-in colours otherwise
    property var theme: ({})
    readonly property var defaults: ({
        idle: "#4fd1ff", listening: "#ffb347", thinking: "#a78bfa", working: "#5eeaa0", speaking: "#6ee7ff"
    })
    readonly property var palette: {
        const out = {};
        for (const k in defaults) out[k] = Qt.color(theme[k] || defaults[k]);
        return out;
    }
    Behavior on tint { ColorAnimation { duration: 700; easing.type: Easing.OutCubic } }

    property var bands: new Array(32).fill(0)

    fragmentShader: Qt.resolvedUrl("shaders/orb.frag.qsb")
    blending: true

    FrameAnimation {
        running: orb.visible
        onTriggered: {
            const dt = Math.min(0.05, frameTime);
            const k = 60 * dt;  // frame-rate independent smoothing
            const lerp = (a, b, t) => a + (b - a) * Math.min(1, t * k);
            orb.time += dt;
            orb.spin += dt * (1 + orb.energy * 5);
            orb.level = lerp(orb.level, orb.targetLevel, orb.targetLevel > orb.level ? 0.35 : 0.12);
            const tb = orb.targetBands;
            const b = orb.bands;
            for (let i = 0; i < 32; i++) {
                const v = tb && tb.length === 32 ? tb[i] : 0;
                b[i] = lerp(b[i], v, v > b[i] ? 0.45 : 0.15);
            }
            orb.b0 = Qt.vector4d(b[0], b[1], b[2], b[3]);
            orb.b1 = Qt.vector4d(b[4], b[5], b[6], b[7]);
            orb.b2 = Qt.vector4d(b[8], b[9], b[10], b[11]);
            orb.b3 = Qt.vector4d(b[12], b[13], b[14], b[15]);
            orb.b4 = Qt.vector4d(b[16], b[17], b[18], b[19]);
            orb.b5 = Qt.vector4d(b[20], b[21], b[22], b[23]);
            orb.b6 = Qt.vector4d(b[24], b[25], b[26], b[27]);
            orb.b7 = Qt.vector4d(b[28], b[29], b[30], b[31]);
            const idle = orb.mood === "idle";
            const breath = 0.5 + 0.5 * Math.sin(orb.time * 1.3);
            orb.energy = idle ? 0.08 + 0.06 * breath : 0.15 + orb.level;
            orb.think = lerp(orb.think, orb.mood === "thinking" || orb.mood === "working" ? 1 : 0, 0.06);
            orb.spectrum = lerp(orb.spectrum, idle ? 0 : 1, 0.08);
        }
    }
}
