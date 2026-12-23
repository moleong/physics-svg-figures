#!/usr/bin/env python3
"""渲染 SVG 並與原圖合成並排／疊合對照圖，供模型實際開圖目視驗收。

用法：
  # 有原圖：並排圖（左原圖、右渲染 SVG）；加 --overlay 額外產生紅青疊合圖
  python3 render-compare.py 成品.html --index 0 --ref 原圖.png -o /tmp/review.png
  python3 render-compare.py 成品.html --index 0 --ref 原圖.png --overlay -o /tmp/review.png

  # 無原圖：只產生渲染圖，供核對題設語意
  python3 render-compare.py 成品.html --index 0 -o /tmp/render-only.png

依賴：Pillow，以及系統安裝的 Microsoft Edge / Chrome / Chromium（無頭截圖）。
工具只產生圖檔並印出路徑，不做語意判定；模型須用圖像檢視工具實際打開檢查。
只讀取 HTML 中靜態內聯的 <svg>（優先 class 含 diagram 者），不執行原頁面的繪圖 JS。
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError:
    sys.exit('ERROR: 需要 Pillow（python3 -m pip install Pillow）。')

SVG_RE = re.compile(r'<svg\b[^>]*>.*?</svg>', re.S | re.I)
VB_RE = re.compile(r'view[Bb]ox\s*=\s*(["\'])(.*?)\1', re.S | re.I)
W_RE = re.compile(r'\bwidth\s*=\s*(["\'])([\d.]+)', re.I)
H_RE = re.compile(r'\bheight\s*=\s*(["\'])([\d.]+)', re.I)
CLASS_RE = re.compile(r'class\s*=\s*(["\'])(.*?)\1', re.S)

FIGURE_VARS_CSS = """
  :root {
    --figure-structure: #333; --figure-fill: #fff;
    --figure-gravity: #333; --figure-motion: #e74c3c;
    --figure-force: #2980b9; --figure-guide: #7f8c8d;
    --figure-current: #d63384; --figure-before: #3498db;
    --figure-after: #e74c3c;
  }
"""


def find_browser(explicit=None):
    candidates = []
    if explicit:
        candidates.append(explicit)
    env_browser = os.environ.get('PHYSICS_SVG_BROWSER')
    if env_browser and not explicit:
        candidates.append(env_browser)
    if not explicit and not env_browser:
        for name in ('msedge', 'google-chrome', 'chromium', 'chromium-browser'):
            found = shutil.which(name)
            if found:
                candidates.append(found)
        home = Path.home()
        candidates.extend([
            '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
            '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
            '/Applications/Chromium.app/Contents/MacOS/Chromium',
            str(home / 'Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge'),
            str(home / 'Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),
        ])
        win_roots = [os.environ.get('PROGRAMFILES(X86)'), os.environ.get('PROGRAMFILES'), os.environ.get('LOCALAPPDATA')]
        for root in filter(None, win_roots):
            candidates.extend([
                str(Path(root) / 'Microsoft/Edge/Application/msedge.exe'),
                str(Path(root) / 'Google/Chrome/Application/chrome.exe'),
            ])
    for c in candidates:
        if c and Path(c).is_file():
            return c
    sys.exit('ERROR: 找不到 Edge/Chrome/Chromium。請用 --browser 指定瀏覽器執行檔路徑，或設環境變數 PHYSICS_SVG_BROWSER。')


def extract_svg(source_path):
    src = Path(source_path).read_text(encoding='utf-8')
    all_svgs = [m.group(0) for m in SVG_RE.finditer(src)]
    diagrams = []
    for s in all_svgs:
        m = re.match(r'<svg\b[^>]*>', s, re.S)
        cm = CLASS_RE.search(m.group(0)) if m else None
        if cm and 'diagram' in cm.group(2).split():
            diagrams.append(s)
    pool = diagrams if diagrams else all_svgs
    if not pool:
        sys.exit(f'ERROR: 在 {source_path} 找不到內聯 <svg>。')
    return pool


def svg_pixel_size(svg_text, scale):
    opening = re.match(r'<svg\b[^>]*>', svg_text, re.S).group(0)
    vb = VB_RE.search(opening)
    if vb:
        try:
            nums = [float(v) for v in re.split(r'[\s,]+', vb.group(2).strip()) if v]
            if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
                return round(nums[2] * scale), round(nums[3] * scale), vb.group(2)
        except ValueError:
            pass
    wm = W_RE.search(opening)
    hm = H_RE.search(opening)
    w = float(wm.group(2)) if wm else 400.0
    h = float(hm.group(2)) if hm else 300.0
    return round(w * scale), round(h * scale), f'0 0 {w} {h} (fallback)'


def render_svg(browser, svg_text, w, h):
    pad = 16
    win_w, win_h = w + pad * 2, h + pad * 2
    svg_with_class = svg_text
    opening = re.match(r'<svg\b[^>]*>', svg_text, re.S).group(0)
    if 'class=' not in opening:
        svg_with_class = svg_text.replace(opening, opening[:-1] + ' class="diagram">', 1)

    with tempfile.TemporaryDirectory(prefix='svg-render-') as tmp:
        tmp_path = Path(tmp)
        html_path = tmp_path / 'frame.html'
        png_path = tmp_path / 'shot.png'
        doc = f'''<!DOCTYPE html>
<html><head><meta charset="UTF-8"><style>
{FIGURE_VARS_CSS}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; padding: 0; background: #fff; }}
body {{ padding: {pad}px; font-family: "Times New Roman", "Microsoft JhengHei", "PingFang TC", serif; }}
svg {{ display: block; width: {w}px; height: {h}px; }}
</style></head>
<body>{svg_with_class}</body></html>'''
        html_path.write_text(doc, encoding='utf-8')

        common = [
            browser, '--disable-gpu', '--no-first-run', '--no-default-browser-check',
            '--hide-scrollbars', '--force-device-scale-factor=1',
            f'--user-data-dir={tmp_path / "profile"}',
            f'--window-size={win_w},{win_h}',
            f'--screenshot={png_path}',
            html_path.as_uri(),
        ]
        last_err = ''
        for mode_flag in ('--headless=new', '--headless'):
            cmd = [common[0], mode_flag] + common[1:]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
            except subprocess.TimeoutExpired:
                sys.exit('ERROR: 瀏覽器截圖逾時（45 秒）。')
            if proc.returncode == 0 and png_path.exists() and png_path.stat().st_size > 0:
                with Image.open(png_path) as im:
                    rgb = im.convert('RGB')
                    return rgb.crop((pad, pad, pad + w, pad + h))
            last_err = (proc.stderr or proc.stdout or '').strip()[-400:]
        sys.exit(f'ERROR: 瀏覽器截圖失敗：{last_err}')


def tight_crop(im, threshold):
    gray = ImageOps.grayscale(im)
    mask = gray.point(lambda v: 255 if v < threshold else 0)
    box = mask.getbbox()
    if not box:
        return im
    pad = max(8, min(40, round(max(im.width, im.height) * 0.03)))
    x0 = max(0, box[0] - pad)
    y0 = max(0, box[1] - pad)
    x1 = min(im.width, box[2] + pad)
    y1 = min(im.height, box[3] + pad)
    return im.crop((x0, y0, x1, y1))


def fit_contain(im, box_w, box_h):
    ratio = min(box_w / im.width, box_h / im.height)
    nw, nh = max(1, round(im.width * ratio)), max(1, round(im.height * ratio))
    resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new('RGB', (box_w, box_h), (255, 255, 255))
    canvas.paste(resized, ((box_w - nw) // 2, (box_h - nh) // 2))
    return canvas


def default_font(size=18):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def compose_side_by_side(ref_path, render_im, out_path, max_h=900, do_trim=True):
    if do_trim:
        render_im = tight_crop(render_im, 250)
    render_h = min(render_im.height, max_h)
    render_w = round(render_im.width * render_h / render_im.height)
    svg_panel = render_im.resize((render_w, render_h), Image.Resampling.LANCZOS)

    if ref_path:
        with Image.open(ref_path) as ref_src:
            ref_rgb = ref_src.convert('RGB')
        if do_trim:
            ref_rgb = tight_crop(ref_rgb, 215)
        ref_w = round(ref_rgb.width * render_h / ref_rgb.height)
        ref_panel = ref_rgb.resize((max(1, ref_w), render_h), Image.Resampling.LANCZOS)
        ref_label, svg_label = 'Original', 'SVG Render'
    else:
        ref_panel, ref_w = None, 0
        ref_label, svg_label = None, 'SVG Render'

    margin, gap, header = 16, 20, 34
    total_w = margin * 2 + (ref_w + gap if ref_panel is not None else 0) + render_w
    total_h = header + render_h + margin
    canvas = Image.new('RGB', (total_w, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    font = default_font(18)

    if ref_panel is not None:
        draw.text((margin, 8), ref_label, fill=(40, 40, 40), font=font)
        canvas.paste(ref_panel, (margin, header))
        svg_x = margin + ref_w + gap
    else:
        svg_x = margin
    draw.text((svg_x, 8), svg_label, fill=(40, 40, 40), font=font)
    canvas.paste(svg_panel, (svg_x, header))
    canvas.save(out_path)
    return (total_w, total_h)


def make_overlay(ref_path, render_im, out_path, do_trim=True):
    from PIL import ImageChops
    if do_trim:
        render_im = tight_crop(render_im, 250)
    with Image.open(ref_path) as ref_src:
        ref_src_im = ref_src.convert('RGB')
        if do_trim:
            ref_src_im = tight_crop(ref_src_im, 215)
        ref_fit = fit_contain(ref_src_im, render_im.width, render_im.height)
    ref_mask = ImageOps.grayscale(ref_fit).point(lambda v: 255 if v < 210 else 0)
    svg_mask = ImageOps.grayscale(render_im).point(lambda v: 255 if v < 210 else 0)
    both = ImageChops.multiply(ref_mask, svg_mask)
    ref_only = ImageChops.subtract(ref_mask, svg_mask)
    svg_only = ImageChops.subtract(svg_mask, ref_mask)

    w, h = render_im.size
    overlay = Image.new('RGB', (w, h), (255, 255, 255))
    overlay.paste((220, 30, 30), (0, 0, w, h), ref_only)
    overlay.paste((0, 120, 230), (0, 0, w, h), svg_only)
    overlay.paste((0, 0, 0), (0, 0, w, h), both)
    overlay.save(out_path)
    return overlay.size


def main():
    p = argparse.ArgumentParser(description='渲染 SVG 並產生原圖並排／疊合對照圖（供 ReadMediaFile 等工具實際檢視）。')
    p.add_argument('input', help='含內聯 SVG 的 .html，或單獨 .svg 檔')
    p.add_argument('--index', type=int, default=0, help='選第幾幅 SVG（預設 0；優先計入 class 含 diagram 的 SVG）')
    p.add_argument('--ref', help='原圖圖檔路徑（不給則只產生渲染圖）')
    p.add_argument('--overlay', action='store_true', help='加產紅青疊合圖（需搭配 --ref；黑=重合、紅=僅原圖、藍=僅 SVG）')
    p.add_argument('-o', '--output', default=None, help='輸出 PNG 路徑（預設 /tmp/svg-review-<檔名>-<index>.png）')
    p.add_argument('--scale', type=float, default=2.0, help='渲染像素放大倍率（相對 viewBox 單位，預設 2.0）')
    p.add_argument('--no-trim', action='store_true', help='不裁外圍空白，保留完整 viewBox 畫布（檢查 viewBox 留白時用）')
    p.add_argument('--browser', help='指定 Edge/Chrome/Chromium 執行檔路徑')
    args = p.parse_args()

    pool = extract_svg(args.input)
    if args.index < 0 or args.index >= len(pool):
        sys.exit(f'ERROR: --index {args.index} 超出範圍（可用 0..{len(pool) - 1}，共 {len(pool)} 幅 SVG）。')
    svg = pool[args.index]
    w, h, vb_desc = svg_pixel_size(svg, args.scale)
    if w < 8 or h < 8 or w > 8000 or h > 8000:
        sys.exit(f'ERROR: 計算出的渲染尺寸異常：{w}x{h}。')

    browser = find_browser(args.browser)
    render_im = render_svg(browser, svg, w, h)

    in_stem = Path(args.input).stem
    out_path = Path(args.output) if args.output else Path('/tmp') / f'svg-review-{in_stem}-{args.index}.png'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path = out_path.resolve()

    if args.ref and not Path(args.ref).is_file():
        sys.exit(f'ERROR: 找不到原圖 {args.ref}。')

    size = compose_side_by_side(args.ref, render_im, out_path, do_trim=not args.no_trim)
    mode = '並排對照圖' if args.ref else '渲染圖'
    trim_note = '已裁外圍空白' if not args.no_trim else '保留完整 viewBox'
    print(f'{mode}：{out_path}（{size[0]}x{size[1]}，{trim_note}，各自等比）')
    print(f'來源 SVG index={args.index}（候選共 {len(pool)} 幅），viewBox={vb_desc}，單圖像素={w}x{h}')

    if args.overlay and args.ref:
        ov_path = out_path.with_name(out_path.stem + '-overlay' + out_path.suffix)
        ov_size = make_overlay(args.ref, render_im, ov_path, do_trim=not args.no_trim)
        print(f'疊合圖：{ov_path}（{ov_size[0]}x{ov_size[1]}；黑=重合、紅=僅原圖、藍=僅 SVG）')
    elif args.overlay and not args.ref:
        print('注意：--overlay 需搭配 --ref 才有意義，已略過疊合圖。')

    print('下一步：請用圖像檢視工具（如 ReadMediaFile）實際打開上述圖檔逐區核對，必要時以 region 放大 3–4 倍看接觸區。')


if __name__ == '__main__':
    main()
