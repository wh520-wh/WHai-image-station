import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Dialog {
    id: root
    title: "涂抹局部重绘蒙版"
    modal: true
    anchors.centerIn: Overlay.overlay
    width: Math.min(820, (Overlay.overlay ? Overlay.overlay.width : 1000) - 80)
    height: Math.min(640, (Overlay.overlay ? Overlay.overlay.height : 720) - 80)
    padding: 20

    property string imageUrl: ""
    property var strokes: []
    property bool eraseMode: false
    property real brushRadius: 0.045
    property var activePoints: []
    signal maskSaved(var strokes)

    function openForImage(url) {
        imageUrl = url;
        strokes = [];
        activePoints = [];
        eraseMode = false;
        open();
        Qt.callLater(() => paintCanvas.requestPaint());
    }

    background: Rectangle {
        radius: 16
        color: Theme.surface
        border.color: Theme.border
    }

    contentItem: ColumnLayout {
        spacing: 14

        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Caption {
                text: "用画笔涂抹需要重绘的局部区域（保存后自动生成标准透明蒙版 PNG）。"
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
            }
            MButton {
                text: "画笔"
                implicitHeight: 32
                primary: !root.eraseMode
                quiet: root.eraseMode
                onClicked: root.eraseMode = false
            }
            MButton {
                text: "橡皮"
                implicitHeight: 32
                primary: root.eraseMode
                quiet: !root.eraseMode
                onClicked: root.eraseMode = true
            }
            MButton {
                text: "撤销"
                implicitHeight: 32
                quiet: true
                enabled: root.strokes.length > 0
                onClicked: {
                    var next = root.strokes.slice(0, root.strokes.length - 1);
                    root.strokes = next;
                    paintCanvas.requestPaint();
                }
            }
            MButton {
                text: "清空"
                implicitHeight: 32
                quiet: true
                enabled: root.strokes.length > 0
                onClicked: {
                    root.strokes = [];
                    paintCanvas.requestPaint();
                }
            }
        }

        Rectangle {
            id: stageBox
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: 12
            color: Theme.dark ? "#0F1411" : "#E7ECE7"
            border.color: Theme.border
            clip: true

            Image {
                id: baseImg
                anchors.fill: parent
                anchors.margins: 10
                source: root.imageUrl
                fillMode: Image.PreserveAspectFit
                asynchronous: false
                onPaintedWidthChanged: paintCanvas.requestPaint()
                onPaintedHeightChanged: paintCanvas.requestPaint()
            }

            Canvas {
                id: paintCanvas
                x: baseImg.x + (baseImg.width - baseImg.paintedWidth) / 2
                y: baseImg.y + (baseImg.height - baseImg.paintedHeight) / 2
                width: Math.max(1, baseImg.paintedWidth)
                height: Math.max(1, baseImg.paintedHeight)

                onPaint: {
                    var ctx = getContext("2d");
                    ctx.clearRect(0, 0, width, height);
                    var shortEdge = Math.max(1, Math.min(width, height));

                    function drawStroke(st) {
                        var pts = st.points || [];
                        if (!pts.length)
                            return;
                        var radius = Math.max(2, st.radius * shortEdge);
                        ctx.save();
                        ctx.globalCompositeOperation = st.erase ? "destination-out" : "source-over";
                        ctx.fillStyle = "rgba(40, 180, 115, 0.58)";
                        ctx.strokeStyle = "rgba(40, 180, 115, 0.58)";
                        ctx.lineWidth = radius * 2;
                        ctx.lineCap = "round";
                        ctx.lineJoin = "round";
                        if (pts.length === 1) {
                            ctx.beginPath();
                            ctx.arc(pts[0][0] * width, pts[0][1] * height, radius, 0, Math.PI * 2);
                            ctx.fill();
                        } else {
                            ctx.beginPath();
                            ctx.moveTo(pts[0][0] * width, pts[0][1] * height);
                            for (var i = 1; i < pts.length; i++) {
                                ctx.lineTo(pts[i][0] * width, pts[i][1] * height);
                            }
                            ctx.stroke();
                        }
                        ctx.restore();
                    }

                    for (var sIdx = 0; sIdx < root.strokes.length; sIdx++) {
                        drawStroke(root.strokes[sIdx]);
                    }
                    if (root.activePoints.length > 0) {
                        drawStroke({
                            points: root.activePoints,
                            radius: root.brushRadius,
                            erase: root.eraseMode
                        });
                    }
                }

                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.CrossCursor
                    function normPoint(mx, my) {
                        var nx = Math.max(0, Math.min(1, mx / Math.max(1, paintCanvas.width)));
                        var ny = Math.max(0, Math.min(1, my / Math.max(1, paintCanvas.height)));
                        return [nx, ny];
                    }
                    onPressed: mouse => {
                        root.activePoints = [normPoint(mouse.x, mouse.y)];
                        paintCanvas.requestPaint();
                    }
                    onPositionChanged: mouse => {
                        if (!(mouse.buttons & Qt.LeftButton))
                            return;
                        var pt = normPoint(mouse.x, mouse.y);
                        root.activePoints = root.activePoints.concat([pt]);
                        paintCanvas.requestPaint();
                    }
                    onReleased: {
                        if (root.activePoints.length > 0) {
                            root.strokes = root.strokes.concat([
                                {
                                    points: root.activePoints,
                                    radius: root.brushRadius,
                                    erase: root.eraseMode
                                }
                            ]);
                            root.activePoints = [];
                            paintCanvas.requestPaint();
                        }
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Caption {
                text: "笔刷大小"
            }
            Slider {
                id: brushSlider
                from: 0.015
                to: 0.12
                value: root.brushRadius
                Layout.preferredWidth: 180
                onMoved: root.brushRadius = value
            }
            Caption {
                text: Math.round(root.brushRadius * 100) + "%"
                Layout.preferredWidth: 36
            }
            Item { Layout.fillWidth: true }
            MButton {
                text: "取消"
                quiet: true
                onClicked: root.close()
            }
            MButton {
                text: "保存蒙版"
                primary: true
                enabled: root.strokes.length > 0
                onClicked: {
                    root.maskSaved(root.strokes);
                    root.close();
                }
            }
        }
    }
}
