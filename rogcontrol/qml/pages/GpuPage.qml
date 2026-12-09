import QtQuick
import QtQuick.Layouts
import '../components'
ColumnLayout {
    id: root
    property var colors
    spacing: 14
    GridLayout { Layout.fillWidth: true; columns: root.width >= 760 ? 2 : 1; columnSpacing: 14; rowSpacing: 14
        ColumnLayout { Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop; spacing: 14
            MetricCard {
                Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop
                colors: root.colors; title: 'Power and temperature'; visible: controls0.hasControls
                TuningControls { id: controls0; Layout.fillWidth: true; colors: root.colors; controller: gpuController; includedKeys: ['watts', 'dyn_boost', 'temp_target'] }
            }
            MetricCard {
                Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop
                colors: root.colors; title: 'Voltage'; visible: controls2.hasControls
                TuningControls { id: controls2; Layout.fillWidth: true; colors: root.colors; controller: gpuController; includedKeys: ['voltage_boost'] }
            }
            MetricCard {
                objectName: 'graphicsBackendCard'
                Layout.fillWidth: true
                colors: root.colors; title: 'Graphics backend'
                SegmentedSetting {
                    objectName: 'graphicsBackendSetting'
                    buttonPrefix: 'graphicsBackendChoice'
                    Layout.fillWidth: true
                    colors: root.colors
                    choices: ['supergfxctl', 'Cardwire']
                    value: gpuController.live.backend === 'cardwire' ? 1 : 0
                    enabled: !appController.busy && !!gpuController.live.backend
                    onEdited: value => gpuController.changeBackend(value === 1 ? 'cardwire' : 'supergfxctl')
                }
                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        text: gpuController.live.backend === 'cardwire' ? 'Live GPU access · Wayland' : 'Graphics modes · NVIDIA-only where available'
                        color: root.colors.mutedText; font.pixelSize: 11
                        Layout.fillWidth: true; wrapMode: Text.WordWrap
                    }
                    HelpInfo {
                        colors: root.colors
                        helpText: 'supergfxctl supports Integrated, Hybrid and NVIDIA-only (where available); mode changes may need a logout or reboot. Cardwire provides live Integrated, Hybrid and Smart GPU access policies on Wayland, with no NVIDIA-only mode. Before switching to Cardwire, select Hybrid in Quick access and complete any required logout or reboot. Switching backends stops the previous manager, verifies the new one and saves the choice. If startup fails, the app attempts to restore the previous manager.'
                    }
                }
            }
        }
        ColumnLayout { Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop; spacing: 14
            MetricCard {
                Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop
                colors: root.colors; title: 'Clock tuning'; visible: controls1.hasControls
                TuningControls { id: controls1; Layout.fillWidth: true; colors: root.colors; controller: gpuController; includedKeys: ['clock_limit', 'clock_offset', 'mem_clock_offset'] }
            }
            MetricCard {
                objectName: 'nvidiaDisplayPowerCard'
                Layout.fillWidth: true; colors: root.colors; title: 'NVIDIA display power saving'
                visible: !!gpuController.displayPower.available
                SettingsSwitch {
                    objectName: 'nvidiaDisplayPowerSwitch'
                    colors: root.colors; title: 'Allow lower display memory clocks'
                    value: !!gpuController.displayPower.enabled
                    deferChanges: true
                    enabled: !!gpuController.displayPower.supported && !appController.busy
                    description: 'May lower idle power with multiple monitors, but can cause brief display glitches. Applies system-wide after rebuilding boot images and rebooting.'
                    helpText: 'Sets NVreg_RegistryDwords="RmDisableDisplayGlitchPerfLimit=1" when on, or 0 when off. Other NVIDIA options are preserved. Requires NVIDIA 615.71.09 or newer.'
                    onEdited: value => gpuController.setDisplayPower(value)
                }
                StatusRow { colors: root.colors; label: 'Running driver'; value: gpuController.displayPower.live === true ? 'On' : gpuController.displayPower.live === false ? 'Off' : 'Unknown' }
                Text { text: gpuController.displayPower.message || ''; color: root.colors.mutedText; Layout.fillWidth: true; wrapMode: Text.WordWrap }
            }
        }
    }
    Text { visible: gpuController.ready && !controls0.hasControls && !controls1.hasControls && !controls2.hasControls; text: 'No supported tuning controls detected.'; color: root.colors.mutedText; Layout.fillWidth: true; wrapMode: Text.WordWrap }
}
