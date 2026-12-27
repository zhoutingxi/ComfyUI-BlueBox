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

// 并排合成视频走 BlueBox 自己的路由：带上 layout，切换布局时后端会重建。
function buildCompareUrl(filename, layout) {
  return (
    "/bluebox/compare_video/" + encodeURIComponent(filename) +
    "?layout=" + encodeURIComponent(layout || "left_right")
  );
}

function pickFirst(v) {
  return Array.isArray(v) ? v[0] : v;
}

app.registerExtension({
  name: "BlueBox.ComparisonVideo",

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData?.name !== "BlueBoxComparisonVideo") return;

    chainCallback(nodeType.prototype, "onNodeCreated", function () {
      const element = document.createElement("div");
      element.style.cssText = `
        width: 100%; height: 100%; box-sizing: border-box;
        display: flex; flex-direction: column; overflow: hidden;
        background: #111;
      `;

      // 单个 video 元素：后端已经把 A/B 拼成一张左右/上下并排的画面
      // （宽高比不同的输入在合成时各自等比放入，不会互相拉伸或错位）。
      const stage = document.createElement("div");
      stage.style.cssText = `
        position: relative; flex: 1 1 auto; min-height: 0;
        overflow: hidden; display: flex; flex-direction: row;
        align-items: center; justify-content: center;
        background: #000;
      `;

      const vCmp = document.createElement("video");
      vCmp.style.cssText = `
        width: 100%; height: 100%; object-fit: contain;
        display: block; background: #000;
      `;
      vCmp.muted = true;
      vCmp.playsInline = true;
      vCmp.preload = "auto";
      stage.appendChild(vCmp);

      // 切换 layout：画面由后端合成，只需让 compare_video 地址带上 layout
      // 重新取视频（该路由会按新布局重建；地址没变就不重载）。
      const applyLayout = () => {
        let layout = "left_right";
        try {
          const w = this.widgets?.find((x) => x.name === "layout");
          if (w && typeof w.value === "string") layout = w.value;
        } catch (_) {}
        try {
          const old = this._cmpVideoUrl;
          if (old) {
            const u = new URL(old, window.location.origin);
            if (u.pathname.startsWith("/bluebox/compare_video/") &&
                u.searchParams.get("layout") !== layout) {
              u.searchParams.set("layout", layout);
              this._cmpVideoUrl = u.toString();
              const t = vCmp.currentTime;
              vCmp.src = this._cmpVideoUrl;
              vCmp.load?.();
              try { vCmp.currentTime = t; } catch (_) {}
            }
          }
        } catch (_) {}
      };
      // 首次 & 后续（widget 变化时）
      try {
        const lw = this.widgets?.find((x) => x.name === "layout");
        if (lw && typeof lw.callback !== "function") {
          const orig = lw.callback;
          lw.callback = (...a) => { try { orig?.(...a); } catch (_) {} applyLayout(); };
        }
      } catch (_) {}
      applyLayout();

      // 底部控制条：播放/暂停 + 时间滑块 + 时间文字
      const bar = document.createElement("div");
      bar.style.cssText = `
        flex: 0 0 auto; display: flex; align-items: center; gap: 6px;
        padding: 4px 6px; background: #1c1c1c; color: #ddd;
        font: 12px/1.2 sans-serif; user-select: none;
      `;

      const btnPlay = document.createElement("button");
      btnPlay.textContent = "▶";
      btnPlay.title = "play / pause";
      btnPlay.style.cssText = `
        flex: 0 0 auto; width: 28px; height: 22px; cursor: pointer;
        background: #2c2c2c; color: #fff; border: 1px solid #444;
        border-radius: 3px; font-size: 12px; line-height: 1;
      `;

      const seek = document.createElement("input");
      seek.type = "range";
      seek.min = "0";
      seek.max = "1000";
      seek.value = "0";
      seek.style.cssText = `flex: 1 1 auto; min-width: 60px; cursor: pointer;`;

      const timeLabel = document.createElement("span");
      timeLabel.textContent = "0.00 / 0.00";
      timeLabel.style.cssText = `flex: 0 0 auto; font-variant-numeric: tabular-nums;`;

      bar.appendChild(btnPlay);
      bar.appendChild(seek);
      bar.appendChild(timeLabel);

      element.appendChild(stage);
      element.appendChild(bar);

      const applyPlay = () => {
        btnPlay.textContent = vCmp.paused ? "▶" : "⏸";
      };

      btnPlay.addEventListener("click", () => {
        if (vCmp.paused) {
          vCmp.play().catch(() => {});
        } else {
          vCmp.pause();
        }
        applyPlay();
      });

      // 拖动滑块：seek 合成视频
      const onSeek = () => {
        const dur = vCmp.duration || 0;
        if (dur <= 0) return;
        const t = (parseFloat(seek.value) / 1000) * dur;
        try { vCmp.currentTime = t; } catch (_) {}
        timeLabel.textContent = t.toFixed(2) + " / " + dur.toFixed(2);
      };
      seek.addEventListener("input", onSeek);

      // 播放时刷新滑块/时间
      const tick = () => {
        const dur = vCmp.duration || 0;
        const cur = vCmp.currentTime || 0;
        if (dur > 0 && !seek.hasPointerCapture?.(1)) {
          seek.value = String(Math.round((cur / dur) * 1000));
        }
        timeLabel.textContent = cur.toFixed(2) + " / " + dur.toFixed(2);
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);

      vCmp.addEventListener("play", applyPlay);
      vCmp.addEventListener("pause", applyPlay);

      // 拖拽/滚轮等交给画布
      stage.addEventListener("wheel", (e) => {
        const cvs = this.graph?.canvas ?? app.canvas;
        if (cvs && typeof cvs.processMouseWheel === "function") cvs.processMouseWheel(e);
        e.preventDefault();
      }, { passive: false });

      this.uuid = makeUUID();
      this.cmpVideoWidget = this.addDOMWidget(nodeData.name, "BlueBoxComparisonVideoWidget", element, {
        serialize: false,
        hideOnZoom: false,
      });
      this.cmpVideoWidget.parentEl = element;
      this.cmpVideoElement = element;

      this.setSize([640, 420]);
      this.resizable = true;

      chainCallback(this, "onExecuted", function (message) {
        if (!message) return;
        if (message.error) {
          timeLabel.textContent = "error: " + pickFirst(message.error);
          return;
        }
        const cmpName = pickFirst(message["cmp_video"]);
        const aName = pickFirst(message["a_video"]);
        const bName = pickFirst(message["b_video"]);
        const subfolder = pickFirst(message["subfolder"]) || "BlueBoxComparisonVideo";
        const type = pickFirst(message["type"]) || "temp";
        const urlA = aName ? buildViewUrl(aName, subfolder, type) : "";
        const urlB = bName ? buildViewUrl(bName, subfolder, type) : "";
        // 优先用后端合成好的并排视频（走 compare_video 路由，切换 layout 时
        // 由后端按新布局重建）；旧版后端没有 cmp_video 时退回显示 A。
        const layoutNow = this.widgets?.find((x) => x.name === "layout")?.value || "left_right";
        const shown = cmpName ? buildCompareUrl(cmpName, layoutNow) : urlA;
        if (!shown) return;
        vCmp.src = shown;
        vCmp.load?.();
        this._cmpVideoUrl = shown;
        this._videoA = urlA;
        this._videoB = urlB;
        this.properties.cmpVidA = { url: urlA };
        this.properties.cmpVidB = { url: urlB };
        try { applyLayout(); } catch (_) {}
      });
    });
  },
});
