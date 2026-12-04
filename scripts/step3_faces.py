# -*- coding: utf-8 -*-
"""Step 3：人脸检测 + 特征提取 + 聚类，把同一个人归到一堆。

流程：MTCNN 找脸 -> 取最大那张脸 -> InceptionResnetV1 出 512 维特征
-> 余弦距离层次聚类 -> 按簇大小排序编号（A/B/C...）。

局限（必须提前告诉用户）：
侧脸、背影、戴口罩、墨镜、远景小脸会漏检或分错。纯背影和剪影根本没有人脸，
只能进「无人」或场景类，进不了人物簇。

一个已知坑：MTCNN 对裁切后的区域做对齐时，如果脸框贴边或过小，
会返回空张量导致 torch.cat 报错。这里做了降级——裁切失败就退回整图检测。

用法：
    python step3_faces.py --src <图片目录> --out <输出目录>
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import torch
from PIL import Image
from facenet_pytorch import MTCNN, InceptionResnetV1
from sklearn.cluster import AgglomerativeClustering

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as C


def main():
    ap = argparse.ArgumentParser(description="人脸检测与聚类")
    C.add_common_args(ap)
    args = ap.parse_args()
    _, out = C.resolve_paths(args.src, args.out)

    thumb_dir = os.path.join(out, "thumbs")
    meta_path = os.path.join(out, "step1_meta.json")
    if not os.path.exists(meta_path):
        sys.exit("缺少 step1_meta.json，请先运行 step1_thumbs.py")
    meta = json.load(open(meta_path, encoding="utf-8"))

    torch.set_num_threads(max(1, (os.cpu_count() or 2) - 1))
    # 人脸检测固定用 CPU：MTCNN 里有些算子在 MPS/CUDA 上不兼容，
    # 换设备省下的那点时间不值得冒报错的风险。
    mtcnn = MTCNN(keep_all=True, select_largest=False, min_face_size=40,
                  thresholds=[0.6, 0.7, 0.7], factor=0.85, device="cpu")
    resnet = InceptionResnetV1(pretrained="vggface2").eval()

    faces = []
    t0 = time.time()
    fail = 0

    for i, m in enumerate(meta, 1):
        p = os.path.join(thumb_dir, m["thumb"])
        rec = {"thumb": m["thumb"], "n_face": 0, "emb": None,
               "area": 0.0, "box": None, "det": 0.0}
        try:
            im = Image.open(p).convert("RGB")
            boxes, probs = mtcnn.detect(im)
            n = 0 if boxes is None else len(boxes)
            rec["n_face"] = n
            if n > 0:
                areas = [(b[2] - b[0]) * (b[3] - b[1]) for b in boxes]
                k = int(np.argmax(areas))
                b = boxes[k]
                W, H = im.size
                rec["area"] = round(float(areas[k] / (W * H)), 4)
                rec["box"] = [float(v) for v in b]
                rec["det"] = round(float(probs[k]), 3)

                crop = im.crop((max(0, b[0]), max(0, b[1]),
                                min(W, b[2]), min(H, b[3])))
                emb = None
                if crop.size[0] > 20 and crop.size[1] > 20:
                    for candidate in (crop, im):
                        try:
                            t = mtcnn(candidate)
                        except Exception:
                            t = None
                        if t is not None and t.numel() > 0:
                            with torch.no_grad():
                                e = resnet(t).numpy()[0]
                            e = e / (np.linalg.norm(e) + 1e-9)
                            emb = [round(float(v), 5) for v in e]
                            break
                rec["emb"] = emb
        except Exception as e:
            fail += 1
            print(f"FAIL {m['thumb']} {e}", flush=True)
        faces.append(rec)
        if i % 100 == 0:
            print(f"  {i}/{len(meta)}  {time.time()-t0:.0f}s", flush=True)

    idx = [i for i, f in enumerate(faces) if f["emb"] is not None]
    print(f"有可用人脸的图片：{len(idx)} / {len(faces)}（检测异常 {fail} 张）", flush=True)

    labels = [-1] * len(faces)
    clusters = []
    if len(idx) >= 2:
        X = np.array([faces[i]["emb"] for i in idx], dtype=np.float32)
        ac = AgglomerativeClustering(n_clusters=None, metric="cosine",
                                     linkage="average",
                                     distance_threshold=C.DIST_THRESHOLD)
        lab = ac.fit_predict(X)
        for pos, i in enumerate(idx):
            labels[i] = int(lab[pos])
        # 按簇大小重排，大的编号靠前
        uniq, cnt = np.unique(lab, return_counts=True)
        order = [int(u) for u in uniq[np.argsort(-cnt)]]
        remap = {u: k for k, u in enumerate(order)}
        labels = [remap[l] if l >= 0 else -1 for l in labels]
        clusters = [{"id": k, "n": int(cnt[np.where(uniq == u)[0][0]])}
                    for k, u in enumerate(order)]

    for i, f in enumerate(faces):
        f["cluster"] = labels[i]

    with open(os.path.join(out, "step3_faces.json"), "w", encoding="utf-8") as fp:
        json.dump({"faces": faces, "clusters": clusters,
                   "threshold": C.DIST_THRESHOLD}, fp, ensure_ascii=False, indent=1)

    print(f"聚类得到 {len(clusters)} 个簇，最大的几个：{[c['n'] for c in clusters[:10]]}",
          flush=True)
    print(f"完成，用时 {time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
