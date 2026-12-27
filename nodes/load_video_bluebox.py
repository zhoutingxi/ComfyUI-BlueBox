import os
import json

import folder_paths

from comfy_api.latest import io as _io
from comfy_api.latest._input_impl import video_types as _video_types


# ---------------------------------------------------------------------------
# BlueBoxLoadVideo
# ---------------------------------------------------------------------------
# 和原生 LoadVideo 一样从 input 目录读文件，输出 VIDEO；额外把源文件和
# 节点上 Frames Editor 标记的框以 bboxes（BOUNDING_BOX）输出，直接接到
# H3 Face Fix Person Detect (SAM3 prompt) 的 manual 输入端。
#
# 框来自前端写在 LoadVideo(BlueBox) 节点 properties.frames_editor.boxes 里
# 的归一化数据（{frame, x, y, w, h}，0..1）。Python 这边通过 hidden
# extra_pnginfo 拿到整份 workflow JSON，再按 node id 取出来，换算成源视频
# 像素坐标的 per-frame bbox dict 列表（和 RTDETR / SAM3 的 BOUNDING_BOX
# 结构一致：每帧一个 list[dict]，dict 含 x/y/width/height/label/score）。
# ---------------------------------------------------------------------------


def _video_files():
    input_dir = folder_paths.get_input_directory()
    try:
        files = [f for f in os.listdir(input_dir) if os.path.isfile(os.path.join(input_dir, f))]
    except Exception:
        return []
    try:
        return sorted(folder_paths.filter_files_content_types(files, ["video"]))
    except Exception:
        return sorted(files)


def _node_props_from_extra(extra_pnginfo, node_id):
    """从 extra_pnginfo 里挖出本节点的 properties（兼容 dict / list 两种格式）。"""
    if not extra_pnginfo or node_id is None:
        return {}
    try:
        nid = int(node_id)
    except Exception:
        try:
            nid = str(node_id)
        except Exception:
            return {}
    candidates = []
    if isinstance(extra_pnginfo, dict):
        wf = extra_pnginfo.get("workflow")
        if wf is not None:
            candidates.append(wf)
        for v in extra_pnginfo.values():
            candidates.append(v)
    else:
        candidates.append(extra_pnginfo)
    for wf in candidates:
        try:
            nodes = wf.get("nodes") if isinstance(wf, dict) else None
            if isinstance(nodes, dict):  # 少数版本用 dict 存节点
                nodes = list(nodes.values())
            if not nodes:
                continue
            for n in nodes:
                if not isinstance(n, dict):
                    continue
                if n.get("id") == nid or str(n.get("id")) == str(nid):
                    props = n.get("properties") or {}
                    if isinstance(props, dict):
                        fe = props.get("frames_editor")
                        if isinstance(fe, dict) and fe.get("boxes"):
                            return props
        except Exception:
            continue
    return {}


def _boxes_from_props(props, n_frames, width, height):
    """归一化 boxes -> per-frame list of {"x","y","width","height","label","score"}。"""
    per_frame = [[] for _ in range(int(n_frames))]
    try:
        fe = (props or {}).get("frames_editor") or {}
        boxes = fe.get("boxes") if isinstance(fe, dict) else None
    except Exception:
        boxes = None
    if not isinstance(boxes, list):
        return per_frame
    w = float(width or 0)
    h = float(height or 0)
    if w <= 0 or h <= 0:
        return per_frame
    for b in boxes:
        if not isinstance(b, dict):
            continue
        try:
            fi = int(b.get("frame", b.get("frameIndex", 0)))
            x = float(b.get("x", 0.0))
            y = float(b.get("y", 0.0))
            bw = float(b.get("w", b.get("width", 0.0)))
            bh = float(b.get("h", b.get("height", 0.0)))
        except Exception:
            continue
        if fi < 0 or fi >= len(per_frame):
            continue
        # 归一化 -> 像素，且夹在画面内
        px = min(max(x, 0.0), 1.0) * w
        py = min(max(y, 0.0), 1.0) * h
        pw = min(max(bw, 0.0), 1.0 - min(max(x, 0.0), 1.0)) * w
        ph = min(max(bh, 0.0), 1.0 - min(max(y, 0.0), 1.0)) * h
        if pw <= 0 or ph <= 0:
            continue
        per_frame[fi].append({
            "x": float(px), "y": float(py),
            "width": float(pw), "height": float(ph),
            "label": "manual", "score": 1.0,
        })
    return per_frame


class BlueBoxLoadVideo:
    """Load a video from the input folder, preview it in-node, and emit the
    Frames Editor boxes as BOUNDING_BOX for H3 Face Fix Person Detect."""

    CATEGORY = "BlueBox/tools"
    FUNCTION = "load"
    RETURN_TYPES = ("VIDEO", "BOUNDING_BOX")
    RETURN_NAMES = ("video", "bboxes")
    OUTPUT_NODE = True
    DESCRIPTION = (
        "Load Video (BlueBox): previews the selected video in the node "
        "(H.264 + faststart, whole clip plays without stalls), with a "
        "'标记目标框' button to draw per-frame boxes, and a bboxes output "
        "that wires straight into H3 Face Fix Person Detect (SAM3 prompt)."
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "file": (_video_files(), {"tooltip": "Video from the input folder."}),
            },
            "hidden": {
                "unique_id": "UNIQUE_ID",
                "extra_pnginfo": "EXTRA_PNGINFO",
            },
        }

    @classmethod
    def VALIDATE_INPUTS(cls, file, **kwargs):
        if not folder_paths.exists_annotated_filepath(file):
            return "Invalid video file: {}".format(file)
        return True

    @classmethod
    def IS_CHANGED(cls, file, **kwargs):
        try:
            return os.path.getmtime(folder_paths.get_annotated_filepath(file))
        except Exception:
            return float("nan")

    def load(self, file, unique_id=None, extra_pnginfo=None):
        import folder_paths as _fp

        video_path = _fp.get_annotated_filepath(file)
        source = _video_types.VideoFromFile(video_path)

        width, height = 0, 0
        n_frames = 0
        fps = 24.0
        try:
            width, height = source.get_dimensions()
        except Exception:
            pass
        try:
            comp = source.get_components()
            if comp.images is not None:
                n_frames = int(comp.images.shape[0])
                height = int(comp.images.shape[1])
                width = int(comp.images.shape[2])
            if comp.frame_rate:
                fps = float(comp.frame_rate)
        except Exception:
            pass

        # 前端在 onExecuted 里需要文件名/子目录/帧数/尺寸来建 /view 地址和
        # 帧时间表；子目录从 file 的相对路径拆出来（原生 LoadVideo 同样处理）。
        name = file.replace("\\", "/")
        subfolder, _, filename = name.rpartition("/")
        display_name = filename or name

        props = _node_props_from_extra(extra_pnginfo, unique_id)
        bboxes = _boxes_from_props(props, n_frames, width, height)
        print(f"[BlueBox] LoadVideo: {display_name} {width}x{height} {n_frames}f "
              f"{fps:.3g}fps boxes={sum(len(x) for x in bboxes)}", flush=True)

        return {
            "ui": {
                "video": [display_name],
                "subfolder": [subfolder],
                "type": ["input"],
                "n_frames": [int(n_frames)],
                "fps": [float(fps)],
                "width": [int(width)],
                "height": [int(height)],
            },
            "result": (source, bboxes),
        }


NODE_CLASS_MAPPINGS = {
    "BlueBoxLoadVideo": BlueBoxLoadVideo,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BlueBoxLoadVideo": "Load Video (BlueBox)",
}
