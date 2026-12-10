import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import '../components'

ColumnLayout {
    id: root
    property var colors
    readonly property var editor: appProfilesController
    property int selectedSetting: 0
    spacing: 12

    Connections {
        target: root.editor
        function onPicked() {
            root.selectedSetting = 0
            overrides.open()
        }
    }

    RowLayout {
        Layout.fillWidth: true
        Layout.topMargin: 10
        Text {
            Layout.fillWidth: true
            text: root.editor.apps.length ? "Hover an app and click the pen to edit its overrides."
                                          : "Choose an application to set overrides that apply while it runs."
            wrapMode: Text.WordWrap
            color: root.colors.mutedText
        }
        RogButton {
            colors: root.colors
            objectName: "addApplication"
            text: "Add application…"
            enabled: !appController.busy
            onClicked: { picker.open(); root.editor.loadCandidates(sourceChoice.value) }
        }
    }

    Flow {
        Layout.fillWidth: true
        spacing: 12
        Repeater {
            model: root.editor.apps
            delegate: Item {
                id: tile
                required property var modelData
                width: 120
                height: 128
                HoverHandler { id: hover }
                AngularPanel {
                    anchors.fill: parent
                    cut: 10
                    decorated: false
                    fillColor: hover.hovered ? root.colors.hover : root.colors.panel
                    lineColor: hover.hovered ? root.colors.accent : root.colors.border
                    accentColor: root.colors.accent
                }
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 6
                    Item {
                        Layout.alignment: Qt.AlignHCenter
                        Layout.preferredWidth: 56
                        Layout.preferredHeight: 56
                        Image {
                            id: icon
                            anchors.fill: parent
                            source: "image://appicon/" + encodeURIComponent(tile.modelData.icon || tile.modelData.name)
                            sourceSize: Qt.size(56, 56)
                            fillMode: Image.PreserveAspectFit
                        }
                        Text {
                            anchors.centerIn: parent
                            visible: icon.status !== Image.Ready
                            text: "▣"
                            font.pixelSize: 40
                            color: root.colors.mutedText
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        text: tile.modelData.name
                        color: root.colors.text
                        font.pixelSize: 12
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WrapAnywhere
                        elide: Text.ElideRight
                        maximumLineCount: 2
                    }
                }
                ToolTip.visible: hover.hovered
                ToolTip.text: tile.modelData.path
                ToolTip.delay: 600
                RogButton {
                    objectName: "editApp"
                    colors: root.colors
                    text: "✎"
                    implicitWidth: 30
                    implicitHeight: 30
                    anchors.top: parent.top
                    anchors.right: parent.right
                    anchors.margins: 4
                    opacity: hover.hovered || activeFocus ? 1 : 0
                    enabled: !appController.busy
                    Accessible.name: "Edit overrides for " + tile.modelData.name
                    onClicked: {
                        root.selectedSetting = 0
                        root.editor.select(tile.modelData.path)
                        overrides.open()
                    }
                }
            }
        }
    }

    RogDialog {
        id: picker
        objectName: "applicationPicker"
        colors: root.colors
        parent: Overlay.overlay
        title: "Add application"
        width: Math.min(parent.width - 32, 620)
        height: Math.min(parent.height - 32, 660)
        acceptText: "Browse file…"
        onAccepted: root.editor.choose()
        ColumnLayout {
            anchors.fill: parent
            spacing: 12
            SettingsChoice {
                id: sourceChoice
                Layout.fillWidth: true
                colors: root.colors
                title: "Applications"
                choices: ['installed', 'running']
                labels: ['Installed apps', 'Running apps']
                value: 'installed'
                enabled: !root.editor.loading
                onEdited: value => { sourceChoice.value = value; root.editor.loadCandidates(value) }
            }
            TextField {
                id: search
                objectName: "applicationSearch"
                Layout.fillWidth: true
                placeholderText: "Search applications…"
                color: root.colors.text
                placeholderTextColor: root.colors.mutedText
                Accessible.name: "Search applications"
                background: Rectangle { color: root.colors.window; border.color: root.colors.border; radius: 5 }
            }
            Text {
                Layout.fillWidth: true
                text: root.editor.loading ? "Loading applications…" : "Select an app, or browse for an executable, script, or AppImage."
                color: root.colors.mutedText
                wrapMode: Text.WordWrap
            }
            ListView {
                id: appList
                objectName: "applicationList"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 6
                model: root.editor.candidates.filter(app =>
                    (app.name + " " + app.path).toLowerCase().includes(search.text.toLowerCase()))
                ScrollBar.vertical: ScrollBar {}
                delegate: ItemDelegate {
                    required property var modelData
                    width: appList.width
                    height: 58
                    Accessible.name: modelData.name + " " + modelData.path
                    contentItem: RowLayout {
                        Image {
                            Layout.preferredWidth: 32; Layout.preferredHeight: 32
                            source: "image://appicon/" + encodeURIComponent(modelData.icon || modelData.name)
                            sourceSize: Qt.size(32, 32)
                            fillMode: Image.PreserveAspectFit
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            Text { Layout.fillWidth: true; text: modelData.name; color: root.colors.text; elide: Text.ElideRight }
                            Text { Layout.fillWidth: true; text: modelData.path; color: root.colors.mutedText; font.pixelSize: 11; elide: Text.ElideMiddle }
                        }
                    }
                    background: Rectangle { color: parent.hovered ? root.colors.hover : root.colors.window; radius: 5 }
                    onClicked: { picker.close(); root.editor.selectCandidate(modelData.path) }
                }
                Text {
                    anchors.centerIn: parent
                    visible: !root.editor.loading && appList.count === 0
                    text: "No matching applications. Try Running apps or Browse file."
                    color: root.colors.mutedText
                    width: parent.width
                    wrapMode: Text.WordWrap
                    horizontalAlignment: Text.AlignHCenter
                }
            }
        }
        onOpened: search.text = ''
    }

    RogDialog {
        id: overrides
        objectName: "overridesDialog"
        colors: root.colors
        parent: Overlay.overlay
        width: Math.min(parent.width - 32, 560)
        height: Math.min(parent.height - 32, 640)
        title: root.editor.displayName
        acceptText: "Save profile"
        rejectText: "Cancel"
        onAccepted: root.editor.save()
        ScrollView {
            anchors.fill: parent
            contentWidth: availableWidth
            clip: true
            ColumnLayout {
                width: parent.width
                enabled: !appController.busy
                spacing: 14

                Text {
                    Layout.fillWidth: true
                    text: root.editor.path
                    wrapMode: Text.WrapAnywhere
                    color: root.colors.mutedText
                }
                Text {
                    Layout.fillWidth: true
                    text: "Overrides apply while the application runs. Inherited settings follow the system profile."
                    wrapMode: Text.WordWrap
                    color: root.colors.mutedText
                }

                RogComboBox {
                    colors: root.colors
                    Layout.fillWidth: true
                    model: root.editor.rows.map(row => row.section.toUpperCase() + " · " + row.title
                                                + (row.overridden ? " · Override" : ""))
                    currentIndex: Math.min(root.selectedSetting, count - 1)
                    onActivated: index => root.selectedSetting = index
                    // a new model (every edit relabels rows) resets currentIndex to 0
                    onModelChanged: currentIndex = Math.min(root.selectedSetting, count - 1)
                    objectName: "settingCombo"
                    Accessible.name: "Setting to edit"
                }

                Repeater {
                    model: root.editor.rows.length
                    MetricCard {
                        required property int index
                        readonly property var row: root.editor.rows[index]
                        Layout.fillWidth: true
                        colors: root.colors
                        title: row.title
                        visible: index === Math.min(root.selectedSetting, root.editor.rows.length - 1)
                        SettingsChoice {
                            visible: row.kind === 'bool'
                            Layout.fillWidth: true
                            colors: root.colors
                            title: row.title
                            choices: ['inherit', 'on', 'off']
                            labels: ['No override', 'On', 'Off']
                            value: row.overridden ? (row.value ? 'on' : 'off') : 'inherit'
                            enabled: row.available || row.overridden
                            onEdited: value => root.editor.setMode(row.section, row.key, value)
                        }
                        SettingsSwitch {
                            visible: row.kind !== 'bool'
                            Layout.fillWidth: true
                            colors: root.colors
                            title: row.overridden ? "Override enabled" : "Inherited"
                            value: row.overridden
                            enabled: row.available || row.overridden
                            onEdited: value => root.editor.toggle(row.section, row.key, value)
                        }
                        Text {
                            visible: !row.available
                            text: row.section === 'keyboard' && row.key === 'rgb'
                                  ? "Requires RGB support and a saved, restorable global lighting mode. Ambient cannot be overridden."
                                  : "Waiting for a supported control or a restorable system profile value."
                            color: root.colors.mutedText
                            wrapMode: Text.WordWrap
                            Layout.fillWidth: true
                        }
                        Loader {
                            Layout.fillWidth: true
                            visible: row.kind !== 'bool'
                            sourceComponent: row.kind === 'lighting' ? lighting : row.section === 'fans' ? curve : slider
                            Component {
                                id: lighting
                                ColumnLayout {
                                    enabled: row.available && row.overridden
                                    spacing: 10
                                    SettingsChoice {
                                        colors: root.colors
                                        Layout.fillWidth: true
                                        title: "Lighting mode"
                                        choices: row.choices || []
                                        value: row.value.mode || 'Static'
                                        onEdited: value => root.editor.setLighting('mode', value)
                                    }
                                    Text {
                                        text: "Uses the active system profile's keyboard color."
                                        color: root.colors.mutedText
                                        visible: row.value.mode === 'Profile Color'
                                        Layout.fillWidth: true
                                        wrapMode: Text.WordWrap
                                    }
                                    Text { text: "Primary color"; color: root.colors.text; visible: ['Static', 'Breathing', 'Pulse', 'Gradient Static'].includes(row.value.mode) }
                                    ColorPicker {
                                        colors: root.colors
                                        visible: ['Static', 'Breathing', 'Pulse', 'Gradient Static'].includes(row.value.mode)
                                        value: Qt.rgba((row.value.r === undefined ? 255 : row.value.r) / 255, (row.value.g || 0) / 255, (row.value.b || 0) / 255, 1)
                                        onEdited: value => root.editor.setLighting('color1', value.toString())
                                    }
                                    Text { text: "Secondary color"; color: root.colors.text; visible: ['Breathing', 'Gradient Static'].includes(row.value.mode) }
                                    ColorPicker {
                                        colors: root.colors
                                        visible: ['Breathing', 'Gradient Static'].includes(row.value.mode)
                                        value: Qt.rgba((row.value.r2 || 0) / 255, (row.value.g2 || 0) / 255, (row.value.b2 === undefined ? 255 : row.value.b2) / 255, 1)
                                        onEdited: value => root.editor.setLighting('color2', value.toString())
                                    }
                                    SettingsChoice {
                                        colors: root.colors
                                        Layout.fillWidth: true
                                        title: "Animation speed"
                                        visible: ['Breathing', 'Pulse', 'Color Cycle', 'Rainbow'].includes(row.value.mode)
                                        choices: ['1', '2', '3']
                                        labels: ['Slow', 'Medium', 'Fast']
                                        value: String(row.value.speed || 2)
                                        onEdited: value => root.editor.setLighting('speed', value)
                                    }
                                }
                            }
                            Component {
                                id: slider
                                SliderRow {
                                    colors: root.colors
                                    title: row.title
                                    unit: row.unit || ""
                                    minimum: row.min || 0
                                    maximum: row.max || 100
                                    step: row.step || 1
                                    value: Number(row.value) / (row.scale || 1)
                                    enabled: row.available && row.overridden
                                    onEdited: value => root.editor.stage(row.section, row.key, value)
                                }
                            }
                            Component {
                                id: curve
                                CurveEditor {
                                    id: fanEditor
                                    colors: root.colors
                                    points: row.value || []
                                    enabled: row.available && row.overridden
                                    onPointMoved: (index, temperature, percent) =>
                                        root.editor.movePoint(row.key, index, temperature, percent)
                                    onPointAdded: (temperature, percent) => {
                                        const index = root.editor.addPoint(row.key, temperature, percent)
                                        if (index >= 0)
                                            fanEditor.selectedPoint = index
                                    }
                                    onPointRemoved: index => root.editor.removePoint(row.key, index)
                                }
                            }
                        }
                    }
                }

                RogButton {
                    colors: root.colors
                    text: "Remove profile"
                    visible: root.editor.apps.some(app => app.path === root.editor.path)
                    onClicked: {
                        root.editor.remove()
                        overrides.close()
                    }
                }
            }
        }
    }
}
