# -*- coding: utf-8 -*-
"""一键跑完整流程：环境检查 -> 缩略图 -> 打标 -> 场景 -> 人脸 -> 出报告。

用法：
    python run_all.py --src <图片目录> [--out <输出目录>] [--mode link|copy]

单独重跑某一步时直接用对应的 step 脚本，已生成的中间结果会被复用。
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config as C


def run(script, src, out, extra=None):
    cmd = [sys.executable, "-u", os.path.join(HERE, script),
           "--src", src, "--out", out] + (extra or [])
    print(f"\n{'='*60}\n>>> {script}\n{'='*60}", flush=True)
    t0 = time.time()
    code = subprocess.call(cmd)
    if code != 0:
        sys.exit(f"{script} 执行失败（退出码 {code}）")
    print(f"<<< {script} 完成，用时 {time.time()-t0:.0f}s", flush=True)


def main():
    ap = argparse.ArgumentParser(description="照片按内容分类，一键跑完")
    C.add_common_args(ap)
    ap.add_argument("--mode", default="link", choices=["link", "copy"],
                    help="link=硬链接（推荐，同盘不占空间） copy=复制")
    ap.add_argument("--skip-setup", action="store_true", help="跳过环境检查")
    ap.add_argument("--proxy", default="auto", help="auto | none | http://host:port")
    args = ap.parse_args()

    src, out = C.resolve_paths(args.src, args.out)
    print(f"源目录：{src}\n输出目录：{out}", flush=True)

    if not args.skip_setup:
        cmd = [sys.executable, "-u", os.path.join(HERE, "setup_env.py"),
               "--out", out, "--proxy", args.proxy]
        if subprocess.call(cmd) != 0:
            sys.exit("环境准备失败")

    t_all = time.time()
    run("step1_thumbs.py", src, out)
    run("step2_clip.py", src, out)
    run("step2b_scene.py", src, out)
    run("step3_faces.py", src, out)
    run("step4_build.py", src, out, ["--mode", args.mode])

    print(f"\n全部完成，总用时 {time.time()-t_all:.0f}s")
    print(f"打开这个文件看结果：{os.path.join(out, '分类报告.html')}")
    print(f"要挑片/删废片，再跑：python {os.path.join(HERE, 'cull.py')} --out \"{out}\"")


if __name__ == "__main__":
    main()
