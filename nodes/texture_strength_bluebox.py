import numpy as np
import torch
try:
    import scipy.ndimage as ndi
except Exception:  # pragma: no cover - scipy 不存在的兜底
    ndi = None


# ============================================================
# 与 web/mask-editor.html 的「纹理」按钮保持同一套原理：
#   正值 = 锐化（只作用于边缘，高频细节 = 小模糊 - 大模糊）
#   负值 = 柔化（向大半径模糊结果插值）
# 常量与遮罩编辑器一致。
# ============================================================
BLUR_SMALL_RADIUS = 0.8   # 小半径模糊的 sigma 参考（px）
BLUR_LARGE_RADIUS = 2.5   # 大半径模糊的 sigma 参考（px）
TEXTURE_GAIN = 4.0        # 滑块值 /100 后乘的增益（与编辑器一致）
EDGE_MASK_LOW = 0.05      # 边缘遮罩下阈值（梯度）
EDGE_MASK_HIGH = 0.2      # 边缘遮罩上阈值（梯度）


def _blur_rgb(rgb: np.ndarray, sigma: float) -> np.ndarray:
    """对 HxWx3 float 图像逐通道做可选分离高斯模糊。"""
    if sigma <= 0:
        return rgb
    if ndi is not None:
        out = np.empty_like(rgb)
        for c in range(rgb.shape[2]):
            out[..., c] = ndi.gaussian_filter(rgb[..., c], sigma=sigma, mode="nearest")
        return out
    # 兜底：scipy 不可用时用简单可分离卷积
    radius = max(1, int(round(float(sigma) * 3)))
    k = np.arange(-radius, radius + 1, dtype=np.float32)
    w = np.exp(-0.5 * (k / max(float(sigma), 1e-6)) ** 2)
    w = (w / w.sum()).astype(np.float32)
    out = np.empty_like(rgb)
    for c in range(rgb.shape[2]):
        ch = rgb[..., c]
        pad = np.pad(ch, ((0, 0), (radius, radius)), mode="edge")
        tmp = np.zeros_like(ch)
        for i, wi in enumerate(w):
            tmp += pad[:, i:i + ch.shape[1]] * wi
        pad2 = np.pad(tmp, ((radius, radius), (0, 0)), mode="edge")
        ch2 = np.zeros_like(ch)
        for i, wi in enumerate(w):
            ch2 += pad2[i:i + ch.shape[0], :] * wi
        out[..., c] = ch2
    return out


def _edge_mask(rgb: np.ndarray) -> np.ndarray:
    """与遮罩编辑器 edgeMask() 等价的边缘遮罩。

    取四邻域差分，按 RGB 三通道 RMS 求梯度；
    梯度 <= LOW 时权重 1，>= HIGH 时权重 0，中间平滑过渡。
    """
    h, w = rgb.shape[:2]
    left = np.roll(rgb, 1, axis=1)
    right = np.roll(rgb, -1, axis=1)
    up = np.roll(rgb, 1, axis=0)
    down = np.roll(rgb, -1, axis=0)
    left[:, 0, :] = rgb[:, 0, :]
    right[:, -1, :] = rgb[:, -1, :]
    up[0, :, :] = rgb[0, :, :]
    down[-1, :, :] = rgb[-1, :, :]

    gx = np.sqrt(np.mean((right - left) ** 2, axis=2))
    gy = np.sqrt(np.mean((down - up) ** 2, axis=2))
    grad = np.sqrt(gx * gx + gy * gy)

    t = (grad - EDGE_MASK_LOW) / (EDGE_MASK_HIGH - EDGE_MASK_LOW)
    smooth = 1.0 - t * t * (3.0 - 2.0 * t)
    mask = np.where(grad <= EDGE_MASK_LOW, 1.0,
                    np.where(grad >= EDGE_MASK_HIGH, 0.0, smooth)).astype(np.float32)
    return mask


def _apply_texture(rgb: np.ndarray, amount: float) -> np.ndarray:
    """amount 为 -1.0 ~ 1.0（等于滑块值 /100）。

    与 mask-editor.html 的 applyTexture 完全同构：
      * amt > 0：c + amt * (smallBlur - largeBlur) * edgeMask
      * amt < 0：mix(c, largeBlur, clamp(-amt/4, 0, 1))
    """
    if abs(amount) < 1e-6:
        return rgb
    small = _blur_rgb(rgb, BLUR_SMALL_RADIUS / 2.0)   # sigma = radius/2（与 computeGaussianKernel 一致）
    large = _blur_rgb(rgb, BLUR_LARGE_RADIUS / 2.0)

    if amount > 0.0:
        mid_freq = small - large
        w = _edge_mask(rgb)[..., None]
        out = rgb + (amount * TEXTURE_GAIN * 2.5) * mid_freq * w
    else:
        t = min(1.0, max(0.0, -amount * TEXTURE_GAIN / 4.0))
        out = rgb + (large - rgb) * t
    return np.clip(out, 0.0, 1.0)


class BlueBoxTextureStrength:
    """
    Texture Strength (BlueBox)

    增减画面纹理强度（锐化 / 柔化），原理照搬内置遮罩编辑器的「纹理」按钮：
      * 正值： sharpen —— 取「小半径模糊 - 大半径模糊」的高频细节，
              在边缘处增强，平坦区域受 edgeMask 保护不被加噪。
      * 负值： soften  —— 向大半径模糊结果插值。
    纹理参数 -100 ~ +100（手动填入），0 为原图不变。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
                "texture": ("INT", {
                    "default": 0,
                    "min": -100,
                    "max": 100,
                    "step": 1,
                    "display": "number",
                }),
            },
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)
    FUNCTION = "run"
    CATEGORY = "BlueBox/Color"
    DESCRIPTION = (
        "Texture Strength (BlueBox)：-100~+100 增减图像纹理。"
        "正值锐化（仅边缘）、负值柔化；0 不变。"
        "原理同内置遮罩编辑器「纹理」按钮。"
    )

    def run(self, image, texture):
        img = image
        if img.dim() == 3:
            img = img.unsqueeze(0)

        arr = img.detach().cpu().numpy().astype(np.float32)
        if arr.ndim != 4:
            raise ValueError("Texture Strength (BlueBox): image 需为 BHWC 张量")

        b, h, w, c = arr.shape
        rgb = arr[..., :3]
        alpha = arr[..., 3:4] if c >= 4 else None

        amount = float(texture) / 100.0
        out_rgb = np.empty_like(rgb)
        for i in range(b):
            out_rgb[i] = _apply_texture(rgb[i], amount)

        if alpha is not None:
            out = np.concatenate([out_rgb, alpha], axis=-1)
        else:
            out = out_rgb

        return (torch.from_numpy(np.ascontiguousarray(out)),)


NODE_CLASS_MAPPINGS = {
    "BlueBoxTextureStrength": BlueBoxTextureStrength,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BlueBoxTextureStrength": "Texture Strength (BlueBox)",
}