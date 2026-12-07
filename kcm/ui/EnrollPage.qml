import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts

import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM
import org.kde.private.kcms.facelock

// Scanning a face: introduction, live camera image with the ring, and the result.
KCM.SimpleKCM {
    id: page

    property string faceId: ""      // empty: new face
    property string faceName: ""
    property bool autoStart: false

    readonly property var enrollment: kcm.enrollment
    readonly property string phase: enrollment.phase
    readonly property string stage: {
        switch (phase) {
        case "starting": case "position": case "scan": case "processing":
            return "scan"
        case "done":
            return "done"
        case "error":
            return "error"
        default:
            return "intro"
        }
    }
    readonly property bool improving: faceId !== ""

    // The service sends codes; the texts are translated here.
    function hintText(code) {
        switch (code) {
        case "starting": return i18n("Starting the camera…")
        case "no-face": return i18n("Position your face in the circle")
        case "far": return i18n("Move a little closer")
        case "near": return i18n("Move back a little")
        case "off-center": return i18n("Keep your face in the middle")
        case "dark": return i18n("Too dark: add more light on your face")
        case "others": return i18n("Make sure only you are in view")
        case "steady": return i18n("Hold your head still for a moment…")
        case "move": return i18n("Slowly move your head in a circle")
        case "center": return i18n("Now look straight at the camera for a moment")
        case "almost": return i18n("Almost there…")
        case "again": return i18n("One more circle, a little slower")
        case "processing": return i18n("Saving…")
        case "camera-open": return i18n("The camera could not be opened. Is another app using it?")
        case "camera-lost": return i18n("The camera image was lost.")
        case "too-few": return i18n("Not enough clear images were captured. Try again with more light and only you in view.")
        case "different-face": return i18n("This does not look like “%1”. Add it as a new face instead.", enrollment.errorFaceName)
        case "timeout": return i18n("Scanning took too long.")
        case "failed": return i18n("Something went wrong.")
        default: return enrollment.hint
        }
    }

    title: improving ? i18n("Improve “%1”", faceName) : i18n("Add Face")

    Component.onCompleted: {
        enrollment.cancel()   // clear any previous session
        if (autoStart) {
            enrollment.start(faceId, faceName)
        }
    }
    Component.onDestruction: {
        if (stage === "scan") {
            enrollment.cancel()
        }
    }

    onStageChanged: {
        if (stage === "done") {
            checkAnimation.restart()
            nameField.text = faceName
        } else if (stage === "error") {
            ring.shake()
        }
    }

    ColumnLayout {
        width: parent.width
        spacing: Kirigami.Units.largeSpacing

        Item {
            Layout.preferredHeight: Kirigami.Units.largeSpacing
        }

        // --- Camera image with ring ---
        Item {
            id: stageArea
            readonly property real size: Math.min(page.width - Kirigami.Units.gridUnit * 4, Kirigami.Units.gridUnit * 19)
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: size
            Layout.preferredHeight: size

            FaceRing {
                id: ring
                anchors.fill: parent
                ticks: enrollment.ticks
                pose: enrollment.pose
                hasPose: enrollment.hasPose
                mode: {
                    switch (page.phase) {
                    case "position": case "starting": return "searching"
                    case "scan": return "scanning"
                    case "processing": return "processing"
                    case "done": return "done"
                    case "error": return "error"
                    default: return "idle"
                    }
                }
            }

            // Background of the circle, visible until the first camera image arrives.
            Rectangle {
                id: disc
                anchors.centerIn: parent
                width: parent.width * 0.74
                height: width
                radius: width / 2
                color: Kirigami.Theme.alternateBackgroundColor
                border.width: 1
                border.color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.12)
            }

            CameraPreview {
                id: preview
                anchors.centerIn: parent
                width: disc.width
                height: width
                source: page.enrollment
                opacity: page.stage === "scan" && page.enrollment.hasFrame ? 1 : 0
                scale: page.stage === "scan" ? (page.phase === "scan" ? 1 : 0.94) : 0.85
                Behavior on opacity { NumberAnimation { duration: 350; easing.type: Easing.InOutQuad } }
                Behavior on scale { NumberAnimation { duration: 450; easing.type: Easing.OutBack } }
            }

            // Thin circle that lights up once scanning has started.
            Rectangle {
                anchors.centerIn: parent
                width: disc.width + 2
                height: width
                radius: width / 2
                color: "transparent"
                border.width: 2
                border.color: Kirigami.Theme.highlightColor
                opacity: page.phase === "scan" ? 0.9 : 0
                Behavior on opacity { NumberAnimation { duration: 300 } }
            }

            QQC2.BusyIndicator {
                anchors.centerIn: parent
                running: page.stage === "scan" && !page.enrollment.hasFrame
                visible: running
            }

            Kirigami.Icon {
                anchors.centerIn: parent
                width: disc.width * 0.42
                height: width
                source: "facelock"
                opacity: page.stage === "intro" ? 1 : 0
                scale: page.stage === "intro" ? 1 : 0.6
                Behavior on opacity { NumberAnimation { duration: 250 } }
                Behavior on scale { NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }
            }

            // Done: green disc with a check mark that draws itself.
            Rectangle {
                anchors.centerIn: parent
                width: disc.width
                height: width
                radius: width / 2
                color: Qt.rgba(Kirigami.Theme.positiveTextColor.r, Kirigami.Theme.positiveTextColor.g, Kirigami.Theme.positiveTextColor.b, 0.14)
                opacity: page.stage === "done" ? 1 : 0
                scale: page.stage === "done" ? 1 : 0.7
                Behavior on opacity { NumberAnimation { duration: 300 } }
                Behavior on scale { NumberAnimation { duration: 500; easing.type: Easing.OutBack } }

                CheckMark {
                    id: check
                    anchors.fill: parent
                }
            }

            Kirigami.Icon {
                anchors.centerIn: parent
                width: disc.width * 0.35
                height: width
                source: "dialog-warning-symbolic"
                color: Kirigami.Theme.negativeTextColor
                opacity: page.stage === "error" ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 250 } }
            }

            SequentialAnimation {
                id: checkAnimation
                PropertyAction { target: check; property: "progress"; value: 0 }
                PauseAnimation { duration: 450 }
                NumberAnimation { target: check; property: "progress"; to: 1; duration: 450; easing.type: Easing.OutCubic }
            }
        }

        // --- Title and hint ---
        Kirigami.Heading {
            Layout.fillWidth: true
            Layout.topMargin: Kirigami.Units.largeSpacing
            horizontalAlignment: Text.AlignHCenter
            level: 2
            wrapMode: Text.Wrap
            text: {
                switch (page.stage) {
                case "intro": return page.improving ? i18n("Scan Your Face Again") : i18n("Set Up Your Face")
                case "scan": return page.phase === "processing" ? i18n("Almost Done") : i18n("Move Your Head Slowly in a Circle")
                case "done": return page.improving ? i18n("Recognition Improved") : i18n("Face Set Up")
                default: return i18n("That Did Not Work")
                }
            }
        }

        QQC2.Label {
            id: hintLabel
            Layout.fillWidth: true
            Layout.maximumWidth: Kirigami.Units.gridUnit * 22
            Layout.alignment: Qt.AlignHCenter
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            readonly property string wanted: {
                switch (page.stage) {
                case "intro":
                    return page.improving
                        ? i18n("For example with your glasses on, or in the light you often work in. The new images are added to “%1”.", page.faceName)
                        : i18n("Sit in front of the screen with your face well lit. Look at the camera, then slowly move your head around until the ring is full.")
                case "done":
                    return page.improving
                        ? i18np("%1 new sample added.", "%1 new samples added.", page.enrollment.samples)
                        : i18n("Your screen now locks when you walk away.")
                default:
                    return page.hintText(page.enrollment.hintCode)
                }
            }
            text: wanted
            // Soft transition between hints.
            onWantedChanged: hintFade.restart()
            SequentialAnimation {
                id: hintFade
                NumberAnimation { target: hintLabel; property: "opacity"; to: 0.15; duration: 110 }
                PropertyAction { target: hintLabel; property: "text"; value: hintLabel.wanted }
                NumberAnimation { target: hintLabel; property: "opacity"; to: 1; duration: 160 }
            }
        }

        // Progress for screen readers and as an extra cue.
        QQC2.ProgressBar {
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: Kirigami.Units.gridUnit * 10
            visible: page.stage === "scan"
            from: 0
            to: 1
            value: page.enrollment.progress
            Behavior on value { NumberAnimation { duration: 200 } }
        }

        // --- Name (new faces only) ---
        RowLayout {
            Layout.alignment: Qt.AlignHCenter
            visible: page.stage === "done" && !page.improving
            QQC2.Label {
                text: i18n("Name:")
            }
            QQC2.TextField {
                id: nameField
                Layout.preferredWidth: Kirigami.Units.gridUnit * 12
                maximumLength: 64
                onAccepted: doneButton.clicked()
            }
        }

        // --- Buttons ---
        RowLayout {
            Layout.alignment: Qt.AlignHCenter
            Layout.topMargin: Kirigami.Units.largeSpacing
            spacing: Kirigami.Units.largeSpacing

            QQC2.Button {
                visible: page.stage === "intro"
                icon.name: "camera-web"
                text: i18n("Start")
                highlighted: true
                onClicked: page.enrollment.start(page.faceId, page.faceName)
            }
            QQC2.Button {
                visible: page.stage === "scan" && page.enrollment.canFinish
                icon.name: "dialog-ok-apply"
                text: i18n("Finish Now")
                QQC2.ToolTip.visible: hovered
                QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
                QQC2.ToolTip.text: i18n("Save with the images captured so far. A full ring gives better recognition.")
                onClicked: page.enrollment.finish()
            }
            QQC2.Button {
                visible: page.stage === "error"
                icon.name: "view-refresh"
                text: i18n("Try Again")
                highlighted: true
                onClicked: page.enrollment.start(page.faceId, page.faceName)
            }
            QQC2.Button {
                id: doneButton
                visible: page.stage === "done"
                icon.name: "dialog-ok"
                text: i18n("Done")
                highlighted: true
                onClicked: {
                    const name = nameField.text.trim()
                    if (!page.improving && name !== "" && name !== page.faceName) {
                        kcm.daemon.renameFace(page.enrollment.faceId, name)
                    }
                    kcm.pop()
                }
            }
            QQC2.Button {
                visible: page.stage !== "done" && page.phase !== "processing"
                icon.name: "dialog-cancel"
                text: i18n("Cancel")
                onClicked: {
                    page.enrollment.cancel()
                    kcm.pop()
                }
            }
        }

        QQC2.Label {
            Layout.fillWidth: true
            Layout.topMargin: Kirigami.Units.largeSpacing
            visible: page.stage === "intro"
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            font: Kirigami.Theme.smallFont
            color: Kirigami.Theme.disabledTextColor
            text: i18n("Face Lock is paused while scanning. Only cropped faces of 112×112 pixels are stored, on this computer.")
        }
    }
}
