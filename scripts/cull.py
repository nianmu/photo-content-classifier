# -*- coding: utf-8 -*-
"""Step 5（交互）：选片 —— 在浏览器里勾选照片，移入 _已删除 或另存到指定文件夹。

为什么是本地服务而不是纯静态页：
    HTML 没有权限删改磁盘文件。勾选完要让「删除」真的发生，必须有个本地进程执行。
    这里只用标准库起一个只监听 127.0.0.1 的小服务，不引入 Flask 之类的依赖。

安全约定：
    * 只监听 127.0.0.1，不对外网开放
    * 「删除」是移动到 <输出目录>/_已删除/ 并保留原分组结构，文件仍在磁盘上，可恢复
    * 所有写操作记进撤销栈，最多回退 40 步
    * 所有路径限制在输出目录 / 用户明确选择的目标目录内，防目录穿越

跨平台：
    Windows / macOS / Linux 都能跑。选文件夹对话框按平台分支，
    都失败时前端还有手输路径的兜底。硬链接在 exFAT/FAT32 上会失败，自动降级为复制。

用法：
    python cull.py --out <分类结果目录> [--port 8765] [--no-browser]
"""
import argparse
import csv
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config as C
import report as R

HTML_FILE = os.path.join(HERE, "cull.html")
PORT_START = 8765
LOCK = threading.Lock()

# 与 step4_build.py 写出的 分类清单.csv 列名保持一致
COLS = ["新文件名", "所在目录", "人物", "拍摄类型", "拍摄类型置信度",
        "主场景", "场景置信度", "复核状态", "标签Top3", "人脸数", "脸占比",
        "清晰度", "亮度", "原文件", "拍摄日期", "大小MB"]

SCENE_ORDER = C.SCENE_ORDER


class Paths:
    """一次运行用到的所有路径，全部挂在输出目录下面。"""

    def __init__(self, out):
        self.out = out
        self.img = os.path.join(out, "分类图片")
        self.thumbs = os.path.join(out, "thumbs")
        self.trash = os.path.join(out, "_已删除")
        self.csv_main = os.path.join(out, "分类清单.csv")
        self.csv_del = os.path.join(self.trash, "已删除清单.csv")
        self.ops = os.path.join(self.trash, "_ops.json")
        self.cache = os.path.join(out, "_动图缓存")


P = None  # 运行时赋值


# ---------------- CSV 读写 ----------------

def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows):
    """写回 CSV。COLS 是标准列，但会保留数据里出现的额外列，
    这样旧版本（列名不同）的分类结果也不会在选片时丢字段。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fields = list(COLS)
    for r in rows:
        for k in r:
            if k not in fields:
                fields.append(k)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def sort_key(r):
    return (0 if r.get("人物") != "无人" else 1, r.get("人物", ""),
            SCENE_ORDER.index(r["主场景"]) if r.get("主场景") in SCENE_ORDER else 99,
            r.get("原文件", ""))


def thumb_of(r):
    base = os.path.basename(r["原文件"]).rsplit(".", 1)[0]
    return f"{r['拍摄日期']}__{base}.jpg"


def photo_path(r):
    return os.path.join(P.out, r["所在目录"].replace("/", os.sep), r["新文件名"])


def trash_path(r):
    rel = r["所在目录"].split("分类图片/", 1)[-1]
    return os.path.join(P.trash, rel.replace("/", os.sep), r["新文件名"])


def real_path(r):
    for p in (photo_path(r), trash_path(r)):
        if os.path.exists(p):
            return p
    return None


# ---------------- 实况图（Motion Photo） ----------------
# 实况 JPG 是「JPEG + 尾部挂一个 MP4」：XMP 里 MicroVideoOffset 就是视频字节数。
# 视频起点 = 文件大小 - MicroVideoOffset。切出来直接当视频流播，不落临时文件。
# 这是 Google 的通用格式，不是某家相机私有，安卓相册 / Google Photos 都认。

MOTION_CACHE = {}


def motion_info(path):
    """返回 (视频起点, 文件末尾) 或 None。按 路径+大小+mtime 缓存。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        st = os.stat(path)
        key = (path, st.st_size, int(st.st_mtime))
        if key in MOTION_CACHE:
            return MOTION_CACHE[key]
        info = None
        with open(path, "rb") as f:
            head = f.read(6000)
            m = re.search(rb'MicroVideoOffset="(\d+)"', head)
            if m:
                off = int(m.group(1))
                vs = st.st_size - off
                if 0 < vs < st.st_size - 8:
                    f.seek(vs)
                    if b'ftyp' in f.read(64):
                        info = (vs, st.st_size)
        MOTION_CACHE[key] = info
        return info
    except Exception:
        return None


def ffmpeg_path():
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in (r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
              r"C:\ffmpeg\bin\ffmpeg.exe",
              "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg",
              "/usr/bin/ffmpeg"):
        if os.path.exists(c):
            return c
    return None


def ensure_proxy(src, info, name):
    """把内嵌 HEVC 转成 1080p H.264 缓存。没有 ffmpeg 就返回 None（前端只放静态帧）。"""
    exe = ffmpeg_path()
    if not exe:
        return None
    os.makedirs(P.cache, exist_ok=True)
    out = os.path.join(P.cache, os.path.splitext(name)[0] + ".mp4")
    if os.path.exists(out) and os.path.getsize(out) > 4096:
        return out
    tmp_in = out + ".src.mp4"
    tmp_out = out + ".part.mp4"
    try:
        with open(src, "rb") as f:
            f.seek(info[0])
            data = f.read()
        with open(tmp_in, "wb") as f:
            f.write(data)
        subprocess.run(
            [exe, "-y", "-loglevel", "error", "-i", tmp_in,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-vf", "scale=-2:1080", "-c:a", "aac", "-b:a", "128k",
             "-movflags", "+faststart", tmp_out],
            timeout=240, capture_output=True)
        if os.path.exists(tmp_out) and os.path.getsize(tmp_out) > 4096:
            os.replace(tmp_out, out)
            return out
    except Exception as e:
        print(f"  转码失败 {name}: {e}", flush=True)
    finally:
        for t in (tmp_in, tmp_out):
            try:
                if os.path.exists(t):
                    os.remove(t)
            except Exception:
                pass
    return None


# ---------------- 撤销栈 ----------------

def load_ops():
    if os.path.exists(P.ops):
        try:
            return json.load(open(P.ops, encoding="utf-8"))
        except Exception:
            return []
    return []


def save_ops(ops):
    os.makedirs(P.trash, exist_ok=True)
    json.dump(ops[-40:], open(P.ops, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


# ---------------- 状态 ----------------

def pack(r):
    return {
        "n": r["新文件名"], "f": r["所在目录"], "p": r["人物"],
        "s": r["主场景"], "c": float(r["场景置信度"] or 0),
        "st": r["复核状态"], "t": thumb_of(r), "d": r["拍摄日期"],
        "mb": float(r["大小MB"] or 0), "face": int(r["人脸数"] or 0),
        "shot": r["拍摄类型"], "sc": float(r["拍摄类型置信度"] or 0),
        "mo": motion_info(real_path(r)) is not None,
    }


def state():
    rows = read_csv(P.csv_main)
    dels = read_csv(P.csv_del)
    groups = {}
    for r in rows:
        groups[r["所在目录"]] = groups.get(r["所在目录"], 0) + 1
    ops = load_ops()
    return {
        "total": len(rows),
        "photos": [pack(r) for r in rows],
        "deleted": [pack(r) for r in dels],
        "groups": [{"k": k, "n": v} for k, v in groups.items()],
        "ops": [{"id": o["id"], "label": o["label"], "t": o["t"]} for o in ops[-8:]],
        "trash_dir": P.trash,
        "ffmpeg": bool(ffmpeg_path()),
    }


# ---------------- 报告同步 ----------------

def regen_report():
    """让静态报告跟上当前台账，避免两份数据打架。"""
    try:
        rows = read_csv(P.csv_main)
        items = []
        for r in rows:
            items.append({
                "newname": r["新文件名"], "folder": r["所在目录"], "person": r["人物"],
                "shot_type": r["拍摄类型"],
                "shot_conf": float(r["拍摄类型置信度"] or 0),
                "scene": r["主场景"], "conf": float(r["场景置信度"] or 0),
                "need_review": r["复核状态"] == "待复核",
                "bg_uncertain": r["复核状态"] == "背景待定",
                "src_href": r["所在目录"] + "/" + r["新文件名"],
                "m": {"thumb": thumb_of(r)},
                "f": {"n_face": int(r["人脸数"] or 0)},
            })
        R.write_report(items, P.out)
    except Exception as e:
        print(f"  报告重建失败：{e}", flush=True)


# ---------------- 具体操作 ----------------

def do_delete(names):
    rows = read_csv(P.csv_main)
    dels = read_csv(P.csv_del)
    want = set(names)
    hit = [r for r in rows if r["新文件名"] in want]
    if not hit:
        return {"ok": False, "msg": "没有匹配到照片"}

    moved = []
    for r in hit:
        src, dst = photo_path(r), trash_path(r)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            if os.path.exists(dst):
                os.remove(dst)
            shutil.move(src, dst)
            moved.append(r)
        except Exception as e:
            print(f"  移动失败 {src}: {e}", flush=True)

    if not moved:
        return {"ok": False, "msg": "文件移动失败"}

    mv = {r["新文件名"] for r in moved}
    write_csv(P.csv_main, [r for r in rows if r["新文件名"] not in mv])
    write_csv(P.csv_del, dels + moved)

    ops = load_ops()
    ops.append({"id": int(time.time() * 1000), "action": "delete",
                "t": time.strftime("%m-%d %H:%M:%S"),
                "label": f"移入已删除 {len(moved)} 张", "items": moved})
    save_ops(ops)
    return {"ok": True, "msg": f"已移入 _已删除：{len(moved)} 张", "n": len(moved)}


def do_restore(names):
    dels = read_csv(P.csv_del)
    rows = read_csv(P.csv_main)
    want = set(names)
    hit = [r for r in dels if r["新文件名"] in want]
    if not hit:
        return {"ok": False, "msg": "没有匹配到已删除照片"}

    back = []
    for r in hit:
        src, dst = trash_path(r), photo_path(r)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            if os.path.exists(dst):
                os.remove(dst)
            shutil.move(src, dst)
            back.append(r)
        except Exception as e:
            print(f"  恢复失败 {src}: {e}", flush=True)

    if not back:
        return {"ok": False, "msg": "文件恢复失败"}

    bv = {r["新文件名"] for r in back}
    write_csv(P.csv_del, [r for r in dels if r["新文件名"] not in bv])
    write_csv(P.csv_main, sorted(rows + back, key=sort_key))

    ops = load_ops()
    ops.append({"id": int(time.time() * 1000), "action": "restore",
                "t": time.strftime("%m-%d %H:%M:%S"),
                "label": f"恢复 {len(back)} 张", "items": back})
    save_ops(ops)
    return {"ok": True, "msg": f"已恢复：{len(back)} 张", "n": len(back)}


def do_export(names, target, keep_tree=False):
    target = (target or "").strip().strip('"').strip("'")
    if not target:
        return {"ok": False, "msg": "请先选择目标文件夹"}
    try:
        os.makedirs(target, exist_ok=True)
    except Exception as e:
        return {"ok": False, "msg": f"目标文件夹无法创建：{e}"}

    rows = read_csv(P.csv_main)
    want = set(names)
    hit = [r for r in rows if r["新文件名"] in want]
    if not hit:
        return {"ok": False, "msg": "没有匹配到照片"}

    done, skip, size = [], 0, 0.0
    for r in hit:
        src = photo_path(r)
        if not os.path.exists(src):
            skip += 1
            continue
        if keep_tree:
            rel = r["所在目录"].split("分类图片/", 1)[-1].replace("/", os.sep)
            out_dir = os.path.join(target, rel)
        else:
            out_dir = target
        os.makedirs(out_dir, exist_ok=True)
        dst = os.path.join(out_dir, r["新文件名"])
        if os.path.exists(dst):
            skip += 1
            continue
        try:
            shutil.copy2(src, dst)
            done.append({"name": r["新文件名"], "dst": dst})
            size += float(r["大小MB"] or 0)
        except Exception as e:
            print(f"  复制失败 {src}: {e}", flush=True)
            skip += 1

    if not done:
        return {"ok": False, "msg": f"没有复制成功（{skip} 张跳过：已存在或源文件缺失）"}

    ops = load_ops()
    ops.append({"id": int(time.time() * 1000), "action": "export",
                "t": time.strftime("%m-%d %H:%M:%S"),
                "label": f"复制到 {os.path.basename(target) or target} · {len(done)} 张",
                "target": target, "items": done})
    save_ops(ops)
    msg = f"已复制 {len(done)} 张到 {target}"
    if skip:
        msg += f"，{skip} 张跳过（重名或源文件缺失）"
    return {"ok": True, "msg": msg, "n": len(done), "mb": round(size, 1)}


def do_undo():
    ops = load_ops()
    if not ops:
        return {"ok": False, "msg": "没有可撤销的操作"}
    op = ops.pop()
    act = op["action"]

    if act in ("delete", "restore"):
        if act == "delete":
            for it in op["items"]:
                src, dst = trash_path(it), photo_path(it)
                if os.path.exists(src):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(src, dst)
            dels = read_csv(P.csv_del)
            names = {it["新文件名"] for it in op["items"]}
            write_csv(P.csv_del, [r for r in dels if r["新文件名"] not in names])
            write_csv(P.csv_main, sorted(read_csv(P.csv_main) + op["items"], key=sort_key))
        else:
            for it in op["items"]:
                src, dst = photo_path(it), trash_path(it)
                if os.path.exists(src):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(src, dst)
            rows = read_csv(P.csv_main)
            names = {it["新文件名"] for it in op["items"]}
            write_csv(P.csv_main, [r for r in rows if r["新文件名"] not in names])
            write_csv(P.csv_del, read_csv(P.csv_del) + op["items"])

    elif act == "export":
        removed = 0
        for it in op["items"]:
            try:
                if os.path.exists(it["dst"]):
                    os.remove(it["dst"])
                    removed += 1
            except Exception as e:
                print(f"  撤销删除失败 {it['dst']}: {e}", flush=True)
        op["label"] = f"删除复制件 {removed} 张"
    else:
        return {"ok": False, "msg": "未知操作"}

    save_ops(ops)
    return {"ok": True, "msg": f"已撤销「{op['label']}」"}


def pick_folder():
    """调起系统原生文件夹选择框。三条平台分支都失败时返回空串，前端退化为手输。"""
    title = "选择另存的目标文件夹"
    try:
        if sys.platform == "win32":
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms | Out-Null;"
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                f"$d.Description='{title}';"
                "$d.ShowNewFolderButton=$true;"
                "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK)"
                "{Write-Output $d.SelectedPath}"
            )
            for exe in ("powershell", "pwsh"):
                try:
                    p = subprocess.run([exe, "-NoProfile", "-STA", "-Command", ps],
                                       capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=300)
                    got = (p.stdout or "").strip()
                    if got and os.path.isdir(got):
                        return got
                except Exception:
                    continue
        elif sys.platform == "darwin":
            p = subprocess.run(
                ["osascript", "-e",
                 f'POSIX path of (choose folder with prompt "{title}")'],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=300)
            got = (p.stdout or "").strip().rstrip("/")
            if got and os.path.isdir(got):
                return got
        else:
            for cmd in (["zenity", "--file-selection", "--directory", f"--title={title}"],
                        ["kdialog", "--getexistingdirectory"]):
                if not shutil.which(cmd[0]):
                    continue
                try:
                    p = subprocess.run(cmd, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=300)
                    got = (p.stdout or "").strip()
                    if got and os.path.isdir(got):
                        return got
                except Exception:
                    continue
    except Exception as e:
        print(f"  文件夹选择失败：{e}", flush=True)
    return ""


# ---------------- HTTP ----------------

class Handler(BaseHTTPRequestHandler):
    server_version = "PhotoCull/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _safe_under(self, base, rel):
        p = os.path.abspath(os.path.join(base, rel))
        try:
            return p if os.path.abspath(base) == os.path.commonpath([base, p]) else None
        except ValueError:
            return None

    def _send_slice(self, path, start, end, ctype):
        """发送 [start, end) 这一段字节，支持 Range（浏览器拖进度条要用）。"""
        total = end - start
        s, e, partial = start, end - 1, False
        rng = self.headers.get("Range") or ""
        if rng.startswith("bytes="):
            a, _, b = rng[6:].split(",")[0].partition("-")
            try:
                if a.strip() == "":
                    s = max(start, end - int(b))
                else:
                    s = start + int(a)
                    if b.strip():
                        e = start + int(b)
                partial = True
            except ValueError:
                s, e, partial = start, end - 1, False
            s = max(start, min(s, end - 1))
            e = max(s, min(e, end - 1))
        length = e - s + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range", f"bytes {s}-{e}/{total}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(s)
                left = length
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except Exception:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        path, q = u.path, parse_qs(u.query)

        if path in ("/", "/index.html"):
            if not os.path.exists(HTML_FILE):
                return self._send(500, "缺少 cull.html", "text/plain; charset=utf-8")
            return self._send(200, open(HTML_FILE, "rb").read(),
                              "text/html; charset=utf-8")

        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")

        if path == "/api/state":
            with LOCK:
                return self._json(state())

        if path.startswith("/thumbs/"):
            name = unquote(path[len("/thumbs/"):])
            p = self._safe_under(P.thumbs, name)
            if p and os.path.isfile(p):
                return self._send(200, open(p, "rb").read(), "image/jpeg")
            return self._send(404, b"", "image/jpeg")

        if path.startswith("/orig/"):
            name = unquote(path[len("/orig/"):])
            with LOCK:
                rows = read_csv(P.csv_main) + read_csv(P.csv_del)
            hit = next((r for r in rows if r["新文件名"] == name), None)
            if hit:
                p = real_path(hit)
                if p:
                    info = motion_info(p)
                    if info:
                        # 实况图只发 JPEG 段，别把内嵌的几十 MB 视频一起传
                        return self._send(200, open(p, "rb").read(info[0]), "image/jpeg")
                    return self._send(200, open(p, "rb").read(), "image/jpeg")
            return self._send(404, b"", "image/jpeg")

        if path.startswith("/motion/"):
            name = unquote(path[len("/motion/"):])
            with LOCK:
                rows = read_csv(P.csv_main) + read_csv(P.csv_del)
            hit = next((r for r in rows if r["新文件名"] == name), None)
            if not hit:
                return self._send(404, b"", "video/mp4")
            p = real_path(hit)
            info = motion_info(p) if p else None
            if not info:
                return self._send(404, b"", "video/mp4")
            if (q.get("f") or [""])[0] == "h264":
                proxy = ensure_proxy(p, info, name)
                if proxy:
                    return self._send_slice(proxy, 0, os.path.getsize(proxy), "video/mp4")
                return self._send(503, b"", "video/mp4")
            return self._send_slice(p, info[0], info[1], "video/mp4")

        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._json({"ok": False, "msg": "请求体解析失败"})

        with LOCK:
            if u.path == "/api/delete":
                r = do_delete(body.get("names") or [])
            elif u.path == "/api/restore":
                r = do_restore(body.get("names") or [])
            elif u.path == "/api/export":
                r = do_export(body.get("names") or [], body.get("target", ""),
                              bool(body.get("keep_tree")))
            elif u.path == "/api/undo":
                r = do_undo()
            elif u.path == "/api/pickdir":
                r = {"ok": True, "path": pick_folder()}
            else:
                return self._json({"ok": False, "msg": "未知接口"}, 404)
            if r.get("ok") and u.path in ("/api/delete", "/api/restore", "/api/undo"):
                regen_report()
            r["state"] = state()
            return self._json(r)


def free_port(start):
    for p in range(start, start + 40):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def main():
    ap = argparse.ArgumentParser(description="选片：勾选后移入 _已删除 或另存到文件夹")
    C.add_common_args(ap)
    ap.add_argument("--port", type=int, default=PORT_START, help="起始端口，被占用则往后找")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    out = C.resolve_out(args.out)
    global P
    P = Paths(out)

    if not os.path.exists(P.csv_main):
        sys.exit(f"找不到 {P.csv_main}\n请先运行 step4_build.py 生成分类结果")
    if not os.path.isdir(P.thumbs):
        sys.exit(f"找不到缩略图目录 {P.thumbs}，请先运行 step1_thumbs.py")
    os.makedirs(P.trash, exist_ok=True)

    port = free_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)

    print(f"选片工具已启动：{url}")
    print(f"分类目录：{out}")
    print(f"删除的照片会移到：{P.trash}")
    if not ffmpeg_path():
        print("提示：未检测到 ffmpeg，实况图只能看静态帧（不影响其它功能）")
    print("关闭这个窗口即停止服务。\n", flush=True)

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
