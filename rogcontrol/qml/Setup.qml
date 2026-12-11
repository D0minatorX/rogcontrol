import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "theme"
import "components"

ApplicationWindow {
    id: win
    title: "ROG Control Setup"
    width: Math.min(1100, Screen.desktopAvailableWidth - 40)
    height: Math.min(920, Screen.desktopAvailableHeight - 40)
    minimumWidth: 380; minimumHeight: 560
    visible: true
    flags: Qt.Window | Qt.FramelessWindowHint
    color: colors.window
    Palette { id: colors; appearance: "dark" }
    readonly property var setupColors: colors
    readonly property color good: "#8cdbad"
    readonly property bool narrow: width < 720
    property bool showLog: false
    Connections { target: setup; function onCloseRequested() { win.close() } }
    onClosing: event => { if (setup.busy) { event.accepted = false; runningDialog.open() } }

    component LabelText: Text {
        color: colors.text; font.pixelSize: 13; wrapMode: Text.Wrap
    }
    component SmallText: Text {
        color: colors.mutedText; font.pixelSize: 11; wrapMode: Text.Wrap
    }
    component SetupButton: Button {
        id: control
        property bool primary: false
        implicitHeight: 38
        leftPadding: 16; rightPadding: 16
        contentItem: Text { text: control.text; color: control.enabled ? colors.text : colors.mutedText; font.pixelSize: 12; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
        background: Rectangle { radius: 3; color: control.primary ? colors.accent : control.hovered ? "#292d35" : "#1c2028"; border.color: control.primary ? "#ff456f" : colors.border; opacity: control.enabled ? 1 : .5 }
    }
    component DeviceLine: ColumnLayout {
        property string label
        property string value
        Layout.fillWidth: true; spacing: 4
        SmallText { text: label.toUpperCase(); font.pixelSize: 10; font.letterSpacing: 1 }
        LabelText { text: value || "Not detected"; font.pixelSize: 12; Layout.fillWidth: true }
        Rectangle { Layout.fillWidth: true; height: 1; color: "#272c34"; Layout.topMargin: 8; Layout.bottomMargin: 6 }
    }
    function goodStatus(s) { return s === "present" || s === "installed" }
    function busyStatus(s) { return ["working", "downloading", "building", "installing", "checking"].indexOf(s) >= 0 }
    function statusText(s) {
        const names = {present:"Already installed", installed:"Installed", queued:"Queued", checking:"Checking…", working:"Working…", downloading:"Downloading…", building:"Building…", installing:"Installing…", warning:"Needs attention", failed:"Failed", reboot:"Reboot required"}
        return names[s] || s
    }
    header: Rectangle {
        height: 56; color: "#0d1013"
        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: "#383b43" }
        MouseArea {
            anchors.fill: parent
            onPressed: win.startSystemMove()
            onDoubleClicked: win.visibility === Window.Maximized ? win.showNormal() : win.showMaximized()
        }
        RowLayout {
            anchors.fill: parent; anchors.leftMargin: 23; anchors.rightMargin: 8; spacing: win.narrow ? 6 : 16
            Text { text: "<font color='#f00036'>ROG</font> CONTROL"; color: colors.text; font.pixelSize: 16; font.letterSpacing: 2; font.bold: true }
            Rectangle { width: 1; height: 17; color: colors.border }
            SmallText { visible: !win.narrow; text: "SETUP"; font.letterSpacing: 1.5 }
            Item { Layout.fillWidth: true }
            SmallText { visible: !win.narrow; text: "v" + (setup.device.version || "Unknown"); font.family: "monospace" }
            WindowControl { objectName: "setupMinimize"; colors: win.setupColors; glyph: 'minimize'; text: 'Minimize setup'; onClicked: win.showMinimized() }
            WindowControl { objectName: "setupMaximize"; colors: win.setupColors; glyph: win.visibility === Window.Maximized ? 'restore' : 'maximize'; text: 'Maximize or restore setup'; onClicked: win.visibility === Window.Maximized ? win.showNormal() : win.showMaximized() }
            WindowControl { objectName: "setupClose"; colors: win.setupColors; glyph: 'close'; text: 'Close setup'; onClicked: win.close() }
        }
    }
    RowLayout {
        anchors.fill: parent; spacing: 0
        Rectangle {
            visible: !win.narrow
            Layout.preferredWidth: 252; Layout.fillHeight: true
            gradient: Gradient { GradientStop { position: 0; color: "#15181e" } GradientStop { position: 1; color: "#111016" } }
            Rectangle { anchors.right: parent.right; width: 1; height: parent.height; color: "#343841" }
            ScrollView {
                anchors.fill: parent; anchors.margins: 22
                contentWidth: availableWidth
                ColumnLayout {
                    width: parent.width; spacing: 22
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 7
                        SmallText { text: "YOUR DEVICE"; font.letterSpacing: 1.5 }
                        LabelText { text: setup.device.model || "Linux device"; font.pixelSize: 22; font.italic: true; font.bold: true; Layout.fillWidth: true }
                    }
                    Rectangle {
                        Layout.fillWidth: true; implicitHeight: versionCol.implicitHeight + 30
                        color: "#25121d"; border.color: "#5b303d"
                        ColumnLayout {
                            id: versionCol; anchors.fill: parent; anchors.margins: 15; spacing: 9
                            SmallText { text: "INSTALLING VERSION"; font.letterSpacing: 1 }
                            LabelText { text: setup.device.version || "Unknown"; font.pixelSize: 28; font.family: "monospace" }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#49303c" }
                            SmallText { text: "Installed: " + (setup.device.installed_version || "Not installed") + "\n" + (setup.device.mode === 'repair' ? "Repair / reinstall" : setup.device.mode === 'update' ? "Application update" : "Fresh installation"); Layout.fillWidth: true }
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 6
                        DeviceLine { label: "Processor"; value: setup.device.cpu || "" }
                        DeviceLine { label: "Graphics"; value: setup.device.gpu || "" }
                        DeviceLine { label: "Operating system"; value: setup.device.os || "" }
                        DeviceLine { label: "Session"; value: setup.device.session || "" }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 10
                        SmallText { text: "KEPT DURING SETUP"; font.letterSpacing: 1 }
                        Repeater { model: ["Settings and profiles", "Fan RPM calibration", "Start on boot preference"]
                            SmallText { required property string modelData; text: "✓  " + modelData; color: win.good; Layout.fillWidth: true }
                        }
                    }
                }
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.margins: win.narrow ? 18 : 28; spacing: 17
            ColumnLayout {
                Layout.fillWidth: true; spacing: 6
                SmallText { text: setup.demoMode ? "DESIGN PREVIEW · NO SYSTEM CHANGES" : "INSTALLATION / " + setup.phase.toUpperCase(); color: colors.accent; font.letterSpacing: 1.5 }
                LabelText { text: setup.busy ? "Getting everything ready." : setup.needsAttention ? "Setup needs attention." : setup.exitCode === 0 ? (setup.reboot ? "One reboot to go." : setup.warningMessages.length ? "Finished — review warnings." : "Installation finished.") : setup.exitCode > 0 ? "Setup needs attention." : "Ready to set up ROG Control."; font.pixelSize: win.narrow ? 23 : 27; font.bold: true; Layout.fillWidth: true }
                SmallText { text: setup.busy && setup.status === "running" ? "Installed packages are reused. Only missing components are added." : setup.status; Layout.fillWidth: true }
                SmallText { visible: win.narrow; text: (setup.device.model || "Linux device") + " · " + (setup.device.os || "") + "\n" + (setup.device.cpu || "") + "\n" + (setup.device.gpu || "") + "\nInstalled " + (setup.device.installed_version || "—") + " → " + (setup.device.version || "—"); Layout.fillWidth: true }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 5
                Repeater { model: ["System", "Dependencies", "Application", "Verify"]
                    ColumnLayout {
                        required property int index; required property string modelData
                        Layout.fillWidth: true; spacing: 8
                        SmallText { text: (index + 1) + "  " + modelData; font.pixelSize: 10 }
                        Rectangle { Layout.fillWidth: true; height: 2; color: setup.exitCode === 0 && !setup.needsAttention ? win.good : index < setup.stage ? win.good : index === setup.stage && setup.busy ? colors.accent : "#343944" }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true; Layout.fillHeight: true
                color: "#101216"; border.color: colors.border; radius: 3
                ColumnLayout {
                    anchors.fill: parent; anchors.margins: 1; spacing: 0
                    Rectangle {
                        Layout.fillWidth: true; height: 43; color: "#1b1e24"
                        LabelText { anchors.left: parent.left; anchors.leftMargin: 17; anchors.verticalCenter: parent.verticalCenter; text: "//  Dependencies & integrations"; font.bold: true }
                    }
                    ScrollView {
                        Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth
                        ListView {
                            id: packageList; objectName: "setupItems"
                            clip: true; model: setup.items; spacing: 0
                            function followProgress() {
                                if (!setup.busy || setup.currentItemIndex < 0 || setup.currentItemIndex >= count)
                                    return
                                forceLayout()
                                positionViewAtIndex(setup.currentItemIndex, ListView.Contain)
                            }
                            Connections {
                                target: setup
                                function onChanged() { Qt.callLater(packageList.followProgress) }
                            }
                            delegate: Rectangle {
                                id: itemRow
                                required property var modelData
                                width: ListView.view.width
                                height: rowContent.implicitHeight + 22
                                color: win.busyStatus(modelData.status) ? "#28131e" : "#101216"
                                Rectangle { width: 2; height: parent.height; color: colors.accent; visible: win.busyStatus(itemRow.modelData.status) }
                                RowLayout {
                                    id: rowContent
                                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                                    anchors.margins: 11; anchors.leftMargin: 15; anchors.rightMargin: 15; spacing: 10
                                    Text {
                                        text: win.goodStatus(itemRow.modelData.status) ? "✓" : win.busyStatus(itemRow.modelData.status) ? "↓" : itemRow.modelData.status === "warning" || itemRow.modelData.status === "failed" ? "!" : "○"
                                        color: win.goodStatus(itemRow.modelData.status) ? win.good : win.busyStatus(itemRow.modelData.status) ? "#ff7798" : "#a5aab5"
                                        font.pixelSize: 15; Layout.preferredWidth: 18; Layout.alignment: Qt.AlignTop
                                    }
                                    ColumnLayout {
                                        Layout.fillWidth: true; spacing: 3
                                        LabelText { text: itemRow.modelData.label; Layout.fillWidth: true }
                                        SmallText { text: itemRow.modelData.detail; Layout.fillWidth: true; font.pixelSize: 10 }
                                        SmallText { visible: win.narrow; text: win.statusText(itemRow.modelData.status); color: win.goodStatus(itemRow.modelData.status) ? win.good : "#ff9bb4"; Layout.fillWidth: true }
                                    }
                                    SmallText { visible: !win.narrow; text: win.statusText(itemRow.modelData.status); color: win.goodStatus(itemRow.modelData.status) ? win.good : win.busyStatus(itemRow.modelData.status) ? "#ff85a2" : colors.mutedText; Layout.alignment: Qt.AlignTop; Layout.preferredWidth: 106; horizontalAlignment: Text.AlignRight }
                                }
                                Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: "#23272f" }
                            }
                            LabelText {
                                anchors.centerIn: parent; width: Math.max(100, parent.width - 45); horizontalAlignment: Text.AlignHCenter
                                visible: packageList.count === 0
                                text: "Setup will check dependencies and show each package here.\n\nThe application, helper and services follow your existing installation preferences."
                                color: colors.mutedText
                            }
                        }
                    }
                }
            }
            SmallText { visible: setup.reboot; text: "Reboot to activate layered packages, then run:\nbash \"" + setup.installerPath + "\""; color: "#e6bc7e"; Layout.fillWidth: true }
            SmallText {
                visible: !setup.busy && setup.exitCode >= 0 && setup.warningMessages.length > 0
                text: "Setup stayed open because:\n• " + setup.warningMessages.slice(0, 3).join("\n• ")
                color: "#e6bc7e"; Layout.fillWidth: true
            }
            SetupButton { text: win.showLog ? "Hide installation log" : "View installation log"; onClicked: win.showLog = !win.showLog }
            ScrollView {
                visible: win.showLog; Layout.fillWidth: true; Layout.preferredHeight: 130; contentWidth: availableWidth
                TextArea { text: setup.log; readOnly: true; wrapMode: TextEdit.Wrap; font.family: "monospace"; font.pixelSize: 11; color: "#b0bac9"; background: Rectangle { color: "#0a0d11"; border.color: colors.border } }
            }
            Rectangle { Layout.fillWidth: true; height: 1; color: "#373b44" }
            RowLayout {
                Layout.fillWidth: true; spacing: 10
                SmallText { text: setup.busy ? "Setup continues independently of ROG Control.\nPlease leave this window open." : "Settings and calibration are kept."; Layout.fillWidth: true }
                SetupButton { text: "Close"; enabled: !setup.busy; onClicked: win.close() }
                SetupButton { objectName: "setupStart"; primary: true; text: setup.busy ? "Installing…" : setup.canLaunch ? "Launch ROG Control" : setup.needsAttention ? "Retry setup" : "Start setup"; enabled: !setup.busy && !setup.demoMode && !setup.reboot; onClicked: setup.canLaunch ? setup.launch() : setup.start() }
            }
        }
    }
    footer: Rectangle {
        height: 32; color: "#0c0f13"
        RowLayout { anchors.fill: parent; anchors.leftMargin: 22; anchors.rightMargin: 22
            SmallText { text: setup.status; Layout.fillWidth: true; maximumLineCount: 1; elide: Text.ElideRight; font.pixelSize: 10 }
            SmallText { text: "ROG CONTROL SETUP"; font.pixelSize: 10 }
        }
    }
    Dialog {
        id: runningDialog; anchors.centerIn: parent; width: Math.min(win.width - 40, 440); modal: true
        title: "Installation is running"; standardButtons: Dialog.Ok
        LabelText { width: parent.width; text: "Wait for the current package and installation operations to finish. Closing setup must not interrupt your package manager." }
        background: Rectangle { color: colors.panel; border.color: colors.border; radius: 5 }
    }
    Dialog {
        id: promptDialog; anchors.centerIn: parent; width: Math.min(win.width - 40, 460)
        modal: true; closePolicy: Popup.NoAutoClose
        title: setup.pendingPrompt === "password" ? "Administrator authorization" : "Installation choice"
        background: Rectangle { color: "#191c22"; border.color: "#6f3045"; radius: 5 }
        ColumnLayout {
            width: parent.width; spacing: 16
            LabelText { text: setup.pendingPrompt === "password" ? "Enter your sudo password to authorize the current system operation. It is sent directly to sudo and is not saved in the installation log." : setup.promptQuestion; Layout.fillWidth: true }
            TextField { id: password; objectName: "setupPassword"; visible: setup.pendingPrompt === "password"; Layout.fillWidth: true; echoMode: TextInput.Password; placeholderText: "Password"; onAccepted: sendAnswer.clicked() }
            ComboBox { id: choice; visible: setup.pendingPrompt !== "password"; Layout.fillWidth: true; model: setup.pendingPrompt === "tray" ? ["None — skip (default)", "AppIndicator", "Status Tray"] : ["Keep installed (default)", "Remove ryzenadj"]; currentIndex: 0 }
            SmallText { visible: setup.pendingPrompt === "tray"; text: "GNOME Shell will ask you to approve an extension installation. Skipping affects only the tray icon."; Layout.fillWidth: true }
            SetupButton { id: sendAnswer; text: "Continue"; primary: true; Layout.alignment: Qt.AlignRight; onClicked: { let value = setup.pendingPrompt === "password" ? password.text : setup.pendingPrompt === "tray" ? ["3", "1", "2"][choice.currentIndex] : choice.currentIndex === 0 ? "n" : "y"; password.text = ""; setup.answer(value); value = ""; promptDialog.close() } }
        }
    }
    Connections {
        target: setup
        function onPendingPromptChanged() {
            if (setup.pendingPrompt) { choice.currentIndex = 0; password.text = ""; promptDialog.open(); if (setup.pendingPrompt === "password") password.forceActiveFocus() }
            else { password.text = ""; promptDialog.close() }
        }
    }
}
