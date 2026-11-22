import os
import time
import uuid
import numpy as np
from PIL import Image
import folder_paths


COMPARE_PREVIEW_MAX_EDGE = 6400

COMPARE_KEEP_RUNS = 3

MAX_CACHED_SOURCES = 4
_SOURCE_CACHE = {}


def _to_rgb_uint8(tensor):    
    arr = tensor.cpu().numpy()
    if arr.ndim == 3 and arr.shape[-1] >= 3:
        arr = arr[..., :3]

    if arr.dtype == np.uint8:
        pass
    elif arr.dtype in (np.float16, np.float32, np.float64):
        arr = np.clip(arr, 0.0, 1.0) * 255.0
        arr = arr.astype(np.uint8)
    elif arr.dtype == np.uint16:
        arr = (arr.astype(np.float32) / 257.0).astype(np.uint8)
    else:
        arr = np.clip(arr, 0, 255).astype(np.uint8)

    return np.ascontiguousarray(arr)


def _resize_for_preview(pil_image):   
    w, h = pil_image.size
    if max(w, h) <= COMPARE_PREVIEW_MAX_EDGE:
        return pil_image
    scale = COMPARE_PREVIEW_MAX_EDGE / float(max(w, h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return pil_image.resize((nw, nh), Image.LANCZOS)


def _save_preview(pil_image, path, fmt, quality):    
    if fmt == "WEBP":
        pil_image.save(path, format="WEBP", quality=int(quality), method=0)
        return "image/webp"
    pil_image.save(path, format="PNG", compress_level=1)
    return "image/png"


def _encode_original_bytes(pil_image, fmt):
    
    import io

    if fmt == "WEBP":
        buf = io.BytesIO()
        try:
            pil_image.save(buf, format="WEBP", quality=100, method=0)
            return buf.getvalue(), "image/webp", False
        except Exception:
            buf = io.BytesIO()
            pil_image.save(buf, format="PNG", compress_level=1)
            return buf.getvalue(), "image/png", True

    buf = io.BytesIO()
    pil_image.save(buf, format="PNG", compress_level=1)
    return buf.getvalue(), "image/png", False


def _encode_preview_bytes(pil_image, fmt, quality):
    
    import io

    buf = io.BytesIO()
    if fmt == "WEBP":
        pil_image.save(buf, format="WEBP", quality=int(quality), method=0)
        return buf.getvalue(), "image/webp"
    pil_image.save(buf, format="PNG", compress_level=1)
    return buf.getvalue(), "image/png"


def _atomic_write(path, data):
    
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    os.replace(tmp, path)


def get_comparison_dir():
    sub_dir = os.path.join(folder_paths.get_temp_directory(), "BlueBoxComparisonImage")
    os.makedirs(sub_dir, exist_ok=True)
    return sub_dir


def keep_recent_runs(keep=COMPARE_KEEP_RUNS):
    
    sub_dir = get_comparison_dir()
    stamps = set()
    files = {}
    try:
        for name in os.listdir(sub_dir):
            if not name.startswith("bb_cmp_prev_"):
                continue
            parts = name.split("_")
            if len(parts) < 6:
                continue
            files[name] = parts[-2]
            stamps.add(parts[-2])
    except Exception:
        return

    for stamp in sorted(stamps)[:-keep] if len(stamps) > keep else ():
        for name, s in files.items():
            if s != stamp:
                continue
            try:
                os.remove(os.path.join(sub_dir, name))
            except Exception:
                pass


def cache_sources(node_id, image_a, image_b):    
    try:
        src_a = image_a[0].detach().to("cpu").clone()
    except Exception:
        src_a = image_a[0].cpu().clone()
    try:
        src_b = image_b[0].detach().to("cpu").clone()
    except Exception:
        src_b = image_b[0].cpu().clone()

    _SOURCE_CACHE.pop(str(node_id), None)
    _SOURCE_CACHE[str(node_id)] = {"slot_a": src_a, "slot_b": src_b}
    while len(_SOURCE_CACHE) > MAX_CACHED_SOURCES:
        _SOURCE_CACHE.pop(next(iter(_SOURCE_CACHE)))


def get_source(node_id, slot):
    entry = _SOURCE_CACHE.get(str(node_id))
    if not entry:
        return None
    return entry.get(slot)


def encode_original(tensor, fmt):  
    arr = _to_rgb_uint8(tensor)
    pil_full = Image.fromarray(arr, mode="RGB")
    return _encode_original_bytes(pil_full, fmt)


def get_orig_url(node_id, slot, fmt):
    return (
        "/bluebox/compare_original?node_id=" + str(node_id)
        + "&slot=" + str(slot)
        + "&format=" + str(fmt)
    )


class BlueBoxComparisonImage:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image_a": ("IMAGE", ),
                "image_b": ("IMAGE", ),
                "format": (["WEBP", "PNG"], {"default": "WEBP"}),
                "quality": ("INT", {"default": 85, "min": 1, "max": 100, "step": 1}),
            },
            "hidden": {
                "unique_id": "UNIQUE_ID",
            },
        }

    RETURN_TYPES = ()
    FUNCTION = "compare"
    CATEGORY = "BlueBox/experimental"
    OUTPUT_NODE = True
    DESCRIPTION = (
        "Slider comparison of two images via file-backed preview (no base64). "
        "Preview capped at 6400px long edge and encoded with your format/quality. "
        "The full-resolution original is encoded on demand when you right-click "
        "Open/Save/Copy (WEBP q100, PNG lossless), so runs never write originals."
    )

    def compare(self, image_a, image_b, format, quality, unique_id=None):
        node_id = str(unique_id) if unique_id is not None else "unknown"
        sub_dir = get_comparison_dir()
        
        cache_sources(node_id, image_a, image_b)

        stamp = "{}_{}".format(int(time.time() * 1000), uuid.uuid4().hex[:8])

        results = {}

        for tag, tensor in (("a", image_a[0]), ("b", image_b[0])):
            pil_full = Image.fromarray(_to_rgb_uint8(tensor), mode="RGB")
            full_w, full_h = pil_full.size
           
            preview_img = _resize_for_preview(pil_full)
            preview_fname = "bb_cmp_prev_{}_{}.{}".format(
                tag, stamp, "webp" if format == "WEBP" else "png"
            )
            preview_fpath = os.path.join(sub_dir, preview_fname)            
            data, _mime = _encode_preview_bytes(preview_img, format, quality)
            _atomic_write(preview_fpath, data)

            results[tag] = {
                "preview_fname": preview_fname,
                "preview_size": [preview_img.size[0], preview_img.size[1]],
                "orig_size": [full_w, full_h],
            }

        keep_recent_runs()

        return {
            "ui": {
                "a_preview_filename": [results["a"]["preview_fname"]],
                "a_preview_size": [results["a"]["preview_size"]],
                "a_orig_url": [get_orig_url(node_id, "a", format)],
                "a_orig_size": [results["a"]["orig_size"]],
                "b_preview_filename": [results["b"]["preview_fname"]],
                "b_preview_size": [results["b"]["preview_size"]],
                "b_orig_url": [get_orig_url(node_id, "b", format)],
                "b_orig_size": [results["b"]["orig_size"]],
                "subfolder": ["BlueBoxComparisonImage"],
                "type": ["temp"],
            },
            "result": (),
        }


NODE_CLASS_MAPPINGS = {
    "BlueBoxComparisonImage": BlueBoxComparisonImage,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BlueBoxComparisonImage": "Comparison Image (BlueBox)",
}
