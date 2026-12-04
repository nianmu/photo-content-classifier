# -*- coding: utf-8 -*-
"""Step 2b：排除人像标签后重新打分，得到「这张照片在什么地方拍的」。

为什么需要单独一步：
人像照片里，「人像_全身」这类标签会吃掉 95%+ 的概率，剩下所有场景标签
都挤在 0.00x 量级。这时直接取 argmax 等于在噪声里随机挑一个。
把人像标签从候选集里剔除再重新归一化，剩下的分布才是真正的背景场景判断。

副作用要注意：人像图的场景分天然比风景图低（背景被虚化/占比小），
所以不能拿同一个阈值判断「分类对不对」——这由 step4 分级处理。

用法：
    python step2b_scene.py --src <图片目录> --out <输出目录>
"""
import argparse
import collections
import json
import os
import sys
import time

import numpy as np
import torch
import open_clip
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as C

PORTRAIT_PREFIX = "人像"


def main():
    ap = argparse.ArgumentParser(description="场景专用打分（排除人像标签）")
    C.add_common_args(ap)
    args = ap.parse_args()
    _, out = C.resolve_paths(args.src, args.out)
    C.setup_hf_env(out)

    labels = C.load_labels(out)
    scene_labels = {k: v for k, v in labels.items() if not k.startswith(PORTRAIT_PREFIX)}
    if not scene_labels:
        sys.exit("标签里除了人像没有其他类别，无法判断场景")
    print(f"场景标签 {len(scene_labels)} 类（已排除 {len(labels)-len(scene_labels)} 个人像类）",
          flush=True)

    thumb_dir = os.path.join(out, "thumbs")
    meta_path = os.path.join(out, "step1_meta.json")
    if not os.path.exists(meta_path):
        sys.exit("缺少 step1_meta.json，请先运行 step1_thumbs.py")
    meta = json.load(open(meta_path, encoding="utf-8"))

    dev = C.get_device()
    print(f"CLIP 推理设备：{dev}", flush=True)
    ckpt = C.local_clip_ckpt(out)
    model, _, preprocess = open_clip.create_model_and_transforms(
        C.CLIP_MODEL,
        pretrained=ckpt if os.path.exists(ckpt) else C.CLIP_PRETRAINED,
        device=dev)
    model.eval()
    tokz = open_clip.get_tokenizer(C.CLIP_MODEL)

    texts, owners = [], []
    for name, prompts in scene_labels.items():
        for p in prompts:
            for tpl in C.PROMPT_TPL:
                texts.append(tpl.format(p))
                owners.append(name)

    with torch.no_grad():
        tf = model.encode_text(tokz(texts).to(dev))
        tf = tf / tf.norm(dim=-1, keepdim=True)

    names = list(scene_labels.keys())
    results = {}
    t0 = time.time()
    batch, paths = [], []

    def flush(batch, paths):
        if not batch:
            return
        with torch.no_grad():
            imf = model.encode_image(torch.stack(batch).to(dev))
            imf = imf / imf.norm(dim=-1, keepdim=True)
            logits = (100.0 * imf @ tf.T).float().cpu().numpy()
        for row, p in zip(logits, paths):
            per = {}
            for j, own in enumerate(owners):
                if row[j] > per.get(own, -1e9):
                    per[own] = row[j]
            vec = np.array([per[n] for n in names])
            e = np.exp(vec - vec.max())
            prob = e / e.sum()
            order = np.argsort(-prob)
            results[p] = {
                "top": [{"label": names[i], "p": round(float(prob[i]), 4)}
                        for i in order[:4]],
                "p1": round(float(prob[order[0]]), 4),
            }

    for i, m in enumerate(meta, 1):
        try:
            im = Image.open(os.path.join(thumb_dir, m["thumb"])).convert("RGB")
            batch.append(preprocess(im))
            paths.append(m["thumb"])
        except Exception as e:
            print(f"FAIL {m['thumb']} {e}", flush=True)
        if len(batch) >= C.CLIP_BATCH:
            flush(batch, paths)
            batch, paths = [], []
        if i % 200 == 0:
            print(f"  {i}/{len(meta)}  {time.time()-t0:.0f}s", flush=True)
    flush(batch, paths)

    with open(os.path.join(out, "step2b_scene.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)

    cnt = collections.Counter(v["top"][0]["label"] for v in results.values() if v["top"])
    print(f"完成 {len(results)} 张，用时 {time.time()-t0:.0f}s", flush=True)
    for k, n in cnt.most_common(12):
        print(f"  {n:4d}  {k}", flush=True)


if __name__ == "__main__":
    main()
