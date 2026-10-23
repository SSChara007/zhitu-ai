# -*- coding: utf-8 -*-
"""生成职途 AI 应用图标（.ico）。

设计：深蓝渐变圆角底 + 白色「职」字 + 右上角小箭头（职途上升）。
输出：ui.ico（多尺寸 16/32/48/64/128/256）
依赖：pip install pillow
"""
import os

from PIL import Image, ImageDraw, ImageFont

SIZE = 256
OUT = "ui.ico"


def _find_font():
    """找一个支持中文的字体（Windows 通用）。"""
    candidates = [
        "C:/Windows/Fonts/msyhbd.ttc",   # 微软雅黑 Bold
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def main():
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 深蓝到偏青的垂直渐变底（品牌主色系）
    top = (37, 99, 235)      # #2563eb
    bottom = (14, 165, 233)  # #0ea5e9
    for y in range(SIZE):
        t = y / (SIZE - 1)
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        d.line([(0, y), (SIZE, y)], fill=(r, g, b, 255))

    # 圆角矩形剪裁
    mask = Image.new("L", (SIZE, SIZE), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, SIZE - 1, SIZE - 1], radius=48, fill=255)
    # 渐变垫 + 剪裁
    base = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    base.paste(img, (0, 0), mask)
    img = base
    d = ImageDraw.Draw(img)

    # 「职」字（居中）
    font_path = _find_font()
    font = ImageFont.truetype(font_path, 150) if font_path else ImageFont.load_default()
    text = "职"
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (SIZE - tw) / 2 - bbox[0]
    ty = (SIZE - th) / 2 - bbox[1] + 6
    d.text((tx, ty), text, font=font, fill=(255, 255, 255, 255))

    # 右上角小箭头（职途向上）
    ax, ay, al = 200, 56, 30
    d.polygon(
        [(ax, ay + al), (ax + al, ay + al), (ax + al * 0, ay),
         (ax, ay + al * 0)],
        fill=(255, 255, 255, 255),
    )
    # 小箭头由两段线表达更简洁：画一个向右上的白色箭头
    d.line([(ax - 4, ay + al), (ax + al, ay + al)], fill=(255, 255, 255, 255), width=8)
    d.line([(ax + al, ay + al), (ax + al, ay + al - 36)], fill=(255, 255, 255, 255), width=8)

    # 保存多尺寸 ico
    sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(OUT, format="ICO", sizes=sizes)
    print(f"图标已生成: {OUT} ({os.path.getsize(OUT)} bytes)")


if __name__ == "__main__":
    main()
