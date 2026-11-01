import { app } from "../../scripts/app.js";

function setupFallbackWidget(node) {
    if (!node.widgets) node.widgets = [];
    if (node.widgets.find((w) => w.name === "preview_text")) return;

    let widget = null;
    try {
        const ComfyWidgets = window.comfyAPI?.widgets?.ComfyWidgets;
        if (ComfyWidgets && ComfyWidgets["STRING"]) {
            widget = ComfyWidgets["STRING"](
                node,
                "preview_text",
                ["STRING", { multiline: true }],
                app
            ).widget;
        }
    } catch (e) {
        // ignore
    }

    if (!widget && node.addWidget) {
        widget = node.addWidget("text", "preview_text", "", () => {}, { multiline: true });
    }

    if (widget) {
        if (widget.inputEl) {
            widget.inputEl.readOnly = true;
            widget.inputEl.style.opacity = "0.75";
        }
        widget.serialize = false;
    }
}

function updateFallbackWidget(node, message) {
    let text = message?.text;
    if (Array.isArray(text)) {
        text = text.filter((x) => x != null).join("\n\n");
    } else if (text != null) {
        text = String(text);
    } else {
        text = "";
    }

    const widget = node.widgets?.find((w) => w.name === "preview_text");
    if (widget) {
        widget.value = text;
        if (widget.inputEl) {
            widget.inputEl.value = text;
        }
        node.setDirtyCanvas?.(true, true);
    }
}

app.registerExtension({
    name: "ABC.StringCache",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "StringCache") return;

        const origOnNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = origOnNodeCreated ? origOnNodeCreated.apply(this, arguments) : undefined;
            const textPreview = window.comfyAPI?.textPreviewWidgets;
            if (textPreview?.addTextPreviewWidgets) {
                textPreview.addTextPreviewWidgets(this);
            } else {
                setupFallbackWidget(this);
            }
            return r;
        };

        const origOnExecuted = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (message) {
            const r = origOnExecuted ? origOnExecuted.apply(this, arguments) : undefined;
            const textPreview = window.comfyAPI?.textPreviewWidgets;
            if (textPreview?.updateTextPreviewWidgets) {
                textPreview.updateTextPreviewWidgets(this, message);
            } else {
                updateFallbackWidget(this, message);
            }
            return r;
        };
    },
    onNodeOutputsUpdated(outputs) {
        if (!outputs) return;
        const textPreview = window.comfyAPI?.textPreviewWidgets;
        const graph = app.graph || window.comfyAPI?.app?.app?.graph;
        for (const [nodeId, output] of Object.entries(outputs)) {
            const node =
                graph?.getNodeById?.(nodeId) ||
                (app.rootGraph && app.rootGraph.getNodeById?.(nodeId));
            if (node?.type === "StringCache") {
                if (textPreview?.updateTextPreviewWidgets) {
                    textPreview.updateTextPreviewWidgets(node, output);
                } else {
                    updateFallbackWidget(node, output);
                }
            }
        }
    },
});
