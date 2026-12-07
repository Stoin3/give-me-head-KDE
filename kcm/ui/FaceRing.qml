import QtQuick

import org.kde.kirigami as Kirigami

// Ring van streepjes rond het camerabeeld.
//   idle/searching: een lichtgolf draait rond
//   scanning:       streepjes lichten op in de richting waarin je je hoofd draait;
//                   de streepjes in je huidige kijkrichting worden langer
//   processing:     ring vol, draait langzaam
//   done:           alles wordt groen, één voor één
//   error:          rood, ring schudt
Item {
    id: ring

    property string ticks: ""
    property string mode: "idle"
    property point pose: Qt.point(0, 0)
    property bool hasPose: false
    readonly property int count: 48

    readonly property real tickLength: width * 0.06
    readonly property real tickWidth: Math.max(3, width * 0.013)
    readonly property real poseAngle: Math.atan2(pose.y, pose.x) * 180 / Math.PI
    readonly property real poseStrength: hasPose ? Math.min(1, Math.sqrt(pose.x * pose.x + pose.y * pose.y)) : 0
    readonly property bool waving: mode === "idle" || mode === "searching"

    property real sweep: 0
    NumberAnimation on sweep {
        running: ring.waving && ring.visible
        from: 0
        to: 360
        duration: 2600
        loops: Animation.Infinite
    }

    // Tijdens het verwerken draait de volle ring langzaam rond.
    RotationAnimator on rotation {
        running: ring.mode === "processing"
        from: 0
        to: 360
        duration: 3000
        loops: Animation.Infinite
        onRunningChanged: if (!running) ring.rotation = 0
    }

    function shake() {
        shakeAnimation.restart()
    }

    SequentialAnimation {
        id: shakeAnimation
        property real distance: ring.width * 0.03
        NumberAnimation { target: shakeTranslate; property: "x"; to: -shakeAnimation.distance; duration: 60 }
        NumberAnimation { target: shakeTranslate; property: "x"; to: shakeAnimation.distance; duration: 80 }
        NumberAnimation { target: shakeTranslate; property: "x"; to: -shakeAnimation.distance / 2; duration: 80 }
        NumberAnimation { target: shakeTranslate; property: "x"; to: shakeAnimation.distance / 2; duration: 80 }
        NumberAnimation { target: shakeTranslate; property: "x"; to: 0; duration: 60 }
    }
    transform: Translate { id: shakeTranslate }

    function distance(a, b) {
        return Math.abs(((a - b) % 360 + 540) % 360 - 180)
    }

    Repeater {
        model: ring.count

        Item {
            id: tick

            required property int index
            readonly property real angle: index * 360 / ring.count
            readonly property bool lit: ring.mode === "done" || ring.mode === "processing"
                || ring.ticks.charAt(index) === "1"
            readonly property real near: ring.mode === "scanning" && ring.hasPose
                ? Math.max(0, 1 - ring.distance(angle, ring.poseAngle) / 28) * ring.poseStrength : 0
            readonly property real wave: ring.waving
                ? Math.max(0, 1 - ring.distance(angle, ring.sweep) / 80) : 0

            anchors.fill: parent
            // Streepje 0 wijst naar rechts; met de klok mee (zoals de dienst rekent).
            rotation: angle + 90

            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 0
                width: ring.tickWidth
                radius: width / 2
                height: ring.tickLength * (tick.lit ? 1.3 : 0.85) * (1 + 0.6 * tick.near)
                color: ring.mode === "error" ? Kirigami.Theme.negativeTextColor
                    : ring.mode === "done" ? Kirigami.Theme.positiveTextColor
                    : tick.lit ? Kirigami.Theme.highlightColor
                    : Kirigami.Theme.textColor
                opacity: tick.lit || ring.mode === "error" ? 1
                    : ring.waving ? 0.15 + 0.55 * tick.wave
                    : 0.22 + 0.6 * tick.near

                Behavior on height {
                    NumberAnimation { duration: 280; easing.type: Easing.OutBack }
                }
                Behavior on color {
                    SequentialAnimation {
                        // Bij "klaar" loopt het groen als een golf rond.
                        PauseAnimation { duration: ring.mode === "done" ? tick.index * 9 : 0 }
                        ColorAnimation { duration: 260 }
                    }
                }
                Behavior on opacity {
                    enabled: !ring.waving
                    NumberAnimation { duration: 180 }
                }
            }
        }
    }
}
