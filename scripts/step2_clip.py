# -*- coding: utf-8 -*-
"""Step 2：CLIP 零样本打标（拍摄类型 + 全部标签分数）。

不用训练、不用标注，标签随时能改。同一标签写多条提示词取最高分，
再对每个标签做 softmax 得到概率。

输出 step2_clip.json：每张图的 top5 和全部标签分数。
其中 top1 主要用来判断「这是自拍/全身/合影/背影，还是纯风景」。

用法：
    python step2_clip.py --src <图片目录> --out <输出目录>
"""
import argparse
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


def build_text_features(model, tokenizer, labels, dev="cpu"):
    texts, owners = [], []
    for name, prompts in labels.items():
        for p in prompts:
            for tpl in C.PROMPT_TPL:
                texts.append(tpl.format(p))
                owners.append(name)
    with torch.no_grad():
        tf = model.encode_text(tokenizer(texts).to(dev))
        tf = tf / tf.norm(dim=-1, keepdim=True)
    return tf, owners


def main():
    ap = argparse.ArgumentParser(description="CLIP 零样本打标")
    C.add_common_args(ap)
    args = ap.parse_args()
    _, out = C.resolve_paths(args.src, args.out)
    C.setup_hf_env(out)

    labels = C.load_labels(out)
    thumb_dir = os.path.join(out, "thumbs")
    meta_path = os.path.join(out, "step1_meta.json")
    if not os.path.exists(meta_path):
        sys.exit("缺少 step1_meta.json，请先运行 step1_thumbs.py")
    meta = json.load(open(meta_path, encoding="utf-8"))

    dev = C.get_device()
    print(f"CLIP 推理设备：{dev}", flush=True)
    ckpt = C.local_clip_ckpt(out)
    if os.path.exists(ckpt):
        model, _, preprocess = open_clip.create_model_and_transforms(
            C.CLIP_MODEL, pretrained=ckpt, device=dev)
    else:
        print("未找到本地权重，尝试自动下载（可能较慢）", flush=True)
        model, _, preprocess = open_clip.create_model_and_transforms(
            C.CLIP_MODEL, pretrained=C.CLIP_PRETRAINED, device=dev)
    model.eval()
    tokenizer = open_clip.get_tokenizer(C.CLIP_MODEL)

    tf, owners = build_text_features(model, tokenizer, labels, dev)
    names = list(labels.keys())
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
                        for i in order[:5]],
                "all": {names[i]: round(float(prob[i]), 4) for i in range(len(names))},
            }

    for i, m in enumerate(meta, 1):
        p = os.path.join(thumb_dir, m["thumb"])
        try:
            im = Image.open(p).convert("RGB")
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

    with open(os.path.join(out, "step2_clip.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)

    import collections
    cnt = collections.Counter(v["top"][0]["label"] for v in results.values() if v["top"])
    print(f"完成 {len(results)} 张，用时 {time.time()-t0:.0f}s", flush=True)
    for k, n in cnt.most_common(10):
        print(f"  {n:4d}  {k}", flush=True)


if __name__ == "__main__":
    main()
