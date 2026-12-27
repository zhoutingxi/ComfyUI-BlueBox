import os
import time
import uuid
import numpy as np
import torch
import folder_paths


def get_comparison_video_dir():
    sub_dir = os.path.join(folder_paths.get_temp_directory(), "BlueBoxComparisonVideo")
    os.makedirs(sub_dir, exist_ok=True)
    return sub_dir


def _to_rgb_uint8(frames):
    """[B,H,W,C] tensor -> [B,H,W,3] uint8."""
    arr = frames.detach().cpu().numpy() if hasattr(frames, "detach") else np.asarray(frames)
    if arr.ndim == 4 and arr.shape[-1] >= 3:
        arr = arr[..., :3]
    if arr.dtype == np.uint8:
        pass
    elif arr.dtype in (np.float16, np.float32, np.float64):
        arr = np.clip(arr, 0.0, 1.0) * 255.0
        arr = arr.astype(np.uint8)
    else:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    return np.ascontiguousarray(arr)


def _encode_video(frames_u8, path, fps, crf=23):
    """Write [B,H,W,3] uint8 frames to an mp4 (H.264) via PyAV."""
    import av
    from fractions import Fraction

    B, H, W, _ = frames_u8.shape
    container = av.open(path, mode="w")
    try:
        # PyAV 19 的 add_stream 要求 rate 是 Fraction（传 float 会抛
        # AttributeError: 'float' object has no attribute 'numerator'）
        stream = container.add_stream("libx264", rate=Fraction(round(float(fps) * 100), 100).limit_denominator(1000))
        stream.width = W
        stream.height = H
        stream.pix_fmt = "yuv420p"
        try:
            stream.options = {"crf": str(int(crf)), "preset": "veryfast"}
        except Exception:
            pass
        for i in range(B):
            frame = av.VideoFrame.from_ndarray(frames_u8[i], format="rgb24")
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    finally:
        container.close()


def _load_source_frames(path):
    """Read an mp4 into an [n,H,W,3] float tensor (0..1), None on failure."""
    try:
        import av
    except Exception:
        return None
    try:
        frames = []
        with av.open(path) as container:
            stream = container.streams.video[0]
            for frame in container.decode(stream):
                arr = frame.to_ndarray(format="rgb24")
                frames.append(torch.from_numpy(arr).float() / 255.0)
        if not frames:
            return None
        return torch.stack(frames, dim=0).permute(0, 3, 1, 2)
    except Exception:
        return None


def _serve_compare_video(request):
    """Route: rebuild the A/B side-by-side mp4 for a given layout, then serve it."""
    from aiohttp import web

    sub_dir = get_comparison_video_dir()
    name = os.path.basename(request.match_info.get("name", ""))
    layout = request.query.get("layout", "left_right")
    if layout not in ("left_right", "top_bottom"):
        layout = "left_right"
    stem = name[:-4] if name.endswith(".mp4") else name
    # stem looks like bb_cmpvid_cmp_<stamp>
    stamp = stem[len("bb_cmpvid_cmp_"):] if stem.startswith("bb_cmpvid_cmp_") else stem
    fname_a = os.path.join(sub_dir, "bb_cmpvid_a_{}.mp4".format(stamp))
    fname_b = os.path.join(sub_dir, "bb_cmpvid_b_{}.mp4".format(stamp))
    fname_out = os.path.join(sub_dir, "bb_cmpvid_cmp_{}_{}.mp4".format(stamp, layout))
    if not (os.path.isfile(fname_a) and os.path.isfile(fname_b)):
        return web.Response(status=404, text="comparison video not found")
    if not os.path.isfile(fname_out):
        # source mp4 paths/timestamps from the original run are not stored,
        # so the rebuilt video is encoded at 24 fps / crf 23 (match the node
        # defaults; layout switching is a preview convenience only).
        ta = _load_source_frames(fname_a)
        tb = _load_source_frames(fname_b)
        if ta is None or tb is None:
            return web.Response(status=500, text="cannot decode comparison source video")
        n = min(ta.shape[0], tb.shape[0])
        ta = ta[:n]
        tb = tb[:n]
        ha, wa = int(ta.shape[2]), int(ta.shape[3])
        hb, wb = int(tb.shape[2]), int(tb.shape[3])
        if (ha, wa) != (hb, wb):
            import torch.nn.functional as F

            scale = min(wa / float(wb), ha / float(hb))
            nw = max(1, min(wa, int(round(wb * scale))))
            nh = max(1, min(ha, int(round(hb * scale))))
            tb = F.interpolate(tb, size=(nh, nw), mode="bilinear", align_corners=False)
            if (nh, nw) != (ha, wa):
                canvas = torch.zeros((tb.shape[0], 3, ha, wa), dtype=tb.dtype)
                x0 = (wa - nw) // 2
                y0 = (ha - nh) // 2
                canvas[:, :, y0:y0 + nh, x0:x0 + nw] = tb
                tb = canvas
        if layout == "top_bottom":
            out = torch.cat([ta, tb], dim=2)
        else:
            out = torch.cat([ta, tb], dim=3)
        out_u8 = (out.permute(0, 2, 3, 1).numpy() * 255.0).clip(0, 255).astype(np.uint8)
        try:
            _encode_video(out_u8, fname_out, 24.0, 23)
        except Exception as e:
            print(f"[BlueBox] rebuild comparison video failed: {e}", flush=True)
            return web.Response(status=500, text=str(e))
    return web.FileResponse(fname_out)


class BlueBoxComparisonVideo:
    """Side-by-side video comparison with synchronized play/seek controls."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "frames_a": ("IMAGE",),
                "frames_b": ("IMAGE",),
                "fps": ("FLOAT", {"default": 24.0, "min": 1.0, "max": 240.0, "step": 0.01}),
                "layout": (["left_right", "top_bottom"], {"default": "left_right"}),
                "crf": ("INT", {"default": 23, "min": 0, "max": 51, "step": 1}),
            },
            "hidden": {
                "unique_id": "UNIQUE_ID",
            },
        }

    RETURN_TYPES = ()
    FUNCTION = "compare"
    CATEGORY = "BlueBox/tools"
    OUTPUT_NODE = True
    DESCRIPTION = (
        "Compare two video clips: both are saved to temp mp4s and shown in a "
        "side-by-side (or stacked) view with one shared play/pause + seek bar. "
        "The slider/buttons act on both videos at once."
    )

    def compare(self, frames_a, frames_b, fps, layout, crf, unique_id=None):
        layout = str(layout)
        sub_dir = get_comparison_video_dir()
        stamp = "{}_{}".format(int(time.time() * 1000), uuid.uuid4().hex[:8])

        a = _to_rgb_uint8(frames_a)
        b = _to_rgb_uint8(frames_b)

        # 对齐帧数（两个视频同长，共同的播放/拖动才有意义）
        n = min(a.shape[0], b.shape[0])
        if n <= 0:
            return {"ui": {"error": ["empty input"]}}
        a = a[:n]
        b = b[:n]

        # 尺寸对齐（宽高比不同时把 B 等比缩放到 A 的尺寸，居中补黑边；
        # 不做拉伸，否则画面会被压扁/拉长）
        if a.shape[1:3] != b.shape[1:3]:
            import torch.nn.functional as F

            ha, wa = int(a.shape[1]), int(a.shape[2])
            hb, wb = int(b.shape[1]), int(b.shape[2])
            scale = min(wa / float(wb), ha / float(hb))
            nw = max(1, min(wa, int(round(wb * scale))))
            nh = max(1, min(ha, int(round(hb * scale))))
            tb = torch.from_numpy(b).permute(0, 3, 1, 2).float() / 255.0
            tb = F.interpolate(tb, size=(nh, nw), mode="bilinear", align_corners=False)
            if (nh, nw) != (ha, wa):
                canvas = torch.zeros((tb.shape[0], 3, ha, wa), dtype=tb.dtype)
                x0 = (wa - nw) // 2
                y0 = (ha - nh) // 2
                canvas[:, :, y0:y0 + nh, x0:x0 + nw] = tb
                tb = canvas
            b = (tb.permute(0, 2, 3, 1).numpy() * 255.0).clip(0, 255).astype(np.uint8)

        # 对比视图：把两路画面拼成一张左右/上下并排的视频，宽高比不同也能
        # 各按原比例显示（窄条居中补黑边），避免两个独立视频元素各缩各的。
        ha, wa = int(a.shape[1]), int(a.shape[2])
        if layout == "top_bottom":
            out_h, out_w = ha * 2, wa
        else:
            out_h, out_w = ha, wa * 2
        out = np.zeros((n, out_h, out_w, 3), dtype=np.uint8)
        if layout == "top_bottom":
            out[:, :ha, :, :] = a
            out[:, ha:ha * 2, :, :] = b
        else:
            out[:, :, :wa, :] = a
            out[:, :, wa:wa * 2, :] = b

        fname_a = "bb_cmpvid_a_{}.mp4".format(stamp)
        fname_b = "bb_cmpvid_b_{}.mp4".format(stamp)
        fname_cmp = "bb_cmpvid_cmp_{}.mp4".format(stamp)
        try:
            _encode_video(a, os.path.join(sub_dir, fname_a), fps, crf)
            _encode_video(b, os.path.join(sub_dir, fname_b), fps, crf)
            _encode_video(out, os.path.join(sub_dir, fname_cmp), fps, crf)
        except Exception as e:
            print(f"[BlueBox] comparison video encode failed: {e}", flush=True)
            return {"ui": {"error": [str(e)]}}

        return {
            "ui": {
                "a_video": [fname_a],
                "b_video": [fname_b],
                "cmp_video": [fname_cmp],
                "video_size": [[int(out_w), int(out_h)]],
                "n_frames": [int(n)],
                "fps": [float(fps)],
                "subfolder": ["BlueBoxComparisonVideo"],
                "type": ["temp"],
            },
            "result": (),
        }


NODE_CLASS_MAPPINGS = {
    "BlueBoxComparisonVideo": BlueBoxComparisonVideo,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "BlueBoxComparisonVideo": "Comparison Video (BlueBox)",
}
