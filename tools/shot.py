# -*- coding: utf-8 -*-
"""把页面快照（HTML）渲染成 PNG，用于每轮改动后的效果确认。

原理：本机 Edge/Chrome 的无头模式能直接对 file:// 截图，但页面依赖 /static 下的 CSS，
所以先把 <link rel="stylesheet"> 换成内联 <style>，让快照离线可渲染。

用法：
    python tools/shot.py out_dir a.html b.html ...
输出：out_dir/a.png ...
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS_FILE = ROOT / "static" / "css" / "style.css"


def find_browser() -> str:
    """找本机可用的 Chromium 系浏览器。"""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    raise SystemExit("没找到 Edge/Chrome，无法截图")


def inline_css(html: str) -> str:
    """把每个 /static 的 <link stylesheet> 换成内联 <style>，让离线快照保持样式。

    2027-01-02：v3.1 前端刷新后样式分成 style.css / tokens.css / motion.css（+ 页面级），
    旧实现只把第一个 link 换成 style.css，会把 tokens/motion 整个弄丢，截图和真实页面不一致。
    现在逐个按 href 内联；非 /static 的 link 保持原样。
    """
    link_re = re.compile(r'<link[^>]+rel=["\']?stylesheet["\']?[^>]*>', re.I)
    href_re = re.compile(r'href=["\']([^"\']+)["\']')

    def repl(match: re.Match) -> str:
        tag = match.group(0)
        href = href_re.search(tag)
        if not href or not href.group(1).startswith("/static/"):
            return tag
        path = ROOT / href.group(1).lstrip("/")
        if not path.exists():
            return tag
        return "<style>\n" + path.read_text(encoding="utf-8", errors="ignore") + "\n</style>"

    return inline_scripts(link_re.sub(repl, html))


def inline_scripts(html: str) -> str:
    """把 /static/js/*.js 的外链脚本内联进来。

    快照是 file:// 打开的，`/static/js/scene.js` 这种绝对路径取不到，
    背景互动层就会整块缺失——截图和真实页面不一致。内联后一致。
    """
    def repl(m: re.Match) -> str:
        src = m.group(1)
        if not src.startswith("/static/"):
            return m.group(0)
        path = ROOT / src.lstrip("/")
        if not path.exists():
            return m.group(0)
        code = path.read_text(encoding="utf-8", errors="ignore")
        return "<script>\n" + code + "\n</script>"

    return re.sub(r'<script[^>]+src="([^"]+)"[^>]*>\s*</script>', repl, html)


def shoot(browser: str, html_path: Path, out_path: Path, size: str = "1440,1000", scale: int = 1) -> bool:
    """渲染一张。返回是否成功。"""
    profile = tempfile.mkdtemp(prefix="zt_shot_profile_")
    try:
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--disable-extensions",
            "--force-prefers-reduced-motion",  # 实拍时避免动画被截在半路
            "--virtual-time-budget=4000",      # 等 JS 跑完（分数环滚动、懒加载面板）
            f"--user-data-dir={profile}",
            f"--window-size={size}",
            f"--force-device-scale-factor={scale}",
            f"--screenshot={out_path}",
            html_path.as_uri(),
        ]
        subprocess.run(cmd, capture_output=True, timeout=90, encoding="utf-8", errors="replace")
        return out_path.exists() and out_path.stat().st_size > 0
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="HTML 快照 → PNG（本机 Edge/Chrome 无头渲染）")
    parser.add_argument("out_dir", help="输出目录")
    parser.add_argument("files", nargs="+", help="HTML 快照文件")
    parser.add_argument("--size", default="1440,1000", help="视口尺寸，如 2560,1350（README 截图用这个）")
    parser.add_argument("--scale", type=int, default=1, help="设备像素比，2 = 2 倍清晰度（1280 视口出 2560 图）")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    browser = find_browser()

    ok = 0
    for src in args.files:
        src_path = Path(src).resolve()
        if not src_path.exists():
            print(f"跳过（不存在）: {src_path}")
            continue
        prepared = src_path.with_suffix(".inlined.html")
        prepared.write_text(inline_css(src_path.read_text(encoding="utf-8", errors="ignore")), encoding="utf-8")
        try:
            target = out_dir / f"{src_path.stem}.png"
            if shoot(browser, prepared, target, size=args.size, scale=args.scale):
                print(f"OK {target.name}  {target.stat().st_size // 1024}KB")
                ok += 1
            else:
                print(f"失败: {src_path.name}")
        finally:
            prepared.unlink(missing_ok=True)

    print(f"完成 {ok}/{len(args.files)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
