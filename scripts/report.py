# -*- coding: utf-8 -*-
"""分类报告的 HTML 生成，供 step4_build.py 与 cull.py 共用。

为什么单独拆出来：分类跑完要出一份报告，选片删完/恢复完也要让报告跟上，
两处必须用同一套版式，否则同一批照片会出现两份长得不一样的报告。

调用方只需要提供 rows，每行是下面这个形状（字段缺失会按默认值处理）：

    {
      "newname":   "A_瀑布_001.jpg",
      "folder":    "分类图片/人像/A",      # 分组依据
      "person":    "A",
      "shot_type": "人像_全身",
      "shot_conf": 0.86,
      "scene":     "瀑布",
      "conf":      0.78,
      "need_review":   False,             # 连拍摄类型都不确定
      "bg_uncertain":  False,             # 人像已确定，只是背景分低
      "src_href":  "../原图/x.jpg",       # 点开看原图的链接
      "m": {"thumb": "20260818__x.jpg"},  # 缩略图文件名
      "f": {"n_face": 1},                 # 人脸数，仅用于展示
    }

用法：
    import report
    report.write_report(rows, out_dir)
"""
import collections
import html
import os

import config as C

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


def card_html(r):
    """单张照片的卡片。字段缺失时退化为空值，不抛异常。"""
    m = r.get("m") or {}
    f = r.get("f") or {}
    thumb = "thumbs/" + html.escape(m.get("thumb", ""))
    if r.get("need_review"):
        cls, badge = "card review", f'<span class="badge">待复核 {r.get("shot_conf", 0):.2f}</span>'
    elif r.get("bg_uncertain"):
        cls, badge = "card bgq", '<span class="badge q">背景待定</span>'
    else:
        cls, badge = "card", ""
    faces = f.get("n_face", 0)
    face_txt = f" · 脸{faces}" if faces else ""
    return (
        f'<div class="{cls}">'
        f'<a href="{html.escape(r.get("src_href", ""))}" target="_blank">'
        f'<img loading="lazy" src="{thumb}"></a>'
        f'<div class="cap"><div class="nm">{html.escape(r.get("newname", ""))}{badge}</div>'
        f'<div class="tg">{html.escape(r.get("shot_type", ""))} {r.get("shot_conf", 0):.2f}'
        f' · {html.escape(r.get("scene", ""))} {r.get("conf", 0):.2f}{face_txt}</div></div></div>'
    )


def build_html(rows):
    """把 rows 拼成完整的 HTML 字符串。"""
    groups = collections.OrderedDict()
    for r in rows:
        groups.setdefault(r.get("folder", ""), []).append(r)

    rev_rows = sorted([r for r in rows if r.get("need_review")],
                      key=lambda x: x.get("shot_conf", 0))
    bgq_rows = sorted([r for r in rows if r.get("bg_uncertain")],
                      key=lambda x: x.get("conf", 0))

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
        parts.extend(card_html(r) for r in rev_rows)
        parts.append("</div></section>")

    if bgq_rows:
        parts.append(f'<section id="背景待定" class="bgqbox">'
                     f'<h2>背景待定 · 人像已确定，但背景场景分 &lt; {C.SCENE_CONF_MIN:.2f}</h2>'
                     f'<div class="meta">{len(bgq_rows)} 张。自拍背景本就虚化，'
                     f'地点不确定属于正常，不影响人物分组</div><div class="grid">')
        parts.extend(card_html(r) for r in bgq_rows)
        parts.append("</div></section>")

    for g, items in groups.items():
        parts.append(f'<section id="{html.escape(g)}"><h2>{html.escape(g)}</h2>'
                     f'<div class="meta">{len(items)} 张</div><div class="grid">')
        parts.extend(card_html(r) for r in items)
        parts.append("</div></section>")

    parts.append("</body></html>")
    return "".join(parts)


def write_report(rows, out_dir, filename="分类报告.html"):
    """生成报告文件，返回统计信息 {path, total, review, bgq}。"""
    path = os.path.join(out_dir, filename)
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_html(rows))
    return {
        "path": path,
        "total": len(rows),
        "review": sum(1 for r in rows if r.get("need_review")),
        "bgq": sum(1 for r in rows if r.get("bg_uncertain")),
    }
