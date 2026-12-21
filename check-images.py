#!/usr/bin/env python3
"""建筑设计资料库图片自动检查（防白图复发）。

用法:
  python3 check-images.py            # 全量: URL 可达性 + 高清变换 + 数字索引
  python3 check-images.py --offline  # 只查结构: 数字索引/封面索引/空 src

检查项:
  1. index.html 里所有远程图片 URL 可达 (200/206)
  2. detailHi 变换出的 large_jpg / Dezeen 原图 URL 可达
     (详情卡先出原图、高清后升级, 任一失效都会白图或糊图)
     封面三档变换 small_jpg/newsletter/slideshow 可达 (任一失效封面糊/白)
  3. 数字 src 索引都在 imgs0-8.js 的 __IMGS 范围内
  4. coverIdx 都在 covers.js 的 __COVERS 范围内
任一失败退出码 1 并列出问题。每日入库/扩容后跑一遍再上线。
"""
import concurrent.futures
import pathlib
import re
import sys
import urllib.parse
import urllib.request

SITE = pathlib.Path(__file__).resolve().parent
html = (SITE / "index.html").read_text(encoding="utf-8")


def detail_hi(u: str) -> str:
    if "images.adsttc.com" in u:
        return re.sub(r"/(small_jpg|medium_jpg|newsletter)/", "/large_jpg/", u)
    if "dezeen.com" in u:
        return re.sub(r"-\d+x\d+(?=\.(?:jpg|jpeg|png|webp)(?:\?|$))", "", u, flags=re.I)
    return u


problems = []

# --- 结构检查: 数字索引 ---
imgs_total = sum(
    (SITE / f"imgs{i}.js").read_text(encoding="utf-8").count("data:image")
    for i in range(20) if (SITE / f"imgs{i}.js").exists()
)
numeric = [int(x) for x in re.findall(r'"src":\s*(\d+)', html)]
bad_idx = sorted({n for n in numeric if n >= imgs_total})
if bad_idx:
    problems.append(f"数字 src 索引越界 (__IMGS 共 {imgs_total}): {bad_idx}")

covers_total = (SITE / "covers.js").read_text(encoding="utf-8").count("data:image")
cover_idx = [int(x) for x in re.findall(r'"coverIdx":\s*(\d+)', html)]
bad_cover = sorted({n for n in cover_idx if n >= imgs_total})  # coverIdx 索引 __IMGS 原图
if bad_cover:
    problems.append(f"coverIdx 越界 (__IMGS 共 {imgs_total}): {bad_cover}")

cases = len(re.findall(r'"slug":', html))
print(f"案例 {cases} 本 · 数字图索引 {len(numeric)} (上限 {imgs_total}) · "
      f"封面索引 {len(cover_idx)} (上限 {covers_total})")

# --- 网络检查: 原图 + 高清变换 ---
if "--offline" not in sys.argv:
    urls = {u for u in re.findall(r'https://[^\s"\'<>]+', html)
            if re.search(r'\.(?:jpg|jpeg|png|webp)(?:\?|$)', u, re.I)}
    # 只查图片 CDN, 跳过来源页链接
    urls = {u for u in urls if "images.adsttc.com" in u or "dezeen.com" in u}
    cover_urls = {u for u in re.findall(r'"cover":\s*"(https://[^"]+)"', html)
                  if "images.adsttc.com" in u}
    cover_variants = {re.sub(r"/(small_jpg|medium_jpg|newsletter|large_jpg|slideshow)/",
                             f"/{v}/", u)
                      for u in cover_urls for v in ("small_jpg", "newsletter", "slideshow")}
    check_urls = sorted(urls | {detail_hi(u) for u in urls} | cover_variants)
    print(f"远程图 URL {len(urls)} 个, 含高清变换共查 {len(check_urls)} 个…")

    def check(url):
        req = urllib.request.Request(
            urllib.parse.quote(url, safe=":/?&=#%"), headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-1023"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                r.read(1024)
                return r.status
        except Exception as e:  # noqa: BLE001
            return getattr(e, "code", str(e))

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        results = list(ex.map(check, check_urls))
    for u, r in zip(check_urls, results):
        if r not in (200, 206):
            problems.append(f"图片不可达 [{r}] {u}")

if problems:
    print(f"\n✗ {len(problems)} 个问题:")
    for p in problems:
        print(" ", p)
    sys.exit(1)
print("✓ 全部图片检查通过")
