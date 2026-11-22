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

function extFromMime(mime, fallback) {
  if (mime === "image/webp") return "webp";
  if (mime === "image/png") return "png";
  return fallback || "png";
}

app.registerExtension({
  name: "BlueBox.ComparisonImage",

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData?.name !== "BlueBoxComparisonImage") return;

    chainCallback(nodeType.prototype, "onNodeCreated", function () {      
      const element = document.createElement("div");
      element.style.cssText = `
        width: 100%; height: 100%; box-sizing: border-box;
        display: flex; flex-direction: column; overflow: hidden;
      `;

      
      const stage = document.createElement("div");
      stage.style.cssText = `
        position: relative; flex: 1 1 auto; min-height: 0;
        overflow: hidden; user-select: none;
        background: #111;
      `;
      element.appendChild(stage);
      
      const infoBar = document.createElement("div");
      infoBar.style.cssText = `
        flex: 0 0 auto; padding: 2px 6px; text-align: center;
        white-space: nowrap; overflow: hidden; user-select: none;
        background: transparent; border: none;
        color: inherit; font-family: inherit; font-size: inherit;
        line-height: 1.2; display: none;
      `;
      element.appendChild(infoBar);
      
      const layerA = document.createElement("div");
      layerA.style.cssText = `position: absolute; inset: 0; overflow: hidden;`;
     
      const layerB = document.createElement("div");
      layerB.style.cssText = `position: absolute; top: 0; bottom: 0; left: 0; width: 50%; overflow: hidden;`;
      
      const layerBInner = document.createElement("div");
      layerBInner.style.cssText = `position: absolute; top: 0; left: 0; height: 100%; overflow: hidden;`;
      layerB.appendChild(layerBInner);

      const imgStyle = `
        position: absolute; inset: 0; width: 100%; height: 100%;
        pointer-events: none; display: block;
        object-fit: contain; object-position: center;
      `;

      const imgA = document.createElement("img");
      imgA.style.cssText = imgStyle;
      imgA.draggable = false;
      imgA.decoding = "async";

      const imgB = document.createElement("img");
      imgB.style.cssText = imgStyle;
      imgB.draggable = false;
      imgB.decoding = "async";

      layerA.appendChild(imgB);
      layerBInner.appendChild(imgA);
      
      const divider = document.createElement("div");
      divider.style.cssText = `
        position: absolute; top: 0; bottom: 0; left: 50%;
        width: 0;
        background: transparent;
        box-shadow: 0 0 0 0.5px rgba(255,255,255,.85);
        cursor: ew-resize;
        z-index: 3; touch-action: none;
        pointer-events: none;
      `;
      
      const mkLabel = (text, side) => {
        const el = document.createElement("div");
        el.textContent = text;
        el.style.cssText = `
          position: absolute; top: 6px; ${side}: 8px; z-index: 4;
          padding: 1px 6px; border-radius: 3px;
          font: 11px/1.4 sans-serif; color: #fff;
          background: rgba(0,0,0,.5); pointer-events: none;
          max-width: 45%; overflow: hidden; text-overflow: ellipsis;
          white-space: nowrap;
        `;
        return el;
      };
      const labelAEl = mkLabel("A", "left");
      const labelBEl = mkLabel("B", "right");

      stage.append(layerA, layerB, divider, labelAEl, labelBEl);
   
      let dragging = false;
      let ratio = 0.5;

      const toStageLocalX = (clientX) => {
        const r = stage.getBoundingClientRect();
        const s = r.width / (stage.offsetWidth || 1);
        return (clientX - r.left) / (s || 1);
      };

      const applyRatio = () => {
        const sw = stage.clientWidth;
        if (sw <= 0) return;
        const x = Math.round(ratio * sw);
        layerB.style.width = `${x}px`;
        layerBInner.style.width = `${sw}px`;
        divider.style.left = `${x}px`;

        const zoom = app?.canvas?.ds?.scale || 1;
        const spread = 0.5 / Math.max(zoom, 0.01);
        divider.style.boxShadow = `0 0 0 ${spread}px rgba(255,255,255,.85)`;
      };

      const setRatioFromClientX = (clientX) => {
        const sw = stage.clientWidth;
        if (sw <= 0) return;
        const localX = toStageLocalX(clientX);
        ratio = Math.min(1, Math.max(0, localX / sw));
        applyRatio();
      };

      const resync = () => applyRatio();

      const onPointerDown = (e) => {
        if (e.button !== 0 && e.pointerType === "mouse") return;
        dragging = true;
        stage.setPointerCapture?.(e.pointerId);
        setRatioFromClientX(e.clientX);
        e.preventDefault();
        e.stopPropagation();
      };
      const onPointerMove = (e) => {
        if (!dragging) return;
        setRatioFromClientX(e.clientX);
        e.preventDefault();
      };
      const onPointerUp = (e) => {
        if (!dragging) return;
        dragging = false;
        try { stage.releasePointerCapture?.(e.pointerId); } catch (_) {}
      };

      stage.addEventListener("pointerdown", onPointerDown, { passive: false });
      stage.addEventListener("pointermove", onPointerMove, { passive: false });
      stage.addEventListener("pointerup", onPointerUp);
      stage.addEventListener("pointercancel", onPointerUp);

      const ro = new ResizeObserver(() => resync());
      ro.observe(stage);
      
      const ds = app?.canvas?.ds;
      let prevOnChanged = null;
      if (ds) {
        prevOnChanged = ds.onChanged;
        ds.onChanged = function (...args) {
          resync();
          if (prevOnChanged) prevOnChanged.apply(this, args);
        };
      }
   
      stage.addEventListener("wheel", (e) => {
        const cvs = this.graph?.canvas ?? app.canvas;
        if (cvs && typeof cvs.processMouseWheel === "function") {
          cvs.processMouseWheel(e);
        }
        e.preventDefault();
      }, { passive: false });
     
      stage.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        e.stopPropagation();
        const cvs = this.graph?.canvas ?? app.canvas;
        if (!cvs) return;

        if (typeof cvs.processContextMenu === "function") {
          cvs.processContextMenu(this, e);
          return;
        }
        if (typeof cvs.getNodeMenuOptions === "function" &&
            typeof LGraphCanvas !== "undefined" &&
            LGraphCanvas.ContextMenu) {
          const options = cvs.getNodeMenuOptions(this);
          new LGraphCanvas.ContextMenu(cvs, e, cvs.canvas.constructor, options);
        }
      });
      
      let middleDragging = false;
      stage.addEventListener("pointerdown", (e) => {
        if (e.button !== 1) return;
        middleDragging = true;
        e.preventDefault();
        e.stopPropagation();

        const cvs = this.graph?.canvas ?? app.canvas;
        if (!cvs) return;

        if (typeof cvs.processMouseDown === "function") {
          cvs.processMouseDown(e);
        } else if (typeof cvs.onMouseDown === "function") {
          cvs.onMouseDown(e);
        }

        const onMove = (ev) => {
          if (!middleDragging) return;
          ev.preventDefault();
          if (typeof cvs.processMouseMove === "function") {
            cvs.processMouseMove(ev);
          } else if (typeof cvs.onMouseMove === "function") {
            cvs.onMouseMove(ev);
          }
        };
        const onUp = (ev) => {
          if (!middleDragging) return;
          middleDragging = false;
          if (typeof cvs.processMouseUp === "function") {
            cvs.processMouseUp(ev);
          } else if (typeof cvs.onMouseUp === "function") {
            cvs.onMouseUp(ev);
          }
          window.removeEventListener("pointermove", onMove, true);
          window.removeEventListener("pointerup", onUp, true);
        };
        window.addEventListener("pointermove", onMove, true);
        window.addEventListener("pointerup", onUp, true);
      }, { passive: false });
      
      this.uuid = makeUUID();
      this.cmpWidget = this.addDOMWidget(nodeData.name, "BlueBoxComparisonWidget", element, {
        serialize: false,
        hideOnZoom: false,
      });
      this.cmpWidget.parentEl = element;

      this.cmpElement = element;
      this.cmpStage = stage;
      this.cmpLayerA = layerA;
      this.cmpLayerB = layerB;
      this.cmpImgA = imgA;
      this.cmpImgB = imgB;
      this.cmpInfoBar = infoBar;
      this.cmpLabelA = labelAEl;
      this.cmpLabelB = labelBEl;
      this.cmpResync = resync;
      this.cmpResizeObserver = ro;

      this.setSize([520, 400]);
      this.resizable = true;

      chainCallback(this, "onRemoved", function () {
        try { ro.disconnect(); } catch (_) {}
        if (ds && prevOnChanged) {
          if (ds.onChanged !== prevOnChanged) ds.onChanged = prevOnChanged;
        }
      });
      
      chainCallback(this, "onExecuted", function (message) {
        if (!message) return;

        const subfolder = pickFirst(message["subfolder"]) || "BlueBoxComparisonImage";
        const type = pickFirst(message["type"]) || "temp";

        const aPrevFname = pickFirst(message["a_preview_filename"]);
        const aPrevSize = pickFirst(message["a_preview_size"]) ?? null;
        const aOrigSize = pickFirst(message["a_orig_size"]) ?? aPrevSize;
        const aOrigUrl = pickFirst(message["a_orig_url"]) || null;

        const bPrevFname = pickFirst(message["b_preview_filename"]);
        const bPrevSize = pickFirst(message["b_preview_size"]) ?? null;
        const bOrigSize = pickFirst(message["b_orig_size"]) ?? bPrevSize;
        const bOrigUrl = pickFirst(message["b_orig_url"]) || null;

        if (!aPrevFname || !bPrevFname) return;

        const aPrevUrl = buildViewUrl(aPrevFname, subfolder, type);
        const bPrevUrl = buildViewUrl(bPrevFname, subfolder, type);
       
        this._srcA = { origUrl: aOrigUrl, previewUrl: aPrevUrl };
        this._srcB = { origUrl: bOrigUrl, previewUrl: bPrevUrl };
     
        this.properties.cmpA = {
          previewUrl: aPrevUrl,
          origUrl: aOrigUrl,
          previewSize: aPrevSize,
          origSize: aOrigSize,
        };
        this.properties.cmpB = {
          previewUrl: bPrevUrl,
          origUrl: bOrigUrl,
          previewSize: bPrevSize,
          origSize: bOrigSize,
        };

        imgA.onload = () => resync();
        imgB.onload = () => resync();
        imgA.src = aPrevUrl;
        imgB.src = bPrevUrl;

        const fmtSize = (s) =>
          Array.isArray(s) && s.length === 2 ? `${s[0]}×${s[1]}` : "?";

        const same =
          aOrigSize && bOrigSize &&
          aOrigSize[0] === bOrigSize[0] && aOrigSize[1] === bOrigSize[1];

        let text = same
          ? `${fmtSize(aOrigSize)}`
          : `A: ${fmtSize(aOrigSize)}  |  B: ${fmtSize(bOrigSize)}`;
        text += "  ·  右键 Open/Save 生成原图";

        infoBar.textContent = text;
        infoBar.style.display = "block";

        applyRatio();
      });
    }); // onNodeCreated
  },
  
  getNodeMenuItems(node) {
    const items = [];
    if (node?.comfyClass !== 'BlueBoxComparisonImage') return items;

    const mkGroup = (label, slot, data, fallbackData) => {
      const src = data || fallbackData;
      if (!src) return [];
      const url = src.origUrl || src.previewUrl;
      if (!url) return [];

      const title = `${label} (image_${slot})`;

      return [
        {
          content: `Open ${title}`,
          callback: () => { window.open(url, "_blank"); }
        },
        {
          content: `Save ${title}`,
          callback: async () => {
            try {
              const resp = await fetch(url);
              const blob = await resp.blob();
              const ext = extFromMime(blob.type, "png");
              const blobUrl = URL.createObjectURL(blob);
              const a = document.createElement("a");
              a.href = blobUrl;
              a.download = `bluebox_compare_${slot}.${ext}`;
              document.body.appendChild(a);
              a.click();
              document.body.removeChild(a);
              setTimeout(() => URL.revokeObjectURL(blobUrl), 10000);
            } catch (e) {
              console.error("[BlueBox] Save failed", e);
            }
          }
        },
        {
          content: `Copy ${title}`,
          callback: async () => {
            try {
              const blob = await (await fetch(url)).blob();
              await navigator.clipboard.write([new ClipboardItem({ [blob.type]: blob })]);
            } catch (e) {
              console.error("[BlueBox] Copy failed", e);
            }
          }
        },
      ];
    };

    items.push(...mkGroup("A", "a", node?._srcA, node?.properties?.cmpA));
    if (items.length) items.push(null);
    items.push(...mkGroup("B", "b", node?._srcB, node?.properties?.cmpB));

    return items;
  },
});

