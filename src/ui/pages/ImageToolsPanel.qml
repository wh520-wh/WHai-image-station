import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "../components"

Item {
    id: page
    objectName: "imageToolsPanel"
    property var shell
    readonly property var s: studio.state
    property string operation: "convert"
    property bool showResult: true
    readonly property var input: s.toolInput || ({})
    readonly property var result: s.toolResult || ({})
    readonly property bool hasInput: !!input.path
    readonly property bool hasResult: !!result.path
    readonly property bool working: s.toolBusy || s.toolLoading || s.toolExporting
    readonly property bool compact: page.width < 900 || page.height < 570
    readonly property var displayed: hasResult && showResult ? result : input
    readonly property bool cropping: operation === "crop" && (!hasResult || !showResult)
    readonly property int pendingCount: s.toolTotal - s.toolCompleted - s.toolFailed
    function options() {
        const settings = {operation: operation, output_format: formatChoice.currentText, edge: Number(edgeField.text), quality: Math.round(qualitySlider.value)};
        if (operation === "crop") settings.crop = cropEditor.crop;
        if (operation === "rotate") settings.rotation = [90, 180, 270][rotationChoice.currentIndex];
        return settings;
    }
    Component.onCompleted: {
        const o = s.toolOptions || {};
        operation = o.operation || "convert";
        formatChoice.currentIndex = o.output_format === "JPEG" ? 1 : o.output_format === "WEBP" ? 2 : 0;
        edgeField.text = String(o.edge || 2048);
        qualitySlider.value = o.quality || 85;
        rotationChoice.currentIndex = Math.max(0, [90, 180, 270].indexOf(o.rotation || 90));
        cropEditor.crop = o.crop || [0, 0, 1, 1];
    }
    function statusText(status) {
        return ({loading: "正在读取", waiting: "待处理", running: "正在处理", completed: "已保存", failed: "失败", cancelled: "已停止"})[status] || status;
    }
    ColumnLayout {
        anchors.fill: parent
        spacing: 16
        ScrollView {
            id: bodyScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            GridLayout {
                width: bodyScroll.availableWidth
                columns: page.width >= 650 ? 2 : 1
                columnSpacing: 20
                rowSpacing: 20
                Rectangle {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredWidth: page.width >= 650 ? (page.compact ? 270 : 300) : bodyScroll.availableWidth
                    Layout.maximumWidth: page.width >= 650 ? (page.compact ? 270 : 320) : 100000
                    Layout.preferredHeight: controls.implicitHeight + (page.compact ? 32 : 40)
                    color: Theme.surface
                    radius: 14
                    border.color: Theme.border
                    ColumnLayout {
                        id: controls
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        anchors.margins: page.compact ? 16 : 20
                        spacing: page.compact ? 10 : 15
                        RowLayout {
                            Icon { name: "image"; tint: Theme.accent }
                            Heading { text: "图片处理"; font.pixelSize: 17 }
                            Item { Layout.fillWidth: true }
                            Caption { text: "本地"; color: Theme.accent }
                        }
                        GridLayout {
                            columns: 2
                            Layout.fillWidth: true
                            columnSpacing: 6
                            rowSpacing: 6
                            Repeater {
                                model: [
                                    { id: "convert", title: "格式转换", detail: "PNG、JPEG 与 WebP", icon: "convert" },
                                    { id: "resize", title: "尺寸调整", detail: "保持比例，按最长边缩小", icon: "resize" },
                                    { id: "compress", title: "图片压缩", detail: "优化体积，调整输出品质", icon: "compress" },
                                    { id: "crop", title: "裁切", detail: "选取保留区域", icon: "crop" },
                                    { id: "rotate", title: "旋转", detail: "旋转并保存新图", icon: "rotate" }
                                ]
                                delegate: Button {
                                    id: toolChoice
                                    required property var modelData
                                    objectName: "tool_" + modelData.id
                                    Layout.fillWidth: true
                                    implicitHeight: 44
                                    padding: 10
                                    enabled: !page.working
                                    Accessible.name: modelData.title
                                    onClicked: { presetChoice.currentIndex = 0; page.operation = modelData.id; page.showResult = modelData.id !== "crop" && modelData.id !== "rotate"; }
                                    background: Rectangle {
                                        radius: 10
                                        color: page.operation === toolChoice.modelData.id ? Theme.accentWash : toolChoice.down || toolChoice.hovered ? Theme.subtle : "transparent"
                                        border.color: toolChoice.activeFocus ? Theme.accent : "transparent"
                                        Behavior on color { ColorAnimation { duration: Theme.reduced ? 0 : 100 } }
                                    }
                                    contentItem: RowLayout {
                                        spacing: 6
                                        Icon { name: toolChoice.modelData.icon; tint: page.operation === toolChoice.modelData.id ? Theme.accent : Theme.muted }
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 3
                                            Heading { text: toolChoice.modelData.title; font.pixelSize: 12 }
                                        }
                                    }
                                }
                            }
                        }
                        Rectangle { Layout.fillWidth: true; height: 1; color: Theme.border }
                        Caption { text: "常用输出预设"; color: Theme.ink }
                        MCombo {
                            id: presetChoice
                            objectName: "toolPreset"
                            Layout.fillWidth: true
                            model: ["自定义设置", "网页分享 · WebP 1920", "高清导出 · JPEG 4096", "透明素材 · PNG"]
                            enabled: !page.working
                            onActivated: {
                                if (currentIndex === 0) return;
                                page.operation = currentIndex === 3 ? "convert" : "resize";
                                formatChoice.currentIndex = currentIndex === 1 ? 2 : currentIndex === 2 ? 1 : 0;
                                edgeField.text = currentIndex === 2 ? "4096" : "1920";
                                qualitySlider.value = currentIndex === 2 ? 92 : 82;
                                page.showResult = true;
                            }
                        }
                        Caption { text: "输出格式"; color: Theme.ink }
                        MCombo {
                            id: formatChoice
                            objectName: "toolFormat"
                            Layout.fillWidth: true
                            model: ["PNG", "JPEG", "WebP"]
                            currentIndex: page.operation === "compress" ? 2 : 0
                            enabled: !page.working
                            onActivated: presetChoice.currentIndex = 0
                        }
                        ColumnLayout {
                            visible: page.operation === "rotate"
                            Layout.fillWidth: true
                            Caption { text: "顺时针旋转"; color: Theme.ink }
                            MCombo { id: rotationChoice; objectName: "toolRotation"; model: ["90°", "180°", "270°"]; Layout.fillWidth: true; enabled: !page.working }
                        }
                        ColumnLayout {
                            visible: page.operation === "crop"
                            Layout.fillWidth: true
                            spacing: 8
                            Caption { text: "拖动选区或角点，也可输入边界百分比。"; Layout.fillWidth: true }
                            RowLayout {
                                MButton { text: "重置"; quiet: true; enabled: !page.working; onClicked: { cropEditor.ratio(0); page.showResult = false; } }
                                MButton { text: "1:1"; quiet: true; enabled: !page.working; onClicked: { cropEditor.ratio(1); page.showResult = false; } }
                                MButton { text: "4:3"; quiet: true; enabled: !page.working; onClicked: { cropEditor.ratio(4 / 3); page.showResult = false; } }
                            }
                            GridLayout {
                                columns: 2
                                Layout.fillWidth: true
                                Repeater {
                                    model: ["左", "上", "右", "下"]
                                    ColumnLayout {
                                        required property string modelData
                                        required property int index
                                        Layout.fillWidth: true
                                        Caption { text: modelData + " · %" }
                                        MField {
                                            objectName: "cropPercent_" + index
                                            Layout.fillWidth: true
                                            text: (cropEditor.crop[index] * 100).toFixed(1)
                                            enabled: !page.working
                                            validator: DoubleValidator { bottom: 0; top: 100; decimals: 2; locale: "en_US" }
                                            Accessible.name: modelData + "边界百分比"
                                            onEditingFinished: {
                                                const c = cropEditor.crop.slice(), n = Number(text) / 100;
                                                if (acceptableInput) c[index] = n;
                                                if (c[0] < c[2] && c[1] < c[3]) cropEditor.crop = c;
                                                text = Qt.binding(() => (cropEditor.crop[index] * 100).toFixed(1));
                                                page.showResult = false;
                                            }
                                        }
                                    }
                                }
                            }
                            Caption { text: "本批图片按相同比例裁切，原图保留。"; Layout.fillWidth: true; font.pixelSize: 11 }
                        }
                        ColumnLayout {
                            visible: page.operation === "resize"
                            Layout.fillWidth: true
                            spacing: 8
                            Caption { text: "最长边 · 像素"; color: Theme.ink }
                            MField {
                                id: edgeField
                                objectName: "toolEdge"
                                Layout.fillWidth: true
                                text: "2048"
                                validator: IntValidator { bottom: 64; top: 8192 }
                                inputMethodHints: Qt.ImhDigitsOnly
                                enabled: !page.working
                                onTextEdited: presetChoice.currentIndex = 0
                            }
                            Caption { text: "保持原比例，不放大小图。"; font.pixelSize: 11; Layout.fillWidth: true; visible: !page.compact }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 4
                            visible: formatChoice.currentIndex !== 0
                            RowLayout {
                                Layout.fillWidth: true
                                Caption { text: "输出品质"; color: Theme.ink }
                                Item { Layout.fillWidth: true }
                                Caption { text: Math.round(qualitySlider.value); color: Theme.accent }
                            }
                            Slider {
                                id: qualitySlider
                                objectName: "toolQuality"
                                Layout.fillWidth: true
                                from: 1; to: 100; value: 85; stepSize: 1
                                enabled: !page.working
                                onMoved: presetChoice.currentIndex = 0
                                Accessible.name: "输出品质"
                                palette.highlight: Theme.accent
                            }
                        }
                        Caption {
                            Layout.fillWidth: true
                            font.pixelSize: 11
                            text: formatChoice.currentIndex === 1 ? "透明区域会填充为白色。" : formatChoice.currentIndex === 0 ? "PNG 保留透明度，使用无损压缩。" : "WebP 保留透明度，适合较小的文件。"
                        }
                    }
                }
                Rectangle {
                    objectName: "toolPreviewCard"
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredHeight: Math.max(previewControls.implicitHeight + 40, page.compact ? 410 : 510)
                    color: Theme.surface
                    radius: 14
                    border.color: drop.containsDrag ? Theme.accent : Theme.border
                    ColumnLayout {
                        id: previewControls
                        anchors.fill: parent
                        anchors.margins: 20
                        spacing: 12
                        RowLayout {
                            Layout.fillWidth: true
                            Heading { text: s.toolTotal > 1 ? "批量处理 · " + s.toolTotal + " 张" : page.hasInput ? "画面预览" : "选择图片"; font.pixelSize: 17 }
                            Item { Layout.fillWidth: true }
                            MButton { text: "添加图片"; objectName: "addToolImages"; quiet: true; iconName: "folder"; visible: s.toolTotal > 0; enabled: !page.working; onClicked: studio.chooseToolImage() }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            spacing: 12
                            ListView {
                                id: imageList
                                objectName: "toolImageList"
                                visible: s.toolTotal > 1 || s.toolFailed > 0
                                Layout.preferredWidth: page.width < 800 ? 140 : 190
                                Layout.fillHeight: true
                                Layout.minimumHeight: 210
                                clip: true
                                spacing: 6
                                model: studio.toolModel
                                currentIndex: s.toolSelectedIndex
                                onCurrentIndexChanged: positionViewAtIndex(currentIndex, ListView.Contain)
                                reuseItems: true
                                ScrollBar.vertical: ScrollBar {}
                                Keys.onUpPressed: studio.selectToolImage(Math.max(0, currentIndex - 1))
                                Keys.onDownPressed: studio.selectToolImage(Math.min(count - 1, currentIndex + 1))
                                delegate: Button {
                                    id: imageRow
                                    required property var record
                                    required property int index
                                    objectName: "toolRow_" + index
                                    width: imageList.width
                                    height: 70
                                    padding: 10
                                    Accessible.name: record.name + "，" + page.statusText(record.status)
                                    onClicked: { studio.selectToolImage(index); page.showResult = true; }
                                    background: Rectangle {
                                        radius: 9
                                        color: s.toolSelectedIndex === imageRow.index ? Theme.accentWash : imageRow.hovered ? Theme.subtle : Theme.surface
                                        border.color: imageRow.activeFocus || s.toolSelectedIndex === imageRow.index ? Theme.accent : Theme.border
                                    }
                                    contentItem: ColumnLayout {
                                        spacing: 4
                                        Text {
                                            text: imageRow.record.name
                                            Layout.fillWidth: true
                                            elide: Text.ElideMiddle
                                            font.family: Theme.font
                                            font.pixelSize: 12
                                            color: Theme.ink
                                        }
                                        RowLayout {
                                            Layout.fillWidth: true
                                            spacing: 4
                                            Icon { name: imageRow.record.status === "completed" ? "check" : imageRow.record.status === "failed" ? "close" : "image"; tint: imageRow.record.status === "failed" ? Theme.danger : Theme.accent; width: 14; height: 14 }
                                            Text {
                                                text: page.statusText(imageRow.record.status)
                                                Layout.fillWidth: true
                                                font.family: Theme.font
                                                font.pixelSize: 11
                                                color: imageRow.record.status === "failed" ? Theme.danger : Theme.muted
                                            }
                                        }
                                    }
                                    ToolTip.visible: hovered
                                    ToolTip.text: record.error || record.path
                                }
                            }
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.minimumHeight: 210
                            color: Theme.subtle
                            radius: 10
                            clip: true
                            Image {
                                objectName: "toolImagePreview"
                                anchors.centerIn: parent
                                width: (rotation % 180 ? parent.height : parent.width) - 24
                                height: (rotation % 180 ? parent.width : parent.height) - 24
                                visible: !page.cropping
                                rotation: page.operation === "rotate" && (!page.hasResult || !page.showResult) ? [90, 180, 270][rotationChoice.currentIndex] : 0
                                source: page.displayed.imageUrl || ""
                                asynchronous: true
                                autoTransform: true
                                fillMode: Image.PreserveAspectFit
                                sourceSize: Qt.size(1400, 1400)
                                opacity: page.working ? 0.45 : 1
                                Behavior on opacity { NumberAnimation { duration: Theme.reduced ? 0 : 120 } }
                            }
                            CropEditor { id: cropEditor; objectName: "toolCropEditor"; anchors.fill: parent; source: page.input.imageUrl || ""; originalWidth: page.input.width || 1; originalHeight: page.input.height || 1; visible: page.cropping && page.hasInput; interactive: !page.working }
                            ColumnLayout {
                                anchors.centerIn: parent
                                width: Math.min(parent.width - 40, 310)
                                visible: s.toolTotal === 0 && !page.working
                                spacing: 14
                                Rectangle {
                                    Layout.alignment: Qt.AlignHCenter
                                    width: 56; height: 56; radius: 16
                                    color: Theme.accentWash
                                    Icon { anchors.centerIn: parent; name: "image"; tint: Theme.accent; width: 26; height: 26 }
                                }
                                Heading { text: "从图片开始"; font.pixelSize: 18; Layout.alignment: Qt.AlignHCenter }
                                Caption { text: "拖入一张或多张图片，也可多选。\n支持 PNG、JPEG、WebP。"; horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true }
                                MButton { text: "选择图片"; objectName: "chooseToolImage"; primary: true; iconName: "folder"; Layout.alignment: Qt.AlignHCenter; onClicked: studio.chooseToolImage() }
                            }
                            BusyIndicator { anchors.centerIn: parent; running: page.working; visible: running; palette.highlight: Theme.accent }
                        }
                        }
                        RowLayout {
                            visible: s.toolTotal > 0
                            Layout.fillWidth: true
                            Caption { text: page.input.name || "选择列表中的图片查看详情"; Layout.fillWidth: true; elide: Text.ElideMiddle; maximumLineCount: 1 }
                            MButton { text: "移除"; objectName: "removeToolImage"; quiet: true; enabled: !page.working; onClicked: studio.removeToolImage(s.toolSelectedIndex) }
                            MButton { text: "清空"; objectName: "clearToolImages"; quiet: true; enabled: !page.working; onClicked: studio.clearToolImages() }
                        }
                        RowLayout {
                            visible: page.hasInput
                            Layout.fillWidth: true
                            Caption { text: page.displayed.width + " × " + page.displayed.height + " · " + page.displayed.format + " · " + page.displayed.sizeText; Layout.fillWidth: true; color: Theme.ink }
                            MButton { text: page.showResult ? "查看原图" : "查看结果"; quiet: true; visible: page.hasResult; onClicked: page.showResult = !page.showResult }
                        }
                        Caption {
                            objectName: "toolResultSummary"
                            visible: page.hasResult
                            Layout.fillWidth: true
                            text: !page.result.recordSaved ? "已生成新文件，可另存为" : page.result.savedPercent > 0 ? "体积减少 " + page.result.savedPercent + "% · 已保存到作品库" : page.result.savedPercent < 0 ? "体积增加 " + Math.abs(page.result.savedPercent) + "% · 已保存到作品库" : "体积与原图相同 · 已保存到作品库"
                            color: Theme.accent
                            font.pixelSize: 12
                        }
                    }
                    DropArea {
                        id: drop
                        anchors.fill: parent
                        enabled: !page.working
                        onDropped: event => {
                            if (event.hasUrls && event.urls.length > 0) {
                                const paths = [];
                                for (let i = 0; i < event.urls.length; i++) paths.push(String(event.urls[i]));
                                studio.loadToolImages(paths);
                                event.acceptProposedAction();
                            }
                        }
                    }
                }
            }
        }
        ColumnLayout {
            visible: s.toolTotal > 0
            Layout.fillWidth: true
            spacing: 6
            RowLayout {
                Layout.fillWidth: true
                Caption { objectName: "toolBatchSummary"; text: "共 " + s.toolTotal + " 张 · 已保存 " + s.toolCompleted + " · 失败 " + s.toolFailed + " · 待处理 " + page.pendingCount; Layout.fillWidth: true }
                Caption { text: s.toolStopRequested && s.toolBusy ? "当前图片完成后停止" : "原图保留"; color: s.toolStopRequested && s.toolBusy ? Theme.accent : Theme.muted }
            }
            ProgressBar {
                id: batchProgress
                objectName: "toolBatchProgress"
                Layout.fillWidth: true
                from: 0; to: Math.max(1, s.toolTotal); value: s.toolCompleted + s.toolFailed
                palette.highlight: Theme.accent
                background: Rectangle { implicitHeight: 4; color: Theme.border; radius: 2 }
                contentItem: Item {
                    implicitHeight: 4
                    Rectangle { width: parent.width * batchProgress.visualPosition; height: parent.height; color: Theme.accent; radius: 2 }
                }
            }
        }
        Caption { text: s.toolError || ""; visible: !!s.toolError; color: Theme.danger; Layout.fillWidth: true; Accessible.role: Accessible.AlertMessage }
        Caption { text: "已恢复上次本地批次。继续时沿用各项原参数，已完成项会跳过。"; visible: s.toolRestored; Layout.fillWidth: true; color: Theme.accent }
        Flow {
            Layout.fillWidth: true
            spacing: 8
            MButton { objectName: "resumeImageTools"; text: "继续上次批次"; visible: s.toolRestored && page.pendingCount > 0; enabled: !page.working; primary: true; onClicked: studio.resumeImageTools() }
            MButton {
                objectName: "runImageTool"
                text: s.toolBusy ? "正在处理…" : s.toolTotal > 1 ? page.pendingCount > 0 ? "处理待完成 " + page.pendingCount + " 张" : "重新处理全部" : "处理并保存"
                primary: !(s.toolRestored && page.pendingCount > 0)
                iconName: "check"
                enabled: s.toolTotal > 0 && !page.working && (page.operation !== "resize" || edgeField.acceptableInput)
                onClicked: { page.showResult = true; studio.runImageEdit(page.options()); }
            }
            MButton { text: s.toolStopRequested ? "正在停止…" : "停止"; objectName: "stopImageTools"; visible: s.toolBusy; enabled: !s.toolStopRequested; onClicked: studio.stopImageTools() }
            MButton { text: "重试失败项"; objectName: "retryImageTools"; visible: s.toolFailed > 0; enabled: !page.working; onClicked: studio.retryCurrentImageTools() }
            MButton { text: s.toolExporting ? "正在导出…" : "导出结果"; objectName: "exportImageTools"; visible: s.toolTotal > 1; enabled: !page.working && s.toolOutputCount > 0; onClicked: studio.exportImageTools() }
            MButton { text: "另存为"; enabled: page.hasResult && !page.working; onClicked: studio.saveImage(page.result.path) }
            MButton { text: "复制"; enabled: page.hasResult && !page.working; onClicked: studio.copyImage(page.result.path) }
            MButton { text: "作为参考图"; enabled: page.hasResult && !page.working && s.caps.reference; onClicked: studio.useImageAsReference(page.result.path) }
        }
    }
}
