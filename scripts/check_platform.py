# -*- coding: utf-8 -*-
"""跨平台自检：换机器/换系统后先跑这个，确认环境能支撑整个流程。

检查项：
  操作系统 / Python / 架构
  七个必需的 Python 包
  两个模型权重是否就位
  硬链接是否可用（决定 step4 用 link 还是 copy）
  本地代理是否可用（决定模型能否下载）

用法：
    python check_platform.py [--out <输出目录>]
"""
import argparse
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as C

OK = "OK  "
WARN = "注意"
FAIL = "失败"


def line(tag, msg):
    print(f"[{tag}] {msg}", flush=True)


def check_system():
    line(OK, f"系统 {platform.system()} {platform.release()} / {platform.machine()}")
    line(OK, f"Python {platform.python_version()} ({sys.executable})")
    if sys.version_info < (3, 10):
        line(FAIL, "Python 版本过低，需要 3.10+")
        return False
    return True


def check_packages():
    import importlib
    pkgs = [
        ("numpy", "numpy"), ("cv2", "opencv-python-headless"),
        ("sklearn", "scikit-learn"), ("torch", "torch"),
        ("torchvision", "torchvision"), ("open_clip", "open-clip-torch"),
        ("facenet_pytorch", "facenet-pytorch"),
    ]
    ok = True
    for mod, pkg in pkgs:
        try:
            m = importlib.import_module(mod)
            ver = getattr(m, "__version__", "")
            line(OK, f"{pkg} {ver}".strip())
        except Exception:
            line(FAIL, f"{pkg} 未安装")
            ok = False
    return ok


def check_device():
    try:
        import torch
    except Exception:
        return
    if torch.cuda.is_available():
        line(OK, f"检测到 CUDA，可设 PHOTO_DEVICE=cuda 加速（当前默认 cpu）")
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        line(OK, "检测到 Apple MPS，可设 PHOTO_DEVICE=mps 加速 CLIP（人脸仍走 CPU）")
    if not torch.cuda.is_available() and not (mps and mps.is_available()):
        line(OK, "纯 CPU 运行，600 张约 3 分钟")


def check_models(out):
    ckpt = C.local_clip_ckpt(out)
    if os.path.exists(ckpt) and os.path.getsize(ckpt) > 100_000_000:
        line(OK, f"CLIP 权重 {os.path.getsize(ckpt)/1048576:.0f} MB")
    else:
        line(WARN, f"CLIP 权重缺失，运行 setup_env.py 下载（约 577MB）")

    torch_dir = os.path.join(os.path.expanduser("~"), ".cache", "torch", "checkpoints")
    dst = os.path.join(torch_dir, C.FACENET_FILE)
    if os.path.exists(dst) and os.path.getsize(dst) > 100_000_000:
        line(OK, f"vggface2 权重 {os.path.getsize(dst)/1048576:.0f} MB")
    else:
        line(WARN, "vggface2 权重缺失，运行 setup_env.py 下载（约 112MB）")


def check_hardlink():
    """实际测一次硬链接，决定 step4 该用 link 还是 copy。"""
    tmp = tempfile.mkdtemp(prefix="hl_")
    try:
        a = os.path.join(tmp, "a.txt")
        b = os.path.join(tmp, "b.txt")
        with open(a, "w") as f:
            f.write("x")
        try:
            os.link(a, b)
            line(OK, "硬链接可用，step4 默认 --mode link（不占额外空间）")
            return True
        except OSError as e:
            line(WARN, f"硬链接不可用（{e.strerror or e}），step4 会自动降级为复制")
            return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_cross_device(out):
    """提醒：源和输出不在同一磁盘时硬链接会失败。"""
    try:
        if os.name == "nt":
            d1 = os.path.splitdrive(os.path.abspath(out))[0].upper()
            line(OK, f"输出在 {d1 or '当前盘'}，若源目录在别的盘符，step4 会自动改为复制")
        else:
            st = os.stat(out)
            line(OK, f"输出所在设备号 {st.st_dev}，源若挂载在别的卷会自动改为复制")
    except Exception:
        pass


def check_proxy():
    """复用 setup_env 的分阶段探测：系统配置 -> 环境变量 -> 监听端口 -> 常见端口。"""
    try:
        import setup_env as S
    except Exception as e:
        line(WARN, f"无法加载代理探测模块：{e}")
        return None

    sys_p = S.system_proxy()
    env_p = S.env_proxy()
    if sys_p:
        line(OK, f"系统代理配置：{sys_p[0]}")
    if env_p:
        line(OK, f"环境变量代理：{env_p[0]}")
    if sys_p and env_p and sys_p[0] != env_p[0]:
        line(WARN, "系统配置与环境变量不一致，以下面实际可用的为准")

    p = S.find_proxy()
    if p:
        line(OK, f"实际可用代理：{p}")
    else:
        line(WARN, "未发现可用代理；若模型下载失败，用 --proxy 手动指定或 --proxy none 直连")
    return p


def check_encoding():
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    if "utf" in enc:
        line(OK, f"控制台编码 {enc}，中文输出正常")
    else:
        line(WARN, f"控制台编码 {enc}，中文可能乱码。可设 PYTHONIOENCODING=utf-8")


def main():
    ap = argparse.ArgumentParser(description="跨平台环境自检")
    ap.add_argument("--out", help="输出目录（用于检查模型权重）")
    args = ap.parse_args()

    print("=" * 56)
    print("照片分类 skill · 环境自检")
    print("=" * 56)

    ok = check_system()
    check_encoding()
    ok = check_packages() and ok
    check_device()

    out = args.out or os.path.join(os.getcwd(), "照片分类结果")
    os.makedirs(out, exist_ok=True)
    check_models(out)
    check_hardlink()
    check_cross_device(out)
    check_proxy()

    print("-" * 56)
    if ok:
        print("依赖齐全。缺模型权重就先跑 setup_env.py，然后可以直接 run_all.py")
    else:
        print("有依赖缺失，先跑：python setup_env.py --out <输出目录>")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
