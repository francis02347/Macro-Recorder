from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import mss
import numpy as np
from PIL import Image


@dataclass
class MatchResult:
    found: bool
    x: int
    y: int
    confidence: float
    bbox: tuple[int, int, int, int] = (0, 0, 0, 0)


def _open_sct():
    cls = getattr(mss, "MSS", mss.mss)
    return cls()


def get_virtual_screen_rect() -> dict[str, int]:
    with _open_sct() as sct:
        m = sct.monitors[0]
        return {
            "left": int(m["left"]),
            "top": int(m["top"]),
            "width": int(m["width"]),
            "height": int(m["height"]),
        }


def capture_screen(region: dict[str, int] | None = None) -> tuple[Image.Image, int, int]:
    """Capture virtual desktop or specific region.

    Returns (PIL RGB Image, origin_x, origin_y).
    """
    with _open_sct() as sct:
        if region:
            box = {
                "left": int(region["x"]),
                "top": int(region["y"]),
                "width": max(1, int(region["w"])),
                "height": max(1, int(region["h"])),
            }
        else:
            m = sct.monitors[0]
            box = {
                "left": int(m["left"]),
                "top": int(m["top"]),
                "width": int(m["width"]),
                "height": int(m["height"]),
            }
        shot = sct.grab(box)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
        return img, box["left"], box["top"]


def capture_patch_around(x: int, y: int, size: int = 52) -> tuple[Image.Image, tuple[int, int]]:
    """Capture a square patch centered on physical screen point (x, y).

    Returns (PIL RGB Image, (offset_x, offset_y)) where offset is click position relative
    to patch center (normally (0, 0) unless clamped at screen edge).
    """
    virt = get_virtual_screen_rect()
    half = size // 2
    left = max(virt["left"], min(x - half, virt["left"] + virt["width"] - size))
    top = max(virt["top"], min(y - half, virt["top"] + virt["height"] - size))
    w = min(size, virt["width"])
    h = min(size, virt["height"])
    img, origin_x, origin_y = capture_screen({"x": left, "y": top, "w": w, "h": h})
    center_x = origin_x + w // 2
    center_y = origin_y + h // 2
    return img, (x - center_x, y - center_y)


def _to_gray_float(img: Image.Image) -> np.ndarray:
    arr = np.asarray(img, dtype=np.float64)
    if arr.ndim == 3:
        return 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    return arr


def _ncc_map_fft(screen: np.ndarray, template: np.ndarray) -> np.ndarray:
    """Compute exact Normalized Cross-Correlation (NCC) via 2D FFT + float64 integral images.

    Very fast in pure NumPy (~35-80 ms for 1920x1080) and handles brightness shifts well.
    """
    screen = np.asarray(screen, dtype=np.float64)
    template = np.asarray(template, dtype=np.float64)
    sh, sw = screen.shape
    th, tw = template.shape
    out_h = sh - th + 1
    out_w = sw - tw + 1
    if out_h <= 0 or out_w <= 0:
        return np.empty((0, 0), dtype=np.float32)

    n = float(th * tw)
    t_mean = float(template.mean())
    t_zero = template - t_mean
    t_norm = float(np.sqrt(np.sum(t_zero * t_zero)))

    # Handle flat/solid-color template safely with RMSE fallback
    if t_norm < 1e-3:
        diff = screen - t_mean
        diff_sq = diff * diff
        pad = np.pad(diff_sq, ((1, 0), (1, 0)), mode="constant")
        integ = pad.cumsum(axis=0).cumsum(axis=1)
        win_sq = (
            integ[th:, tw:]
            - integ[:-th, tw:]
            - integ[th:, :-tw]
            + integ[:-th, :-tw]
        )
        rmse = np.sqrt(np.maximum(win_sq / n, 0.0))
        return (1.0 - np.clip(rmse / 255.0, 0.0, 1.0)).astype(np.float32)

    # Integral images of screen and screen^2 in float64 to prevent catastrophic cancellation
    pad_s = np.pad(screen, ((1, 0), (1, 0)), mode="constant")
    int_s = pad_s.cumsum(axis=0).cumsum(axis=1)
    win_sum = int_s[th:, tw:] - int_s[:-th, tw:] - int_s[th:, :-tw] + int_s[:-th, :-tw]

    pad_s2 = np.pad(screen * screen, ((1, 0), (1, 0)), mode="constant")
    int_s2 = pad_s2.cumsum(axis=0).cumsum(axis=1)
    win_sum2 = int_s2[th:, tw:] - int_s2[:-th, tw:] - int_s2[th:, :-tw] + int_s2[:-th, :-tw]

    win_var = np.maximum(win_sum2 - (win_sum * win_sum) / n, 0.0)
    win_norm = np.sqrt(win_var)

    # Cross-correlation via rfft2
    fft_h = 1 << (sh + th - 2).bit_length()
    fft_w = 1 << (sw + tw - 2).bit_length()
    f_screen = np.fft.rfft2(screen, s=(fft_h, fft_w))
    f_templ = np.fft.rfft2(t_zero[::-1, ::-1], s=(fft_h, fft_w))
    corr_full = np.fft.irfft2(f_screen * f_templ, s=(fft_h, fft_w))
    corr = corr_full[th - 1 : th - 1 + out_h, tw - 1 : tw - 1 + out_w]

    denom = win_norm * t_norm
    ncc = np.zeros((out_h, out_w), dtype=np.float32)
    valid = denom > 1e-3
    ncc[valid] = (corr[valid] / denom[valid]).astype(np.float32)
    return np.clip(ncc, -1.0, 1.0)


def match_template_in_image(
    screen_img: Image.Image,
    template_img: Image.Image,
    origin_x: int = 0,
    origin_y: int = 0,
    min_confidence: float = 0.85,
) -> MatchResult:
    """Find best match of template_img inside screen_img using coarse-to-fine NCC + color verification."""
    sw, sh = screen_img.size
    tw, th = template_img.size
    if tw > sw or th > sh or tw < 4 or th < 4:
        return MatchResult(False, 0, 0, 0.0)

    t_rgb = np.asarray(template_img, dtype=np.float32)
    s_rgb_full = np.asarray(screen_img, dtype=np.float32)

    def combined_score(bx: int, by: int, gray_ncc: float) -> float:
        patch_rgb = s_rgb_full[by : by + th, bx : bx + tw]
        color_diff = float(np.mean(np.abs(patch_rgb - t_rgb)) / 255.0)
        color_score = 1.0 - color_diff
        return float(max(0.0, min(1.0, 0.70 * gray_ncc + 0.30 * color_score)))

    # Downscale large screens by 2x for fast candidate finding when template is big enough
    use_pyramid = (sw * sh > 600_000) and (tw >= 18 and th >= 18)

    if use_pyramid:
        s_small = _to_gray_float(screen_img.resize((sw // 2, sh // 2), Image.Resampling.BILINEAR))
        t_small = _to_gray_float(template_img.resize((tw // 2, th // 2), Image.Resampling.BILINEAR))
        coarse_ncc = _ncc_map_fft(s_small, t_small)
        if coarse_ncc.size == 0:
            return MatchResult(False, 0, 0, 0.0)

        # Pick well-separated top peaks via greedy non-max suppression on coarse map
        s_full = _to_gray_float(screen_img)
        t_full = _to_gray_float(template_img)
        coarse_work = coarse_ncc.copy()
        supp_r = max(4, min(tw, th) // 4)
        margin = 10

        best_conf = -1.0
        best_pos = (0, 0)

        for _ in range(10):
            flat_idx = int(np.argmax(coarse_work))
            peak_val = float(coarse_work.ravel()[flat_idx])
            if peak_val < 0.25:
                break
            cy, cx = divmod(flat_idx, coarse_work.shape[1])
            # Suppress neighborhood so we inspect distinct icons on screen
            sy0 = max(0, cy - supp_r)
            sy1 = min(coarse_work.shape[0], cy + supp_r + 1)
            sx0 = max(0, cx - supp_r)
            sx1 = min(coarse_work.shape[1], cx + supp_r + 1)
            coarse_work[sy0:sy1, sx0:sx1] = -2.0

            fx, fy = cx * 2, cy * 2
            x0 = max(0, fx - margin)
            y0 = max(0, fy - margin)
            x1 = min(sw, fx + tw + margin)
            y1 = min(sh, fy + th + margin)
            crop = s_full[y0:y1, x0:x1]
            local_ncc = _ncc_map_fft(crop, t_full)
            if local_ncc.size == 0:
                continue
            ly, lx = np.unravel_index(int(np.argmax(local_ncc)), local_ncc.shape)
            cand_x, cand_y = x0 + int(lx), y0 + int(ly)
            conf = combined_score(cand_x, cand_y, float(local_ncc[ly, lx]))
            if conf > best_conf:
                best_conf = conf
                best_pos = (cand_x, cand_y)

        if best_conf < 0.0:
            return MatchResult(False, 0, 0, 0.0)
        final_conf = best_conf
    else:
        s_full = _to_gray_float(screen_img)
        t_full = _to_gray_float(template_img)
        ncc = _ncc_map_fft(s_full, t_full)
        if ncc.size == 0:
            return MatchResult(False, 0, 0, 0.0)
        by, bx = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
        best_pos = (int(bx), int(by))
        final_conf = combined_score(int(bx), int(by), float(ncc[by, bx]))

    bx, by = best_pos
    center_x = origin_x + bx + tw // 2
    center_y = origin_y + by + th // 2
    return MatchResult(
        found=final_conf >= min_confidence,
        x=center_x,
        y=center_y,
        confidence=final_conf,
        bbox=(origin_x + bx, origin_y + by, tw, th),
    )


def find_template_on_screen(
    template_img: Image.Image,
    min_confidence: float = 0.85,
    timeout: float = 5.0,
    region: dict[str, int] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> MatchResult:
    """Search for template_img on screen until found or timeout expires."""
    deadline = time.monotonic() + max(0.05, timeout)
    last_result = MatchResult(False, 0, 0, 0.0)
    while True:
        if should_stop and should_stop():
            return last_result
        screen_img, ox, oy = capture_screen(region)
        res = match_template_in_image(screen_img, template_img, ox, oy, min_confidence)
        last_result = res
        if res.found:
            return res
        if time.monotonic() >= deadline:
            return last_result
        time.sleep(0.18)


def compute_image_change_percent(img_a: Image.Image, img_b: Image.Image) -> float:
    """Return percentage (0..100) of pixels that changed noticeably between two frames."""
    if img_a.size != img_b.size:
        return 100.0
    a = np.asarray(img_a, dtype=np.int16)
    b = np.asarray(img_b, dtype=np.int16)
    # Max channel difference per pixel
    diff = np.max(np.abs(a - b), axis=2) if a.ndim == 3 else np.abs(a - b)
    changed = np.count_nonzero(diff > 18)
    return float((changed / diff.size) * 100.0)


def wait_for_screen_change(
    region: dict[str, int] | None = None,
    threshold_percent: float = 2.0,
    timeout: float = 15.0,
    poll_interval: float = 0.2,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[bool, float]:
    """Wait until the screen (or region) changes by at least threshold_percent."""
    baseline, _, _ = capture_screen(region)
    deadline = time.monotonic() + max(0.1, timeout)
    last_pct = 0.0
    while True:
        if should_stop and should_stop():
            return False, last_pct
        time.sleep(poll_interval)
        if should_stop and should_stop():
            return False, last_pct
        current, _, _ = capture_screen(region)
        last_pct = compute_image_change_percent(baseline, current)
        if last_pct >= threshold_percent:
            return True, last_pct
        if time.monotonic() >= deadline:
            return False, last_pct


def hex_to_rgb(color_hex: str) -> tuple[int, int, int]:
    cleaned = color_hex.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color: {color_hex}")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    return f"#{int(r):02X}{int(g):02X}{int(b):02X}"


def get_pixel_color(x: int, y: int) -> tuple[int, int, int]:
    """Read the RGB color of a single physical screen pixel at (x, y)."""
    with _open_sct() as sct:
        shot = sct.grab({"left": int(x), "top": int(y), "width": 1, "height": 1})
        r, g, b = shot.pixel(0, 0)
        return int(r), int(g), int(b)


def colors_match(
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    tolerance: int = 10,
) -> bool:
    tol = max(0, int(tolerance))
    return (
        abs(int(c1[0]) - int(c2[0])) <= tol
        and abs(int(c1[1]) - int(c2[1])) <= tol
        and abs(int(c1[2]) - int(c2[2])) <= tol
    )


def wait_for_pixel_color(
    x: int,
    y: int,
    target_rgb: tuple[int, int, int],
    tolerance: int = 10,
    mode: str = "appear",
    timeout: float = 30.0,
    poll_interval: float = 0.08,
    should_stop: Callable[[], bool] | None = None,
    pixel_reader: Callable[[int, int], tuple[int, int, int]] | None = None,
) -> tuple[bool, tuple[int, int, int]]:
    """Wait until pixel at (x, y) matches (mode='appear') or stops matching (mode='disappear')."""
    deadline = time.monotonic() + max(0.05, timeout)
    want_match = mode != "disappear"
    last_rgb = (0, 0, 0)

    if pixel_reader is not None:
        while True:
            if should_stop and should_stop():
                return False, last_rgb
            last_rgb = pixel_reader(int(x), int(y))
            if colors_match(last_rgb, target_rgb, tolerance) == want_match:
                return True, last_rgb
            if time.monotonic() >= deadline:
                return False, last_rgb
            time.sleep(poll_interval)

    with _open_sct() as sct:
        box = {"left": int(x), "top": int(y), "width": 1, "height": 1}
        while True:
            if should_stop and should_stop():
                return False, last_rgb
            try:
                shot = sct.grab(box)
                r, g, b = shot.pixel(0, 0)
                last_rgb = (int(r), int(g), int(b))
                if colors_match(last_rgb, target_rgb, tolerance) == want_match:
                    return True, last_rgb
            except Exception:
                pass
            if time.monotonic() >= deadline:
                return False, last_rgb
            time.sleep(poll_interval)


def wait_for_pixel_conditions(
    conditions: list[dict],
    *,
    timeout: float = 30.0,
    match_mode: str = "any",
    poll_interval: float = 0.08,
    should_stop: Callable[[], bool] | None = None,
    pixel_reader: Callable[[int, int], tuple[int, int, int]] | None = None,
) -> tuple[bool, list[int], list[tuple[int, int, int]]]:
    """Wait for any/all configured pixel conditions and report satisfied rows."""
    if not conditions:
        raise ValueError("At least one pixel condition is required.")
    if match_mode not in {"any", "all"}:
        raise ValueError(f"Unsupported pixel condition logic: {match_mode}")

    deadline = time.monotonic() + max(0.05, timeout)
    last_rgbs = [(0, 0, 0) for _ in conditions]

    def poll(read_pixel: Callable[[int, int], tuple[int, int, int]]):
        outcomes: list[bool] = []
        for index, condition in enumerate(conditions):
            try:
                rgb = read_pixel(int(condition["x"]), int(condition["y"]))
                last_rgbs[index] = tuple(int(channel) for channel in rgb)
            except Exception:
                outcomes.append(False)
                continue
            want_match = str(condition.get("mode", "appear")) != "disappear"
            outcomes.append(
                colors_match(
                    last_rgbs[index],
                    condition["target_rgb"],
                    int(condition.get("tolerance", 10)),
                )
                == want_match
            )
        matched = (
            all(outcomes)
            if match_mode == "all"
            else any(outcomes)
        )
        indexes = [i for i, outcome in enumerate(outcomes) if outcome]
        return matched, indexes

    if pixel_reader is not None:
        while True:
            if should_stop and should_stop():
                return False, [], last_rgbs
            matched, indexes = poll(pixel_reader)
            if matched:
                return True, indexes, last_rgbs
            if time.monotonic() >= deadline:
                return False, [], last_rgbs
            time.sleep(poll_interval)

    with _open_sct() as sct:
        def read_pixel(x: int, y: int) -> tuple[int, int, int]:
            shot = sct.grab({"left": x, "top": y, "width": 1, "height": 1})
            return tuple(int(channel) for channel in shot.pixel(0, 0))

        while True:
            if should_stop and should_stop():
                return False, [], last_rgbs
            matched, indexes = poll(read_pixel)
            if matched:
                return True, indexes, last_rgbs
            if time.monotonic() >= deadline:
                return False, [], last_rgbs
            time.sleep(poll_interval)
