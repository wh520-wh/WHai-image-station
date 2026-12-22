import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "../components"

Item {
    id: page
    property var shell
    readonly property var s: studio.state
    readonly property var stats: s.genStats || ({})
    readonly property var mcpCfg: s.mcpSettings || ({})
    readonly property var allAgents: s.aiAgents || []
    readonly property var detectedAgents: allAgents.filter(x => x.detected)
    readonly property int connectedCount: allAgents.filter(x => x.mcp_installed).length
    property int currentTab: 0
    property string cfgSig: ""

    function syncPolicyFields() {
        maxPerCallField.text = String(mcpCfg.max_per_call || 3);
        hourlyField.text = String(mcpCfg.hourly_limit || 0);
        dailyField.text = String(mcpCfg.daily_limit || 0);
        previewCheck.checked = mcpCfg.include_preview !== false;
    }
    Component.onCompleted: {
        cfgSig = JSON.stringify(mcpCfg);
        syncPolicyFields();
        Qt.callLater(() => studio.refreshAiIntegration());
    }
    Connections {
        target: studio
        function onStateChanged() {
            var nextSig = JSON.stringify(page.mcpCfg);
            if (nextSig !== page.cfgSig) {
                page.cfgSig = nextSig;
                page.syncPolicyFields();
            }
        }
    }

    Menu {
        id: aiMoreMenu
        width: 210
        background: Rectangle {
            radius: 12
            color: Theme.surface
            border.color: Theme.border
        }
        MenuItem {
            text: "运行 MCP 握手自检"
            enabled: !s.aiBusy
            onTriggered: studio.runMcpDoctor()
        }
        MenuItem {
            text: "重新扫描本机 Agent"
            enabled: !s.aiBusy
            onTriggered: studio.refreshAiIntegration()
        }
        MenuSeparator {}
        MenuItem {
            text: "注册全局 whai 命令到 PATH"
            enabled: !s.aiBusy
            onTriggered: studio.installCliToPath()
        }
        MenuItem {
            text: "仅安装 / 更新配套 Skill"
            enabled: !s.aiBusy
            onTriggered: studio.installCompanionSkills()
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 18

        // Clean 2-action header
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            ColumnLayout {
                spacing: 6
                Heading {
                    text: "AI 接入"
                    font.pixelSize: 27
                }
                Caption {
                    text: "一键将 WHai 接入本机 AI Agent（MCP + 主动触发 Skill），共享节点与作品库。"
                }
            }
            Item { Layout.fillWidth: true }
            MButton {
                id: aiMoreBtn
                text: "工具"
                iconName: "chevron"
                enabled: !s.aiBusy
                onClicked: aiMoreMenu.popup(aiMoreBtn, aiMoreBtn.width - aiMoreMenu.width, aiMoreBtn.height + 6)
            }
            MButton {
                text: s.aiBusy ? "处理中…" : "一键接入已检测 Agent"
                primary: true
                enabled: !s.aiBusy && page.detectedAgents.length > 0
                onClicked: studio.installAllDetectedAgents(true)
            }
        }

        // Calm 3-column summary strip
        RowLayout {
            Layout.fillWidth: true
            spacing: 14
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                implicitHeight: metric1.implicitHeight + 28
                radius: 12
                color: Theme.surface
                border.color: Theme.border
                ColumnLayout {
                    id: metric1
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: 6
                    Caption { text: "累计生成图片" }
                    Heading {
                        text: (stats.total_images || 0) + " 张"
                        font.pixelSize: 22
                    }
                    Caption {
                        text: "桌面 " + ((stats.by_origin && stats.by_origin.desktop && stats.by_origin.desktop.images) || 0) + " · CLI " + ((stats.by_origin && stats.by_origin.cli && stats.by_origin.cli.images) || 0) + " · MCP " + ((stats.by_origin && stats.by_origin.mcp && stats.by_origin.mcp.images) || 0)
                        font.pixelSize: 11
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                implicitHeight: metric2.implicitHeight + 28
                radius: 12
                color: Theme.surface
                border.color: Theme.border
                ColumnLayout {
                    id: metric2
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: 6
                    Caption { text: "今日生成" }
                    Heading {
                        text: (stats.today_images || 0) + " 张"
                        font.pixelSize: 22
                    }
                    Caption {
                        text: "共 " + (stats.total_tasks || 0) + " 次历史任务 · 可在作品库按来源筛选"
                        font.pixelSize: 11
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                implicitHeight: metric3.implicitHeight + 28
                radius: 12
                color: Theme.surface
                border.color: Theme.border
                ColumnLayout {
                    id: metric3
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: 6
                    Caption { text: "Agent 接入与自检" }
                    Heading {
                        text: page.connectedCount + " / " + page.detectedAgents.length + " 已接入"
                        font.pixelSize: 22
                    }
                    Caption {
                        text: s.mcpDoctor && s.mcpDoctor.ok ? ("自检通过 · " + (s.mcpDoctor.tools || []).length + " 个 MCP 工具就绪") : (s.mcpDoctor && s.mcpDoctor.error ? "自检未通过，请在右上角重试" : "已检测本机 " + page.detectedAgents.length + " 家 AI 客户端")
                        color: s.mcpDoctor && s.mcpDoctor.ok ? Theme.accent : Theme.muted
                        font.pixelSize: 11
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                }
            }
        }

        // Segmented pill tabs matching ToolsPage.qml
        RowLayout {
            Layout.fillWidth: true
            Rectangle {
                Layout.preferredWidth: aiTabs.implicitWidth + 8
                Layout.preferredHeight: 42
                radius: 11
                color: Theme.subtle
                RowLayout {
                    id: aiTabs
                    anchors.centerIn: parent
                    spacing: 4
                    Repeater {
                        model: ["本机已检测 (" + page.detectedAgents.length + ")", "全部支持 (" + page.allAgents.length + ")", "策略与配套 Skill"]
                        delegate: MButton {
                            required property string modelData
                            required property int index
                            text: modelData
                            implicitHeight: 34
                            checked: page.currentTab === index
                            onClicked: page.currentTab = index
                            background: Rectangle {
                                radius: 8
                                color: parent.checked ? Theme.surface : parent.down ? Theme.border : "transparent"
                                border.color: parent.activeFocus ? Theme.accent : "transparent"
                                Behavior on color { ColorAnimation { duration: Theme.reduced ? 0 : 120 } }
                            }
                        }
                    }
                }
            }
            Item { Layout.fillWidth: true }
            Caption {
                visible: page.currentTab !== 2
                text: "修改配置前自动备份至 ~/.imageMaker/backups/"
            }
        }

        // Tab content
        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: page.currentTab === 2 ? 1 : 0

            // View 0: Detected / All Agent List
            ScrollView {
                id: agentScroll
                clip: true
                contentWidth: availableWidth
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: agentScroll.availableWidth
                    spacing: 10
                    readonly property var shownAgents: page.currentTab === 0 ? page.detectedAgents : page.allAgents
                    EmptyState {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 260
                        visible: parent.shownAgents.length === 0
                        title: "未检测到已安装的受支持 AI Agent"
                        detail: "可切换到「全部支持」复制配置片段，或通过命令行运行 whai mcp install。"
                        iconName: "bolt"
                    }
                    Repeater {
                        model: parent.shownAgents
                        delegate: Rectangle {
                            id: agentCard
                            required property var modelData
                            Layout.fillWidth: true
                            implicitHeight: 72
                            radius: 12
                            color: Theme.surface
                            border.color: modelData.mcp_installed ? Theme.accent : Theme.border

                            Menu {
                                id: cardMenu
                                width: 168
                                background: Rectangle {
                                    radius: 10
                                    color: Theme.surface
                                    border.color: Theme.border
                                }
                                MenuItem {
                                    text: "复制配置片段"
                                    onTriggered: studio.copyText(agentCard.modelData.snippet)
                                }
                                MenuItem {
                                    visible: !!agentCard.modelData.mcp_installed
                                    height: visible ? implicitHeight : 0
                                    text: "移除 MCP 接入"
                                    onTriggered: studio.uninstallAgentMcp(agentCard.modelData.id)
                                }
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 16
                                anchors.rightMargin: 14
                                spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 4
                                    RowLayout {
                                        spacing: 8
                                        Text {
                                            text: modelData.name
                                            color: Theme.ink
                                            font.family: Theme.font
                                            font.pixelSize: 14
                                            font.weight: Font.DemiBold
                                        }
                                        Rectangle {
                                            radius: 6
                                            implicitHeight: 20
                                            implicitWidth: statusPill.implicitWidth + 12
                                            color: modelData.mcp_installed ? (modelData.needs_repair ? Theme.subtle : Theme.accentWash) : Theme.subtle
                                            Caption {
                                                id: statusPill
                                                anchors.centerIn: parent
                                                text: modelData.mcp_installed ? (modelData.needs_repair ? "路径待修复" : "已接入") : (modelData.detected ? "未接入" : "未安装")
                                                color: modelData.mcp_installed ? (modelData.needs_repair ? Theme.danger : Theme.accent) : Theme.muted
                                                font.pixelSize: 11
                                                font.weight: Font.DemiBold
                                            }
                                        }
                                        Caption {
                                            visible: !!modelData.skill_supported
                                            text: modelData.skill_installed ? "Skill 已就绪" : "Skill 未安装"
                                            color: modelData.skill_installed ? Theme.accent : Theme.muted
                                            font.pixelSize: 11
                                        }
                                    }
                                    Caption {
                                        text: modelData.config_path
                                        elide: Text.ElideMiddle
                                        Layout.fillWidth: true
                                    }
                                }
                                MButton {
                                    text: modelData.mcp_installed ? (modelData.needs_repair ? "修复路径" : "更新配置") : "一键接入"
                                    primary: modelData.detected && (!modelData.mcp_installed || modelData.needs_repair)
                                    quiet: modelData.mcp_installed && !modelData.needs_repair
                                    implicitHeight: 34
                                    enabled: !s.aiBusy
                                    onClicked: studio.installAgentMcp(modelData.id, true)
                                }
                                MButton {
                                    id: cardMoreBtn
                                    text: "…"
                                    quiet: true
                                    implicitWidth: 36
                                    implicitHeight: 34
                                    onClicked: cardMenu.popup(cardMoreBtn, cardMoreBtn.width - cardMenu.width, cardMoreBtn.height + 4)
                                }
                            }
                        }
                    }
                    Item { height: 12 }
                }
            }

            // View 1: Policy & Companion Skill (clean SettingsPage-style stacked cards)
            ScrollView {
                id: policyScroll
                clip: true
                contentWidth: availableWidth
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                ColumnLayout {
                    width: policyScroll.availableWidth
                    spacing: 16
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: policyCol.implicitHeight + 40
                        radius: 14
                        color: Theme.surface
                        border.color: Theme.border
                        ColumnLayout {
                            id: policyCol
                            anchors.fill: parent
                            anchors.margins: 20
                            spacing: 14
                            Heading {
                                text: "MCP 调用策略"
                                font.pixelSize: 16
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Caption { text: "单次 MCP 调用最大张数"; color: Theme.ink; font.pixelSize: 13 }
                                    Caption { text: "默认每条请求最多 3 张，避免误操作批量生图。" }
                                }
                                MField {
                                    id: maxPerCallField
                                    Layout.preferredWidth: 88
                                    text: String(mcpCfg.max_per_call || 3)
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Caption { text: "每小时 / 每日生成上限（0 = 不限量）"; color: Theme.ink; font.pixelSize: 13 }
                                    Caption { text: "默认不开启限量；如需防死循环保护可按需设置。" }
                                }
                                MField {
                                    id: hourlyField
                                    Layout.preferredWidth: 88
                                    placeholderText: "每小时"
                                    text: String(mcpCfg.hourly_limit || 0)
                                }
                                MField {
                                    id: dailyField
                                    Layout.preferredWidth: 88
                                    placeholderText: "每日"
                                    text: String(mcpCfg.daily_limit || 0)
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Caption { text: "返回压缩预览缩略图"; color: Theme.ink; font.pixelSize: 13 }
                                    Caption { text: "让多模态 AI 画完后自动视觉自检构图与文字。" }
                                }
                                Switch {
                                    id: previewCheck
                                    checked: mcpCfg.include_preview !== false
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                Item { Layout.fillWidth: true }
                                MButton {
                                    text: "保存策略"
                                    primary: true
                                    onClicked: {
                                        var mVal = parseInt(maxPerCallField.text, 10);
                                        var hVal = parseInt(hourlyField.text, 10);
                                        var dVal = parseInt(dailyField.text, 10);
                                        studio.saveMcpSettings(isNaN(mVal) ? 3 : mVal, isNaN(hVal) ? 0 : hVal, isNaN(dVal) ? 0 : dVal, previewCheck.checked);
                                    }
                                }
                            }
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: skillCol.implicitHeight + 40
                        radius: 14
                        color: Theme.surface
                        border.color: Theme.border
                        ColumnLayout {
                            id: skillCol
                            anchors.fill: parent
                            anchors.margins: 20
                            spacing: 12
                            RowLayout {
                                Layout.fillWidth: true
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 3
                                    Heading {
                                        text: "配套主动触发 Skill（whai-image-station）"
                                        font.pixelSize: 16
                                    }
                                    Caption {
                                        text: "AI 遇到需要生图或修图的任务时自动优先调用；调用前明确说明，完成后汇报生成张数、模型与路径。"
                                        wrapMode: Text.WordWrap
                                        Layout.fillWidth: true
                                    }
                                }
                                MButton {
                                    text: "一键安装 / 更新 Skill"
                                    enabled: !s.aiBusy
                                    onClicked: studio.installCompanionSkills()
                                }
                            }
                            Repeater {
                                model: s.skillTargets || []
                                delegate: RowLayout {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    spacing: 8
                                    Rectangle {
                                        width: 7
                                        height: 7
                                        radius: 4
                                        color: modelData.installed ? Theme.accent : Theme.border
                                    }
                                    Caption {
                                        text: modelData.name
                                        color: Theme.ink
                                        Layout.preferredWidth: 220
                                    }
                                    Caption {
                                        text: modelData.path
                                        elide: Text.ElideMiddle
                                        Layout.fillWidth: true
                                    }
                                    Caption {
                                        text: modelData.installed ? "已安装" : "未安装"
                                        color: modelData.installed ? Theme.accent : Theme.muted
                                    }
                                }
                            }
                        }
                    }
                    Item { height: 12 }
                }
            }
        }
    }
}
