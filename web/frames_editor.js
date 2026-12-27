import { app } from "../../scripts/app.js";

// ---------------------------------------------------------------------------
// Frames Editor（装在 LoadVideo 节点的右键菜单里）
//
// 注意：Load Video (BlueBox) 节点自带“标记目标框”按钮，不再需要右键菜单；
// 这里保留原生 LoadVideo 的入口只为兼容，BlueBox 节点不注册该菜单项。
// ---------------------------------------------------------------------------
const FE_MENU_LABEL = "🟦 在 Frames Editor 中标记目标";
// 和 bluebox.js 一样：WEB_DIRECTORY 的线上路径是 /extensions/<包名>/
const EXT_BASE = "/extensions/ComfyUI-BlueBox";
const DB_NAME = "MaskEditorDB";
const STORE = "images";

function dbOpen() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = (e) => {
      const db = e.target.result;
      if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE, { keyPath: "id" });
    };
    req.onsuccess = (e) => resolve(e.target.result);
    req.onerror = (e) => reject(e.target.error);
  });
}
async function dbGet(id) {
  const db = await dbOpen();
  return new Promise((resolve, reject) => {
    const req = db.transaction(STORE, "readonly").objectStore(STORE).get(id);
    req.onsuccess = () => resolve(req.result?.data || null);
    req.onerror = (e) => reject(e.target.error);
  });
}
async function dbPut(id, data) {
  const db = await dbOpen();
  return new Promise((resolve, reject) => {
    const req = db.transaction(STORE, "readwrite").objectStore(STORE).put({ id, data, timestamp: Date.now() });
    req.onsuccess = () => resolve();
    req.onerror = (e) => reject(e.target.error);
  });
}

let _feWin = null;
let _fePoll = null;
let _feTarget = null;
let _feSession = null;

function feOpen(node) {
  const fileWidget = node.widgets?.find((w) => w.name === "file");
  const fname = typeof fileWidget?.value === "string" ? fileWidget.value : "";
  if (!fname) {
    alert("请先在 Load Video 节点里选择视频文件");
    return;
  }
  // 视频 URL（input 目录）
  const videoUrl =
    "/view?filename=" + encodeURIComponent(fname) + "&subfolder=&type=input";

  // ★ 先同步开占位窗口（避免弹窗拦截）
  let win = null;
  try {
    win = window.open("about:blank", "bluebox-frames-editor",
      "width=1400,height=900,menubar=no,toolbar=no,location=no,status=no");
  } catch (e) { win = null; }
  if (win && win.document) {
    try {
      win.document.write(
        '<!doctype html><html><head><meta charset="utf-8"><title>Frames Editor</title></head>' +
        '<body style="margin:0;height:100vh;display:flex;align-items:center;justify-content:center;' +
        'background:#1b1b1f;color:#b9bec7;font:14px sans-serif;">正在打开 Frames Editor…</body></html>'
      );
      win.document.close();
    } catch (e) {}
  }

  const editorUrl =
    `${EXT_BASE}/frames-editor.html?imageId=${encodeURIComponent("fe_" + node.id)}` +
    `&nodeId=${encodeURIComponent(String(node.id))}` +
    `&videoUrl=${encodeURIComponent(videoUrl)}`;

  if (win && !win.closed) {
    try { win.location.href = editorUrl; win.focus(); } catch (e) { win = null; }
  }
  if (!win || win.closed) {
    win = window.open(editorUrl, "bluebox-frames-editor");
  }
  if (!win) {
    alert("弹窗被拦截，请允许本站弹窗");
    return;
  }
  _feWin = win;
  _feTarget = node;
  _feSession = null;
  feStartPolling(node);
}

function feStartPolling(node) {
  if (_fePoll) clearInterval(_fePoll);
  let tries = 0;
  _fePoll = setInterval(async () => {
    tries++;
    if (tries > 3600) { clearInterval(_fePoll); _fePoll = null; return; }
    try {
      const raw = await dbGet("frames_editor_result");
      if (!raw) return;
      let payload;
      try { payload = JSON.parse(raw); } catch (e) { return; }
      if (payload.editorSessionId === _feSession) return;
      _feSession = payload.editorSessionId || "";
      dbPut("frames_editor_result", null).catch(() => {});
      // 结果存到节点属性里（供后续节点/人工用）
      try {
        node.properties = node.properties || {};
        node.properties.frames_editor = payload;
        node.setDirtyCanvas?.(true, true);
      } catch (e) {}
      // 也可以直接弹个提示
      console.log("[BlueBox] Frames Editor result:", payload);
      try {
        if (payload.boxes && payload.boxes.length) {
          clearInterval(_fePoll);
          _fePoll = null;
          alert("Frames Editor：收到 " + payload.boxes.length + " 个框（已存入节点属性 frames_editor）");
        }
      } catch (e) {}
    } catch (e) {}
  }, 500);
}

app.registerExtension({
  name: "BlueBox.FramesEditor",
  getNodeMenuItems(node) {
    try {
      if (!node) return [];
      // comfyClass 在新旧前端的位置不一样（新版在实例上，旧版在 constructor 上）
      const raw = node.comfyClass
        || (node.constructor && node.constructor.comfyClass)
        || node.type
        || "";
      // Load Video (BlueBox) 自带“标记目标框”按钮，不再挂右键菜单；
      // 原生 LoadVideo 仍保留旧入口（兼容老工作流）。
      if (String(raw) !== "LoadVideo") return [];
      return [{
        content: FE_MENU_LABEL,
        callback: () => feOpen(node),
      }];
    } catch (e) {
      return [];
    }
  },
});
