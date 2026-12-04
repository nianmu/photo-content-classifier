# -*- coding: utf-8 -*-
"""环境准备：装依赖、探代理、下模型权重。

这一步是整个流程最容易卡住的地方，原因通常不是代码，而是网络：
  - PyPI 镜像可能对 pip 的 UA 返回 403（清华源遇到过）
  - HuggingFace 官方站可能 502 或超时，要用 hf-mirror.com
  - GitHub Releases 下载可能极慢，需要本地代理
  - 系统代理端口会变（比如 7015 失效但 7897 可用）
所以这里全部自动探测，不用手动试。

用法：
    python setup_env.py --out <输出目录> [--proxy auto|none|http://127.0.0.1:7897]
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
import socket

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as C

REQUIRED = [
    ("numpy", "numpy"),
    ("cv2", "opencv-python-headless"),
    ("sklearn", "scikit-learn"),
    ("torch", "torch"),
    ("torchvision", "torchvision"),
    ("open_clip", "open-clip-torch"),
    ("facenet_pytorch", "facenet-pytorch"),
]

PYPI_MIRRORS = [
    "https://mirrors.aliyun.com/pypi/simple",
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://pypi.org/simple",
]

# 本地代理候选端口，覆盖三大平台的常见客户端：
#   Windows/macOS: Clash 7890/7891/7897, V2Ray 10809, SS 1080
#   macOS: Surge 6152, Quantumult X 1080, ShadowsocksX 1086
#   Linux: privoxy 8118, socks 9050
PROXY_CANDIDATES = [
    7897, 7890, 7891,          # Clash / ClashX / Clash Verge
    10809, 10808,              # V2RayN (Windows)
    1080, 1081, 1086, 1087,    # Shadowsocks / V2Ray / Quantumult X
    6152, 6153,                # Surge (macOS)
    8118,                      # Privoxy (Linux)
    8080, 7015, 33210, 16300,  # 其他常见本地转发端口
]


def log(msg):
    print(f"[setup] {msg}", flush=True)


# ---------- 依赖 ----------

def missing_modules():
    miss = []
    for mod, pkg in REQUIRED:
        try:
            __import__(mod)
        except Exception:
            miss.append(pkg)
    return miss


def pip_install(packages, index_url, timeout=180):
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
           "--no-input", f"--timeout={timeout}", "--retries", "2",
           "--index-url", index_url] + packages
    return subprocess.call(cmd)


def probe_mirror(url, timeout=12):
    """确认这个源真的能给 pip 用（有些源对 pip UA 返回 403）。"""
    try:
        req = urllib.request.Request(url + "/numpy/",
                                     headers={"User-Agent": "pip/24.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def install_deps():
    miss = missing_modules()
    if not miss:
        log("依赖齐全，跳过安装")
        return True
    log(f"缺少依赖：{', '.join(miss)}")

    for mirror in PYPI_MIRRORS:
        if not probe_mirror(mirror):
            log(f"源不可用，跳过：{mirror}")
            continue
        log(f"使用源：{mirror}")
        # facenet-pytorch 单独处理，避免它的构建后端拖垮整批安装
        normal = [p for p in miss if p != "facenet-pytorch"]
        if normal and pip_install(normal, mirror) != 0:
            log(f"该源安装失败，换下一个")
            continue
        if "facenet-pytorch" in miss:
            install_facenet(mirror)
        return not missing_modules()

    log("所有源都失败。请检查网络，或手动指定代理后再试。")
    return False


def install_facenet(mirror):
    """facenet-pytorch 2.6 在 Python 3.13 上没有预编译 wheel，
    且构建后端会尝试重编 numpy 而失败。直接下 py3-none-any 的 wheel 安装最稳。"""
    log("安装 facenet-pytorch（直接取通用 wheel）")
    try:
        with urllib.request.urlopen(mirror + "/facenet-pytorch/", timeout=20) as r:
            page = r.read().decode("utf-8", "ignore")
        import re
        links = re.findall(r'href="([^"]*facenet[_-]pytorch-[^"]*py3-none-any\.whl[^"]*)"', page)
        if not links:
            log("没找到通用 wheel，退回普通安装")
            pip_install(["facenet-pytorch"], mirror)
            return
        href = links[-1].split("#")[0]
        if href.startswith("../../"):
            base = mirror.split("/simple")[0]
            url = base + "/" + href.replace("../../", "")
        elif href.startswith("http"):
            url = href
        else:
            url = mirror + "/" + href.lstrip("/")
        tmp = os.path.join(tempfile.gettempdir(), "facenet_tmp.whl")
        urllib.request.urlretrieve(url, tmp)
        subprocess.call([sys.executable, "-m", "pip", "install", "--no-deps",
                         "--disable-pip-version-check", "--no-input", tmp])
    except Exception as e:
        log(f"facenet 安装异常：{e}")
        pip_install(["facenet-pytorch"], mirror)


# ---------- 代理 ----------
# 本地代理端口极不稳定：同一台机器上实测过 7015 -> 7897 -> 16300 -> 24010 反复变化。
# 所以不能靠写死端口猜，要先从系统配置里读真实设置，再扫描实际监听端口。

def _norm(p):
    """把各种写法统一成 http://host:port。"""
    if not p:
        return None
    p = p.strip()
    if "://" not in p:
        p = "http://" + p
    # socks 代理 urllib 不支持，跳过
    if p.lower().startswith("socks"):
        return None
    return p.rstrip("/")


def system_proxy():
    """读操作系统里实际配置的代理（比猜端口可靠得多）。"""
    found = []

    # Windows：注册表 Internet Settings
    if sys.platform == "win32":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
            try:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
                if enabled and server:
                    # ProxyServer 可能是 "host:port" 或 "http=h:p;https=h:p"
                    for part in str(server).split(";"):
                        val = part.split("=", 1)[-1].strip()
                        if ":" in val:
                            found.append(_norm(val))
            finally:
                winreg.CloseKey(key)
        except Exception:
            pass

    # macOS：scutil --proxy
    elif sys.platform == "darwin":
        try:
            out = subprocess.run(["scutil", "--proxy"], capture_output=True,
                                 text=True, timeout=5).stdout
            host = port = None
            for ln in out.splitlines():
                ln = ln.strip()
                if ln.startswith("HTTPProxy :"):
                    host = ln.split(":", 1)[1].strip()
                elif ln.startswith("HTTPPort :"):
                    port = ln.split(":", 1)[1].strip()
            if host and port:
                found.append(_norm(f"{host}:{port}"))
        except Exception:
            pass
        # 兜底：networksetup
        try:
            out = subprocess.run(["networksetup", "-getwebproxy", "Wi-Fi"],
                                 capture_output=True, text=True, timeout=5).stdout
            enabled = "Enabled: Yes" in out
            host = port = None
            for ln in out.splitlines():
                if ln.startswith("Server:"):
                    host = ln.split(":", 1)[1].strip()
                elif ln.startswith("Port:"):
                    port = ln.split(":", 1)[1].strip()
            if enabled and host and port:
                found.append(_norm(f"{host}:{port}"))
        except Exception:
            pass

    # Linux：GNOME 设置
    else:
        try:
            mode = subprocess.run(["gsettings", "get", "org.gnome.system.proxy", "mode"],
                                  capture_output=True, text=True, timeout=5).stdout
            if "manual" in mode:
                host = subprocess.run(
                    ["gsettings", "get", "org.gnome.system.proxy.http", "host"],
                    capture_output=True, text=True, timeout=5).stdout.strip().strip("'")
                port = subprocess.run(
                    ["gsettings", "get", "org.gnome.system.proxy.http", "port"],
                    capture_output=True, text=True, timeout=5).stdout.strip()
                if host and port:
                    found.append(_norm(f"{host}:{port}"))
        except Exception:
            pass

    return [p for p in found if p]


def env_proxy():
    out = []
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        v = _norm(os.environ.get(key))
        if v and v not in out:
            out.append(v)
    return out


def listening_ports():
    """列出本机正在监听的端口，用来发现没写进候选表的代理客户端。"""
    ports = set()
    try:
        if sys.platform == "win32":
            r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                               text=True, timeout=8, errors="replace")
            for ln in r.stdout.splitlines():
                if "LISTENING" not in ln:
                    continue
                parts = ln.split()
                if len(parts) >= 2 and ":" in parts[1]:
                    try:
                        ports.add(int(parts[1].rsplit(":", 1)[1]))
                    except ValueError:
                        pass
        else:
            # macOS / Linux 都用 lsof，失败再试 ss
            r = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"],
                               capture_output=True, text=True, timeout=8, errors="replace")
            for ln in r.stdout.splitlines()[1:]:
                parts = ln.split()
                if len(parts) >= 9 and ":" in parts[8]:
                    try:
                        ports.add(int(parts[8].rsplit(":", 1)[1]))
                    except ValueError:
                        pass
            if not ports:
                r = subprocess.run(["ss", "-ltn"], capture_output=True,
                                   text=True, timeout=8, errors="replace")
                for ln in r.stdout.splitlines()[1:]:
                    parts = ln.split()
                    if len(parts) >= 4 and ":" in parts[3]:
                        try:
                            ports.add(int(parts[3].rsplit(":", 1)[1]))
                        except ValueError:
                            pass
    except Exception:
        pass
    return sorted(ports)


def find_proxy():
    """分阶段找可用代理，命中即返回，避免无谓的全端口扫描。

    顺序：系统代理配置 -> 环境变量 -> 本机监听端口 -> 常见端口表。
    每一级都真的发请求验证，因为端口开着不代表是代理。
    """
    # 第一级：系统配置（最可靠）。实测环境变量里的代理常常是失效的，
    # 而注册表/scutil 里的才是用户实际在用的那个。
    sys_p = system_proxy()
    for p in sys_p:
        if proxy_works(p):
            log(f"可用代理（系统配置）：{p}")
            return p
    if sys_p:
        log(f"系统配置的代理不可用：{sys_p[0]}")

    # 第二级：环境变量
    env_p = env_proxy()
    for p in env_p:
        if p in sys_p:
            continue
        if proxy_works(p):
            log(f"可用代理（环境变量）：{p}")
            return p
    if env_p:
        log(f"环境变量代理不可用：{env_p[0]}")

    # 第三级：扫本机实际监听的端口（发现没配在系统里的客户端）
    live = [p for p in listening_ports() if 1024 < p < 65535]
    log(f"系统与环境变量都没有可用代理，扫描本机 {len(live)} 个监听端口")
    for port in live:
        p = f"http://127.0.0.1:{port}"
        if p in sys_p or p in env_p:
            continue
        if proxy_works(p, timeout=4):
            log(f"可用代理（扫描发现）：{p}")
            return p

    # 第四级：常见端口表兜底
    for port in PROXY_CANDIDATES:
        p = f"http://127.0.0.1:{port}"
        if p in sys_p or p in env_p:
            continue
        if proxy_works(p, timeout=4):
            log(f"可用代理（常见端口）：{p}")
            return p

    log("没有可用代理，将直连")
    return None


def proxy_works(proxy, timeout=5, retries=2):
    """验证代理是否真的能上外网。

    加 retries 是因为 GitHub 偶发波动会让好代理被误判成不可用——
    实测中同一个代理三次里有一次超时，单次判断会漏掉它。
    """
    host, port = parse_proxy(proxy)
    if not host:
        return False
    # 先做 TCP 探测：本地未监听的端口会立即拒绝，不会拖时间
    try:
        with socket.create_connection((host, port), timeout=1.5):
            pass
    except Exception:
        return False

    # 端口通了还要确认能真的访问外网（很多本地服务也开端口，但不是代理）
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    for attempt in range(retries):
        try:
            with opener.open("https://github.com", timeout=timeout) as r:
                if r.status == 200:
                    return True
        except Exception:
            if attempt + 1 < retries:
                time.sleep(0.5)
    return False


def parse_proxy(p):
    p = p.replace("http://", "").replace("https://", "").strip("/")
    if ":" not in p:
        return None, None
    host, port = p.rsplit(":", 1)
    try:
        return host, int(port)
    except ValueError:
        return None, None


# ---------- 模型权重 ----------

def download(url, dst, proxy=None, min_size=1_000_000, timeout=900):
    """带进度和断点容错的下载。已有完整文件则跳过。"""
    if os.path.exists(dst) and os.path.getsize(dst) >= min_size:
        log(f"已存在，跳过：{os.path.basename(dst)} "
            f"({os.path.getsize(dst)/1048576:.0f} MB)")
        return True

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    log(f"下载 {os.path.basename(dst)}")
    t0 = time.time()

    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)

    try:
        with opener.open(url, timeout=60) as r, open(dst, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            last = 0
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if total and got - last > total / 10:
                    last = got
                    log(f"  {got/1048576:.0f}/{total/1048576:.0f} MB "
                        f"({got/max(time.time()-t0,1)/1024:.0f} KB/s)")
                if time.time() - t0 > timeout:
                    raise TimeoutError("下载超时")
    except Exception as e:
        log(f"下载失败：{e}")
        if os.path.exists(dst) and os.path.getsize(dst) < min_size:
            try:
                os.remove(dst)
            except OSError:
                pass
        return False

    size = os.path.getsize(dst)
    if size < min_size:
        log(f"文件偏小（{size} 字节），可能不是有效权重")
        return False
    log(f"完成 {size/1048576:.0f} MB，用时 {time.time()-t0:.0f}s")
    return True


def ensure_models(out_dir, proxy):
    ok = True

    # CLIP：优先镜像，失败再走代理连官方
    ckpt = C.local_clip_ckpt(out_dir)
    clip_urls = [
        f"{C.HF_MIRROR}/{C.CLIP_HF_REPO}/resolve/main/{C.CLIP_WEIGHT_FILE}",
        f"https://huggingface.co/{C.CLIP_HF_REPO}/resolve/main/{C.CLIP_WEIGHT_FILE}",
    ]
    for u in clip_urls:
        if download(u, ckpt, proxy=None, min_size=100_000_000):
            break
        if download(u, ckpt, proxy=proxy, min_size=100_000_000):
            break
    else:
        log("CLIP 权重下载失败")
        ok = False

    # FaceNet vggface2：放 torch 缓存目录，facenet_pytorch 会自动找到
    torch_dir = os.path.join(os.path.expanduser("~"), ".cache", "torch", "checkpoints")
    dst = os.path.join(torch_dir, C.FACENET_FILE)
    if not download(C.FACENET_URL, dst, proxy=proxy, min_size=100_000_000):
        if not download(C.FACENET_URL, dst, proxy=None, min_size=100_000_000):
            log("vggface2 权重下载失败")
            ok = False

    return ok


def resolve_out_only(out):
    """环境准备只需要输出目录（模型缓存放这里），不需要源目录。"""
    out = out or os.environ.get("PHOTO_OUT")
    if not out:
        out = os.path.join(os.getcwd(), "照片分类结果")
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    return out


def main():
    ap = argparse.ArgumentParser(description="准备照片分类所需环境")
    ap.add_argument("--out", help="输出目录（模型权重缓存在这里，默认 ./照片分类结果）")
    ap.add_argument("--proxy", default="auto",
                    help="auto | none | http://host:port")
    ap.add_argument("--skip-models", action="store_true", help="只装依赖，不下模型")
    args = ap.parse_args()

    out = resolve_out_only(args.out)

    if not install_deps():
        sys.exit("依赖安装失败，请先解决网络问题")

    if args.skip_models:
        log("按要求跳过模型下载")
        return

    if args.proxy == "none":
        proxy = None
    elif args.proxy == "auto":
        proxy = find_proxy()
    else:
        proxy = args.proxy

    if not ensure_models(out, proxy):
        sys.exit("模型权重下载失败")

    log("环境就绪")
    # 简单自检
    import torch, open_clip
    from facenet_pytorch import MTCNN, InceptionResnetV1
    log(f"torch {torch.__version__} / open_clip {open_clip.__version__}")
    MTCNN(keep_all=True, device="cpu")
    InceptionResnetV1(pretrained="vggface2").eval()
    log("模型可离线加载，可以开始跑分类")


if __name__ == "__main__":
    main()
