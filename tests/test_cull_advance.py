# -*- coding: utf-8 -*-
"""验证：灯箱里删除后应停在原位继续看下一张，而不是退回列表。

用合成数据，不碰真实照片。

依赖 playwright（CI 不装，本地手动跑）：
    pip install playwright && playwright install chromium
    python tests/test_cull_advance.py
"""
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
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

sys.path.insert(0, os.path.join(ROOT, "tests"))
import test_cull as T          # 复用造数据与端口工具


def find_chrome():
    """playwright 自带的 chromium，或系统里的 Chrome/Edge。"""
    cands = []
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local", "ms-playwright")
    if os.path.isdir(base):
        for d in sorted(os.listdir(base), reverse=True):
            for rel in (r"chrome-win64\chrome.exe", r"chrome-win\chrome.exe",
                        r"chrome-mac\Chromium.app\Contents\MacOS\Chromium"):
                p = os.path.join(base, d, rel)
                if os.path.exists(p):
                    cands.append(p)
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if os.path.exists(p):
            cands.append(p)
    return cands[0] if cands else None


def free_port(start=8805):
    for p in range(start, start + 30):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("无空闲端口")


def state(port):
    with OPENER.open(f"http://127.0.0.1:{port}/api/state", timeout=20) as r:
        import json
        return json.loads(r.read().decode())


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("需要 playwright：pip install playwright && playwright install chromium")
        return 2
    chrome = find_chrome()
    if not chrome:
        print("找不到可用的 Chromium/Chrome，跳过")
        return 2

    tmp = tempfile.mkdtemp(prefix="lbtest_")
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    T.make_dataset(out)          # 6 张：人像/A 三张、场景/山景 两张、人像/未识别 一张
    port = free_port()

    proc = subprocess.Popen(
        [sys.executable, "-u", os.path.join(SCRIPTS, "cull.py"),
         "--out", out, "--port", str(port), "--no-browser"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace")
    try:
        for _ in range(60):
            try:
                st = state(port)
                break
            except Exception:
                time.sleep(0.25)
        print(f"服务已启动，共 {st['total']} 张")

        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=chrome)
            pg = b.new_page(viewport={"width": 1280, "height": 860})
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            pg.wait_for_timeout(800)

            # 记住列表顺序
            names = pg.eval_on_selector_all(
                ".card", "els => els.map(e => e.dataset.n)")
            print("列表顺序:", names[:4])

            # 打开第 0 张
            pg.locator(".card").nth(0).dblclick()
            pg.wait_for_timeout(600)
            first = pg.locator("#lbName").inner_text()
            print(f"① 打开: {first}")

            # 按 D 删除
            pg.keyboard.press("d")
            pg.wait_for_timeout(400)
            print("② 确认框出现:", pg.locator("#mask").evaluate("e=>e.classList.contains('on')"))
            pg.locator("#dYes").click()
            pg.wait_for_timeout(1200)

            open_now = pg.locator("#lb").evaluate("e=>e.classList.contains('on')")
            now = pg.locator("#lbName").inner_text() if open_now else "(已关闭)"
            total = pg.locator("#sTotal").inner_text()
            print(f"③ 删除后：灯箱仍打开={open_now}，当前显示={now}，总数={total}")

            expect = names[1]
            ok1 = open_now and now == expect
            print(f"   {'PASS' if ok1 else 'FAIL'} 应显示原来的下一张 {expect}")

            # 连续删两次，验证一直往下走
            pg.keyboard.press("d")
            pg.wait_for_timeout(300)
            pg.locator("#dYes").click()
            pg.wait_for_timeout(1200)
            now2 = pg.locator("#lbName").inner_text() if pg.locator("#lb").evaluate(
                "e=>e.classList.contains('on')") else "(已关闭)"
            print(f"④ 再删一次后: {now2}  期望 {names[2]}")
            print(f"   {'PASS' if now2 == names[2] else 'FAIL'}")

            # 边界：删到「列表最后一张」时，应停在新的最后一张，而不是关闭
            pg.wait_for_timeout(300)
            names2 = pg.eval_on_selector_all(
                ".card", "els => els.map(e => e.dataset.n)")
            last, prev = names2[-1], names2[-2]
            while pg.locator("#lbName").inner_text() != last:
                pg.keyboard.press("ArrowRight")
                pg.wait_for_timeout(150)
            print(f"⑤ 跳到末尾: {last}")
            pg.keyboard.press("d")
            pg.wait_for_timeout(300)
            pg.locator("#dYes").click()
            pg.wait_for_timeout(1200)
            still = pg.locator("#lb").evaluate("e=>e.classList.contains('on')")
            shown = pg.locator("#lbName").inner_text() if still else "(已关闭)"
            print(f"   删除后: 灯箱打开={still}，显示={shown}  期望停在前一张 {prev}")
            print(f"   {'PASS' if still and shown == prev else 'FAIL'}")

            # 删空：应自动关闭
            for _ in range(8):
                if not pg.locator("#lb").evaluate("e=>e.classList.contains('on')"):
                    break
                pg.keyboard.press("d")
                pg.wait_for_timeout(250)
                if pg.locator("#mask").evaluate("e=>e.classList.contains('on')"):
                    pg.locator("#dYes").click()
                pg.wait_for_timeout(900)
            left = pg.locator("#sTotal").inner_text()
            lb_on = pg.locator("#lb").evaluate("e=>e.classList.contains('on')")
            print(f"⑥ 清空后：剩余={left}，灯箱打开={lb_on}（应为 0 张且自动关闭）")
            print(f"   {'PASS' if left == '0' and not lb_on else 'FAIL'}")

            print("JS 错误:", errs if errs else "无")
            b.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
