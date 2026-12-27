import os
import time
import uuid
import uuid as _uuid
from fractions import Fraction

import numpy as np
import torch
import folder_paths

from server import PromptServer
from aiohttp import web


PREVIEW_SUBDIR = "BlueBoxPreviewAudio"

# 銆孲ave to output銆嶈鐢ㄦ簮甯ч珮璐ㄩ噺閲嶇紪锛堥瑙堢敤鐨?crf 鍙兘寰堝皬锛夈€?# 浠ユ枃浠跺悕锛坆stamp锛変负閿紦瀛?uint8 甯?+ audio + fps锛岄檺鍒舵潯鐩暟閬垮厤娑ㄥ唴瀛樸€?
_SOURCE_CACHE = {}
_MAX_CACHED = 4


def _preview_dir():
    d = os.path.join(folder_paths.get_temp_directory(), PREVIEW_SUBDIR)
    os.makedirs(d, exist_ok=True)
    return d


def _frames_to_uint8(frames):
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


def _audio_to_float(audio):
    """audio dict -> (waveform [C, L] float32, sample_rate)."""
    if audio is None:
        return None, None
    try:
        wf = audio["waveform"]
        sr = audio.get("sample_rate", audio.get("sampler_rate", 44100))
        if hasattr(wf, "detach"):
            wf = wf.detach().cpu().float().numpy()
        else:
            wf = np.asarray(wf, dtype=np.float32)
        # waveform: [B, C, L] or [C, L]
        if wf.ndim == 3:
            wf = wf[0]
        return wf, int(sr)
    except Exception as e:
        print(f"[BlueBox] preview_video: audio parse failed: {e}", flush=True)
        return None, None


def _encode_preview_video(frames_u8, audio, path, fps, crf=18):
    """Encode [B,H,W,3] uint8 + optional audio to an mp4 via PyAV.

    Also writes a low-resolution HTML-friendly preview (same file). Returns True on success.
    """
    import av

    B, H, W, _ = frames_u8.shape
    # movflags=+faststart锛氭妸 moov 绱㈠紩鏀惧埌鏂囦欢寮€澶达紙榛樿鍦ㄦ湯灏撅級
    # 鈥斺€?娴忚鍣?<video> 娴佸紡鎾斁/seek 鏃朵笉鐢ㄧ瓑鏁翠釜鏂囦欢涓嬭浇锛岄伩鍏嶃€屾挱鏀惧埌涓棿鍗′綇銆嶃€?
    container = av.open(path, mode="w", options={"movflags": "+faststart"})
    try:
        rate = Fraction(int(round(float(fps) * 100)), 100).limit_denominator(1000)
        stream = container.add_stream("libx264", rate=rate)
        stream.width = W
        stream.height = H
        stream.pix_fmt = "yuv420p"
        # 鍏抽敭甯ч棿闅旓細姣?1 绉掑乏鍙充竴涓?I 甯?鈥斺€?娴忚鍣?seek/瑙ｇ爜椤虹晠
        try:
            stream.options = {
                "crf": str(int(crf)),
                "preset": "veryfast",
                "g": str(max(1, int(round(float(fps))))),
            }
        except Exception:
            pass

        audio_stream = None
        wf = None
        if audio is not None:
            wf, sr = _audio_to_float(audio)
            if wf is not None and wf.size > 0:
                try:
                    audio_stream = container.add_stream("aac", rate=sr)
                    audio_stream.layout = "stereo" if wf.shape[0] >= 2 else "mono"
                except Exception as e:
                    print(f"[BlueBox] preview_video: audio stream fail: {e}", flush=True)
                    audio_stream = None

        for i in range(B):
            frame = av.VideoFrame.from_ndarray(frames_u8[i], format="rgb24")
            for pkt in stream.encode(frame):
                container.mux(pkt)

        for pkt in stream.encode():
            container.mux(pkt)

        # 闊抽鍐欐垚涓€鏉¤繛缁殑 fltp frame
        if audio_stream is not None and wf is not None:
            try:
                import av as _av
                sr = int(audio_stream.rate)
                ch = wf.shape[0]
                if ch >= 2:
                    wf_use = wf[:2]
                else:
                    wf_use = wf[0:1]
                # 闄愬埗鍒拌棰戞椂闀?
                max_len = int((B / max(1e-6, float(fps))) * sr)
                if wf_use.shape[1] > max_len:
                    wf_use = wf_use[:, :max_len]
                planar = np.ascontiguousarray(wf_use.astype(np.float32))
                af = _av.AudioFrame.from_ndarray(planar, format="fltp",
                                                 layout="stereo" if ch >= 2 else "mono")
                af.sample_rate = sr
                af.pts = 0
                for pkt in audio_stream.encode(af):
                    container.mux(pkt)
                for pkt in audio_stream.encode(None):
                    container.mux(pkt)
            except Exception as e:
                print(f"[BlueBox] preview_video: audio encode fail: {e}", flush=True)
    finally:
        container.close()
    return True


class PreviewVideoBluebox:
    """Preview a video (with optional audio) without auto-saving to output.

    Renders to the ComfyUI temp folder and shows a player in the node. A
    'Save to output' button copies the temp file into the output directory
    on demand (via the /bluebox/preview_save route).
    """

    CATEGORY = "BlueBox/tools"
    FUNCTION = "run"
    RETURN_TYPES = ()
    OUTPUT_NODE = True
    DESCRIPTION = (
        "Preview a video (frames + optional audio) in the node, stored in temp only. "
        "Click 'Save to output' to copy it to the output folder when you like it."
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
                "fps": ("FLOAT", {"default": 24.0, "min": 1.0, "max": 240.0, "step": 0.01}),
                "crf": ("INT", {"default": 28, "min": 0, "max": 51, "step": 1,
                                "tooltip": "Preview encode quality. 18 = near-lossless (large, the browser "
                                           "player can stutter on big videos); 28 = light and plays smoothly. "
                                           "'Save to output' re-encodes from the source frames at high quality "
                                           "regardless of this value."}),
            },
            "optional": {
                "audio": ("AUDIO",),
                "filename_prefix": ("STRING", {"default": "video/ComfyUI"}),
            },
            "hidden": {"unique_id": "UNIQUE_ID"},
        }

    def run(self, images, fps, crf, audio=None, filename_prefix="video/ComfyUI", unique_id=None):
        t0 = time.time()
        sub = _preview_dir()
        stamp = "{}_{}".format(int(time.time() * 1000), _uuid.uuid4().hex[:8])
        fname = "bb_preview_{}.mp4".format(stamp)
        fpath = os.path.join(sub, fname)

        frames = _frames_to_uint8(images)
        if frames.shape[0] == 0:
            return {"ui": {"error": ["no frames"]}}
        try:
            _encode_preview_video(frames, audio, fpath, fps, crf)
        except Exception as e:
            print(f"[BlueBox] preview_video encode failed: {e}", flush=True)
            return {"ui": {"error": [str(e)]}}

        size = os.path.getsize(fpath)
        print(f"[BlueBox] preview_video: {fname} {size/1024:.0f} KB "
              f"({frames.shape[0]} frames, {time.time()-t0:.1f}s)", flush=True)

        # 缂撳瓨婧愬抚锛堜繚瀛樻椂鐢ㄩ珮璐ㄩ噺閲嶇紪锛?
        try:
            _SOURCE_CACHE[fname] = {"frames": frames, "audio": audio, "fps": float(fps)}
            while len(_SOURCE_CACHE) > _MAX_CACHED:
                _SOURCE_CACHE.pop(next(iter(_SOURCE_CACHE)))
        except Exception:
            pass

        return {
            "ui": {
                "video": [fname],
                "subfolder": [PREVIEW_SUBDIR],
                "type": ["temp"],
                "n_frames": [int(frames.shape[0])],
                "fps": [float(fps)],
                "size_kb": [int(size // 1024)],
                "filename_prefix": [str(filename_prefix)],
                "node_id": [str(unique_id) if unique_id is not None else ""],
            },
            "result": (),
        }


# ---------------------------------------------------------------------------
# "Save to output" route: copy a temp preview file into the output directory
# ---------------------------------------------------------------------------
@PromptServer.instance.routes.post("/bluebox/preview_save")
async def bluebox_preview_save(request):
    try:
        data = await request.json()
        fname = str(data.get("filename", ""))
        prefix = str(data.get("filename_prefix", "video/ComfyUI") or "video/ComfyUI")
    except Exception:
        return web.json_response({"ok": False, "error": "bad request"}, status=400)

    if not fname or "/" in fname or "\\" in fname or ".." in fname:
        return web.json_response({"ok": False, "error": "bad filename"}, status=400)

    src = os.path.join(_preview_dir(), fname)
    if not os.path.isfile(src):
        return web.json_response({"ok": False, "error": "not found: " + fname}, status=404)

    try:
        out_root = folder_paths.get_output_directory()
        # filename_prefix may contain a subdirectory (e.g. "video/ComfyUI")
        sub_dir_prefix = os.path.dirname(prefix) if prefix else ""
        base_prefix = os.path.basename(prefix) if prefix else "ComfyUI"
        dest_dir = os.path.join(out_root, sub_dir_prefix) if sub_dir_prefix else out_root
        os.makedirs(dest_dir, exist_ok=True)

        # find next free counter for this prefix
        counter = 1
        while True:
            cand = "{}_{:05}_.mp4".format(base_prefix, counter)
            if not os.path.exists(os.path.join(dest_dir, cand)):
                break
            counter += 1
        dest = os.path.join(dest_dir, cand)

        # 淇濆瓨鏃剁敤婧愬抚楂樿川閲忛噸缂栵紙棰勮鐢ㄧ殑 crf 鍙兘寰堜綆锛屾瘮濡?28锛?
        entry = _SOURCE_CACHE.get(fname)
        if entry is not None:
            try:
                _encode_preview_video(entry["frames"], entry["audio"], dest,
                                      entry["fps"], 18)
                rel = os.path.relpath(dest, out_root).replace("\\", "/")
                print(f"[BlueBox] preview_video: saved (crf 18) {rel}", flush=True)
                return web.json_response({"ok": True, "path": rel, "filename": cand,
                                          "subfolder": os.path.dirname(rel)})
            except Exception as e:
                print(f"[BlueBox] preview_video re-encode failed, fallback copy: {e}",
                      flush=True)
        # 缂撳瓨缂哄け锛堥噸鍚瓑锛夆啋 鐩存帴澶嶅埗棰勮鏂囦欢
        import shutil
        shutil.copyfile(src, dest)
        rel = os.path.relpath(dest, out_root).replace("\\", "/")
        print(f"[BlueBox] preview_video: saved (copy) {rel}", flush=True)
        return web.json_response({"ok": True, "path": rel, "filename": cand,
                                  "subfolder": os.path.dirname(rel)})
    except Exception as e:
        print(f"[BlueBox] preview_video save failed: {e}", flush=True)
        return web.json_response({"ok": False, "error": str(e)}, status=500)


NODE_CLASS_MAPPINGS = {
    "PreviewVideoBluebox": PreviewVideoBluebox,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "PreviewVideoBluebox": "Preview Video (BlueBox)",
}
