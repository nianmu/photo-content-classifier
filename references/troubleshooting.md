# 故障排查

这个流程的代码部分很少出错，绝大多数卡住都是网络和依赖问题。按下面的顺序排查。

## 一、pip 装不上东西

### 症状：`Could not find a version that satisfies the requirement numpy (from versions: none)`

这个报错**不是**「包不存在」，而是 pip 根本没拿到索引页。常见三种原因：

**1. 镜像对 pip 的 User-Agent 返回 403**

清华源遇到过。用 urllib 能正常访问，但 pip 请求被拒。验证方法：

```bash
python -m pip download --no-deps --dest /tmp/x --log /tmp/pip.log numpy
cat /tmp/pip.log | grep -i "403\|Could not fetch"
```

如果看到 `403 Client Error: Forbidden`，换源：

```bash
python -m pip install <pkg> --index-url https://mirrors.aliyun.com/pypi/simple
```

阿里云源实测可用（500KB/s 左右）。

**2. 代理环境变量指向已失效的端口**

这是最常见的坑。系统里可能残留 `HTTPS_PROXY=http://127.0.0.1:7015`，但那个端口早就不通了，pip 会静默超时然后报「找不到版本」。

**不要靠猜端口，直接读系统配置。**

实测同一台 Windows 机器：

```
系统代理配置（注册表）  http://127.0.0.1:7897    -> 可用
环境变量 HTTPS_PROXY   http://127.0.0.1:24010   -> 不可用
```

环境变量里那个是工具链注入的，只对特定服务生效，拿它去连 GitHub 必然失败。而注册表里的是用户实际在用的代理，一直没变。

各平台读系统代理的方法：

```powershell
# Windows
Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings" |
  Select-Object ProxyEnable, ProxyServer
```

```bash
# macOS
scutil --proxy
networksetup -getwebproxy "Wi-Fi"

# Linux (GNOME)
gsettings get org.gnome.system.proxy mode
gsettings get org.gnome.system.proxy.http host
gsettings get org.gnome.system.proxy.http port
```

如果系统里没配代理，再扫本机实际监听的端口：

```powershell
# Windows
netstat -ano -p TCP | Select-String "LISTENING"

# macOS / Linux
lsof -nP -iTCP -sTCP:LISTEN
# 或
ss -ltn
```

`setup_env.py` 的 `find_proxy()` 已经实现了这套分级探测，按「系统配置 → 环境变量 → 监听端口 → 常见端口」顺序找，每级都真的发请求验证。

**注意端口开着不代表是代理。** 本机可能同时监听几十个端口（数据库、开发服务器等），必须实测能否通过它访问外网。

**还要注意网络抖动。** GitHub 偶发超时会让一个好代理被误判成不可用，所以验证要重试。实测同一个代理三次里有两次成功、一次超时。

**3. 缓存目录指向不存在的路径**

`pip config list` 可能显示 `global.cache-dir='D:\environment\.caches\pip'`，如果 D 盘不存在，pip 会静默失败。加 `--no-cache-dir` 绕过。

## 二、facenet-pytorch 装不上

### 症状：`error: metadata-generation-failed ... numpy` 或 `Cannot import 'mesonpy'`

facenet-pytorch 2.6.0 换了 meson 构建后端，在 Python 3.13 上没有预编译 wheel。它的构建过程会尝试重编 numpy，然后失败。

补 meson 也没用，还会卡在 `Could not find ninja version 1.8.2 or newer`。

**正确做法**：它其实有 `py3-none-any` 的通用 wheel，纯 Python，不需要编译。直接下 wheel 装：

```python
import re, urllib.request
mirror = "https://mirrors.aliyun.com/pypi"
page = urllib.request.urlopen(mirror + "/simple/facenet-pytorch/").read().decode()
href = re.findall(r'href="([^"]*facenet[_-]pytorch-[^"]*py3-none-any\.whl[^"]*)"', page)[-1]
url = mirror + "/" + href.split("#")[0].replace("../../", "")
urllib.request.urlretrieve(url, "facenet_pytorch-2.6.0-py3-none-any.whl")
```

```bash
python -m pip install --no-deps facenet_pytorch-2.6.0-py3-none-any.whl
```

注意 wheel 文件名必须是标准格式（`名称-版本-py3-none-any.whl`），改名成 `fp.whl` 会报 `Invalid wheel filename`。

## 三、模型权重下载失败

### CLIP：`Failed to download file ... Last error: 502 Bad Gateway`

HuggingFace 官方站不通。用镜像：

```bash
export HF_ENDPOINT=https://hf-mirror.com
```

如果 `huggingface_hub` 版本较新不认这个环境变量，直接手动下权重再本地加载：

```bash
curl -L -o open_clip_pytorch_model.bin \
  "https://hf-mirror.com/laion/CLIP-ViT-B-32-laion2B-s34B-b79K/resolve/main/open_clip_pytorch_model.bin"
```

然后 `create_model_and_transforms("ViT-B-32", pretrained="<本地路径>")`。

权重约 577MB，镜像速度约 2MB/s，两分多钟。

### vggface2：下载卡住不动

`InceptionResnetV1(pretrained='vggface2')` 会去 GitHub Releases 下 112MB 的权重。如果代理不通，进程会**空转**——CPU 占用接近 0，内存几百 MB，看起来像卡死但没有报错。

判断方法：

```powershell
Get-Process python | Select-Object Id, CPU, WorkingSet64
```

如果 CPU 累计只有几秒而进程已运行十几分钟，就是在等网络。

权重最终要放在 `~/.cache/torch/checkpoints/20180402-114759-vggface2.pt`。可以手动下载：

```bash
curl -L --proxy http://127.0.0.1:7897 -o \
  ~/.cache/torch/checkpoints/20180402-114759-vggface2.pt \
  "https://github.com/timesler/facenet-pytorch/releases/download/v2.2.9/20180402-114759-vggface2.pt"
```

放好后 `InceptionResnetV1(pretrained='vggface2')` 会在 1 秒内加载完，不再联网。

## 四、人脸检测报 `torch.cat(): expected a non-empty list of Tensors`

MTCNN 对裁切后的小区域做对齐时，如果脸框贴边、过小或被遮挡，会返回空张量。

这个错误会**静默丢数据**——整张图被记为「无人脸」，直接影响后续人物分组。实测 608 张里因此丢了 81 张有脸的照片。

修复方式是在 `mtcnn(crop)` 失败时退回整图再试：

```python
for candidate in (crop, im):
    try:
        t = mtcnn(candidate)
    except Exception:
        t = None
    if t is not None and t.numel() > 0:
        emb = resnet(t)
        break
```

## 五、step4 批量删除被拦截

### 症状：`[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]`

命名规则变化后需要清理旧文件，但一次删除超过 50 个会触发安全保护，脚本中断。

**不要**试图绕过这个保护。改用重命名归档：

```python
archive = os.path.join(out, f"分类图片_旧_{time.strftime('%Y%m%d_%H%M%S')}")
os.rename(img_root, archive)
```

旧目录是硬链接，改名不占空间，也方便回滚。确认新结果没问题后让用户自己删。

## 六、结果看起来不对

### 「为什么一张低置信度的图都找不到」

先确认看的是不是最新的 CSV。如果 `分类清单.csv` 开着 Excel，脚本写不进去会改写成 `分类清单_新.csv`，此时打开旧文件看到的还是旧数据。

### 「报告里标了一堆待复核，但图其实是对的」

检查是不是把「背景待定」当成了「分类错误」。人像图的背景分天然低（自拍背景虚化），这是正常现象，不影响人物分组。真正需要复核的只有「拍摄类型分 < 0.25」那一档。

### 「同一个人被分成了两个簇」

调 `DIST_THRESHOLD`。0.45 偏保守，同一个人的正脸和侧脸可能分开；调到 0.5-0.55 会合并更多，但风险是不同的人被并到一起。这个阈值没有普适最优值，取决于照片里人物的变化程度。

### 「场景全判错了」

先看标签体系里有没有对应类别。CLIP 只能在你给的候选里选，没有「婚礼」标签就永远分不出婚礼。其次确认提示词是英文——`laion2b` 系列对中文理解很弱。
