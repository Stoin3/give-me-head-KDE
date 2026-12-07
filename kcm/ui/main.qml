/*
 * System Settings > Security & Privacy > Give me Head
 */
import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts

import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM

KCM.SimpleKCM {
    id: root

    readonly property var daemon: kcm.daemon
    readonly property var settings: kcm.settings
    readonly property bool featureOn: settings.enabled
    readonly property bool hasFaces: daemon.faces.length > 0

    implicitWidth: Kirigami.Units.gridUnit * 36
    implicitHeight: Kirigami.Units.gridUnit * 40

    function addFace(autoStart) {
        const name = hasFaces ? i18n("Face %1", daemon.faces.length + 1) : kcm.userName
        kcm.push("EnrollPage.qml", { faceId: "", faceName: name, autoStart: autoStart === true })
    }

    function improve(face) {
        kcm.push("EnrollPage.qml", { faceId: face.id, faceName: face.name })
    }

    function confirmRemove(face) {
        removeDialog.faceId = face.id
        removeDialog.faceName = face.name
        removeDialog.open()
    }

    function rename(face) {
        renameDialog.faceId = face.id
        nameField.text = face.name
        renameDialog.open()
    }

    // systemsettings kcm_gmh --args add   opens "Add Face" right away;
    //                              --args scan  also starts scanning.
    Component.onCompleted: {
        if (kcm.startAction === "add" || kcm.startAction === "scan") {
            Qt.callLater(addFace, kcm.startAction === "scan")
        }
    }

    header: ColumnLayout {
        spacing: 0

        Kirigami.InlineMessage {
            Layout.fillWidth: true
            Layout.margins: Kirigami.Units.smallSpacing
            visible: !daemon.available && !daemon.loading && root.featureOn
            type: Kirigami.MessageType.Error
            text: daemon.error || i18n("The Give me Head background service is not reachable.")
            actions: Kirigami.Action {
                icon.name: "view-refresh"
                text: i18n("Try Again")
                onTriggered: daemon.refresh()
            }
        }
        Kirigami.InlineMessage {
            Layout.fillWidth: true
            Layout.margins: Kirigami.Units.smallSpacing
            visible: daemon.available && !root.hasFaces && root.featureOn
            type: Kirigami.MessageType.Information
            text: i18n("Set up your face to start using Give me Head.")
            actions: Kirigami.Action {
                icon.name: "list-add"
                text: i18n("Add Face…")
                onTriggered: root.addFace()
            }
        }
        Kirigami.InlineMessage {
            Layout.fillWidth: true
            Layout.margins: Kirigami.Units.smallSpacing
            visible: daemon.available && daemon.state === "camera-busy"
            type: Kirigami.MessageType.Warning
            text: i18n("Another app is using the camera. Give me Head waits until it is free again.")
        }
        Kirigami.InlineMessage {
            Layout.fillWidth: true
            Layout.margins: Kirigami.Units.smallSpacing
            visible: daemon.available && daemon.error !== ""
            type: Kirigami.MessageType.Error
            showCloseButton: true
            text: daemon.error
            onVisibleChanged: if (!visible) daemon.clearError()
        }
    }

    ColumnLayout {
        spacing: Kirigami.Units.largeSpacing

        StatusHeader {
            Layout.fillWidth: true
        }

        Kirigami.FormLayout {
            Layout.fillWidth: true

            // --- Faces ---
            Kirigami.Separator {
                Kirigami.FormData.isSection: true
                Kirigami.FormData.label: i18n("Faces")
            }

            ColumnLayout {
                Kirigami.FormData.label: root.hasFaces ? i18n("Recognized:") : ""
                Layout.minimumWidth: Kirigami.Units.gridUnit * 18
                spacing: Kirigami.Units.smallSpacing

                Repeater {
                    model: daemon.faces
                    delegate: FaceDelegate {
                        required property var modelData
                        face: modelData
                        Layout.fillWidth: true
                        onImproveRequested: root.improve(modelData)
                        onRenameRequested: root.rename(modelData)
                        onRemoveRequested: root.confirmRemove(modelData)
                    }
                }

                QQC2.Button {
                    icon.name: "list-add"
                    text: root.hasFaces ? i18n("Add Another Face…") : i18n("Add Face…")
                    enabled: daemon.available
                    onClicked: root.addFace()
                }
                QQC2.Label {
                    Layout.fillWidth: true
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                    visible: root.hasFaces
                    wrapMode: Text.Wrap
                    font: Kirigami.Theme.smallFont
                    color: Kirigami.Theme.disabledTextColor
                    text: i18n("Do you sometimes wear glasses, or often work in different light? Choose Improve and scan your face again in that situation.")
                }
            }

            // --- When you walk away ---
            Kirigami.Separator {
                Kirigami.FormData.isSection: true
                Kirigami.FormData.label: i18n("When You Walk Away")
            }

            RowLayout {
                Kirigami.FormData.label: i18n("After:")
                enabled: root.featureOn
                QQC2.SpinBox {
                    from: 1
                    to: 60
                    value: Math.round(settings.noFaceLockAfter)
                    textFromValue: (value) => i18np("%1 second", "%1 seconds", value)
                    valueFromText: (text) => parseInt(text)
                    onValueModified: settings.noFaceLockAfter = value
                    KCM.SettingStateBinding {
                        configObject: settings
                        settingName: "NoFaceLockAfter"
                    }
                }
                QQC2.Label {
                    text: i18n("without your face in view")
                }
            }

            QQC2.CheckBox {
                text: i18n("Stay unlocked while you are in view")
                checked: settings.stayWhileInView
                onToggled: settings.stayWhileInView = checked
                KCM.SettingStateBinding {
                    configObject: settings
                    settingName: "StayWhileInView"
                    extraEnabledConditions: root.featureOn
                }
            }
            QQC2.Label {
                Layout.fillWidth: true
                Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                wrapMode: Text.Wrap
                font: Kirigami.Theme.smallFont
                color: Kirigami.Theme.disabledTextColor
                text: i18n("Looking away, looking down or leaning out of view does not count as gone, as long as your head or body stays where you were. Someone else looking at the screen still locks it.")
            }

            QQC2.CheckBox {
                text: i18n("Show a blinking red border with a countdown before locking")
                checked: settings.warningBorder
                onToggled: settings.warningBorder = checked
                KCM.SettingStateBinding {
                    configObject: settings
                    settingName: "WarningBorder"
                    extraEnabledConditions: root.featureOn
                }
            }
            QQC2.Label {
                Layout.fillWidth: true
                Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                wrapMode: Text.Wrap
                font: Kirigami.Theme.smallFont
                color: Kirigami.Theme.disabledTextColor
                text: i18n("Appears when you have been out of view for a moment and disappears as soon as you are back. Clicks and typing go through it.")
            }

            QQC2.RadioButton {
                Kirigami.FormData.label: i18n("Then:")
                text: i18n("Lock the screen immediately")
                checked: !settings.softLock
                onToggled: settings.softLock = !checked
                KCM.SettingStateBinding {
                    configObject: settings
                    settingName: "SoftLock"
                    extraEnabledConditions: root.featureOn
                }
            }
            QQC2.RadioButton {
                enabled: root.featureOn
                text: i18n("Fade the screen first, then lock")
                checked: settings.softLock
                onToggled: settings.softLock = checked
            }

            RowLayout {
                Kirigami.FormData.label: i18n("Lock after:")
                enabled: root.featureOn && settings.softLock
                QQC2.SpinBox {
                    from: 5
                    to: 600
                    stepSize: 5
                    value: Math.round(settings.softLockTimeout)
                    textFromValue: (value) => i18np("%1 second", "%1 seconds", value)
                    valueFromText: (text) => parseInt(text)
                    onValueModified: settings.softLockTimeout = value
                    KCM.SettingStateBinding {
                        configObject: settings
                        settingName: "SoftLockTimeout"
                    }
                }
                QQC2.Label {
                    text: i18nc("lock after N seconds of being faded", "faded")
                }
            }

            QQC2.ComboBox {
                id: styleBox
                Kirigami.FormData.label: i18n("Fade style:")
                textRole: "text"
                valueRole: "value"
                model: [
                    { value: "blur", text: i18n("Blurred and darker") },
                    { value: "opaque", text: i18n("Completely dark") },
                ]
                Component.onCompleted: currentIndex = indexOfValue(settings.overlayStyle)
                onActivated: settings.overlayStyle = currentValue
                Connections {
                    target: settings
                    function onOverlayStyleChanged() {
                        styleBox.currentIndex = styleBox.indexOfValue(settings.overlayStyle)
                    }
                }
                KCM.SettingStateBinding {
                    configObject: settings
                    settingName: "OverlayStyle"
                    extraEnabledConditions: root.featureOn && settings.softLock
                }
            }

            RowLayout {
                Kirigami.FormData.label: i18n("Darkness:")
                enabled: root.featureOn && settings.softLock && settings.overlayStyle === "blur"
                QQC2.Label {
                    text: i18nc("little darkening", "Light")
                }
                QQC2.Slider {
                    Layout.preferredWidth: Kirigami.Units.gridUnit * 10
                    from: 0.1
                    to: 0.9
                    stepSize: 0.05
                    value: settings.overlayTint
                    onMoved: settings.overlayTint = value
                    KCM.SettingStateBinding {
                        configObject: settings
                        settingName: "OverlayTint"
                    }
                }
                QQC2.Label {
                    text: i18nc("strong darkening", "Dark")
                }
            }

            QQC2.SpinBox {
                Kirigami.FormData.label: i18n("Fade duration:")
                from: 0
                to: 30
                value: Math.round(settings.overlayFade * 10)
                textFromValue: (value, locale) => value === 0
                    ? i18nc("fade duration of zero", "Instant")
                    : i18nc("seconds", "%1 s", Number(value / 10).toLocaleString(locale, "f", 1))
                valueFromText: (text, locale) => Math.round(Number.fromLocaleString(locale, text.replace(/[^0-9,.]/g, "")) * 10)
                onValueModified: settings.overlayFade = value / 10
                KCM.SettingStateBinding {
                    configObject: settings
                    settingName: "OverlayFade"
                    extraEnabledConditions: root.featureOn && settings.softLock
                }
            }

            QQC2.Label {
                Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                visible: settings.softLock
                wrapMode: Text.Wrap
                font: Kirigami.Theme.smallFont
                color: Kirigami.Theme.disabledTextColor
                text: i18n("While the screen is faded, keyboard and mouse do nothing. Look at the screen to continue, or press Meta+L to lock right away.")
            }

            // --- Someone else ---
            Kirigami.Separator {
                Kirigami.FormData.isSection: true
                Kirigami.FormData.label: i18n("Someone Else")
            }

            QQC2.CheckBox {
                Kirigami.FormData.label: i18n("Unknown face:")
                text: i18n("Lock immediately when someone else sits in front of the screen")
                checked: settings.lockOnUnknown
                onToggled: settings.lockOnUnknown = checked
                KCM.SettingStateBinding {
                    configObject: settings
                    settingName: "LockOnUnknown"
                    extraEnabledConditions: root.featureOn
                }
            }

            // --- Recognition ---
            Kirigami.Separator {
                Kirigami.FormData.isSection: true
                Kirigami.FormData.label: i18n("Recognition")
            }

            ColumnLayout {
                Kirigami.FormData.label: i18n("Strictness:")
                Kirigami.FormData.buddyFor: strictness
                enabled: root.featureOn
                spacing: 0
                QQC2.Slider {
                    id: strictness
                    Layout.preferredWidth: Kirigami.Units.gridUnit * 14
                    from: 0.26
                    to: 0.50
                    stepSize: 0.02
                    snapMode: QQC2.Slider.SnapAlways
                    value: settings.matchThreshold
                    onMoved: settings.matchThreshold = value
                    KCM.SettingStateBinding {
                        configObject: settings
                        settingName: "MatchThreshold"
                    }
                }
                RowLayout {
                    Layout.preferredWidth: strictness.Layout.preferredWidth
                    QQC2.Label {
                        text: i18n("Lenient")
                        font: Kirigami.Theme.smallFont
                    }
                    Item { Layout.fillWidth: true }
                    QQC2.Label {
                        text: i18n("Strict")
                        font: Kirigami.Theme.smallFont
                    }
                }
                QQC2.Label {
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 20
                    wrapMode: Text.Wrap
                    font: Kirigami.Theme.smallFont
                    color: Kirigami.Theme.disabledTextColor
                    text: strictness.value < 0.33
                        ? i18n("Recognizes you more easily, but also someone who looks like you.")
                        : strictness.value > 0.42
                            ? i18n("Harder for others, but you will be missed more often.")
                            : i18n("Recommended.")
                }
            }

            QQC2.ComboBox {
                Kirigami.FormData.label: i18n("Camera:")
                textRole: "name"
                valueRole: "path"
                model: daemon.cameras.length > 0 ? daemon.cameras : [{ path: settings.camera, name: settings.camera }]
                onModelChanged: currentIndex = Math.max(0, indexOfValue(settings.camera))
                onActivated: settings.camera = currentValue
                KCM.SettingStateBinding {
                    configObject: settings
                    settingName: "Camera"
                    extraEnabledConditions: root.featureOn && daemon.cameras.length > 0
                }
            }
        }

        QQC2.Label {
            Layout.fillWidth: true
            Layout.topMargin: Kirigami.Units.largeSpacing
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            font: Kirigami.Theme.smallFont
            color: Kirigami.Theme.disabledTextColor
            text: i18n("Give me Head is a convenience, not full security: a photo of you can be recognized. Keep the regular screen lock enabled. Images never leave this computer.")
        }
    }

    Kirigami.PromptDialog {
        id: removeDialog
        property string faceId
        property string faceName
        title: i18n("Remove “%1”?", faceName)
        subtitle: i18n("The stored images of this face will be deleted.")
        standardButtons: Kirigami.Dialog.NoButton
        customFooterActions: [
            Kirigami.Action {
                text: i18n("Remove")
                icon.name: "edit-delete"
                onTriggered: {
                    daemon.removeFace(removeDialog.faceId)
                    removeDialog.close()
                }
            },
            Kirigami.Action {
                text: i18n("Cancel")
                icon.name: "dialog-cancel"
                onTriggered: removeDialog.close()
            }
        ]
    }

    Kirigami.PromptDialog {
        id: renameDialog
        property string faceId
        title: i18n("Rename Face")
        standardButtons: Kirigami.Dialog.Ok | Kirigami.Dialog.Cancel
        onOpened: {
            nameField.forceActiveFocus()
            nameField.selectAll()
        }
        onAccepted: {
            if (nameField.text.trim() !== "") {
                daemon.renameFace(faceId, nameField.text)
            }
        }
        QQC2.TextField {
            id: nameField
            maximumLength: 64
            onAccepted: renameDialog.accept()
        }
    }
}
