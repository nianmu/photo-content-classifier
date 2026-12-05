# -*- coding: utf-8 -*-
"""共享配置：路径解析、标签体系、阈值。

所有 step 脚本都从这里取路径和标签，保证单跑和批量跑一致。

路径优先级：命令行参数 > 环境变量 PHOTO_SRC / PHOTO_OUT > 报错退出。
"""
import os
import sys
import json

# Windows 控制台默认是 GBK，打印中文路径/标签可能抛 UnicodeEncodeError。
# Mac/Linux 本来就是 UTF-8，这里对它们无影响。
if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# ---------- 路径 ----------

def resolve_paths(src=None, out=None):
    """返回 (源图片目录, 输出目录)，并确保输出目录存在。"""
    src = src or os.environ.get("PHOTO_SRC")
    out = out or os.environ.get("PHOTO_OUT")
    if not src:
        sys.exit("缺少源目录：请传 --src 或设置环境变量 PHOTO_SRC")
    if not out:
        # 默认放到源目录旁边的「<源目录名>_分类结果」
        parent = os.path.dirname(os.path.abspath(src.rstrip("\\/")))
        base = os.path.basename(os.path.abspath(src.rstrip("\\/")))
        out = os.path.join(parent, f"{base}_分类结果")
    src = os.path.abspath(src)
    out = os.path.abspath(out)
    if not os.path.isdir(src):
        sys.exit(f"源目录不存在：{src}")
    os.makedirs(out, exist_ok=True)
    return src, out


def add_common_args(parser):
    """给 argparse 加上 --src / --out。"""
    parser.add_argument("--src", help="源图片目录（默认取环境变量 PHOTO_SRC）")
    parser.add_argument("--out", help="输出目录（默认 <源目录>_分类结果）")


def resolve_out(out=None):
    """只解析输出目录。

    选片（cull.py）这类后续步骤只关心「分类结果在哪」，
    不需要源目录，不能走 resolve_paths（那个强制要 src）。
    """
    out = out or os.environ.get("PHOTO_OUT")
    if not out:
        sys.exit("缺少输出目录：请传 --out 或设置环境变量 PHOTO_OUT")
    out = os.path.abspath(out)
    if not os.path.isdir(out):
        sys.exit(f"输出目录不存在：{out}")
    return out


# ---------- 阈值 ----------
# 经验值，可按拍摄风格调整。

THUMB_LONG_SIDE = 768        # 缩略图长边，CLIP 输入 224，768 足够且省时
CLIP_BATCH = 16
FACE_AREA_MIN = 0.004        # 人脸占画面面积下限（0.4%），远景小脸也算
MIN_CLUSTER = 5              # 人脸簇小于此数量不单独编号
DIST_THRESHOLD = 0.45        # 人脸聚类余弦距离阈值，越小越「宁可多分」
SCENE_CONF_MIN = 0.35        # 场景分低于此值：人像标「背景待定」，风景标「待复核」
SHOT_CONF_MIN = 0.25         # 拍摄类型分低于此值：连是不是人像都没判准

# ---------- 模型 ----------

CLIP_MODEL = "ViT-B-32"
CLIP_PRETRAINED = "laion2b_s34b_b79k"
CLIP_HF_REPO = "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
CLIP_WEIGHT_FILE = "open_clip_pytorch_model.bin"

FACENET_URL = ("https://github.com/timesler/facenet-pytorch/releases/download/"
               "v2.2.9/20180402-114759-vggface2.pt")
FACENET_FILE = "20180402-114759-vggface2.pt"

HF_MIRROR = "https://hf-mirror.com"

# ---------- 标签体系 ----------
# key = 内部标签名，value = 英文提示词列表（同一标签多条提示取最高分）。
# 以「人像」开头的标签会被 step2b 排除，用于单独判断背景场景。
# 想增删类别直接改这里，或在输出目录放 labels.json 覆盖（格式相同）。

DEFAULT_LABELS = {
    "人像_自拍特写": [
        "a selfie of a person",
        "a close-up portrait of a person's face",
        "a photo of a person looking at the camera",
    ],
    "人像_全身": [
        "a full body photo of a person standing outdoors",
        "a photo of a person posing in front of scenery",
    ],
    "人像_多人合影": [
        "a group photo of several people",
        "a photo of a group of friends posing together",
        "a photo of a family standing together",
    ],
    "人像_背影剪影": [
        "a photo of a person seen from behind walking away",
        "a silhouette of a person against the light",
    ],
    "猫": ["a photo of a cat", "a close-up of a cute cat", "a kitten sitting", "a cat lying down"],
    "狗": ["a photo of a dog", "a close-up of a dog"],
    "动物_其他": ["a photo of a wild animal", "a bird in nature",
              "a photo of livestock or cattle"],
    "草原草地": ["a photo of a vast grassland", "a green meadow covered with grass",
             "an open field of green grass under the sky"],
    "山景峡谷": ["a photo of mountains and a canyon",
             "a mountain landscape with steep cliffs",
             "a rocky gorge between tall cliffs"],
    "溪流": ["a photo of a stream flowing over rocks",
           "a small creek running through the forest",
           "clear shallow water flowing over stones"],
    "瀑布": ["a photo of a waterfall", "water falling down a cliff"],
    "湖泊": ["a photo of a calm lake", "a lake surrounded by mountains"],
    "海边沙滩": ["a photo of a beach and the sea", "waves on a sandy shore"],
    "森林树木": ["a photo of a forest with tall trees", "dense green trees and foliage"],
    "花海": ["a field full of flowers", "a close-up of blooming flowers"],
    "雪景": ["a snowy landscape", "snow covering the ground and trees"],
    "日落日出": ["a sunset or sunrise sky", "the sun setting behind the horizon"],
    "天空云彩": ["a photo of the sky with clouds", "dramatic clouds in a blue sky"],
    "城市街景": ["a city street scene", "a busy street with shops and pedestrians"],
    "建筑": ["a photo of a building or architecture",
           "a traditional chinese building or gate",
           "an ancient temple or pavilion"],
    "桥梁": ["a photo of a bridge", "a long bridge over water"],
    "观光车": ["people sitting inside a tourist shuttle bus",
             "the interior of a sightseeing bus",
             "passengers in a tour bus looking out the window",
             "a tourist bus with green seats",
             "a tour group inside a bus"],
    "交通工具": ["a car or bus as the main subject of the photo",
              "the exterior of a vehicle on the road",
              "a parked car or bus, no people"],
    "洞穴岩洞": ["inside a large cave", "a rocky cave opening in a cliff"],
    "夜景灯光": ["a night scene with city lights",
             "a photo taken at night with artificial lighting"],
    "室内": ["an indoor room scene", "inside a house or restaurant"],
    "美食": ["a photo of food on a plate", "a meal on a table"],
    "文字标牌": ["a photo of a sign with text", "a signboard with chinese characters"],
    "文件截图": ["a screenshot of a computer screen", "a photo of a document or paper"],
}

PROMPT_TPL = ["a photo of {}.", "a close-up photo of {}.", "{}"]

# 显示用短名
SHORT = {
    "人像_自拍特写": "自拍", "人像_全身": "人像", "人像_多人合影": "合影",
    "人像_背影剪影": "背影", "草原草地": "草原", "山景峡谷": "山景",
    "海边沙滩": "海边", "森林树木": "森林", "日落日出": "日落",
    "天空云彩": "天空", "城市街景": "街景", "洞穴岩洞": "洞穴",
    "夜景灯光": "夜景", "动物_其他": "动物", "文字标牌": "标牌",
    "文件截图": "文档", "交通工具": "交通", "观光车": "观光车",
}

SCENE_ORDER = [
    "人像_自拍特写", "人像_全身", "人像_多人合影", "人像_背影剪影",
    "猫", "狗", "动物_其他", "草原草地", "山景峡谷", "溪流", "瀑布",
    "湖泊", "海边沙滩", "森林树木", "花海", "雪景", "日落日出",
    "天空云彩", "城市街景", "建筑", "桥梁", "观光车", "洞穴岩洞",
    "夜景灯光", "室内", "美食", "交通工具", "文字标牌", "文件截图",
]


def load_labels(out_dir):
    """优先读输出目录下的 labels.json，方便用户自定义后不改代码。"""
    custom = os.path.join(out_dir, "labels.json")
    if os.path.exists(custom):
        try:
            with open(custom, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                print(f"[config] 使用自定义标签 {len(data)} 类：{custom}", flush=True)
                return data
        except Exception as e:
            print(f"[config] labels.json 读取失败，回退默认标签：{e}", flush=True)
    return DEFAULT_LABELS


def setup_hf_env(out_dir):
    """把 HuggingFace 缓存和镜像指到本地，避免下载卡住。"""
    hf = os.path.join(out_dir, "hf_cache")
    os.makedirs(hf, exist_ok=True)
    os.environ["HF_HOME"] = hf
    os.environ["HF_ENDPOINT"] = HF_MIRROR
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    return hf


def local_clip_ckpt(out_dir):
    return os.path.join(out_dir, "models", CLIP_WEIGHT_FILE)


# ---------- 计算设备 ----------
# 默认 cpu：任何机器都能跑，不引入后端兼容问题。
# Mac(Apple Silicon) 想加速可设 PHOTO_DEVICE=mps，N 卡可设 cuda。
# 注意：人脸检测（MTCNN）在 MPS 上有算子不兼容问题，始终用 CPU。

def get_device():
    want = os.environ.get("PHOTO_DEVICE", "").strip().lower()
    if not want or want == "cpu":
        return "cpu"
    try:
        import torch
    except Exception:
        return "cpu"
    if want == "cuda" and torch.cuda.is_available():
        return "cuda"
    if want == "mps" and getattr(torch.backends, "mps", None) \
            and torch.backends.mps.is_available():
        return "mps"
    if want not in ("cpu", "cuda", "mps"):
        print(f"[config] 未知设备 '{want}'，回退 cpu", flush=True)
    return "cpu"
