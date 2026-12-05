# -*- coding: utf-8 -*-
"""轻量冒烟测试：不依赖 torch / opencv，几秒内跑完，可在 CI 和本地直接执行。

只验证「不需要模型就能确定对错」的部分：
  所有脚本能编译
  config 的路径解析、设备回退、标签加载
  step4 的跨盘链接生成、文件名净化

用法：
    python tests/smoke_test.py
"""
import os
import py_compile
import shutil
import sys
import tempfile

# Windows 英文系统的控制台编码是 cp1252，打印中文会抛 UnicodeEncodeError。
# 这里必须在任何 print 之前处理，不能依赖 config.py 里的同名逻辑
# （那个要等 import 之后才生效）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILS.append(name)


def test_compile():
    print("[1] 语法编译")
    for fn in sorted(os.listdir(SCRIPTS)):
        if not fn.endswith(".py"):
            continue
        try:
            py_compile.compile(os.path.join(SCRIPTS, fn), doraise=True)
            check(fn, True)
        except Exception as e:
            check(fn, False, str(e)[:120])


def test_config():
    print("[2] config 模块")
    import config as C

    check("默认标签非空", len(C.DEFAULT_LABELS) > 0, f"{len(C.DEFAULT_LABELS)} 类")
    check("存在人像类", any(k.startswith("人像") for k in C.DEFAULT_LABELS))
    check("SHORT 覆盖人像类",
          all(k in C.SHORT for k in C.DEFAULT_LABELS if k.startswith("人像")))

    tmp = tempfile.mkdtemp(prefix="smoke_")
    try:
        src = os.path.join(tmp, "src")
        os.makedirs(src)
        s, o = C.resolve_paths(src, None)
        check("resolve_paths 返回绝对路径", os.path.isabs(s) and os.path.isabs(o))
        check("默认输出目录已创建", os.path.isdir(o))
        check("默认输出目录名带后缀", o.endswith("_分类结果"), o)

        # 自定义 labels.json 覆盖
        import json
        with open(os.path.join(o, "labels.json"), "w", encoding="utf-8") as f:
            json.dump({"测试类": ["a test label"]}, f, ensure_ascii=False)
        got = C.load_labels(o)
        check("labels.json 生效", list(got.keys()) == ["测试类"], str(list(got.keys())))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    check("设备默认 cpu", C.get_device() == "cpu", C.get_device())

    old = os.environ.get("PHOTO_DEVICE")
    try:
        os.environ["PHOTO_DEVICE"] = "xyz"
        check("未知设备回退 cpu", C.get_device() == "cpu")
        os.environ["PHOTO_DEVICE"] = "mps"
        # 无 MPS 的机器应回退，有 MPS 的机器返回 mps，两者都算合理
        check("mps 请求有明确结果", C.get_device() in ("cpu", "mps"), C.get_device())
    finally:
        if old is None:
            os.environ.pop("PHOTO_DEVICE", None)
        else:
            os.environ["PHOTO_DEVICE"] = old


def test_step4_helpers():
    print("[3] step4 辅助函数")
    import step4_build as S

    check("safe_name 去除非法字符",
          S.safe_name('a/b\\c:d*e?f"g<h>i|j') == "a_b_c_d_e_f_g_h_i_j",
          S.safe_name('a/b\\c:d*e?f"g<h>i|j'))

    tmp = tempfile.mkdtemp(prefix="smoke_")
    try:
        out = os.path.join(tmp, "out")
        os.makedirs(out)
        inner = os.path.join(out, "a.jpg")
        open(inner, "w").close()
        href = S.link_to_source(inner, out)
        check("同目录生成相对链接", href.startswith("../"), href)

        outside = os.path.join(tempfile.gettempdir(), "x.jpg")
        href2 = S.link_to_source(outside, out)
        check("外部路径也能给出链接", href2.startswith("../") or href2.startswith("file://"),
              href2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_report_module():
    print("[4] report 模块（step4 与选片共用）")
    import config as C
    import report as R

    rows = [
        {"newname": "A_瀑布_001.jpg", "folder": "分类图片/人像/A", "person": "A",
         "shot_type": "人像_全身", "shot_conf": 0.9, "scene": "瀑布", "conf": 0.8,
         "need_review": False, "bg_uncertain": False, "src_href": "../a.jpg",
         "m": {"thumb": "t1.jpg"}, "f": {"n_face": 1}},
        {"newname": "B_山景_001.jpg", "folder": "分类图片/人像/B", "person": "B",
         "shot_type": "山景峡谷", "shot_conf": 0.2, "scene": "山景峡谷", "conf": 0.2,
         "need_review": True, "bg_uncertain": False, "src_href": "../b.jpg",
         "m": {"thumb": "t2.jpg"}, "f": {"n_face": 0}},
    ]
    h = R.build_html(rows)
    check("含分组标题", "分类图片/人像/A" in h)
    check("含待复核区块", "待复核" in h)
    check("含缩略图引用", "thumbs/t1.jpg" in h)
    # 待复核那张会在「待复核」区块和它自己的分组里各出现一次
    check("卡片数 = 分组 2 + 待复核重复 1", h.count('class="card') == 3,
          str(h.count('class="card')))
    check("缺字段不抛异常", "<div class=\"card\"" in R.build_html([{"folder": "x"}]))

    tmp = tempfile.mkdtemp(prefix="smoke_")
    try:
        st = R.write_report(rows, tmp)
        check("write_report 返回统计", st["total"] == 2 and st["review"] == 1, str(st))
        check("报告文件已写出", os.path.isfile(os.path.join(tmp, "分类报告.html")))
        check("resolve_out 接受已存在目录", os.path.isabs(C.resolve_out(tmp)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    print(f"平台 {sys.platform} / Python {sys.version.split()[0]}")
    print("=" * 50)
    test_compile()
    test_config()
    test_step4_helpers()
    test_report_module()
    print("=" * 50)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{', '.join(FAILS)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
