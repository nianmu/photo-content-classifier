# -*- coding: utf-8 -*-
"""Step 1：生成缩略图缓存 + 基础质量指标（只读原图，不改动）。

4K 原图平均 20MB+，后续所有模型反复读会很慢。这里统一压到长边 768 的
JPEG 缓存（约 100KB/张），顺带算出清晰度、亮度、色彩浓度，作为辅助判据。

用法：
    python step1_thumbs.py --src <图片目录> --out <输出目录>
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as C

EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")


def collect(root):
    items = []
    for dirpath, _, files in os.walk(root):
        for f in files:
            if f.lower().endswith(EXTS):
                p = os.path.join(dirpath, f)
                rel = os.path.relpath(p, root).replace(os.sep, "/")
                items.append((p, rel))
    items.sort(key=lambda x: x[1])
    return items


def make_thumb(src, dst, long_side=C.THUMB_LONG_SIDE):
    im = Image.open(src)
    try:
        im.draft("RGB", (long_side, long_side))   # JPEG 快速降采样
    except Exception:
        pass
    im = im.convert("RGB")
    w, h = im.size
    scale = long_side / max(w, h)
    if scale < 1:
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    im.save(dst, "JPEG", quality=88, optimize=True)
    return im.size


def metrics(im):
    """清晰度（拉普拉斯方差）、亮度（灰度均值）、色彩浓度（饱和度均值）。"""
    arr = cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    bright = float(gray.mean())
    small = cv2.resize(arr, (80, 45), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    colorful = float(hsv[:, :, 1].mean())
    return round(sharp, 1), round(bright, 1), round(colorful, 1)


def main():
    ap = argparse.ArgumentParser(description="生成缩略图与质量指标")
    C.add_common_args(ap)
    args = ap.parse_args()
    src, out = C.resolve_paths(args.src, args.out)
    thumb_dir = os.path.join(out, "thumbs")
    os.makedirs(thumb_dir, exist_ok=True)

    items = collect(src)
    print(f"找到 {len(items)} 张图片", flush=True)
    if not items:
        sys.exit("没有找到可处理的图片")

    rows = []
    t0 = time.time()
    for i, (p, rel) in enumerate(items, 1):
        flat = rel.replace("/", "__")
        dst = os.path.join(thumb_dir, os.path.splitext(flat)[0] + ".jpg")
        try:
            if not os.path.exists(dst):
                size = make_thumb(p, dst)
            else:
                with Image.open(dst) as t:
                    size = t.size
            sharp, bright, colorful = metrics(Image.open(dst))
            rows.append({
                "rel": rel,
                "file": os.path.basename(p),
                "date": rel.split("/")[0] if "/" in rel else "",
                "thumb": os.path.basename(dst),
                "thumb_w": size[0],
                "thumb_h": size[1],
                "mb": round(os.path.getsize(p) / 1048576, 1),
                "sharp": sharp,
                "bright": bright,
                "colorful": colorful,
            })
        except Exception as e:
            print(f"FAIL {rel} {e}", flush=True)
        if i % 100 == 0:
            print(f"  {i}/{len(items)}  {time.time()-t0:.0f}s", flush=True)

    with open(os.path.join(out, "step1_meta.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    print(f"完成 {len(rows)} 张，用时 {time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
