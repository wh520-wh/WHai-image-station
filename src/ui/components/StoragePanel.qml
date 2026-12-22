import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    id: panel
    objectName: "storagePanel"
    property var shell
    readonly property var s: studio.state
    readonly property var report: s.storageReport || ({})
    readonly property var candidates: report.candidates || []
    readonly property string scanRevision: report.revision || ""
    property var selected: []
    onScanRevisionChanged: selected = (report.candidates || []).map(item => item.path)
    implicitHeight: body.implicitHeight + 44
    radius: 14
    color: Theme.surface
    border.color: Theme.border
    function bytes(value) {
        const n = Number(value || 0);
        return n >= 1073741824 ? (n / 1073741824).toFixed(2) + " GB" : n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : n >= 1024 ? (n / 1024).toFixed(1) + " KB" : n + " B";
    }
    ColumnLayout {
        id: body
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 22
        spacing: 14
        RowLayout {
            Layout.fillWidth: true
            Heading { text: "存储管理"; font.pixelSize: 17; Layout.fillWidth: true }
            MButton { objectName: "scanStorage"; text: s.storageBusy ? "正在处理…" : "扫描占用"; enabled: !s.storageBusy; onClicked: studio.scanStorage() }
        }
        Caption { text: "查看图片占用，清理不再使用的文件。最近 24 小时的文件会保留。"; Layout.fillWidth: true }
        Repeater {
            model: panel.report.groups || []
            RowLayout {
                required property var modelData
                Layout.fillWidth: true
                Caption { text: modelData.name + " · " + modelData.count + " 个文件"; Layout.fillWidth: true; color: Theme.ink }
                Caption { text: panel.bytes(modelData.bytes) }
            }
        }
        Caption {
            visible: !!panel.report.groups
            text: "图片合计 " + panel.bytes(panel.report.totalBytes) + " · 回收区 " + panel.bytes(panel.report.trashBytes)
            color: Theme.ink
            Layout.fillWidth: true
        }
        RowLayout {
            visible: panel.candidates.length > 0
            Layout.fillWidth: true
            Caption { text: "可清理 " + panel.candidates.length + " 个文件 · " + panel.bytes(panel.report.candidateBytes); Layout.fillWidth: true; color: Theme.ink }
            MButton { text: panel.selected.length ? "取消全选" : "全选"; quiet: true; onClicked: panel.selected = panel.selected.length ? [] : panel.candidates.map(item => item.path) }
        }
        ListView {
            objectName: "storageCandidates"
            visible: panel.candidates.length > 0
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(280, panel.candidates.length * 64)
            clip: true
            reuseItems: true
            model: panel.candidates
            ScrollBar.vertical: ScrollBar {}
            delegate: CheckBox {
                id: entry
                required property var modelData
                required property int index
                objectName: "storageCandidate_" + index
                text: modelData.name
                width: ListView.view.width
                height: 64
                checked: panel.selected.indexOf(modelData.path) >= 0
                Accessible.name: modelData.name + "，" + modelData.category + "，" + panel.bytes(modelData.bytes)
                onToggled: panel.selected = checked ? panel.selected.concat([modelData.path]) : panel.selected.filter(path => path !== modelData.path)
                contentItem: ColumnLayout {
                    spacing: 3
                    anchors.left: parent.left
                    anchors.leftMargin: entry.indicator.width + entry.spacing
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    Caption { text: entry.modelData.name + " · " + entry.modelData.category + " · " + panel.bytes(entry.modelData.bytes); Layout.fillWidth: true; color: Theme.ink; maximumLineCount: 1; elide: Text.ElideMiddle }
                    Caption { text: entry.modelData.path; Layout.fillWidth: true; font.pixelSize: 11; maximumLineCount: 1; elide: Text.ElideMiddle }
                }
                ToolTip.visible: hovered
                ToolTip.text: modelData.path
            }
        }
        Caption { visible: !!panel.report.groups && !panel.candidates.length; text: "没有可清理的未引用文件。"; Layout.fillWidth: true }
        Flow {
            Layout.fillWidth: true
            spacing: 8
            MButton {
                objectName: "quarantineStorage"
                text: "移入回收区（" + panel.selected.length + "）"
                enabled: panel.selected.length > 0 && !s.storageBusy
                onClicked: panel.shell.confirm("将选中的 " + panel.selected.length + " 个未引用文件移入回收区？可以撤销。", () => studio.quarantineStorage(panel.selected))
            }
            MButton { objectName: "restoreStorage"; text: "撤销最近一次清理"; enabled: panel.report.restoreCount > 0 && !s.storageBusy; onClicked: studio.restoreStorage() }
            MButton {
                objectName: "emptyStorageTrash"
                text: "清空回收区"
                destructive: true
                enabled: panel.report.trashBytes > 0 && !s.storageBusy
                onClicked: panel.shell.confirm("彻底删除回收区中的文件并释放磁盘空间？此操作无法撤销。", () => studio.emptyStorageTrash())
            }
        }
        Caption { objectName: "storageMessage"; text: s.storageMessage || ""; visible: !!s.storageMessage; Layout.fillWidth: true; Accessible.role: Accessible.StaticText }
    }
}
