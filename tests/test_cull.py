# -*- coding: utf-8 -*-
"""选片服务的端到端测试：造一份合成分类结果，起服务，走完 删除/恢复/另存/撤销。

不依赖 torch / CLIP，秒级完成，可放进 CI。
用法：
    python tests/test_cull.py
"""
import csv
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")

# 系统代理会把 127.0.0.1 也带走，导致测试超时。显式禁用代理。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

COLS = ["新文件名", "所在目录", "人物", "拍摄类型", "拍摄类型置信度",
        "主场景", "场景置信度", "复核状态", "标签Top3", "人脸数", "脸占比",
        "清晰度", "亮度", "原文件", "拍摄日期", "大小MB"]

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILS.append(name)


def make_dataset(out):
    """造 6 张图：人像/A 三张、场景/山景 两张、人像/未识别 一张。"""
    from PIL import Image
    plan = [
        ("人像/A", "A_山景_001.jpg", "人像_全身", "山景峡谷", "A", 1),
        ("人像/A", "A_山景_002.jpg", "人像_全身", "山景峡谷", "A", 1),
        ("人像/A", "A_山景_003.jpg", "人像_自拍特写", "山景峡谷", "A", 1),
        ("场景/山景", "无人_山景_001.jpg", "山景峡谷", "山景峡谷", "无人", 0),
        ("场景/山景", "无人_山景_002.jpg", "山景峡谷", "山景峡谷", "无人", 0),
        ("人像/未识别", "未识别_山景_001.jpg", "人像_全身", "山景峡谷", "未识别", 1),
    ]
    rows = []
    os.makedirs(os.path.join(out, "thumbs"), exist_ok=True)
    for i, (sub, name, shot, scene, person, faces) in enumerate(plan):
        d = os.path.join(out, "分类图片", sub.replace("/", os.sep))
        os.makedirs(d, exist_ok=True)
        img = Image.new("RGB", (320, 240), (40 + i * 25, 90, 140))
        img.save(os.path.join(d, name), "JPEG", quality=80)
        thumb = f"20260101__src{i}.jpg"
        img.save(os.path.join(out, "thumbs", thumb), "JPEG", quality=80)
        rows.append({
            "新文件名": name, "所在目录": "分类图片/" + sub, "人物": person,
            "拍摄类型": shot, "拍摄类型置信度": "0.800",
            "主场景": scene, "场景置信度": "0.700",
            "复核状态": "背景待定" if i == 2 else "",
            "标签Top3": f"{shot}:0.80 | 山景峡谷:0.10", "人脸数": str(faces),
            "脸占比": "0.050", "清晰度": "100.0", "亮度": "120.0",
            "原文件": f"20260101/src{i}.jpg", "拍摄日期": "20260101", "大小MB": "0.1",
        })
    with open(os.path.join(out, "分类清单.csv"), "w", newline="",
              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def free_port(start=8790):
    for p in range(start, start + 30):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("没有空闲端口")


def req(port, path, body=None):
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data,
                               headers={"Content-Type": "application/json"})
    with OPENER.open(r, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    print(f"平台 {sys.platform} / Python {sys.version.split()[0]}")
    print("=" * 52)
    tmp = tempfile.mkdtemp(prefix="culltest_")
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    n = make_dataset(out)
    print(f"[1] 合成数据 {n} 张")

    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-u", os.path.join(SCRIPTS, "cull.py"),
         "--out", out, "--port", str(port), "--no-browser"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace")
    try:
        # 等服务起来
        ok = False
        for _ in range(60):
            try:
                st = req(port, "/api/state")
                ok = True
                break
            except Exception:
                time.sleep(0.25)
        check("服务启动", ok)
        if not ok:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            out_txt = proc.stdout.read() if proc.stdout else ""
            print("服务启动失败，输出：\n" + (out_txt or "(无)"))
            return 1

        print("[2] 初始状态")
        check("总数为 6", st["total"] == 6, str(st["total"]))
        check("分组数为 3", len(st["groups"]) == 3, str(len(st["groups"])))
        check("已删除为空", len(st["deleted"]) == 0)

        print("[3] 移入已删除")
        r = req(port, "/api/delete", {"names": ["A_山景_001.jpg", "无人_山景_001.jpg"]})
        check("删除返回成功", r["ok"], r.get("msg", ""))
        check("剩余 4 张", r["state"]["total"] == 4, str(r["state"]["total"]))
        check("已删除 2 张", len(r["state"]["deleted"]) == 2)
        gone = os.path.join(out, "_已删除", "人像", "A", "A_山景_001.jpg")
        check("文件移到 _已删除 且保留分组", os.path.exists(gone), gone)
        check("原位置已不存在",
              not os.path.exists(os.path.join(out, "分类图片", "人像", "A", "A_山景_001.jpg")))
        rep = open(os.path.join(out, "分类报告.html"), encoding="utf-8").read()
        check("报告已同步（不含已删文件）", "A_山景_001.jpg" not in rep)

        print("[4] 撤销删除")
        r = req(port, "/api/undo", {})
        check("撤销成功", r["ok"], r.get("msg", ""))
        check("恢复到 6 张", r["state"]["total"] == 6, str(r["state"]["total"]))
        check("文件回到原位",
              os.path.exists(os.path.join(out, "分类图片", "人像", "A", "A_山景_001.jpg")))

        print("[5] 另存到文件夹")
        dst = os.path.join(tmp, "picked")
        r = req(port, "/api/export",
                {"names": ["A_山景_002.jpg"], "target": dst, "keep_tree": False})
        check("另存成功", r["ok"], r.get("msg", ""))
        check("目标文件存在", os.path.exists(os.path.join(dst, "A_山景_002.jpg")))
        check("原目录未被删除",
              os.path.exists(os.path.join(out, "分类图片", "人像", "A", "A_山景_002.jpg")))

        print("[6] 撤销另存")
        r = req(port, "/api/undo", {})
        check("撤销成功", r["ok"], r.get("msg", ""))
        check("复制件已删除", not os.path.exists(os.path.join(dst, "A_山景_002.jpg")))

        print("[7] 已删除视图恢复")
        req(port, "/api/delete", {"names": ["未识别_山景_001.jpg"]})
        r = req(port, "/api/restore", {"names": ["未识别_山景_001.jpg"]})
        check("恢复成功", r["ok"], r.get("msg", ""))
        check("回到 6 张", r["state"]["total"] == 6, str(r["state"]["total"]))

        print("[8] 页面与缩略图")
        html = OPENER.open(f"http://127.0.0.1:{port}/", timeout=10).read()
        check("首页返回 HTML", b"<html" in html.lower() or b"<!doctype" in html.lower())
        t = OPENER.open(
            f"http://127.0.0.1:{port}/thumbs/20260101__src0.jpg", timeout=10).read()
        check("缩略图可访问", len(t) > 100, f"{len(t)} 字节")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    print("=" * 52)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{', '.join(FAILS)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
