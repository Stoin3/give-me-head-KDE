import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts

import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM

// Page header: icon, live status and the main switch.
RowLayout {
    id: header

    readonly property var daemon: kcm.daemon
    readonly property var settings: kcm.settings
    readonly property bool on: settings.enabled
    readonly property string status: !on ? "disabled" : !daemon.available ? "offline" : daemon.state

    readonly property color stateColor: {
        switch (status) {
        case "present": case "in-view": case "active": case "absent": case "unknown": case "starting":
            return Kirigami.Theme.positiveTextColor
        case "faded": case "camera-busy": case "no-faces": case "enrolling":
            return Kirigami.Theme.neutralTextColor
        case "offline":
            return Kirigami.Theme.negativeTextColor
        default:
            return Kirigami.Theme.disabledTextColor
        }
    }
    readonly property string statusText: {
        switch (status) {
        case "disabled": return i18nc("Face Lock status", "Off")
        case "offline": return daemon.loading ? i18nc("Face Lock status", "Connecting…") : i18nc("Face Lock status", "Not reachable")
        case "present": return i18nc("Face Lock status", "Active: you are recognized")
        case "in-view": return i18nc("Face Lock status", "Active: you are in view, face not visible")
        case "absent": return i18nc("Face Lock status", "Active: nobody in view")
        case "unknown": return i18nc("Face Lock status", "Active: unknown face in view")
        case "faded": return i18nc("Face Lock status", "Screen faded")
        case "locked": return i18nc("Face Lock status", "Screen locked, camera off")
        case "paused": return i18nc("Face Lock status", "Paused, camera off")
        case "camera-busy": return i18nc("Face Lock status", "Waiting for the camera")
        case "no-faces": return i18nc("Face Lock status", "No face set up yet")
        case "enrolling": return i18nc("Face Lock status", "Scanning a face")
        case "starting": return i18nc("Face Lock status", "Starting…")
        default: return i18nc("Face Lock status", "Active")
        }
    }

    spacing: Kirigami.Units.largeSpacing

    Item {
        implicitWidth: Kirigami.Units.iconSizes.huge
        implicitHeight: Kirigami.Units.iconSizes.huge

        // Gentle pulse while you are recognized.
        Rectangle {
            anchors.centerIn: parent
            width: parent.width
            height: width
            radius: width / 2
            color: header.stateColor
            opacity: 0
            SequentialAnimation on opacity {
                running: header.status === "present" && header.visible
                loops: Animation.Infinite
                alwaysRunToEnd: true
                NumberAnimation { from: 0; to: 0.18; duration: 900; easing.type: Easing.InOutSine }
                NumberAnimation { from: 0.18; to: 0; duration: 1300; easing.type: Easing.InOutSine }
                PauseAnimation { duration: 1200 }
            }
        }
        Kirigami.Icon {
            anchors.centerIn: parent
            width: Kirigami.Units.iconSizes.large
            height: width
            source: "facelock"
            opacity: header.on ? 1 : 0.5
            Behavior on opacity { NumberAnimation { duration: Kirigami.Units.longDuration } }
        }
    }

    ColumnLayout {
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing / 2

        Kirigami.Heading {
            Layout.fillWidth: true
            level: 2
            text: i18n("Face Lock")
            elide: Text.ElideRight
        }
        RowLayout {
            spacing: Kirigami.Units.smallSpacing
            Rectangle {
                implicitWidth: Kirigami.Units.smallSpacing * 2
                implicitHeight: implicitWidth
                radius: width / 2
                color: header.stateColor
                Behavior on color { ColorAnimation { duration: Kirigami.Units.longDuration } }
            }
            QQC2.Label {
                Layout.fillWidth: true
                text: header.statusText
                elide: Text.ElideRight
            }
        }
    }

    QQC2.Button {
        visible: header.on && daemon.available && daemon.state !== "no-faces"
        icon.name: daemon.paused ? "media-playback-start" : "media-playback-pause"
        text: daemon.paused ? i18n("Resume") : i18n("Pause")
        QQC2.ToolTip.visible: hovered
        QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
        QQC2.ToolTip.text: daemon.paused
            ? i18n("Check again whether you are at the computer")
            : i18n("Stop checking for now and release the camera, for example for a video call. Stays paused until you resume or restart.")
        onClicked: daemon.setPaused(!daemon.paused)
    }

    QQC2.Switch {
        id: master
        checked: settings.enabled
        onToggled: settings.enabled = checked
        Accessible.name: i18n("Enable Face Lock")
        KCM.SettingStateBinding {
            configObject: settings
            settingName: "Enabled"
        }
    }
}
