"""Dual-engine vision recognition: OpenCV Multi-Scale Template Matching + Persistent Windows Native OCR."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from config import BASE_DIR, template_path


@dataclass
class DetectionResult:
    found: bool
    cx: int = 0          # center X in full game client image
    cy: int = 0          # center Y in full game client image
    rx: float = 0.0      # normalized [0..1]
    ry: float = 0.0
    confidence: float = 0.0
    source: str = ""     # "template" | "ocr" | "fallback"
    label: str = ""      # matched text or template name
    bbox: Tuple[int, int, int, int] = (0, 0, 0, 0)  # x, y, w, h in client image


@dataclass
class OcrSpan:
    text: str
    x: int
    y: int
    w: int
    h: int


def _normalize_for_match(text: str) -> str:
    return "".join(ch.lower() for ch in text if not ch.isspace())


class WinOcrEngine:
    """Zero-dependency persistent Windows 10/11 WinRT OCR bridge (~10-15ms/call)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._available: Optional[bool] = None
        self._lang_tag: str = ""
        self._tmp_img = os.path.join(
            tempfile.gettempdir(), f"sp_helper_ocr_{os.getpid()}.bmp"
        )
        self._script = os.path.join(BASE_DIR, "ocr_worker.ps1")

    @property
    def language_tag(self) -> str:
        return self._lang_tag

    @property
    def is_available(self) -> bool:
        if self._available is None:
            self.ensure_started()
        return bool(self._available)

    def ensure_started(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if self._available is False:
                return False
            if not os.path.exists(self._script):
                self._available = False
                return False
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                self._proc = subprocess.Popen(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        self._script,
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    creationflags=creationflags,
                )
                ready = self._proc.stdout.readline().strip()
                if ready.startswith("READY:"):
                    self._lang_tag = ready.split(":", 1)[1].strip()
                    self._available = True
                    return True
                self._available = False
                self._terminate_unlocked()
                return False
            except Exception:
                self._available = False
                self._terminate_unlocked()
                return False

    def _terminate_unlocked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
            except Exception:
                pass
            self._proc = None

    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.stdin.write("EXIT\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=1.0)
                except Exception:
                    pass
            self._terminate_unlocked()
            try:
                if os.path.exists(self._tmp_img):
                    os.remove(self._tmp_img)
            except Exception:
                pass

    def recognize_bgr(self, img_bgr: np.ndarray, upscale: float = 1.5) -> List[Dict[str, Any]]:
        """Run OCR on a BGR crop. Returns list of lines with word bounding boxes in original crop coordinates."""
        if img_bgr is None or img_bgr.size == 0:
            return []
        if not self.ensure_started():
            return []

        scale = max(1.0, float(upscale))
        if scale > 1.01:
            work = cv2.resize(
                img_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
            )
        else:
            work = img_bgr

        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return []
            try:
                # BMP writes in <0.5ms and WinRT BitmapDecoder decodes it natively
                ok = cv2.imwrite(self._tmp_img, work)
                if not ok:
                    return []
                self._proc.stdin.write(self._tmp_img + "\n")
                self._proc.stdin.flush()
                raw = self._proc.stdout.readline().strip()
                if not raw:
                    return []
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    parsed = [parsed] if "words" in parsed else []
                if not isinstance(parsed, list):
                    return []
            except Exception:
                self._terminate_unlocked()
                return []

        # Map coordinates back to original crop scale
        inv = 1.0 / scale
        lines: List[Dict[str, Any]] = []
        for entry in parsed:
            words = entry.get("words") or []
            if isinstance(words, dict):
                words = [words]
            mapped_words = []
            for w in words:
                mapped_words.append(
                    {
                        "text": str(w.get("text", "")),
                        "x": int(round(w.get("x", 0) * inv)),
                        "y": int(round(w.get("y", 0) * inv)),
                        "w": max(1, int(round(w.get("w", 1) * inv))),
                        "h": max(1, int(round(w.get("h", 1) * inv))),
                    }
                )
            lines.append({"line": str(entry.get("line", "")), "words": mapped_words})
        return lines

    def find_keywords(
        self,
        img_bgr: np.ndarray,
        keywords: Sequence[str],
        upscale: float = 1.5,
    ) -> List[OcrSpan]:
        """Find all spans in `img_bgr` matching any keyword (handles CJK char-splitting)."""
        if not keywords:
            return []
        lines = self.recognize_bgr(img_bgr, upscale=upscale)
        norm_kws = [_normalize_for_match(k) for k in keywords if k.strip()]
        norm_kws = [k for k in norm_kws if k]
        hits: List[OcrSpan] = []

        for line in lines:
            words = line.get("words") or []
            if not words:
                continue
            # Build character-to-word mapping for exact substring bounding-box union
            joined_chars: List[str] = []
            char_word_idx: List[int] = []
            for wi, w in enumerate(words):
                t = _normalize_for_match(w["text"])
                for ch in t:
                    joined_chars.append(ch)
                    char_word_idx.append(wi)
            joined = "".join(joined_chars)
            if not joined:
                continue

            for kw in norm_kws:
                start = joined.find(kw)
                if start == -1:
                    continue
                end = start + len(kw) - 1
                w_indices = set(char_word_idx[start : end + 1])
                xs = [words[i]["x"] for i in w_indices]
                ys = [words[i]["y"] for i in w_indices]
                x2s = [words[i]["x"] + words[i]["w"] for i in w_indices]
                y2s = [words[i]["y"] + words[i]["h"] for i in w_indices]
                x1, y1 = min(xs), min(ys)
                x2, y2 = max(x2s), max(y2s)
                hits.append(OcrSpan(text=kw, x=x1, y=y1, w=max(1, x2 - x1), h=max(1, y2 - y1)))
                break  # one hit per OCR line is plenty
        return hits


class TemplateMatcher:
    """Fast multi-scale OpenCV template matcher with file-mtime cache."""

    def __init__(self) -> None:
        self._cache: Dict[str, Tuple[float, np.ndarray, np.ndarray]] = {}
        self._lock = threading.Lock()

    def _load(self, name: str) -> Optional[Tuple[np.ndarray, np.ndarray]]:
        path = template_path(name)
        if not os.path.exists(path):
            return None
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None

        with self._lock:
            cached = self._cache.get(path)
            if cached and cached[0] == mtime:
                return cached[1], cached[2]

        # Read unicode-safe file paths on Windows using numpy fromfile
        try:
            data = np.fromfile(path, dtype=np.uint8)
            bgr = cv2.imdecode(data, cv2.IMREAD_COLOR)
            if bgr is None or bgr.size == 0:
                return None
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            with self._lock:
                self._cache[path] = (mtime, bgr, gray)
            return bgr, gray
        except Exception:
            return None

    def has_template(self, name: str) -> bool:
        return os.path.exists(template_path(name))

    def match(
        self,
        crop_bgr: np.ndarray,
        name: str,
        threshold: float = 0.78,
        scales: Sequence[float] = (1.0, 0.92, 1.08, 0.85, 1.15),
    ) -> Optional[Tuple[int, int, int, int, float]]:
        """Return (x, y, w, h, score) in `crop_bgr` coordinates if matched (color-aware BGR)."""
        loaded = self._load(name)
        if loaded is None or crop_bgr is None or crop_bgr.size == 0:
            return None
        tpl_bgr, _ = loaded
        ch, cw = crop_bgr.shape[:2]
        th0, tw0 = tpl_bgr.shape[:2]

        best_score = -1.0
        best_box = (0, 0, 0, 0)

        for s in scales:
            tw = int(round(tw0 * s))
            th = int(round(th0 * s))
            if tw < 8 or th < 8 or tw > cw or th > ch:
                continue
            tpl = (
                tpl_bgr
                if abs(s - 1.0) < 1e-3
                else cv2.resize(tpl_bgr, (tw, th), interpolation=cv2.INTER_AREA if s < 1.0 else cv2.INTER_CUBIC)
            )
            res = cv2.matchTemplate(crop_bgr, tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val > best_score:
                best_score = float(max_val)
                best_box = (max_loc[0], max_loc[1], tw, th)
                # Fast exit if native scale already matched very strongly
                if abs(s - 1.0) < 1e-3 and best_score >= max(threshold + 0.08, 0.88):
                    break

        if best_score >= threshold:
            return best_box[0], best_box[1], best_box[2], best_box[3], best_score
        return None

    def match_all(
        self,
        crop_bgr: np.ndarray,
        name: str,
        threshold: float = 0.74,
        scales: Sequence[float] = (1.0, 0.90, 1.10),
        min_distance_px: int = 22,
        max_hits: int = 40,
    ) -> List[Tuple[int, int, int, int, float]]:
        """Find ALL non-overlapping occurrences of template `name` via color-aware multi-scale NMS."""
        loaded = self._load(name)
        if loaded is None or crop_bgr is None or crop_bgr.size == 0:
            return []
        tpl_bgr, _ = loaded
        ch, cw = crop_bgr.shape[:2]
        th0, tw0 = tpl_bgr.shape[:2]

        raw_hits: List[Tuple[int, int, int, int, float]] = []
        for s in scales:
            tw = int(round(tw0 * s))
            th = int(round(th0 * s))
            if tw < 8 or th < 8 or tw > cw or th > ch:
                continue
            tpl = (
                tpl_bgr
                if abs(s - 1.0) < 1e-3
                else cv2.resize(
                    tpl_bgr,
                    (tw, th),
                    interpolation=cv2.INTER_AREA if s < 1.0 else cv2.INTER_CUBIC,
                )
            )
            res = cv2.matchTemplate(crop_bgr, tpl, cv2.TM_CCOEFF_NORMED)
            ys, xs = np.where(res >= threshold)
            if len(xs) == 0:
                continue
            scores = res[ys, xs]
            order = np.argsort(scores)[::-1]
            # Limit per-scale candidates before NMS for speed
            for idx in order[:200]:
                raw_hits.append((int(xs[idx]), int(ys[idx]), tw, th, float(scores[idx])))

        # Greedy Non-Maximum Suppression by center distance
        raw_hits.sort(key=lambda item: item[4], reverse=True)
        kept: List[Tuple[int, int, int, int, float]] = []
        min_d2 = max(10, min_distance_px) ** 2
        for x, y, w, h, sc in raw_hits:
            cx, cy = x + w // 2, y + h // 2
            too_close = False
            for kx, ky, kw, kh, _ in kept:
                kcx, kcy = kx + kw // 2, ky + kh // 2
                if (cx - kcx) ** 2 + (cy - kcy) ** 2 < min_d2:
                    too_close = True
                    break
            if not too_close:
                kept.append((x, y, w, h, sc))
                if len(kept) >= max_hits:
                    break
        return kept


def crop_roi(frame: np.ndarray, roi: Sequence[float]) -> Tuple[np.ndarray, int, int]:
    """Crop normalized [x1, y1, x2, y2] from frame. Returns (crop, ox, oy)."""
    h, w = frame.shape[:2]
    x1 = max(0, min(w - 1, int(round(roi[0] * w))))
    y1 = max(0, min(h - 1, int(round(roi[1] * h))))
    x2 = max(x1 + 1, min(w, int(round(roi[2] * w))))
    y2 = max(y1 + 1, min(h, int(round(roi[3] * h))))
    return frame[y1:y2, x1:x2], x1, y1


class VisionDetector:
    """Unified detector combining fast OpenCV templates and Windows Native OCR."""

    def __init__(self) -> None:
        self.ocr = WinOcrEngine()
        self.templates = TemplateMatcher()

    def close(self) -> None:
        self.ocr.close()

    def find_target(
        self,
        frame_bgr: np.ndarray,
        roi: Sequence[float],
        template_name: Optional[str] = None,
        keywords: Optional[Sequence[str]] = None,
        use_template: bool = True,
        use_ocr: bool = True,
        threshold: float = 0.78,
        ocr_upscale: float = 1.5,
    ) -> DetectionResult:
        """Detect a UI target within `roi` using template matching first, then OCR."""
        if frame_bgr is None or frame_bgr.size == 0:
            return DetectionResult(False)
        fh, fw = frame_bgr.shape[:2]
        crop, ox, oy = crop_roi(frame_bgr, roi)

        # 1. OpenCV Template Matching (<3ms)
        if use_template and template_name and self.templates.has_template(template_name):
            m = self.templates.match(crop, template_name, threshold=threshold)
            if m is not None:
                x, y, w, h, score = m
                cx = ox + x + w // 2
                cy = oy + y + h // 2
                return DetectionResult(
                    found=True,
                    cx=cx,
                    cy=cy,
                    rx=cx / max(1, fw),
                    ry=cy / max(1, fh),
                    confidence=score,
                    source="template",
                    label=template_name,
                    bbox=(ox + x, oy + y, w, h),
                )

        # 2. Windows Native OCR (~10-15ms, zero calibration!)
        if use_ocr and keywords and self.ocr.is_available:
            spans = self.ocr.find_keywords(crop, keywords, upscale=ocr_upscale)
            if spans:
                # Pick first match (or largest/clearest)
                sp = spans[0]
                cx = ox + sp.x + sp.w // 2
                cy = oy + sp.y + sp.h // 2
                return DetectionResult(
                    found=True,
                    cx=cx,
                    cy=cy,
                    rx=cx / max(1, fw),
                    ry=cy / max(1, fh),
                    confidence=0.95,
                    source="ocr",
                    label=sp.text,
                    bbox=(ox + sp.x, oy + sp.y, sp.w, sp.h),
                )

        return DetectionResult(False)

    def save_template_from_crop(self, name: str, crop_bgr: np.ndarray) -> str:
        """Save BGR numpy crop as PNG template (unicode-path safe)."""
        path = template_path(name)
        ok, buf = cv2.imencode(".png", crop_bgr)
        if not ok:
            raise RuntimeError("Failed to encode template PNG")
        buf.tofile(path)
        return path

    def find_all_anchors(
        self,
        frame_bgr: np.ndarray,
        roi: Sequence[float] = (0.10, 0.10, 0.90, 0.88),
        template_names: Sequence[str] = ("anchor_icon", "anchor_icon_2"),
        threshold: float = 0.74,
        min_distance_px: int = 24,
    ) -> List[DetectionResult]:
        """Find all unlocked teleport anchor icons visible on the current map frame."""
        if frame_bgr is None or frame_bgr.size == 0:
            return []
        fh, fw = frame_bgr.shape[:2]
        crop, ox, oy = crop_roi(frame_bgr, roi)
        merged: List[DetectionResult] = []

        for tname in template_names:
            if not self.templates.has_template(tname):
                continue
            hits = self.templates.match_all(
                crop, tname, threshold=threshold, min_distance_px=min_distance_px
            )
            for x, y, w, h, sc in hits:
                cx = ox + x + w // 2
                cy = oy + y + h // 2
                merged.append(
                    DetectionResult(
                        found=True,
                        cx=cx,
                        cy=cy,
                        rx=cx / max(1, fw),
                        ry=cy / max(1, fh),
                        confidence=sc,
                        source="template",
                        label=tname,
                        bbox=(ox + x, oy + y, w, h),
                    )
                )

        # Deduplicate across multiple anchor template variants
        merged.sort(key=lambda d: d.confidence, reverse=True)
        deduped: List[DetectionResult] = []
        min_d2 = max(14, min_distance_px) ** 2
        for d in merged:
            if all((d.cx - k.cx) ** 2 + (d.cy - k.cy) ** 2 >= min_d2 for k in deduped):
                deduped.append(d)
        return deduped

    def find_quest_marker_on_map(
        self,
        frame_bgr: np.ndarray,
        roi: Sequence[float] = (0.08, 0.08, 0.92, 0.90),
        threshold: float = 0.74,
        use_color_fallback: bool = True,
    ) -> DetectionResult:
        """Locate the active quest icon on the world map via calibrated template or gold-hue fallback."""
        if frame_bgr is None or frame_bgr.size == 0:
            return DetectionResult(False)
        fh, fw = frame_bgr.shape[:2]

        # 1. Calibrated quest marker template(s)
        for tname in ("quest_marker", "quest_marker_2"):
            if self.templates.has_template(tname):
                det = self.find_target(
                    frame_bgr,
                    roi=roi,
                    template_name=tname,
                    keywords=None,
                    use_template=True,
                    use_ocr=False,
                    threshold=threshold,
                )
                if det.found:
                    return det

        # 2. Optional zero-calibration fallback: vivid golden/amber quest marker blob in HSV
        if use_color_fallback:
            crop, ox, oy = crop_roi(frame_bgr, roi)
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            # Vivid golden-yellow / warm orange-yellow range typical of RPG main-quest pins
            mask = cv2.inRange(hsv, np.array([17, 155, 195]), np.array([34, 255, 255]))
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            best = None
            best_score = 0.0
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if area < 90 or area > 4500:
                    continue
                x, y, w, h = cv2.boundingRect(cnt)
                aspect = w / max(1.0, float(h))
                if aspect < 0.45 or aspect > 2.2:
                    continue
                # Prefer compact diamond/circle markers closer to center
                fill_ratio = area / max(1.0, float(w * h))
                if fill_ratio < 0.28:
                    continue
                cx_c = x + w // 2
                cy_c = y + h // 2
                dist_norm = (
                    ((ox + cx_c) / max(1, fw) - 0.5) ** 2
                    + ((oy + cy_c) / max(1, fh) - 0.5) ** 2
                ) ** 0.5
                score = min(1.0, area / 600.0) * (1.2 - min(0.8, dist_norm))
                if score > best_score:
                    best_score = score
                    best = (ox + x, oy + y, w, h, ox + cx_c, oy + cy_c)
            if best is not None:
                bx, by, bw, bh, cx, cy = best
                return DetectionResult(
                    found=True,
                    cx=cx,
                    cy=cy,
                    rx=cx / max(1, fw),
                    ry=cy / max(1, fh),
                    confidence=round(min(0.85, best_score), 2),
                    source="color",
                    label="金色任务标",
                    bbox=(bx, by, bw, bh),
                )

        return DetectionResult(False)
