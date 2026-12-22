import QtQuick

Item {
    id: editor
    property url source
    property var crop: [0, 0, 1, 1]
    property bool interactive: true
    property int originalWidth: 1
    property int originalHeight: 1
    readonly property int pixelWidth: Math.max(1, originalWidth)
    readonly property int pixelHeight: Math.max(1, originalHeight)
    activeFocusOnTab: true
    Accessible.role: Accessible.Pane
    Accessible.name: "图片裁切区域"
    Accessible.description: "拖动选择区域，拖动角点调整大小。方向键移动，Shift 加方向键调整右边和下边。也可输入百分比。"
    function clamp(n, low, high) { return Math.max(low, Math.min(high, n)); }
    function point(area, mouse) {
        const p = area.mapToItem(bounds, mouse.x, mouse.y);
        return Qt.point(clamp(p.x / Math.max(1, bounds.width), 0, 1), clamp(p.y / Math.max(1, bounds.height), 0, 1));
    }
    function ratio(value) {
        if (!value) { crop = [0, 0, 1, 1]; return; }
        const aspect = pixelWidth / pixelHeight;
        const w = Math.min(1, value / aspect), h = Math.min(1, aspect / value);
        crop = [(1 - w) / 2, (1 - h) / 2, (1 + w) / 2, (1 + h) / 2];
    }
    Keys.onPressed: event => {
        if (!interactive || [Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down].indexOf(event.key) < 0) return;
        let c = crop.slice();
        const dx = event.key === Qt.Key_Left ? -1 / pixelWidth : event.key === Qt.Key_Right ? 1 / pixelWidth : 0;
        const dy = event.key === Qt.Key_Up ? -1 / pixelHeight : event.key === Qt.Key_Down ? 1 / pixelHeight : 0;
        if (event.modifiers & Qt.ShiftModifier) {
            c[2] = clamp(c[2] + dx, c[0] + 1 / pixelWidth, 1);
            c[3] = clamp(c[3] + dy, c[1] + 1 / pixelHeight, 1);
        } else {
            const x = clamp(dx, -c[0], 1 - c[2]), y = clamp(dy, -c[1], 1 - c[3]);
            c = [c[0] + x, c[1] + y, c[2] + x, c[3] + y];
        }
        crop = c;
        event.accepted = true;
    }
    Image {
        id: preview
        anchors.fill: parent
        anchors.margins: 12
        source: editor.source
        sourceSize: Qt.size(1400, 1400)
        asynchronous: true
        autoTransform: true
        fillMode: Image.PreserveAspectFit
    }
    Item {
        id: bounds
        anchors.centerIn: preview
        width: preview.paintedWidth
        height: preview.paintedHeight
        visible: width > 0 && height > 0
        MouseArea {
            id: draw
            objectName: "cropDrawArea"
            anchors.fill: parent
            enabled: editor.interactive
            cursorShape: Qt.CrossCursor
            property point start
            onPressed: mouse => { editor.forceActiveFocus(); start = editor.point(draw, mouse); }
            onPositionChanged: mouse => {
                if (!pressed) return;
                const p = editor.point(draw, mouse);
                const left = Math.min(start.x, p.x), top = Math.min(start.y, p.y);
                const right = Math.max(start.x, p.x), bottom = Math.max(start.y, p.y);
                if (right > left && bottom > top) editor.crop = [left, top, right, bottom];
            }
        }
        Rectangle { x: 0; y: 0; width: parent.width; height: selection.y; color: Theme.dark ? Theme.canvas : Theme.ink; opacity: 0.42 }
        Rectangle { x: 0; y: selection.y; width: selection.x; height: selection.height; color: Theme.dark ? Theme.canvas : Theme.ink; opacity: 0.42 }
        Rectangle { x: selection.x + selection.width; y: selection.y; width: Math.max(0, parent.width - x); height: selection.height; color: Theme.dark ? Theme.canvas : Theme.ink; opacity: 0.42 }
        Rectangle { x: 0; y: selection.y + selection.height; width: parent.width; height: Math.max(0, parent.height - y); color: Theme.dark ? Theme.canvas : Theme.ink; opacity: 0.42 }
        Rectangle {
            id: selection
            objectName: "cropSelection"
            x: editor.crop[0] * bounds.width
            y: editor.crop[1] * bounds.height
            width: (editor.crop[2] - editor.crop[0]) * bounds.width
            height: (editor.crop[3] - editor.crop[1]) * bounds.height
            color: "transparent"
            border.width: editor.activeFocus ? 3 : 2
            border.color: Theme.accent
            Repeater {
                model: 2
                Rectangle { required property int index; x: selection.width * (index + 1) / 3; width: 1; height: selection.height; color: Theme.dark ? Theme.ink : Theme.surface; opacity: 0.6 }
            }
            Repeater {
                model: 2
                Rectangle { required property int index; y: selection.height * (index + 1) / 3; height: 1; width: selection.width; color: Theme.dark ? Theme.ink : Theme.surface; opacity: 0.6 }
            }
            MouseArea {
                id: move
                anchors.fill: parent
                anchors.margins: 8
                enabled: editor.interactive && (editor.crop[0] > 0 || editor.crop[1] > 0 || editor.crop[2] < 1 || editor.crop[3] < 1)
                cursorShape: Qt.SizeAllCursor
                property point start
                property var original
                onPressed: mouse => { editor.forceActiveFocus(); start = editor.point(move, mouse); original = editor.crop.slice(); }
                onPositionChanged: mouse => {
                    if (!pressed) return;
                    const p = editor.point(move, mouse);
                    const dx = editor.clamp(p.x - start.x, -original[0], 1 - original[2]);
                    const dy = editor.clamp(p.y - start.y, -original[1], 1 - original[3]);
                    editor.crop = [original[0] + dx, original[1] + dy, original[2] + dx, original[3] + dy];
                }
            }
        }
        Repeater {
            model: 4
            Rectangle {
                id: handle
                required property int index
                x: (index % 2 ? selection.x + selection.width : selection.x) - 5
                y: (index >= 2 ? selection.y + selection.height : selection.y) - 5
                width: 10; height: 10; radius: 2
                color: Theme.surface
                border.color: Theme.accent
                MouseArea {
                    id: resize
                    anchors.fill: parent
                    anchors.margins: -7
                    enabled: editor.interactive
                    cursorShape: handle.index === 0 || handle.index === 3 ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor
                    onPressed: editor.forceActiveFocus()
                    onPositionChanged: mouse => {
                        if (!pressed) return;
                        const p = editor.point(resize, mouse), c = editor.crop.slice();
                        if (handle.index % 2) c[2] = editor.clamp(p.x, c[0] + 1 / editor.pixelWidth, 1);
                        else c[0] = editor.clamp(p.x, 0, c[2] - 1 / editor.pixelWidth);
                        if (handle.index >= 2) c[3] = editor.clamp(p.y, c[1] + 1 / editor.pixelHeight, 1);
                        else c[1] = editor.clamp(p.y, 0, c[3] - 1 / editor.pixelHeight);
                        editor.crop = c;
                    }
                }
            }
        }
    }
}
