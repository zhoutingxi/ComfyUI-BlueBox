import { app } from "../../scripts/app.js";
import { makeUUID, chainCallback } from "./bluebox_utils.js";

function buildViewUrl(filename, subfolder, type) {
  return (
    "/view?filename=" +
    encodeURIComponent(filename) +
    "&subfolder=" +
    encodeURIComponent(subfolder || "") +
    "&type=" +
    encodeURIComponent(type || "input")
  );
}

function pickFirst(v) {
  return Array.isArray(v) ? v[0] : v;
}

// 帧号 ↔ 时间换算用视频的真实帧率（编辑器里写死 24 会在大部分视频上错位）。
// 用均匀时间表驱动（duration / nFrames），平均帧率本身和帧号对不上时也不会错位。
function frameTimesFromMetadata(duration, nFrames) {
  const n = Math.max(1, Math.floor(nFrames));
  const dur = Number.isFinite(duration) && duration > 0 ? duration : 0;
  if (n <= 1) return [0];
  const step = dur > 0 ? dur / n : 1 / 24;
  const times = [];
  for (let i = 0; i < n; i++) times.push((i + 0.5) * step);
  return times;
}

function frameIndexFromTime(t, times) {
  let lo = 0;
  let hi = times.length - 1;
  if (hi < 0) return 0;
  if (t <= times[0]) return 0;
  if (t >= times[hi]) return hi;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid] <= t) lo = mid;
    else hi = mid;
  }
  return times[hi] - t < t - times[lo] ? hi : lo;
}

const FRAME_EPS = 0.02;

app.registerExtension({
  name: "BlueBox.VideoLoadBluebox",

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData?.name !== "BlueBoxLoadVideo") return;

    chainCallback(nodeType.prototype, "onNodeCreated", function () {
      const element = document.createElement("div");
      element.style.cssText = `
        width: 100%; height: 100%; box-sizing: border-box;
        display: flex; flex-direction: column; overflow: hidden;
        background: #111;
      `;

      // ---- 播放区：一个 video，controls 全屏显示；播放时自动停在下一帧边界 ----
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

      // ---- 帧号显示 ----
      const info = document.createElement("div");
      info.style.cssText = `
        position: absolute; top: 4px; left: 6px; z-index: 3;
        padding: 1px 6px; border-radius: 3px;
        font: 11px/1.4 sans-serif; color: #fff;
        background: rgba(0,0,0,.55); pointer-events: none;
        font-variant-numeric: tabular-nums;
      `;
      info.textContent = "frame - / -";
      stage.appendChild(info);

      // ---- 状态/按钮行 ----
      const bar = document.createElement("div");
      bar.style.cssText = `
        flex: 0 0 auto; display: flex; align-items: center; gap: 6px;
        padding: 4px 6px; background: #1c1c1c; color: #ddd;
        font: 12px/1.2 sans-serif; user-select: none;
      `;

      const status = document.createElement("span");
      status.style.cssText = `flex: 1 1 auto; overflow: hidden; text-overflow: ellipsis;
        white-space: nowrap; font-variant-numeric: tabular-nums;`;
      status.textContent = "—";

      const btnMark = document.createElement("button");
      btnMark.textContent = "标记目标框";
      btnMark.title = "逐帧手绘目标框，结果输出到节点的 bboxes 端口";
      btnMark.style.cssText = `
        flex: 0 0 auto; height: 22px; padding: 0 8px; cursor: pointer;
        background: #8a5a12; color: #fff; border: 1px solid #a06a16;
        border-radius: 3px; font-size: 12px; line-height: 1;
      `;

      const btnClear = document.createElement("button");
      btnClear.textContent = "清除框";
      btnClear.title = "清除本节点已标记的所有框";
      btnClear.style.cssText = `
        flex: 0 0 auto; height: 22px; padding: 0 8px; cursor: pointer;
        background: #2c2c2c; color: #fff; border: 1px solid #444;
        border-radius: 3px; font-size: 12px; line-height: 1;
      `;

      bar.appendChild(status);
      bar.appendChild(btnMark);
      bar.appendChild(btnClear);
      element.appendChild(stage);
      element.appendChild(bar);

      const state = {
        filename: "",
        subfolder: "",
        type: "input",
        nFrames: 0,
        width: 0,
        height: 0,
        times: [],
        boxes: [], // [{frame, x, y, w, h}] — 归一化 0..1
        editorOpen: false,
      };

      // ---- 播放时在帧边界吸附：把 currentTime 拉回最近的帧中心，
      //      保证解码器永远不会吐出“下一帧/混合帧”，两边看到的帧号一致 ----
      let lastSnap = 0;
      const snapToFrame = () => {
        const n = state.nFrames;
        if (n <= 0 || !state.times.length) return;
        const t = video.currentTime || 0;
        const idx = frameIndexFromTime(t, state.times);
        const target = state.times[idx];
        if (Math.abs(t - target) > FRAME_EPS) {
          const now = performance.now();
          if (now - lastSnap > 60) {
            lastSnap = now;
            try { video.currentTime = target; } catch (_) {}
          }
        }
        info.textContent = "frame " + idx + " / " + (n - 1);
      };
      video.addEventListener("timeupdate", snapToFrame);
      video.addEventListener("seeked", snapToFrame);
      video.addEventListener("pause", snapToFrame);

      // 拖拽/滚轮等交给画布（视频控件自己要吃 pointer，不拦）
      stage.addEventListener("wheel", (e) => {
        const cvs = this.graph?.canvas ?? app.canvas;
        if (cvs && typeof cvs.processMouseWheel === "function") cvs.processMouseWheel(e);
        e.preventDefault();
      }, { passive: false });

      // ---- Frames Editor 弹窗 + IndexedDB 轮询 ----
      const DB = {
        db: null,
        init() {
          return new Promise((resolve, reject) => {
            if (this.db) return resolve(this.db);
            const req = indexedDB.open("MaskEditorDB", 1);
            req.onupgradeneeded = (e) => {
              const db = e.target.result;
              if (!db.objectStoreNames.contains("images")) {
                db.createObjectStore("images", { keyPath: "id" });
              }
            };
            req.onsuccess = (e) => { this.db = e.target.result; resolve(this.db); };
            req.onerror = (e) => reject(e.target.error);
          });
        },
        get(id) {
          return this.init().then((db) => new Promise((resolve, reject) => {
            const r = db.transaction("images", "readonly").objectStore("images").get(id);
            r.onsuccess = () => resolve(r.result?.data || null);
            r.onerror = (e) => reject(e.target.error);
          }));
        },
        delete(id) {
          return this.init().then((db) => new Promise((resolve, reject) => {
            const r = db.transaction("images", "readwrite").objectStore("images").delete(id);
            r.onsuccess = () => resolve();
            r.onerror = (e) => reject(e.target.error);
          }));
        },
      };

      const EXT_BASE = "/extensions/ComfyUI-BlueBox";
      const RESULT_KEY = "frames_editor_result";
      const boxSummary = () => {
        const frames = new Set(state.boxes.map((b) => b.frame));
        return state.boxes.length
          ? `${state.boxes.length} 个框 · ${frames.size} 帧`
          : "未标记";
      };
      const refreshBoxStatus = () => {
        const base = state.nFrames > 0
          ? `${state.nFrames} 帧 · ${state.width}×${state.height}`
          : "—";
        status.textContent = `${base} · ${boxSummary()}`;
      };

      // 把编辑器传回来的框清洗后存进节点属性（供 Python 端口读取）
      const applyBoxes = (node, boxes) => {
        const clean = [];
        for (const b of boxes || []) {
          const frame = Math.max(0, Math.floor(Number(b.frameIndex)));
          const x = Math.min(1, Math.max(0, Number(b.x)));
          const y = Math.min(1, Math.max(0, Number(b.y)));
          const w = Math.min(1 - x, Math.max(0, Number(b.w)));
          const h = Math.min(1 - y, Math.max(0, Number(b.h)));
          if (Number.isFinite(frame) && w > 0 && h > 0) clean.push({ frame, x, y, w, h });
        }
        state.boxes = clean;
        try {
          node.properties = node.properties || {};
          if (clean.length) node.properties.frames_editor = { boxes: clean };
          else delete node.properties.frames_editor;
          node.setDirtyCanvas?.(true, true);
        } catch (_) {}
        refreshBoxStatus();
      };

      let poll = null;
      let session = null;
      const stopPoll = () => {
        if (poll) { clearInterval(poll); poll = null; }
        state.editorOpen = false;
        btnMark.disabled = false;
        btnMark.textContent = "标记目标框";
      };

      const openEditor = () => {
        if (state.editorOpen) return;
        if (!state.filename) {
          status.textContent = "请先选择视频文件";
          return;
        }
        const videoUrl = buildViewUrl(state.filename, state.subfolder, state.type);
        // 真实帧率：优先用后端返回的 fps；没有就用 duration/nFrames 推算
        let fpsEff = 0;
        if (state.nFrames > 0 && video.duration > 0) fpsEff = state.nFrames / video.duration;
        // 把已画的框带上，编辑器里能接着改
        const boxesParam = JSON.stringify(
          state.boxes.map((b) => ({ frameIndex: b.frame, x: b.x, y: b.y, w: b.w, h: b.h }))
        );
        const editorUrl =
          `${EXT_BASE}/frames-editor.html?imageId=${encodeURIComponent("fe_" + this.id)}` +
          `&nodeId=${encodeURIComponent(String(this.id))}` +
          `&videoUrl=${encodeURIComponent(videoUrl)}` +
          `&nFrames=${encodeURIComponent(String(state.nFrames || 0))}` +
          `&fps=${encodeURIComponent(String(fpsEff || ""))}` +
          `&boxes=${encodeURIComponent(boxesParam)}`;

        let win = null;
        try {
          win = window.open("about:blank", "bluebox-frames-editor",
            "width=1400,height=900,menubar=no,toolbar=no,location=no,status=no");
        } catch (_) { win = null; }
        if (!win) {
          alert("弹窗被拦截，请允许本站弹窗");
          return;
        }
        try { win.location.href = editorUrl; win.focus(); } catch (_) {
          win = null;
        }
        if (!win) return;

        state.editorOpen = true;
        btnMark.disabled = true;
        btnMark.textContent = "编辑器已打开…";
        session = null;

        if (poll) clearInterval(poll);
        poll = setInterval(async () => {
          if (win.closed) { stopPoll(); return; }
          try {
            const raw = await DB.get(RESULT_KEY);
            if (!raw) return;
            let payload;
            try { payload = JSON.parse(raw); } catch (_) { return; }
            if (payload.editorSessionId === session) return;
            session = payload.editorSessionId || "";
            DB.delete(RESULT_KEY).catch(() => {});
            applyBoxes(this, payload.boxes || []);
            stopPoll();
          } catch (_) {}
        }, 500);
      };

      btnMark.addEventListener("click", openEditor);
      btnClear.addEventListener("click", () => {
        applyBoxes(this, []);
      });

      // ---- 把 DOM widget 挂到节点 ----
      this.uuid = makeUUID();
      this.videoLoadWidget = this.addDOMWidget(nodeData.name, "BlueBoxVideoLoadWidget", element, {
        serialize: false,
        hideOnZoom: false,
      });
      this.videoLoadWidget.parentEl = element;
      this.videoLoadElement = element;
      this._videoLoadState = state;

      this.setSize([520, 420]);
      this.resizable = true;

      chainCallback(this, "onSerialize", function (o) {
        try {
          o.properties = o.properties || {};
          if (state.boxes.length) o.properties.frames_editor = { boxes: state.boxes };
          else delete o.properties.frames_editor;
        } catch (_) {}
      });
      chainCallback(this, "onConfigure", function () {
        try {
          const saved = this.properties?.frames_editor?.boxes;
          if (saved && saved.length) applyBoxes(this, saved);
          refreshBoxStatus();
        } catch (_) {}
      });

      // 节点从画布上删掉时关掉轮询、恢复按钮
      const origOnRemoved = this.onRemoved;
      this.onRemoved = function () {
        try { stopPoll(); } catch (_) {}
        if (origOnRemoved) return origOnRemoved.apply(this, arguments);
      };

      chainCallback(this, "onExecuted", function (message) {
        if (!message) return;
        if (message.error) {
          status.textContent = "error: " + pickFirst(message.error);
          refreshBoxStatus();
          return;
        }
        const fname = pickFirst(message["video"]);
        const sub = pickFirst(message["subfolder"]) || "";
        const type = pickFirst(message["type"]) || "input";
        const nFrames = Number(pickFirst(message["n_frames"]) || 0);
        const width = Number(pickFirst(message["width"]) || 0);
        const height = Number(pickFirst(message["height"]) || 0);
        if (!fname) return;
        state.filename = fname;
        state.subfolder = sub;
        state.type = type;
        state.nFrames = nFrames;
        state.width = width;
        state.height = height;
        state.times = [];
        video.src = buildViewUrl(fname, sub, type);
        video.load?.();
        refreshBoxStatus();
        // 视频可播放时立刻显示首帧（即使没点运行，也能看到当前文件）
        video.addEventListener("loadeddata", function onFirstReady() {
          video.removeEventListener("loadeddata", onFirstReady);
          if (!state.times.length) {
            state.times = frameTimesFromMetadata(video.duration, nFrames);
          }
          refreshBoxStatus();
          snapToFrame();
        }, { once: true });
      });

      // 节点刚创建（还没执行）时，如果 file widget 有值，也预加载预览：
      // 让用户不用先点一次“运行”才能看到视频和打开标记框。
      const preloadFromWidget = () => {
        const w = this.widgets?.find((x) => x.name === "file");
        if (!w || !w.value) return;
        state.filename = String(w.value);
        state.subfolder = "";
        state.type = "input";
        video.src = buildViewUrl(state.filename, state.subfolder, state.type);
        video.load?.();
        status.textContent = "已预加载视频，点击运行获取帧数";
      };
      preloadFromWidget();
      // 用户换了文件就自动更新预览
      const fileW = this.widgets?.find((x) => x.name === "file");
      if (fileW && typeof fileW.callback !== "function") {
        const orig = fileW.callback;
        fileW.callback = (...a) => {
          try { orig?.(...a); } catch (_) {}
          preloadFromWidget();
        };
      }
    });
  },
});
