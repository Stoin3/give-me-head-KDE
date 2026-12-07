import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts

import org.kde.kirigami as Kirigami

// One enrolled face: thumbnail, name, number of samples and actions.
RowLayout {
    id: delegate

    property var face

    signal improveRequested()
    signal renameRequested()
    signal removeRequested()

    spacing: Kirigami.Units.largeSpacing

    Kirigami.Avatar {
        implicitWidth: Kirigami.Units.iconSizes.large
        implicitHeight: Kirigami.Units.iconSizes.large
        source: delegate.face.thumbnail ? "file://" + delegate.face.thumbnail : ""
        name: delegate.face.name
    }

    ColumnLayout {
        Layout.fillWidth: true
        spacing: 0
        QQC2.Label {
            Layout.fillWidth: true
            text: delegate.face.name
            font.bold: true
            elide: Text.ElideRight
        }
        QQC2.Label {
            Layout.fillWidth: true
            font: Kirigami.Theme.smallFont
            color: Kirigami.Theme.disabledTextColor
            elide: Text.ElideRight
            text: i18nc("number of samples · date added", "%1 · added %2",
                        i18np("%1 sample", "%1 samples", delegate.face.samples),
                        new Date(delegate.face.created * 1000).toLocaleDateString(Qt.locale(), Locale.ShortFormat))
        }
    }

    QQC2.ToolButton {
        icon.name: "edit-image-face-add"
        text: i18nc("@action:button improve recognition of this face", "Improve")
        display: QQC2.AbstractButton.IconOnly
        QQC2.ToolTip.visible: hovered
        QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
        QQC2.ToolTip.text: i18n("Scan again, for example with glasses or in different light")
        onClicked: delegate.improveRequested()
    }
    QQC2.ToolButton {
        icon.name: "edit-rename"
        text: i18n("Rename")
        display: QQC2.AbstractButton.IconOnly
        QQC2.ToolTip.visible: hovered
        QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
        QQC2.ToolTip.text: text
        onClicked: delegate.renameRequested()
    }
    QQC2.ToolButton {
        icon.name: "edit-delete"
        text: i18n("Remove")
        display: QQC2.AbstractButton.IconOnly
        QQC2.ToolTip.visible: hovered
        QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
        QQC2.ToolTip.text: text
        onClicked: delegate.removeRequested()
    }
}
