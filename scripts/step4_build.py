# -*- coding: utf-8 -*-
"""Step 4：合并结果 -> 建目录 + 重命名 + CSV 清单 + HTML 报告。

输出：
    分类图片/人像/<A|B|C|多人|未识别>/   认出人的按人物分组
    分类图片/场景/<场景>/                没人的按场景分组
    分类清单.csv                          每张图的完整判据
    分类报告.html                         本地画廊，待复核的置顶
    人物样张/<X>_样张.jpg                 每个字母挑一张代表脸，方便认人
    人物索引.html                         样张一览

三条设计原则：
1. 原图不动。分类目录用硬链接（同盘不占额外空间，删原图也不影响）。
2. 分数不够就别硬猜。场景分低于阈值时，文件名写「人像」而不是那个不可靠的场景，
   避免出现「A_洞穴_005」实际是花丛山坡这种误导。
3. 复核分两级。CLIP 在「自拍/全身/合影」这些近义子类上分数天然拉不开，
   不能拿单一阈值判断对错；真正该看的是场景分和「是不是连人像都没判准」。

用法：
    python step4_build.py --src <图片目录> --out <输出目录> [--mode link|copy]
"""
import argparse
import collections
import csv
import html
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as C


def safe_name(s):
    for ch in '\\/:*?"<>|':
        s = s.replace(ch, "_")
    return s


def load_json(path, default=None):
    if not os.path.exists(path):
        sys.exit(f"缺少 {os.path.basename(path)}，请先运行前面的步骤")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def link_to_source(src_abs, out):
    """生成报告里「点开看原图」的链接。

    同盘用相对路径（报告整个目录可以随便搬）。
    跨盘符时 os.path.relpath 会抛 ValueError（Windows 上源在 D、输出在 C 很常见），
    这时退回 file:// URI —— Path.as_uri() 在各平台都能正确处理。
    """
    try:
        rel = os.path.relpath(src_abs, out).replace(os.sep, "/")
        return "../" + rel
    except ValueError:
        from pathlib import Path
        return Path(src_abs).as_uri()


def card_html(r, conf_min):
    thumb = "thumbs/" + html.escape(r["m"]["thumb"])
    if r["need_review"]:
        cls, badge = "card review", f'<span class="badge">待复核 {r["shot_conf"]:.2f}</span>'
    elif r["bg_uncertain"]:
        cls, badge = "card bgq", '<span class="badge q">背景待定</span>'
    else:
        cls, badge = "card", ""
    faces = r["f"].get("n_face", 0)
    face_txt = f" · 脸{faces}" if faces else ""
    return (
        f'<div class="{cls}">'
        f'<a href="{html.escape(r["src_href"])}" target="_blank">'
        f'<img loading="lazy" src="{thumb}"></a>'
        f'<div class="cap"><div class="nm">{html.escape(r["newname"])}{badge}</div>'
        f'<div class="tg">{html.escape(r["shot_type"])} {r["shot_conf"]:.2f}'
        f' · {html.escape(r["scene"])} {r["conf"]:.2f}{face_txt}</div></div></div>'
    )


HTML_HEAD = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>照片分类报告</title><style>
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
background:#faf9f7;color:#2c2c2a}
header{padding:28px 32px;border-bottom:1px solid #e5e2db;background:#fff}
h1{font-size:20px;font-weight:500;margin:0 0 6px}
.sub{font-size:13px;color:#5f5e5a;line-height:1.6}
nav{position:sticky;top:0;z-index:9;background:#fff;border-bottom:1px solid #e5e2db;
padding:10px 32px;display:flex;gap:8px;flex-wrap:wrap}
nav a{font-size:12px;color:#185fa5;text-decoration:none;padding:4px 10px;border:1px solid #d8e6f5;
border-radius:20px;background:#f4f9fe}
nav a:hover{background:#e6f1fb}
nav a.hot{background:#FAEEDA;border-color:#EF9F27;color:#854F0B;font-weight:500}
section{padding:20px 32px}
h2{font-size:15px;font-weight:500;margin:0 0 4px}
.meta{font-size:12px;color:#888780;margin-bottom:14px;line-height:1.6}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:14px}
.card{background:#fff;border:1px solid #e5e2db;border-radius:10px;overflow:hidden}
.card img{width:100%;height:130px;object-fit:cover;display:block;background:#eee}
.card .cap{padding:7px 9px;font-size:11px;line-height:1.45}
.card .nm{color:#2c2c2a;word-break:break-all}
.card .tg{color:#888780;margin-top:2px}
.card.review{border:2px solid #EF9F27;box-shadow:0 0 0 1px #FAC775 inset}
.card.review .tg{color:#854F0B;font-weight:500}
.card.bgq{border:1px solid #D3D1C7}
.badge{display:inline-block;background:#FAEEDA;color:#854F0B;font-size:10px;
padding:1px 6px;border-radius:10px;margin-left:4px;vertical-align:middle}
.badge.q{background:#F1EFE8;color:#5F5E5A}
section.reviewbox{background:#FAEEDA;border-bottom:1px solid #EF9F27}
section.reviewbox h2{color:#633806}
section.reviewbox .meta{color:#854F0B}
section.bgqbox{background:#F1EFE8;border-bottom:1px solid #D3D1C7}
</style></head><body>
<header><h1>照片分类报告</h1>
<div class="sub">共 __TOTAL__ 张 · 拍摄类型与人物分组由 CLIP + 人脸聚类判断<br>
__REVTXT__ · __NBG__ 张背景场景待定（人像本身已确定，不影响人物分组）</div>
</header><nav>__NAV__</nav>"""


def main():
    ap = argparse.ArgumentParser(description="生成分类目录与报告")
    C.add_common_args(ap)
    ap.add_argument("--mode", default="link", choices=["link", "copy"],
                    help="link=硬链接（同盘不占空间，推荐） copy=复制")
    ap.add_argument("--no-rename-archive", action="store_true",
                    help="不归档旧分类目录（默认会重命名为 分类图片_旧_<时间>）")
    args = ap.parse_args()
    src, out = C.resolve_paths(args.src, args.out)

    meta = load_json(os.path.join(out, "step1_meta.json"))
    clip = load_json(os.path.join(out, "step2_clip.json"))
    clip2 = load_json(os.path.join(out, "step2b_scene.json"))
    fj = load_json(os.path.join(out, "step3_faces.json"))
    faces = {f["thumb"]: f for f in fj["faces"]}

    rows = []
    for m in meta:
        th = m["thumb"]
        c = clip.get(th, {"top": [], "all": {}})
        f = faces.get(th, {"n_face": 0, "cluster": -1, "area": 0.0, "det": 0.0})
        top = c["top"]
        shot_type = top[0]["label"] if top else "待定"
        shot_conf = top[0]["p"] if top else 0.0

        sc2 = clip2.get(th, {"top": [], "p1": 0})
        scene = sc2["top"][0]["label"] if sc2["top"] else "待定"
        conf = sc2["top"][0]["p"] if sc2["top"] else 0.0

        is_portrait = shot_type.startswith("人像")
        need_review = shot_conf < C.SHOT_CONF_MIN or ((not is_portrait) and conf < C.SCENE_CONF_MIN)
        bg_uncertain = is_portrait and (not need_review) and conf < C.SCENE_CONF_MIN

        # 文件名里的场景：分数不够就不硬猜
        if shot_type == "人像_自拍特写":
            filename_scene = "特写"          # 脸部特写背景全虚化
        elif conf < C.SCENE_CONF_MIN:
            filename_scene = "人像" if is_portrait else "待定"
        else:
            filename_scene = scene

        # 人物归属
        cid = f.get("cluster", -1)
        cluster_size = 0
        if cid >= 0:
            cluster_size = sum(1 for ff in faces.values() if ff.get("cluster") == cid)
        if cid >= 0 and cluster_size >= C.MIN_CLUSTER and f.get("area", 0) >= C.FACE_AREA_MIN:
            person = chr(ord("A") + cid) if cid < 26 else f"P{cid}"
        elif f.get("n_face", 0) >= 2:
            person = "多人"
        elif f.get("n_face", 0) >= 1 or is_portrait:
            person = "未识别"
        else:
            person = "无人"

        rows.append({
            "m": m, "clip": c, "f": f, "person": person,
            "scene": scene, "conf": conf, "shot_type": shot_type,
            "shot_conf": shot_conf, "need_review": need_review,
            "bg_uncertain": bg_uncertain,
            "is_person": person != "无人",
            "folder_scene": C.SHORT.get(scene, scene),
            "scene_disp": C.SHORT.get(filename_scene, filename_scene),
            "src_href": link_to_source(
                os.path.join(src, m["rel"].replace("/", os.sep)), out),
            "top3": " | ".join(f"{t['label']}:{t['p']:.2f}" for t in top[:3]),
        })

    # 编号后实际张数太少的簇降级，避免一张图也占一个字母
    real = collections.Counter(r["person"] for r in rows
                               if r["person"] not in ("无人", "未识别", "多人"))
    for r in rows:
        if r["person"] in real and real[r["person"]] < 3:
            r["person"] = "未识别"

    rows.sort(key=lambda r: (0 if r["is_person"] else 1,
                             r["person"],
                             C.SCENE_ORDER.index(r["scene"]) if r["scene"] in C.SCENE_ORDER else 99,
                             r["m"]["rel"]))

    # ---- 建目录 ----
    img_root = os.path.join(out, "分类图片")
    if os.path.isdir(img_root) and not args.no_rename_archive:
        archive = os.path.join(out, f"分类图片_旧_{time.strftime('%Y%m%d_%H%M%S')}")
        try:
            os.rename(img_root, archive)
            print(f"旧目录已归档 -> {os.path.basename(archive)}", flush=True)
        except OSError as e:
            print(f"归档失败（可忽略）：{e}", flush=True)

    seq = collections.Counter()
    link_fail = 0
    copied = 0
    cross_device = False
    for r in rows:
        folder = (os.path.join(img_root, "人像", r["person"]) if r["is_person"]
                  else os.path.join(img_root, "场景", safe_name(r["folder_scene"])))
        os.makedirs(folder, exist_ok=True)
        key = (folder, r["person"], r["scene_disp"])
        seq[key] += 1
        newname = f"{r['person']}_{r['scene_disp']}_{seq[key]:03d}.jpg"
        dst = os.path.join(folder, newname)
        src_path = os.path.join(src, r["m"]["rel"].replace("/", os.sep))
        if not os.path.exists(dst):
            try:
                if args.mode == "link":
                    os.link(src_path, dst)
                else:
                    shutil.copy2(src_path, dst)
            except OSError as e:
                # 跨磁盘/分区时硬链接不可用（Mac 上源在外接盘、输出在本地盘很常见），
                # exFAT/FAT32 也不支持硬链接。自动降级为复制，不让整个流程失败。
                msg = str(e).lower()
                link_unsupported = (
                    getattr(e, "errno", None) in (18, 1, 95)   # EXDEV / EPERM / EOPNOTSUPP
                    or "cross-device" in msg
                    or "not supported" in msg
                    or "invalid argument" in msg
                )
                if args.mode == "link" and link_unsupported:
                    cross_device = True
                    try:
                        shutil.copy2(src_path, dst)
                        copied += 1
                    except Exception as e2:
                        link_fail += 1
                        print(f"COPYFAIL {src_path} {e2}", flush=True)
                else:
                    link_fail += 1
                    print(f"LINKFAIL {src_path} {e}", flush=True)
        r["newname"] = newname
        r["folder"] = os.path.relpath(folder, out).replace(os.sep, "/")

    if cross_device:
        print("提示：源目录与输出目录不在同一磁盘，硬链接不可用，已自动改为复制"
              f"（{copied} 张）。这会占用与原图相同的空间。", flush=True)

    # ---- CSV ----
    csv_path = os.path.join(out, "分类清单.csv")
    try:
        fp = open(csv_path, "w", newline="", encoding="utf-8-sig")
    except PermissionError:
        csv_path = os.path.join(out, "分类清单_新.csv")
        print(f"分类清单.csv 被占用（可能开着 Excel），改写 {os.path.basename(csv_path)}",
              flush=True)
        fp = open(csv_path, "w", newline="", encoding="utf-8-sig")
    with fp:
        w = csv.writer(fp)
        w.writerow(["新文件名", "所在目录", "人物", "拍摄类型", "拍摄类型置信度",
                    "主场景", "场景置信度", "复核状态", "标签Top3", "人脸数",
                    "脸占比", "清晰度", "亮度", "原文件", "拍摄日期", "大小MB"])
        for r in rows:
            state = ("待复核" if r["need_review"]
                     else ("背景待定" if r["bg_uncertain"] else ""))
            w.writerow([r["newname"], r["folder"], r["person"], r["shot_type"],
                        f"{r['shot_conf']:.3f}", r["scene"], f"{r['conf']:.3f}",
                        state, r["top3"], r["f"].get("n_face", 0),
                        r["f"].get("area", 0), r["m"]["sharp"], r["m"]["bright"],
                        r["m"]["rel"], r["m"]["date"], r["m"]["mb"]])

    # ---- 人物样张 ----
    persons = [p for p in collections.Counter(
        r["person"] for r in rows if r["is_person"]).keys()
        if p not in ("无人", "未识别", "多人")]
    sample_dir = os.path.join(out, "人物样张")
    os.makedirs(sample_dir, exist_ok=True)
    samples = []
    for p in sorted(persons):
        cand = [r for r in rows if r["person"] == p]
        cand.sort(key=lambda x: (-x["f"].get("area", 0), -x["shot_conf"]))
        if not cand:
            continue
        r = cand[0]
        dst = os.path.join(sample_dir, f"{p}_样张.jpg")
        try:
            shutil.copy2(os.path.join(out, "thumbs", r["m"]["thumb"]), dst)
            samples.append((p, len([x for x in rows if x["person"] == p]), f"{p}_样张.jpg"))
        except Exception as e:
            print(f"SAMPLEFAIL {p} {e}", flush=True)

    if samples:
        cards = "".join(
            f'<div class="card"><img src="人物样张/{html.escape(fn)}">'
            f'<div class="cap"><div class="nm">{p}</div>'
            f'<div class="tg">{n} 张</div></div></div>'
            for p, n, fn in samples)
        with open(os.path.join(out, "人物索引.html"), "w", encoding="utf-8") as f:
            f.write(f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>人物索引</title><style>
body{{margin:0;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
background:#faf9f7;color:#2c2c2a;padding:28px 32px}}
h1{{font-size:18px;font-weight:500;margin:0 0 6px}}
.sub{{font-size:13px;color:#5f5e5a;margin-bottom:20px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:14px}}
.card{{background:#fff;border:1px solid #e5e2db;border-radius:10px;overflow:hidden}}
.card img{{width:100%;height:150px;object-fit:cover;display:block;background:#eee}}
.cap{{padding:7px 9px;font-size:11px;line-height:1.5}}
.nm{{font-size:13px;font-weight:500}}
.tg{{color:#888780}}
</style></head><body>
<h1>人物索引</h1>
<div class="sub">每个字母挑一张脸最大的样张，用来确认 A/B/C 分别是谁</div>
<div class="grid">{cards}</div></body></html>""")

    # ---- HTML 报告 ----
    groups = collections.OrderedDict()
    for r in rows:
        groups.setdefault(r["folder"], []).append(r)

    rev_rows = sorted([r for r in rows if r["need_review"]], key=lambda x: x["shot_conf"])
    bgq_rows = sorted([r for r in rows if r["bg_uncertain"]], key=lambda x: x["conf"])

    nav = []
    if rev_rows:
        nav.append(f'<a class="hot" href="#待复核">待复核 ({len(rev_rows)})</a>')
    if bgq_rows:
        nav.append(f'<a href="#背景待定">背景待定 ({len(bgq_rows)})</a>')
    for g in groups:
        nav.append(f'<a href="#{html.escape(g)}">{html.escape(g)} ({len(groups[g])})</a>')

    revtxt = (f'<b>{len(rev_rows)} 张待复核</b>（连拍摄类型都不确定）'
              if rev_rows else '<b>没有需要复核的图</b>')
    parts = [HTML_HEAD.replace("__NAV__", "".join(nav))
             .replace("__TOTAL__", str(len(rows)))
             .replace("__REVTXT__", revtxt)
             .replace("__NBG__", str(len(bgq_rows)))]

    if rev_rows:
        parts.append(f'<section id="待复核" class="reviewbox">'
                     f'<h2>待复核 · 拍摄类型置信度 &lt; {C.SHOT_CONF_MIN:.2f}</h2>'
                     f'<div class="meta">{len(rev_rows)} 张，按置信度从低到高排列，建议逐张确认</div>'
                     f'<div class="grid">')
        parts.extend(card_html(r, C.SCENE_CONF_MIN) for r in rev_rows)
        parts.append("</div></section>")

    if bgq_rows:
        parts.append(f'<section id="背景待定" class="bgqbox">'
                     f'<h2>背景待定 · 人像已确定，但背景场景分 &lt; {C.SCENE_CONF_MIN:.2f}</h2>'
                     f'<div class="meta">{len(bgq_rows)} 张。自拍背景本就虚化，'
                     f'地点不确定属于正常，不影响人物分组</div><div class="grid">')
        parts.extend(card_html(r, C.SCENE_CONF_MIN) for r in bgq_rows)
        parts.append("</div></section>")

    for g, items in groups.items():
        parts.append(f'<section id="{html.escape(g)}"><h2>{html.escape(g)}</h2>'
                     f'<div class="meta">{len(items)} 张</div><div class="grid">')
        parts.extend(card_html(r, C.SCENE_CONF_MIN) for r in items)
        parts.append("</div></section>")

    parts.append("</body></html>")
    with open(os.path.join(out, "分类报告.html"), "w", encoding="utf-8") as f:
        f.write("".join(parts))

    # ---- 控制台摘要 ----
    print(f"\n处理 {len(rows)} 张" + (f"，链接失败 {link_fail} 张" if link_fail else ""))
    print("人物分布：", collections.Counter(r["person"] for r in rows).most_common())
    print("场景分布：", collections.Counter(r["scene"] for r in rows).most_common(12))
    print(f"待复核 {len(rev_rows)} 张 · 背景待定 {len(bgq_rows)} 张")
    print(f"输出目录：{out}")
    print("  ├─ 分类图片/")
    print("  ├─ 分类清单.csv")
    print("  ├─ 分类报告.html")
    if samples:
        print("  └─ 人物索引.html")


if __name__ == "__main__":
    main()
