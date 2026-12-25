import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "../components"

Item {
    id: page
    property var shell
    readonly property var s: studio.state
    property string selectedId: ""
    property var editing: ({})
    property var modelEdits: []
    property var uploadCfg: ({ mode: "none", endpoint: "/files", upload_url: "", file_field: "file", response_url_path: "" })
    property string signature: ""
    property string lastAddedId: ""
    property bool dirty: false
    property bool discoveryOnlyImage: true
    property var discoverySelected: ({})

    function interfaceShortLabel(iface) {
        return ({
                openai_images: "Images",
                openai_chat_image: "对话生图",
                gemini: "Gemini",
                gemini_generate_content: "Gemini 反代",
                bfl: "FLUX",
                minimax: "MiniMax",
                comfyui: "ComfyUI",
                custom: "自定义"
            })[iface] || iface || "";
    }
    function parsedObj(raw) {
        try {
            var val = typeof raw === "string" ? JSON.parse(raw || "{}") : raw;
            return val && typeof val === "object" && !Array.isArray(val) ? val : ({});
        } catch (e) {
            return ({});
        }
    }
    function patchEditing(patch) {
        editing = Object.assign({}, editing, patch);
        dirty = true;
    }
    function syncUploadJson(nextCfg) {
        uploadCfg = Object.assign({}, uploadCfg, nextCfg);
        var clean = { mode: uploadCfg.mode || "none" };
        if (clean.mode === "provider_files") {
            clean.endpoint = (uploadCfg.endpoint || "/files").trim();
            if (uploadCfg.file_field) clean.file_field = uploadCfg.file_field.trim();
            if (uploadCfg.response_url_path) clean.response_url_path = uploadCfg.response_url_path.trim();
        } else if (clean.mode === "custom_http") {
            clean.upload_url = (uploadCfg.upload_url || "").trim();
            if (uploadCfg.file_field) clean.file_field = uploadCfg.file_field.trim();
            if (uploadCfg.response_url_path) clean.response_url_path = uploadCfg.response_url_path.trim();
        }
        patchEditing({ upload_config_json: JSON.stringify(clean) });
    }
    function loadSource(sourceId) {
        var source = s.sources.find(x => x.id === sourceId);
        if (!source)
            source = s.sources[0];
        selectedId = source ? source.id : "";
        editing = source ? JSON.parse(JSON.stringify(source)) : ({});
        var parsedUp = parsedObj(editing.upload_config_json);
        uploadCfg = {
            mode: parsedUp.mode || "none",
            endpoint: parsedUp.endpoint || "/files",
            upload_url: parsedUp.upload_url || "",
            file_field: parsedUp.file_field || "file",
            response_url_path: parsedUp.response_url_path || ""
        };
        modelEdits = s.models.filter(x => x.source_id === selectedId).map(x => {
            var copy = JSON.parse(JSON.stringify(x));
            var caps = parsedObj(copy.capabilities_json);
            copy.reference_transport = caps.reference_transport || (editing.interface_type === "openai_chat_image" ? "data_uri" : editing.interface_type === "gemini" || editing.interface_type === "gemini_generate_content" ? "base64_json" : "multipart");
            return copy;
        });
        keyField.text = "";
        dirty = false;
    }
    Component.onCompleted: {
        signature = JSON.stringify(s.sources) + JSON.stringify(s.models);
        lastAddedId = s.editSourceId || "";
        loadSource(s.editSourceId || "");
    }
    Connections {
        target: studio
        function onStateChanged() {
            var next = JSON.stringify(page.s.sources) + JSON.stringify(page.s.models);
            if (page.s.editSourceId && page.s.editSourceId !== page.lastAddedId) {
                page.lastAddedId = page.s.editSourceId;
                page.loadSource(page.lastAddedId);
            } else if (page.signature !== next) {
                page.signature = next;
                if (!page.dirty)
                    page.loadSource(page.selectedId);
            }
        }
    }

    Menu {
        id: addPresetMenu
        width: 270
        background: Rectangle {
            radius: 12
            color: Theme.surface
            border.color: Theme.border
        }
        MenuItem {
            text: "New-API / One-API · 图像接口"
            onTriggered: studio.addPreset("new_api_images")
        }
        MenuItem {
            text: "New-API / One-API · 对话生图"
            onTriggered: studio.addPreset("new_api_chat")
        }
        MenuItem {
            text: "New-API / One-API · Gemini 反代"
            onTriggered: studio.addPreset("new_api_gemini")
        }
        MenuItem {
            text: "本地 ComfyUI 工作流"
            onTriggered: studio.addPreset("comfyui")
        }
        MenuSeparator {}
        MenuItem {
            text: "OpenAI 官方"
            onTriggered: studio.addPreset("openai")
        }
        MenuItem {
            text: "Google Gemini 官方"
            onTriggered: studio.addPreset("gemini")
        }
        MenuItem {
            text: "Black Forest Labs · FLUX"
            onTriggered: studio.addPreset("bfl")
        }
        MenuItem {
            text: "MiniMax 官方"
            onTriggered: studio.addPreset("minimax")
        }
        MenuItem {
            text: "自定义兼容来源"
            onTriggered: studio.addPreset("compatible")
        }
    }

    Menu {
        id: sourceMoreMenu
        width: 190
        background: Rectangle {
            radius: 12
            color: Theme.surface
            border.color: Theme.border
        }
        MenuItem {
            text: "测试连通性（免费只读）"
            enabled: !s.discoveryBusy
            onTriggered: studio.testSourceConnection(page.editing, keyField.text)
        }
        MenuSeparator {}
        MenuItem {
            text: "复制单行分享码"
            onTriggered: studio.copyNodeShareCode(page.selectedId)
        }
        MenuItem {
            text: "导出为 JSON 文件"
            onTriggered: studio.exportNodeProfileFile(page.selectedId)
        }
        MenuItem {
            text: "查看服务商文档"
            onTriggered: {
                var preset = s.presets.find(x => x.interface_type === page.editing.interface_type);
                if (preset && preset.docs_url)
                    studio.openLink(preset.docs_url);
            }
        }
        MenuSeparator {}
        MenuItem {
            text: "删除此来源…"
            onTriggered: shell.confirm("删除「" + page.editing.name + "」及其模型配置？已生成的作品会保留。", () => studio.deleteSource(page.selectedId))
        }
    }

    Dialog {
        id: importDialog
        title: "导入节点配置"
        modal: true
        anchors.centerIn: parent
        width: 540
        padding: 22
        property string conflictMode: "rename"
        background: Rectangle {
            radius: 14
            color: Theme.surface
            border.color: Theme.border
        }
        contentItem: ColumnLayout {
            spacing: 12
            Caption {
                text: "粘贴 whai://node/v1/... 分享码或 Node Profile JSON，或直接选择 JSON 文件。导入默认不包含明文密钥。"
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
            MTextArea {
                id: importTextArea
                Layout.fillWidth: true
                Layout.preferredHeight: 150
                placeholderText: "whai://node/v1/... 或 { \"schema\": \"whai-node-profile/v1\", ... }"
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Caption {
                    text: "同名冲突"
                }
                MCombo {
                    Layout.preferredWidth: 130
                    model: ["rename", "overwrite", "skip"]
                    currentIndex: 0
                    onActivated: importDialog.conflictMode = currentText
                }
                Item {
                    Layout.fillWidth: true
                }
                MButton {
                    text: "选择 JSON 文件…"
                    onClicked: {
                        importDialog.close();
                        studio.importNodeProfileFile(importDialog.conflictMode);
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: 4
                Item {
                    Layout.fillWidth: true
                }
                MButton {
                    text: "取消"
                    quiet: true
                    onClicked: importDialog.close()
                }
                MButton {
                    text: "导入节点"
                    primary: true
                    enabled: importTextArea.text.trim().length > 0
                    onClicked: {
                        studio.importNodeProfileText(importTextArea.text, importDialog.conflictMode);
                        importTextArea.text = "";
                        importDialog.close();
                    }
                }
            }
        }
    }

    Dialog {
        id: discoverDialog
        title: "自动发现模型与能力推测"
        modal: true
        anchors.centerIn: parent
        width: 660
        height: 520
        padding: 22
        background: Rectangle {
            radius: 14
            color: Theme.surface
            border.color: Theme.border
        }
        readonly property var visibleItems: (s.discoveredModels || []).filter(x => !page.discoveryOnlyImage || x.is_image_candidate)
        contentItem: ColumnLayout {
            spacing: 12
            RowLayout {
                Layout.fillWidth: true
                Caption {
                    text: s.discoveryBusy ? "正在查询节点模型列表（不会发送付费生图请求）…" : ("共发现 " + (s.discoveredModels || []).length + " 个模型，当前显示 " + discoverDialog.visibleItems.length + " 个")
                    Layout.fillWidth: true
                }
                CheckBox {
                    text: "仅看候选图像模型"
                    checked: page.discoveryOnlyImage
                    palette.windowText: Theme.ink
                    onToggled: page.discoveryOnlyImage = checked
                }
            }
            ListView {
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 6
                model: discoverDialog.visibleItems
                delegate: Rectangle {
                    required property var modelData
                    width: ListView.view.width
                    height: 62
                    radius: 10
                    color: Theme.canvas
                    border.color: Theme.border
                    RowLayout {
                        anchors.fill: parent
                        anchors.margins: 10
                        spacing: 10
                        CheckBox {
                            checked: !!page.discoverySelected[modelData.model_id]
                            enabled: !modelData.already_configured
                            palette.windowText: Theme.ink
                            onToggled: {
                                var next = Object.assign({}, page.discoverySelected);
                                next[modelData.model_id] = checked;
                                page.discoverySelected = next;
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 2
                            Text {
                                text: modelData.model_id + (modelData.already_configured ? "（已配置）" : "")
                                color: Theme.ink
                                font.family: Theme.font
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                                Layout.fillWidth: true
                            }
                            Caption {
                                text: "参考图:" + (modelData.capabilities.reference ? "支持(" + modelData.capabilities.reference_transport + ")" : "否") + (modelData.suggested_interface_type !== page.editing.interface_type ? (" · 建议协议:" + modelData.suggested_interface_type) : "") + " · " + modelData.inferred_reason
                                elide: Text.ElideRight
                                Layout.fillWidth: true
                            }
                        }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                MButton {
                    text: "全选当前候选"
                    quiet: true
                    onClicked: {
                        var next = Object.assign({}, page.discoverySelected);
                        for (var i = 0; i < discoverDialog.visibleItems.length; i++) {
                            var item = discoverDialog.visibleItems[i];
                            if (!item.already_configured)
                                next[item.model_id] = true;
                        }
                        page.discoverySelected = next;
                    }
                }
                Item {
                    Layout.fillWidth: true
                }
                MButton {
                    text: "关闭"
                    quiet: true
                    onClicked: discoverDialog.close()
                }
                MButton {
                    text: "加入模型列表"
                    primary: true
                    onClicked: {
                        var added = page.modelEdits.slice();
                        for (var i = 0; i < (s.discoveredModels || []).length; i++) {
                            var item = s.discoveredModels[i];
                            if (page.discoverySelected[item.model_id] && !added.some(x => x.model_id === item.model_id)) {
                                var sameProtocol = item.suggested_interface_type === page.editing.interface_type;
                                var defaultTransport = page.editing.interface_type === "openai_chat_image" ? "data_uri" : (page.editing.interface_type === "gemini" || page.editing.interface_type === "gemini_generate_content") ? "base64_json" : "multipart";
                                var chosenTransport = sameProtocol ? (item.capabilities.reference_transport || defaultTransport) : defaultTransport;
                                var minimalCaps = {
                                    reference: !!item.capabilities.reference,
                                    reference_transport: chosenTransport
                                };
                                added.push({
                                    display_name: item.display_name,
                                    model_id: item.model_id,
                                    default_size: sameProtocol ? item.default_size : "",
                                    default_quality: sameProtocol ? item.default_quality : "",
                                    default_n: 1,
                                    is_active: 1,
                                    reference_image_enabled: !!item.capabilities.reference,
                                    reference_transport: chosenTransport,
                                    capabilities_json: JSON.stringify(minimalCaps)
                                });
                            }
                        }
                        page.modelEdits = added;
                        page.dirty = true;
                        page.discoverySelected = ({});
                        discoverDialog.close();
                    }
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 20
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            ColumnLayout {
                spacing: 6
                Heading {
                    text: "来源与模型"
                    font.pixelSize: 27
                }
                Caption {
                    text: "统一管理官方接口、中转站与本地 ComfyUI，桌面端 / CLI / MCP 共享。"
                }
            }
            Item {
                Layout.fillWidth: true
            }
            MButton {
                text: "导入"
                enabled: !s.busy
                onClicked: importDialog.open()
            }
            MButton {
                id: addSourceBtn
                text: "添加来源"
                iconName: "create"
                primary: true
                enabled: !s.busy
                onClicked: addPresetMenu.popup(addSourceBtn, 0, addSourceBtn.height + 6)
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 20

            ListView {
                Layout.preferredWidth: 224
                Layout.fillHeight: true
                clip: true
                spacing: 8
                model: s.sources
                delegate: Rectangle {
                    required property var modelData
                    width: ListView.view.width
                    height: 76
                    radius: 12
                    color: page.selectedId === modelData.id ? Theme.accentWash : Theme.surface
                    border.color: page.selectedId === modelData.id ? Theme.accent : Theme.border
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 13
                        spacing: 6
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            Text {
                                text: modelData.name
                                color: Theme.ink
                                font.family: Theme.font
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                Layout.fillWidth: true
                                elide: Text.ElideRight
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            Rectangle {
                                width: 6
                                height: 6
                                radius: 3
                                color: !modelData.is_active ? Theme.muted
                                       : (modelData.health_status === "auth_failed" || modelData.health_status === "endpoint_error") ? Theme.danger
                                       : (modelData.has_key || modelData.auth_preset === "none") ? Theme.accent
                                       : Theme.border
                            }
                            Caption {
                                text: !modelData.is_active ? "已停用"
                                      : modelData.health_status === "auth_failed" ? "密钥异常"
                                      : modelData.health_status === "endpoint_error" ? "地址异常"
                                      : modelData.health_status === "healthy" ? "已验证可用"
                                      : (modelData.auth_preset === "none" ? "本地免密钥" : modelData.has_key ? "已就绪" : "待填密钥")
                                color: !modelData.is_active ? Theme.muted
                                       : (modelData.health_status === "auth_failed" || modelData.health_status === "endpoint_error") ? Theme.danger
                                       : (modelData.has_key || modelData.auth_preset === "none") ? Theme.accent
                                       : Theme.muted
                            }
                            Item {
                                Layout.fillWidth: true
                            }
                            Caption {
                                text: page.interfaceShortLabel(modelData.interface_type)
                                font.pixelSize: 10
                            }
                        }
                    }
                    TapHandler {
                        onTapped: page.loadSource(modelData.id)
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.fillHeight: true
                radius: 14
                color: Theme.surface
                border.color: Theme.border
                EmptyState {
                    anchors.fill: parent
                    visible: !page.selectedId
                    title: "添加你的第一个来源"
                    detail: "点右上角「添加来源」选择官方、New-API 中转或本地 ComfyUI，或直接导入节点配置。"
                    iconName: "sources"
                }

                ColumnLayout {
                    visible: !!page.selectedId
                    anchors.fill: parent
                    spacing: 0

                    // Sticky card header
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.margins: 20
                        Layout.bottomMargin: 14
                        spacing: 10
                        Heading {
                            text: page.editing.name || "来源设置"
                            font.pixelSize: 18
                            elide: Text.ElideRight
                            Layout.fillWidth: true
                        }
                        Rectangle {
                            visible: !!page.editing.health_status
                            radius: 6
                            color: (page.editing.health_status === "auth_failed" || page.editing.health_status === "endpoint_error")
                                   ? Theme.subtle
                                   : page.editing.health_status === "healthy" ? Theme.accentWash : Theme.subtle
                            border.color: (page.editing.health_status === "auth_failed" || page.editing.health_status === "endpoint_error")
                                          ? Theme.danger : "transparent"
                            implicitWidth: healthTag.implicitWidth + 14
                            implicitHeight: 24
                            Caption {
                                id: healthTag
                                anchors.centerIn: parent
                                text: page.editing.health_status === "healthy" ? "已验证可用"
                                      : page.editing.health_status === "auth_failed" ? "密钥异常"
                                      : page.editing.health_status === "endpoint_error" ? "地址异常"
                                      : "待验证"
                                color: (page.editing.health_status === "auth_failed" || page.editing.health_status === "endpoint_error")
                                       ? Theme.danger
                                       : page.editing.health_status === "healthy" ? Theme.accent : Theme.muted
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                            }
                        }
                        Rectangle {
                            visible: page.dirty
                            radius: 6
                            color: Theme.accentWash
                            implicitWidth: dirtyTag.implicitWidth + 14
                            implicitHeight: 24
                            Caption {
                                id: dirtyTag
                                anchors.centerIn: parent
                                text: "未保存"
                                color: Theme.accent
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                            }
                        }
                        MButton {
                            text: s.discoveryBusy ? "测试中…" : "测试连通性"
                            implicitHeight: 34
                            enabled: !s.discoveryBusy && !!page.selectedId
                            onClicked: studio.testSourceConnection(page.editing, keyField.text)
                        }
                        MButton {
                            id: moreBtn
                            text: "更多"
                            iconName: "chevron"
                            implicitHeight: 34
                            onClicked: sourceMoreMenu.popup(moreBtn, moreBtn.width - sourceMoreMenu.width, moreBtn.height + 6)
                        }
                    }
                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: Theme.border
                    }

                    // Scrollable form body
                    ScrollView {
                        id: sourceEditor
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        contentWidth: availableWidth
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        ColumnLayout {
                            id: sourceBody
                            width: Math.max(200, sourceEditor.availableWidth - 44)
                            x: 22
                            spacing: 14
                            Item { height: 6 }

                            Rectangle {
                                visible: !!page.editing.last_error && (page.editing.health_status === "auth_failed" || page.editing.health_status === "endpoint_error")
                                Layout.fillWidth: true
                                implicitHeight: errBannerRow.implicitHeight + 16
                                radius: 10
                                color: Theme.subtle
                                border.color: Theme.danger
                                RowLayout {
                                    id: errBannerRow
                                    anchors.fill: parent
                                    anchors.margins: 8
                                    spacing: 8
                                    Caption {
                                        text: "最近检测异常：" + (page.editing.last_error || "")
                                        color: Theme.danger
                                        wrapMode: Text.WordWrap
                                        Layout.fillWidth: true
                                    }
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                Layout.maximumWidth: sourceBody.width
                                spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    Layout.preferredWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                    spacing: 6
                                    Caption { text: "来源名称" }
                                    MField {
                                        Layout.fillWidth: true
                                        Layout.minimumWidth: 0
                                        Layout.maximumWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                        text: page.editing.name || ""
                                        placeholderText: "例如：我的 New-API 中转站"
                                        onTextEdited: page.patchEditing({ name: text })
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    Layout.preferredWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                    spacing: 6
                                    Caption { text: "协议类型" }
                                    MCombo {
                                        Layout.fillWidth: true
                                        Layout.minimumWidth: 0
                                        Layout.maximumWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                        model: s.interfaces
                                        textRole: "name"
                                        currentIndex: s.interfaces.findIndex(x => x.id === page.editing.interface_type)
                                        onActivated: {
                                            var iface = s.interfaces[currentIndex].id;
                                            var presetAuth = (iface === "gemini" || iface === "gemini_generate_content") ? "gemini" : iface === "bfl" ? "bfl" : iface === "comfyui" ? "none" : "openai";
                                            page.patchEditing({ interface_type: iface, auth_preset: presetAuth });
                                        }
                                    }
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                Layout.maximumWidth: sourceBody.width
                                spacing: 12
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    Layout.preferredWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                    spacing: 6
                                    Caption { text: "API 地址" }
                                    MField {
                                        Layout.fillWidth: true
                                        Layout.minimumWidth: 0
                                        Layout.maximumWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                        text: page.editing.api_base_url || ""
                                        placeholderText: page.editing.interface_type === "comfyui" ? "http://127.0.0.1:8188" : "https://api.example.com/v1"
                                        onTextEdited: page.patchEditing({ api_base_url: text })
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    Layout.preferredWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                    spacing: 6
                                    Caption { text: "API Key" }
                                    MField {
                                        id: keyField
                                        objectName: "sourceKey"
                                        Layout.fillWidth: true
                                        Layout.minimumWidth: 0
                                        Layout.maximumWidth: Math.max(100, (sourceBody.width - 12) / 2)
                                        echoMode: TextInput.Password
                                        placeholderText: page.editing.auth_preset === "none" ? "本地免密钥" : page.editing.has_key ? "已保存 · 留空保留原密钥" : "填入密钥"
                                    }
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 18
                                CheckBox {
                                    text: "启用此来源"
                                    checked: !!page.editing.is_active
                                    palette.windowText: Theme.ink
                                    onToggled: page.patchEditing({ is_active: checked ? 1 : 0 })
                                }
                                CheckBox {
                                    text: "允许 AI (MCP) 调用"
                                    checked: page.editing.allow_agent_call !== 0
                                    palette.windowText: Theme.ink
                                    onToggled: page.patchEditing({ allow_agent_call: checked ? 1 : 0 })
                                }
                            }

                            Rectangle {
                                Layout.fillWidth: true
                                height: 1
                                color: Theme.border
                                Layout.topMargin: 4
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                Layout.maximumWidth: sourceBody.width
                                spacing: 8
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    spacing: 2
                                    Heading {
                                        text: "模型列表 (" + page.modelEdits.length + ")"
                                        font.pixelSize: 15
                                    }
                                    Caption {
                                        text: "按需开启参考图与传输方式，或自动发现中转模型。"
                                        elide: Text.ElideRight
                                        Layout.fillWidth: true
                                    }
                                }
                                MButton {
                                    text: s.discoveryBusy ? "发现中…" : "自动发现模型"
                                    implicitHeight: 34
                                    enabled: !s.discoveryBusy && !!page.selectedId
                                    onClicked: {
                                        page.discoverySelected = ({});
                                        discoverDialog.open();
                                        studio.discoverSourceModels(page.editing, keyField.text);
                                    }
                                }
                                MButton {
                                    text: "添加模型"
                                    iconName: "create"
                                    implicitHeight: 34
                                    quiet: true
                                    onClicked: {
                                        page.modelEdits = page.modelEdits.concat([
                                            {
                                                display_name: "",
                                                model_id: "",
                                                is_active: 1,
                                                reference_image_enabled: page.editing.interface_type === "openai_chat_image" || page.editing.interface_type === "comfyui",
                                                reference_transport: page.editing.interface_type === "openai_chat_image" ? "data_uri" : "multipart",
                                                capabilities_json: "{}"
                                            }
                                        ]);
                                        page.dirty = true;
                                    }
                                }
                            }

                            Repeater {
                                model: page.modelEdits
                                delegate: Rectangle {
                                    required property var modelData
                                    required property int index
                                    Layout.fillWidth: true
                                    implicitHeight: modelRowCol.implicitHeight + 20
                                    radius: 10
                                    color: Theme.canvas
                                    border.color: Theme.border
                                    ColumnLayout {
                                        id: modelRowCol
                                        anchors.fill: parent
                                        anchors.margins: 10
                                        spacing: 8
                                        RowLayout {
                                            Layout.fillWidth: true
                                            spacing: 8
                                            MField {
                                                Layout.fillWidth: true
                                                Layout.minimumWidth: 0
                                                Layout.preferredWidth: 1
                                                text: modelData.display_name || ""
                                                placeholderText: "显示名称"
                                                onTextEdited: {
                                                    page.modelEdits[index].display_name = text;
                                                    page.dirty = true;
                                                }
                                            }
                                            MField {
                                                Layout.fillWidth: true
                                                Layout.minimumWidth: 0
                                                Layout.preferredWidth: 1
                                                text: modelData.model_id || ""
                                                placeholderText: "模型 ID（需与服务商一致）"
                                                onTextEdited: {
                                                    page.modelEdits[index].model_id = text;
                                                    page.dirty = true;
                                                }
                                            }
                                            CheckBox {
                                                checked: !!modelData.is_active
                                                palette.windowText: Theme.ink
                                                Accessible.name: "启用这个模型"
                                                onToggled: {
                                                    page.modelEdits[index].is_active = checked ? 1 : 0;
                                                    page.dirty = true;
                                                }
                                            }
                                            MButton {
                                                text: "移除"
                                                quiet: true
                                                implicitHeight: 34
                                                onClicked: {
                                                    var list = page.modelEdits.slice();
                                                    list.splice(index, 1);
                                                    page.modelEdits = list;
                                                    page.dirty = true;
                                                }
                                            }
                                        }
                                        RowLayout {
                                            Layout.fillWidth: true
                                            spacing: 10
                                            CheckBox {
                                                id: refCheck
                                                text: "支持参考图 / 图生图"
                                                checked: !!modelData.reference_image_enabled
                                                palette.windowText: Theme.ink
                                                onToggled: {
                                                    page.modelEdits[index].reference_image_enabled = checked;
                                                    page.dirty = true;
                                                }
                                            }
                                            Caption {
                                                visible: refCheck.checked
                                                text: "传图方式"
                                            }
                                            MCombo {
                                                visible: refCheck.checked
                                                Layout.preferredWidth: 132
                                                implicitHeight: 34
                                                model: ["multipart", "data_uri", "base64_json", "url_only"]
                                                currentIndex: Math.max(0, model.indexOf(modelData.reference_transport || "multipart"))
                                                onActivated: {
                                                    page.modelEdits[index].reference_transport = currentText;
                                                    page.dirty = true;
                                                }
                                            }
                                            Item { Layout.fillWidth: true }
                                        }
                                    }
                                }
                            }

                            MButton {
                                id: advanced
                                text: checked ? "收起连接与上传设置" : "连接、上传与高级扩展"
                                iconName: "settings"
                                quiet: true
                                checkable: true
                            }

                            Rectangle {
                                visible: advanced.checked
                                Layout.fillWidth: true
                                implicitHeight: advCol.implicitHeight + 28
                                radius: 10
                                color: Theme.canvas
                                border.color: Theme.border
                                ColumnLayout {
                                    id: advCol
                                    anchors.fill: parent
                                    anchors.margins: 14
                                    spacing: 12
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 12
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 5
                                            Caption { text: "认证方式" }
                                            MCombo {
                                                Layout.fillWidth: true
                                                model: ["openai", "gemini", "bfl", "none"]
                                                currentIndex: Math.max(0, model.indexOf(page.editing.auth_preset || "openai"))
                                                onActivated: page.patchEditing({ auth_preset: currentText })
                                            }
                                        }
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 5
                                            Caption { text: "响应格式（兼容来源）" }
                                            MCombo {
                                                Layout.fillWidth: true
                                                model: ["auto", "openai", "minimax"]
                                                currentIndex: Math.max(0, model.indexOf(page.editing.response_format || "auto"))
                                                onActivated: page.patchEditing({ response_format: currentText })
                                            }
                                        }
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 12
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 5
                                            Caption { text: "代理地址" }
                                            MField {
                                                Layout.fillWidth: true
                                                text: page.editing.proxy || ""
                                                placeholderText: "可选，例如 http://127.0.0.1:7890"
                                                onTextEdited: page.patchEditing({ proxy: text })
                                            }
                                        }
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 5
                                            Caption { text: "参考图上传服务（url_only 模型）" }
                                            MCombo {
                                                Layout.fillWidth: true
                                                model: ["none", "provider_files", "custom_http"]
                                                currentIndex: Math.max(0, model.indexOf(page.uploadCfg.mode || "none"))
                                                onActivated: page.syncUploadJson({ mode: currentText })
                                            }
                                        }
                                    }
                                    RowLayout {
                                        visible: page.uploadCfg.mode === "provider_files" || page.uploadCfg.mode === "custom_http"
                                        Layout.fillWidth: true
                                        spacing: 12
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 5
                                            Caption { text: page.uploadCfg.mode === "provider_files" ? "文件接口路径" : "上传完整 URL" }
                                            MField {
                                                Layout.fillWidth: true
                                                text: page.uploadCfg.mode === "provider_files" ? (page.uploadCfg.endpoint || "/files") : (page.uploadCfg.upload_url || "")
                                                placeholderText: page.uploadCfg.mode === "provider_files" ? "/files" : "https://upload.example.com/image"
                                                onTextEdited: page.uploadCfg.mode === "provider_files" ? page.syncUploadJson({ endpoint: text }) : page.syncUploadJson({ upload_url: text })
                                            }
                                        }
                                        ColumnLayout {
                                            Layout.preferredWidth: 110
                                            spacing: 5
                                            Caption { text: "表单字段" }
                                            MField {
                                                Layout.fillWidth: true
                                                text: page.uploadCfg.file_field || "file"
                                                onTextEdited: page.syncUploadJson({ file_field: text })
                                            }
                                        }
                                        ColumnLayout {
                                            Layout.preferredWidth: 140
                                            spacing: 5
                                            Caption { text: "响应 URL 路径" }
                                            MField {
                                                Layout.fillWidth: true
                                                text: page.uploadCfg.response_url_path || ""
                                                placeholderText: "如 data.url"
                                                onTextEdited: page.syncUploadJson({ response_url_path: text })
                                            }
                                        }
                                    }
                                    Caption { text: "自定义请求头（JSON 对象）" }
                                    MField {
                                        Layout.fillWidth: true
                                        text: page.editing.custom_headers || "{}"
                                        placeholderText: "{}"
                                        onTextEdited: page.patchEditing({ custom_headers: text })
                                    }
                                    Caption { text: "节点扩展配置 JSON（如 ComfyUI 自定义 workflow_json / steps / cfg / denoise）" }
                                    MField {
                                        Layout.fillWidth: true
                                        text: page.editing.extra_config_json || "{}"
                                        placeholderText: "{}"
                                        onTextEdited: page.patchEditing({ extra_config_json: text })
                                    }
                                }
                            }
                            Item { height: 12 }
                        }
                    }

                    // Sticky footer bar
                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: Theme.border
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.margins: 16
                        Layout.leftMargin: 22
                        Layout.rightMargin: 22
                        Caption {
                            text: "保存配置仅做格式校验，不会发送付费生图请求。"
                            Layout.fillWidth: true
                        }
                        MButton {
                            text: s.busy ? "正在保存…" : "保存配置"
                            primary: true
                            enabled: !s.busy
                            onClicked: {
                                page.dirty = false;
                                studio.saveSource(page.editing, page.modelEdits, keyField.text);
                            }
                        }
                    }
                }
            }
        }
    }
}
