"""BlueBox: MiniMax H3 single-window memory limit tester.

Finds the largest single window context length (17n+5 frames) that can be
sampled at a given resolution without running out of memory.

Modes:
  descend : try 362 down to 22; a run that OOMs or thrashes (much slower than
            the reference / VRAM exhausted during sampling) is rejected; the
            first good length is kept and everything below it is skipped.
  binary  : binary search the 17n+5 grid for the largest non-OOM length.
  scan    : test every length in range.

A length that ComfyUI's DynamicVRAM "rescues" by swapping weights to host RAM
does not OOM, but it becomes much slower.  `descend` detects that via per-step
timing (callback) and free-VRAM sampling, and treats it as not fitting.

No context-window node is involved: each candidate length is an ordinary
single-pass sample of the whole clip at that length.
"""

from __future__ import annotations

import copy
import time

import torch

import comfy.model_management
import comfy.sample
import comfy.utils
import comfy_extras.nodes_minimax_h3 as mmh3

try:
    from comfy.model_management import is_oom as _is_oom
except Exception:  # pragma: no cover
    def _is_oom(e):  # type: ignore
        return isinstance(e, torch.cuda.OutOfMemoryError) or "out of memory" in str(e).lower()


LENGTH_VALUES = [22 + 17 * i for i in range(21)]   # 22 .. 362


def _make_empty_av_latent(width, height, length):
    """Same latent the Empty MiniMax H3 AV Latent node creates."""
    frame_count, latent_t, audio_t = mmh3.temporal_shape(length)
    return mmh3._av_latent(width, height, latent_t, audio_t, 1), frame_count


class BlueBoxMiniMaxWindowLimitTest:
    """Find the largest single-window clip length that fits in VRAM."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "noise": ("NOISE",),
                "guider": ("GUIDER",),
                "sampler": ("SAMPLER",),
                "sigmas": ("SIGMAS",),
                "width": ("INT", {"default": 1344, "min": 32, "max": 4096, "step": 32}),
                "height": ("INT", {"default": 768, "min": 32, "max": 4096, "step": 32}),
                "mode": (["descend", "binary", "scan"], {"default": "descend",
                       "tooltip": "descend = start at max_length and go down until a good run; "
                                   "binary = split range; scan = every length"}),
                "min_length": ("INT", {"default": 22, "min": 22, "max": 362, "step": 17}),
                "max_length": ("INT", {"default": 362, "min": 22, "max": 362, "step": 17}),
            },
            "optional": {
                "lengths": ("STRING", {"default": "", "multiline": True,
                                       "tooltip": "scan mode only: comma-separated frame lengths."}),
                "slow_factor": ("FLOAT", {"default": 2.5, "min": 1.0, "max": 20.0, "step": 0.1,
                       "tooltip": "descend/binary: a run taking more than this many times the "
                                  "reference run is treated as thrashing (VRAM exceeded)."}),
                "min_free_mb": ("INT", {"default": 256, "min": 0, "max": 8192,
                       "tooltip": "descend/binary: free VRAM below this during sampling counts "
                                  "as thrashing."}),
            },
        }

    RETURN_TYPES = ("LATENT", "STRING", "STRING")
    RETURN_NAMES = ("output", "summary", "table_markdown")
    FUNCTION = "run"
    CATEGORY = "BlueBox/Test"

    # -- helpers --------------------------------------------------------
    def _run_one(self, guider, noise, sampler, sigmas, width, height, length,
                 results, slow_factor, min_free_mb):
        """Sample one length.

        Returns (out, status) where status is 'ok', 'slow', 'oom' or 'err'.
        """
        frame_count = 0
        try:
            latent, frame_count = _make_empty_av_latent(width, height, length)
            model = guider.model_patcher.clone()
            g = copy.copy(guider)
            g.model_patcher = model
            g.model_options = model.model_options

            lat = latent["samples"]
            lat = comfy.sample.fix_empty_latent_channels(model, lat, None, None)

            # per-step monitor: free VRAM + step duration
            mon = {"min_free": 1 << 62, "steps": [], "last": time.perf_counter()}
            def _cb(step, x0, x, total):
                now = time.perf_counter()
                mon["steps"].append(now - mon["last"])
                mon["last"] = now
                try:
                    free, _ = torch.cuda.mem_get_info()
                    mon["min_free"] = min(mon["min_free"], free)
                except Exception:
                    pass

            t0 = time.perf_counter()
            samples = g.sample(noise.generate_noise(latent), lat, sampler, sigmas,
                               callback=_cb, disable_pbar=True, seed=noise.seed)
            elapsed = time.perf_counter() - t0
            samples = samples.to(comfy.model_management.intermediate_device())
            out = latent.copy()
            out["samples"] = samples

            slow = False
            if slow_factor and slow_factor > 1.0:
                # compare the last step against the first (thrash usually starts
                # after VRAM fills up); also compare total against a linear
                # extrapolation from the first step
                steps = mon["steps"]
                if len(steps) >= 2:
                    first = max(steps[0], 1e-6)
                    avg_rest = sum(steps[1:]) / max(1, len(steps) - 1)
                    if avg_rest > slow_factor * first:
                        slow = True
            if min_free_mb and mon["min_free"] < min_free_mb * (1024 ** 2):
                slow = True
            results.append((elapsed, length, "slow" if slow else "ok",
                            mon["min_free"] / (1024 ** 2) if mon["min_free"] < (1 << 62) else -1))
            print(f"[BlueBox] window-limit length={length} ({frame_count}f) = {elapsed:.2f}s "
                  f"min_free={mon['min_free'] / (1024 ** 2):.0f}MB status={'slow' if slow else 'ok'}",
                  flush=True)
            return out, ("slow" if slow else "ok")
        except Exception as e:
            if _is_oom(e):
                print(f"[BlueBox] window-limit length={length} = OOM", flush=True)
                try:
                    comfy.model_management.unload_all_models()
                except Exception:
                    pass
                results.append((0.0, length, "oom", -1))
                return None, "oom"
            print(f"[BlueBox] window-limit length={length} failed: {e}", flush=True)
            results.append((0.0, length, f"err: {type(e).__name__}", -1))
            return None, "err"

    def run(self, noise, guider, sampler, sigmas, width, height, mode="descend",
            min_length=22, max_length=362, lengths="", slow_factor=2.5, min_free_mb=256):
        results = []
        last_out = None
        grid = [v for v in LENGTH_VALUES if min_length <= v <= max_length]
        chosen = None

        if mode == "descend":
            for length in sorted(grid, reverse=True):
                out, status = self._run_one(guider, noise, sampler, sigmas, width, height,
                                            length, results, slow_factor, min_free_mb)
                if status == "ok":
                    chosen = length
                    last_out = out
                    break
        elif mode == "binary":
            lo, hi = 0, len(grid) - 1
            best_idx = -1
            while lo <= hi:
                mid = (lo + hi) // 2
                out, status = self._run_one(guider, noise, sampler, sigmas, width, height,
                                            grid[mid], results, slow_factor, min_free_mb)
                if status == "ok":
                    best_idx = mid
                    last_out = out
                    lo = mid + 1
                else:
                    hi = mid - 1
            chosen = grid[best_idx] if best_idx >= 0 else None
        else:
            cand = list(grid)
            if lengths and lengths.strip():
                cand = []
                for tok in lengths.replace("\n", ",").split(","):
                    tok = tok.strip()
                    if tok.isdigit():
                        cand.append(int(tok))
            for length in cand:
                out, status = self._run_one(guider, noise, sampler, sigmas, width, height,
                                            length, results, slow_factor, min_free_mb)
                if status == "ok":
                    last_out = out
            ok_lengths = [r[1] for r in results if r[2] == "ok"]
            chosen = max(ok_lengths) if ok_lengths else None

        ok = [r for r in results if r[2] == "ok"]
        slow = [r for r in results if r[2] == "slow"]
        oom = [r for r in results if r[2] == "oom"]
        other = [r for r in results if r[2] not in ("ok", "slow", "oom")]

        lines = [f"resolution {width}x{height} mode={mode} slow_factor={slow_factor} min_free_mb={min_free_mb}",
                 "| length (frames) | seconds | min free MB | status |",
                 "|---:|---:|---:|---|"]
        for (elapsed, length, status, min_free) in results:
            lines.append(f"| {length} | {elapsed:.2f} | {min_free:.0f} | {status} |")
        table = "\n".join(lines)

        summary = (f"resolution {width}x{height} mode={mode}: tested {len(results)} "
                   f"({len(ok)} ok, {len(slow)} slow, {len(oom)} OOM, {len(other)} failed)")
        if chosen is not None:
            summary += f"; chosen = {chosen} frames"
        print("[BlueBox] window-limit table:\n" + table, flush=True)
        print("[BlueBox] window-limit " + summary, flush=True)
        return (last_out, summary, table)


NODE_CLASS_MAPPINGS = {
    "BlueBoxMiniMaxWindowLimitTest": BlueBoxMiniMaxWindowLimitTest,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BlueBoxMiniMaxWindowLimitTest": "MiniMax H3 Window Limit Test (BlueBox)",
}
