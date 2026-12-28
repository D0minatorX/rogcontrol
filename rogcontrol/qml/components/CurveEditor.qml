import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
ColumnLayout {
    id: root
    property var colors
    property var points: []
    property var calibration: [0, 1]
    property string displayUnit: 'percent'
    property int selectedPoint: 0
    property int draggingPoint: -1
    property var dragPoints: []
    property var dragBase: []
    property string dragProfile: ''
    readonly property var displayPoints: draggingPoint >= 0 ? dragPoints : points
    function cancelDrag() { draggingPoint = -1; dragPoints = []; dragBase = [] }
    function startDrag(index) {
        dragProfile = appController.activeProfile
        dragBase = points.map(point => [point[0], point[1]])
        dragPoints = dragBase.map(point => [point[0], point[1]])
        selectedPoint = index
        draggingPoint = index
    }
    function dragTo(temperature, percent) {
        if (draggingPoint < 0) return
        var copy = dragPoints.slice(), index = draggingPoint
        var low = index ? copy[index-1][0]+1 : 0
        var high = index+1 < copy.length ? copy[index+1][0]-1 : 100
        copy[index] = [Math.max(low, Math.min(high, Math.round(temperature))), Math.max(0, Math.min(100, Math.round(percent)))]
        for (var i = 0; i < copy.length; i++)
            if (i !== index) copy[i] = [copy[i][0], i < index ? Math.min(dragBase[i][1], copy[index][1]) : Math.max(dragBase[i][1], copy[index][1])]
        dragPoints = copy
    }
    function finishDrag() {
        if (draggingPoint < 0) return
        var index = draggingPoint, point = dragPoints[index]
        var valid = enabled && appController.activeProfile === dragProfile && JSON.stringify(points) === JSON.stringify(dragBase)
        // One bridge call per gesture, after a responsive local preview.
        if (valid) pointMoved(index, point[0], point[1])
        cancelDrag()
    }
    signal pointMoved(int index, real temperature, real percent)
    signal pointAdded(real temperature, real percent)
    signal pointRemoved(int index)
    spacing: 12
    function ordinate(pct) { return displayUnit === 'rpm' ? (pct === 0 ? 0 : calibration[0] + calibration[1] * pct) : pct }
    function addPoint() {
        if (points.length >= 8) return
        var gap = 0, at = -1
        for (var i = 0; i < points.length - 1; i++) {
            var distance = points[i+1][0] - points[i][0]
            if (distance > gap && distance >= 2) { gap = distance; at = i }
        }
        if (at >= 0) pointAdded(Math.round((points[at][0]+points[at+1][0])/2), Math.round((points[at][1]+points[at+1][1])/2))
        else if (points.length && points[0][0] > 0) pointAdded(points[0][0]-1, points[0][1])
        else if (points.length && points[points.length-1][0] < 100) pointAdded(points[points.length-1][0]+1, points[points.length-1][1])
    }
    Flow {
        Layout.fillWidth: true; spacing: 8
        RogButton { colors: root.colors; text: '+ Add point'; primary: true; enabled: root.points.length < 8; onClicked: root.addPoint() }
        RogButton { colors: root.colors; text: 'Remove selected'; enabled: root.points.length > 2 && root.selectedPoint >= 0; onClicked: root.pointRemoved(root.selectedPoint) }
    }
    Rectangle {
        id: chart
        Layout.fillWidth: true; Layout.preferredHeight: Math.max(230, Math.min(300, root.width * .4))
        color: root.colors.window; radius: 6
        border.color: activeFocus ? root.colors.accent : root.colors.border
        activeFocusOnTab: true
        Accessible.role: Accessible.Chart
        Accessible.name: 'Fan curve. Add a point with the Add point button. Select and drag points, or use arrow keys to adjust the selected point.'
        property real leftInset: root.displayUnit === 'rpm' ? 58 : 42
        property real rightInset: 20
        property real topInset: 24
        property real bottomInset: 36
        function px(t) { return leftInset + t / 100 * (width-leftInset-rightInset) }
        function py(p) { return topInset + (1-p/100) * (height-topInset-bottomInset) }
        function temperature(x) { return Math.max(0, Math.min(100, (x-leftInset)/(width-leftInset-rightInset)*100)) }
        function duty(y) { return Math.max(0, Math.min(100, (1-(y-topInset)/(height-topInset-bottomInset))*100)) }
        Keys.onPressed: event => {
            if (root.draggingPoint >= 0) { event.accepted = true; return }
            if (event.key === Qt.Key_Plus || event.key === Qt.Key_Insert) { root.addPoint(); event.accepted = true; return }
            if (root.selectedPoint < 0 || root.selectedPoint >= root.points.length) return
            var point = root.points[root.selectedPoint]
            var step = event.modifiers & Qt.ShiftModifier ? 5 : 1
            if (event.key === Qt.Key_Delete || event.key === Qt.Key_Backspace) root.pointRemoved(root.selectedPoint)
            else if (event.key === Qt.Key_Left) root.pointMoved(root.selectedPoint, Math.max(0, point[0]-step), point[1])
            else if (event.key === Qt.Key_Right) root.pointMoved(root.selectedPoint, Math.min(100, point[0]+step), point[1])
            else if (event.key === Qt.Key_Up) root.pointMoved(root.selectedPoint, point[0], Math.min(100, point[1]+step))
            else if (event.key === Qt.Key_Down) root.pointMoved(root.selectedPoint, point[0], Math.max(0, point[1]-step))
            else { event.accepted = false; return }
            event.accepted = true
        }
        Canvas {
            id: graph
            anchors.fill: parent
            onWidthChanged: requestPaint()
            onHeightChanged: requestPaint()
            onPaint: {
                var ctx = getContext('2d'); ctx.reset()
                ctx.font = '10px sans-serif'; ctx.lineWidth = 1
                for (var tick = 0; tick <= 100; tick += 20) {
                    ctx.strokeStyle = root.colors.border; ctx.beginPath()
                    ctx.moveTo(chart.px(0), chart.py(tick)); ctx.lineTo(chart.px(100), chart.py(tick)); ctx.stroke()
                    ctx.fillStyle = root.colors.mutedText; ctx.textAlign = 'right'
                    ctx.fillText(Math.round(root.ordinate(tick)).toString(), chart.leftInset-9, chart.py(tick)+4)
                    ctx.textAlign = 'center'; ctx.fillText(tick + '°', chart.px(tick), height-12)
                }
                for (var column = 0; column <= 100; column += 20) {
                    ctx.strokeStyle = root.colors.border; ctx.beginPath(); ctx.moveTo(chart.px(column), chart.py(0)); ctx.lineTo(chart.px(column), chart.py(100)); ctx.stroke()
                }
                if (!root.displayPoints.length) return
                var first = root.displayPoints[0], last = root.displayPoints[root.displayPoints.length-1]
                var fill = ctx.createLinearGradient(0, chart.py(100), 0, chart.py(0))
                fill.addColorStop(0, '#44200f18'); fill.addColorStop(1, '#08200f18')
                ctx.fillStyle = fill; ctx.beginPath(); ctx.moveTo(chart.px(0), chart.py(0)); ctx.lineTo(chart.px(0), chart.py(first[1]))
                for (var i = 0; i < root.displayPoints.length; i++) ctx.lineTo(chart.px(root.displayPoints[i][0]), chart.py(root.displayPoints[i][1]))
                ctx.lineTo(chart.px(100), chart.py(last[1])); ctx.lineTo(chart.px(100), chart.py(0)); ctx.closePath(); ctx.fill()
                ctx.strokeStyle = root.colors.accent; ctx.lineWidth = 2.5; ctx.beginPath(); ctx.moveTo(chart.px(0), chart.py(first[1]))
                for (i = 0; i < root.displayPoints.length; i++) ctx.lineTo(chart.px(root.displayPoints[i][0]), chart.py(root.displayPoints[i][1]))
                ctx.lineTo(chart.px(100), chart.py(last[1])); ctx.stroke()
                if (root.selectedPoint >= 0 && root.selectedPoint < root.displayPoints.length) {
                    var selected = root.displayPoints[root.selectedPoint]
                    ctx.strokeStyle = root.colors.mutedText; ctx.lineWidth = 1
                    ctx.setLineDash([3, 5]); ctx.beginPath()
                    ctx.moveTo(chart.px(selected[0]), chart.py(0)); ctx.lineTo(chart.px(selected[0]), chart.py(selected[1]))
                    ctx.lineTo(chart.px(0), chart.py(selected[1])); ctx.stroke(); ctx.setLineDash([])
                }
                for (i = 0; i < root.displayPoints.length; i++) {
                    ctx.fillStyle = i === root.selectedPoint ? root.colors.text : root.colors.accent
                    ctx.strokeStyle = root.colors.window; ctx.lineWidth = 3
                    ctx.beginPath(); ctx.arc(chart.px(root.displayPoints[i][0]), chart.py(root.displayPoints[i][1]), i === root.selectedPoint ? 7 : 5.5, 0, Math.PI*2); ctx.fill(); ctx.stroke()
                }
            }
        }
        MouseArea {
            anchors.fill: parent; hoverEnabled: true
            preventStealing: root.draggingPoint >= 0
            scrollGestureEnabled: false
            cursorShape: root.draggingPoint >= 0 ? Qt.ClosedHandCursor : Qt.CrossCursor
            function nearest(x, y) {
                var best = -1, distance = 18*18
                for (var i = 0; i < root.points.length; i++) {
                    var dx = x-chart.px(root.points[i][0]), dy = y-chart.py(root.points[i][1])
                    if (dx*dx+dy*dy < distance) { distance = dx*dx+dy*dy; best = i }
                }
                return best
            }
            onPressed: mouse => { chart.forceActiveFocus(); var index = nearest(mouse.x, mouse.y); if (index >= 0) root.startDrag(index) }
            onPositionChanged: mouse => { if (pressed && root.draggingPoint >= 0) root.dragTo(chart.temperature(mouse.x), chart.duty(mouse.y)) }
            onReleased: root.finishDrag()
            onCanceled: root.cancelDrag()
            onDoubleClicked: mouse => {
                if (nearest(mouse.x, mouse.y) < 0 && mouse.x >= chart.leftInset && mouse.x <= width-chart.rightInset && mouse.y >= chart.topInset && mouse.y <= height-chart.bottomInset)
                    root.pointAdded(chart.temperature(mouse.x), chart.duty(mouse.y))
            }
        }
    }
    RowLayout {
        Layout.fillWidth: true
        Text {
            text: root.selectedPoint >= 0 && root.selectedPoint < root.displayPoints.length ? 'Point ' + (root.selectedPoint+1) + '   ·   ' + root.displayPoints[root.selectedPoint][0] + ' °C   /   ' + Math.round(root.ordinate(root.displayPoints[root.selectedPoint][1])) + (root.displayUnit === 'rpm' ? ' RPM' : ' %') : 'Select a point'
            color: root.colors.accent; font.pixelSize: 13; font.weight: Font.Medium; Layout.fillWidth: true; wrapMode: Text.WordWrap
        }
        Text { text: root.displayPoints.length + ' / 8 points'; color: root.colors.mutedText; font.pixelSize: 11 }
    }
    Text { text: 'Drag to adjust · Double-click the graph to add · Arrow keys for fine control'; color: root.colors.mutedText; font.pixelSize: 11; wrapMode: Text.WordWrap; Layout.fillWidth: true }
    onPointsChanged: {
        if (draggingPoint >= 0 && JSON.stringify(points) !== JSON.stringify(dragBase)) cancelDrag()
        selectedPoint = Math.min(selectedPoint, points.length-1)
        graph.requestPaint()
    }
    onDisplayPointsChanged: graph.requestPaint()
    onEnabledChanged: if (!enabled) cancelDrag()
    Connections { target: appController; function onStateChanged() { if (root.draggingPoint >= 0 && appController.activeProfile !== root.dragProfile) root.cancelDrag() } }
    onSelectedPointChanged: graph.requestPaint()
    onDisplayUnitChanged: graph.requestPaint()
    onCalibrationChanged: graph.requestPaint()
    onColorsChanged: graph.requestPaint()
}
