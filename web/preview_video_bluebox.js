import { app } from "../../scripts/app.js";
import { makeUUID, chainCallback } from "./bluebox_utils.js";

function buildViewUrl(filename, subfolder, type) {
  return (
    "/view?filename=" +
    encodeURIComponent(filename) +
    "&subfolder=" +
    encodeURIComponent(subfolder || "") +
    "&type=" +
    encodeURIComponent(type || "temp")
  );
}

function pickFirst(v) {
  return Array.isArray(v) ? v[0] : v;
}

app.registerExtension({
  name: "BlueBox.PreviewVideoBluebox",

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData?.name !== "PreviewVideoBluebox") return;

    chainCallback(nodeType.prototype, "onNodeCreated", function () {
      const element = document.createElement("div");
      element.style.cssText = `
        width: 100%; height: 100%; box-sizing: border-box;
        display: flex; flex-direction: column; overflow: hidden;
        background: #111;
      `;

      const stage = document.createElement("div");
      stage.style.cssText = `
        position: relative; flex: 1 1 auto; min-height: 0;
        display: flex; align-items: center; justify-content: center;
        background: #000; overflow: hidden;
      `;

      const video = document.createElement("video");
      video.style.cssText = `
        width: 100%; height: 100%; object-fit: contain; display: block;
        background: #000;
      `;
      video.controls = true;
      video.playsInline = true;
      video.preload = "auto";
      stage.appendChild(video);

      // 状态行 + 保存按钮
      const bar = document.createElement("div");
      bar.style.cssText = `
        flex: 0 0 auto; display: flex; align-items: center; gap: 6px;
        padding: 4px 6px; background: #1c1c1c; color: #ddd;
        font: 12px/1.2 sans-serif; user-select: none;
      `;

      const info = document.createElement("span");
      info.style.cssText = `flex: 1 1 auto; overflow: hidden; text-overflow: ellipsis;
        white-space: nowrap; font-variant-numeric: tabular-nums;`;
      info.textContent = "—";

      const saveBtn = document.createElement("button");
      saveBtn.textContent = "Save to output";
      saveBtn.style.cssText = `
        flex: 0 0 auto; height: 22px; padding: 0 8px; cursor: pointer;
        background: #2c6e2c; color: #fff; border: 1px solid #3a8a3a;
        border-radius: 3px; font-size: 12px; line-height: 1;
      `;
      saveBtn.disabled = true;
      saveBtn.style.opacity = "0.5";

      bar.appendChild(info);
      bar.appendChild(saveBtn);
      element.appendChild(stage);
      element.appendChild(bar);

      const state = { filename: null, prefix: "video/ComfyUI" };

      const doSave = async () => {
        if (!state.filename) return;
        saveBtn.disabled = true;
        saveBtn.textContent = "Saving…";
        try {
          const r = await fetch("/bluebox/preview_save", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ filename: state.filename, filename_prefix: state.prefix }),
          });
          const j = await r.json();
          if (j && j.ok) {
            info.textContent = "saved → " + j.path;
            saveBtn.textContent = "Saved ✓";
            saveBtn.style.background = "#2c6e2c";
          } else {
            info.textContent = "save failed: " + (j && j.error ? j.error : "?");
            saveBtn.textContent = "Save to output";
            saveBtn.disabled = false;
          }
        } catch (e) {
          info.textContent = "save error: " + e;
          saveBtn.textContent = "Save to output";
          saveBtn.disabled = false;
        }
      };
      saveBtn.addEventListener("click", doSave);

      // 让画布的滚动/右键等正常
      stage.addEventListener("wheel", (e) => {
        const cvs = this.graph?.canvas ?? app.canvas;
        if (cvs && typeof cvs.processMouseWheel === "function") cvs.processMouseWheel(e);
        e.preventDefault();
      }, { passive: false });

      this.uuid = makeUUID();
      this.previewAudioWidget = this.addDOMWidget(nodeData.name, "BlueBoxPreviewAudioWidget", element, {
        serialize: false,
        hideOnZoom: false,
      });
      this.previewAudioWidget.parentEl = element;
      this.previewAudioElement = element;

      this.setSize([520, 360]);
      this.resizable = true;

      chainCallback(this, "onExecuted", function (message) {
        if (!message) return;
        if (message.error) {
          info.textContent = "error: " + pickFirst(message.error);
          saveBtn.disabled = true;
          saveBtn.style.opacity = "0.5";
          return;
        }
        const fname = pickFirst(message["video"]);
        const sub = pickFirst(message["subfolder"]) || "BlueBoxPreviewAudio";
        const type = pickFirst(message["type"]) || "temp";
        const prefix = pickFirst(message["filename_prefix"]) || "video/ComfyUI";
        const nFrames = pickFirst(message["n_frames"]);
        const sizeKb = pickFirst(message["size_kb"]);
        if (!fname) return;
        const url = buildViewUrl(fname, sub, type);
        state.filename = fname;
        state.prefix = prefix;
        video.src = url;
        video.load?.();
        info.textContent = `${nFrames ?? "?"} frames · ${sizeKb ?? "?"} KB · temp`;
        saveBtn.disabled = false;
        saveBtn.style.opacity = "1";
        saveBtn.style.background = "#2c6e2c";
        saveBtn.textContent = "Save to output";
      });
    });
  },
});
