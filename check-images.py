#!/usr/bin/env python3
"""建筑设计资料库图片自动检查（防白图复发）。

用法:
  python3 check-images.py            # 全量: URL 可达性 + 高清变换 + 数字索引
  python3 check-images.py --offline  # 只查结构: 数字索引/封面索引/空 src
  python3 check-images.py --new-case <slug或id> [--new-case ...]
      # Jim 2026-12-22 规定: 每天新加入的书必须自检。入库后、上线前
      # 对每本新书跑严格门, 任一不过不许上线, 修好/换源后重跑:
      #   封面清晰度: 竖版裁切后有效宽 >=580px (中心书约290 CSS px x2 视网膜)
      #   详情能打开: 必填字段/精读六段/sources 齐全, hero 图源可解析
      #   详情图显示: 图库 6-10 张, 每张可达/可解码且宽 >=800px

检查项:
  1. index.html 里所有远程图片 URL 可达 (200/206)
  2. detailHi 变换出的 large_jpg / Dezeen 原图 URL 可达
     (详情卡先出原图、高清后升级, 任一失效都会白图或糊图)
     封面三档变换 small_jpg/newsletter/slideshow 可达 (任一失效封面糊/白)
  3. 数字 src 索引都在 imgs*.js 的 __IMGS 范围内, 且 data URL 可解码有尺寸
  4. coverIdx 都在 __IMGS 范围内; 内嵌封面竖版裁切有效宽 >=400
  5. 逐本详情可打开: slug/id 不重复, 必填字段与图库 kind/caption/src 齐全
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
# 瘦身 2026-12-23: 精读在 details/details-N.js 分片, 内嵌封面在 covers/cover-N.js,
# 搜索全文在 search.js; 检查必须覆盖分片, 不能只查 index.html
_detail_texts = [f.read_text(encoding="utf-8")
                 for f in sorted((SITE / "details").glob("details-*.js"))]
_all_data_text = html + "\n".join(_detail_texts)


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
numeric = [int(x) for x in re.findall(r'"src":\s*(\d+)', _all_data_text)]
bad_idx = sorted({n for n in numeric if n >= imgs_total})
if bad_idx:
    problems.append(f"数字 src 索引越界 (__IMGS 共 {imgs_total}): {bad_idx}")

covers_total = len(list((SITE / "covers").glob("cover-*.js")))
cover_idx = [int(x) for x in re.findall(r'"coverIdx":\s*(\d+)', html)]
bad_cover = sorted({n for n in cover_idx if n >= imgs_total})  # coverIdx 索引 __IMGS 原图
if bad_cover:
    problems.append(f"coverIdx 越界 (__IMGS 共 {imgs_total}): {bad_cover}")

# --- 内嵌封面清晰度: 必须竖版裁切(书比例3/4.15), 有效宽>=400 ---
# 旧版900px横图裁竖版有效宽仅约434px且升级依赖41MB图库, 先添加的书必糊
import base64 as _b64
import struct as _struct
def _webp_size(data):
    # VP8X/VP8/VP8L header parse, no PIL dependency
    if data[12:16] == b"VP8X":
        return (int.from_bytes(data[24:27], "little") + 1,
                int.from_bytes(data[27:30], "little") + 1)
    if data[12:16] == b"VP8L":
        b = int.from_bytes(data[21:25], "little")
        return ((b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1)
    if data[12:16] == b"VP8 ":
        return (int.from_bytes(data[26:28], "little") & 0x3FFF,
                int.from_bytes(data[28:30], "little") & 0x3FFF)
    return (0, 0)
_cover_urls = []
for _i in range(covers_total):
    _cf = SITE / "covers" / f"cover-{_i}.js"
    _m = re.findall(r'data:image/[^"]+', _cf.read_text(encoding="utf-8")) if _cf.exists() else []
    if len(_m) != 1:
        problems.append(f"covers/cover-{_i}.js 应有且仅有 1 张封面, 实际 {len(_m)}")
    _cover_urls.append(_m[0] if _m else "data:image/webp;base64,")
for _i, _u in enumerate(_cover_urls):
    _w, _h = _webp_size(_b64.b64decode(_u.split(",", 1)[1]))
    if _w < 400 or not (0.65 < _w / max(_h, 1) < 0.80):
        problems.append(f"内嵌封面[{_i}] {_w}x{_h} 非竖版高清裁切, 落位必糊")
# hero-hi 必须带 data-img-idx 才能在图库加载后补填, 否则详情背景不显示
_hero_seg = html.split('class="hero-hi"', 1)[-1][:300] if 'class="hero-hi"' in html else ""
if "data-img-idx" not in _hero_seg:
    problems.append("hero-hi 缺 data-img-idx, 图库未加载时详情背景永不补填")

# --- 逐本详情可打开检查 (Jim 2026-12-22: 新书自检封面清晰/详情打开/图片显示) ---
import json as _json
_img_urls = []
for _i in range(20):
    _p = SITE / f"imgs{_i}.js"
    if _p.exists():
        _img_urls += re.findall(r'data:image/[^"]+', _p.read_text(encoding="utf-8"))
_img_sizes = []
for _u in _img_urls:
    try:
        _img_sizes.append(_webp_size(_b64.b64decode(_u.split(",", 1)[1])))
    except Exception:  # noqa: BLE001
        _img_sizes.append((0, 0))
for _i, (_w, _h) in enumerate(_img_sizes):
    if _w < 400 or _h <= 0:
        problems.append(f"__IMGS[{_i}] {_w}x{_h} 不可解码或过小, 详情图会白/糊")

_cases = []
try:
    _start = html.index("var CASES = ") + len("var CASES = ")
    _cases, _ = _json.JSONDecoder().raw_decode(html[_start:])
    # 合并详情分片 (按 id 每 50 本一片) 与搜索索引, 缺一片详情就打不开
    _details = {}
    for _t in _detail_texts:
        _details.update(_json.loads(_t.split("]=", 1)[1].rstrip().rstrip(";")))
    _hay = _json.loads((SITE / "search.js").read_text(encoding="utf-8")
                       .split("=", 1)[1].rstrip().rstrip(";"))
    for _c in _cases:
        _d = _details.get(_c.get("slug"))
        if not _d:
            problems.append(f"案例 {_c.get('slug')} 缺详情分片, 详情页打不开")
        else:
            _c.update(_d)
        if not (isinstance(_c.get("id"), int) and 1 <= _c["id"] <= len(_hay)
                and _hay[_c["id"] - 1]):
            problems.append(f"案例 {_c.get('slug')} 缺搜索索引, 全文搜索搜不到")
        _gal = _c.get("gallery") or []
        if _c.get("imgs") != len(_gal) or _c.get("plans") != sum(
                g.get("kind") == "户型图" for g in _gal):
            problems.append(f"案例 {_c.get('slug')} 轻索引 imgs/plans 与图库不一致, 首页徽标会错")
except Exception as _e:  # noqa: BLE001
    problems.append(f"CASES/分片解析失败, 详情页打不开: {_e}")

_new_keys = [sys.argv[i + 1] for i, a in enumerate(sys.argv)
             if a == "--new-case" and i + 1 < len(sys.argv)]
_new_cases = [c for c in _cases
              if c.get("slug") in _new_keys or str(c.get("id")) in _new_keys]
if _new_keys and len(_new_cases) != len(set(_new_keys)):
    problems.append(f"--new-case 未全部找到 (要查 {_new_keys}, "
                    f"找到 {[c.get('slug') for c in _new_cases]}), 新书可能没入库")

_seen_slug, _seen_id = set(), set()
for _c in _cases:
    _tag = f"案例 {_c.get('slug') or _c.get('id')}"
    if _c.get("slug") in _seen_slug:
        problems.append(f"{_tag} slug 重复, 详情路由会串书")
    if _c.get("id") in _seen_id:
        problems.append(f"{_tag} id 重复")
    _seen_slug.add(_c.get("slug")); _seen_id.add(_c.get("id"))
    for _f in ("id", "slug", "title", "type", "positioning", "spaceDesign",
               "materialColor", "details", "transferable", "notLearn",
               "verdict", "sources", "gallery"):
        if not _c.get(_f):
            problems.append(f"{_tag} 缺 {_f}, 详情页打开会缺块/报错")
    _cov = _c.get("cover")
    if _c.get("coverShard") is not None:
        if not (isinstance(_c["coverShard"], int) and 0 <= _c["coverShard"] < covers_total):
            problems.append(f"{_tag} 封面 coverShard 越界, 封面白图")
    elif not (isinstance(_cov, str) and _cov.startswith("https://")):
        problems.append(f"{_tag} 封面不是 https URL 也不是内嵌封面分片: {_cov!r}")
    for _g in _c.get("gallery") or []:
        if not _g.get("kind") or not _g.get("caption"):
            problems.append(f"{_tag} 图库图缺 kind/caption")
        _s = _g.get("src")
        if isinstance(_s, int):
            if not (0 <= _s < len(_img_sizes)):
                problems.append(f"{_tag} 图库数字 src {_s} 越界, 详情图白图")
        elif not (isinstance(_s, str) and _s.startswith("https://")):
            problems.append(f"{_tag} 图库 src 无效: {_s!r}")

# 新书严格门 (结构部分; 远程图尺寸在联网段查)
for _c in _new_cases:
    _tag = f"新书 {_c.get('slug')}"
    _gal = _c.get("gallery") or []
    if not (6 <= len(_gal) <= 10):
        problems.append(f"{_tag} 图库 {len(_gal)} 张, 规定 6-10 张")
    _cov = _c.get("cover")
    if _c.get("coverShard") is not None:
        _ci = _c["coverShard"]
        if _ci < len(_cover_urls):
            _w, _h = _webp_size(_b64.b64decode(_cover_urls[_ci].split(",", 1)[1]))
            if _w < 580 or not (0.65 < _w / max(_h, 1) < 0.80):
                problems.append(f"{_tag} 内嵌封面 {_w}x{_h} 有效宽<580 或非竖版, 落位必糊")
        if _c.get("coverIdx") is None:
            problems.append(f"{_tag} 内嵌封面缺 coverIdx, 详情 hero 背景无原图可换")
    for _g in _gal:
        if isinstance(_g.get("src"), int) and 0 <= _g["src"] < len(_img_sizes):
            if _img_sizes[_g["src"]][0] < 800:
                problems.append(f"{_tag} 详情图 __IMGS[{_g['src']}] 宽 "
                                f"{_img_sizes[_g['src']][0]}<800, 详情显示必糊")

cases = len(_cases) or len(re.findall(r'"slug":', html))
print(f"案例 {cases} 本 · 数字图索引 {len(numeric)} (上限 {imgs_total}) · "
      f"封面索引 {len(cover_idx)} (上限 {covers_total})"
      + (f" · 新书严格门 {[c.get('slug') for c in _new_cases]}" if _new_keys else ""))

# --- 网络检查: 原图 + 高清变换 ---
if "--offline" not in sys.argv:
    urls = {u for u in re.findall(r'https://[^\s"\'<>]+', _all_data_text)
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
        # 2026-12-27: CDN 并发限流会 Remote-closed 误报 1395 张; 瞬时错误重试 3 次, 4xx 不重试
        last = None
        for _try in range(3):
            req = urllib.request.Request(
                urllib.parse.quote(url, safe=":/?&=#%"), headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-1023"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    r.read(1024)
                    return r.status
            except Exception as e:  # noqa: BLE001
                last = getattr(e, "code", str(e))
                if isinstance(last, int) and 400 <= last < 500:
                    return last
        return last

    with concurrent.futures.ThreadPoolExecutor(max_workers=48) as ex:
        results = list(ex.map(check, check_urls))
    for u, r in zip(check_urls, results):
        if r not in (200, 206):
            problems.append(f"图片不可达 [{r}] {u}")

    # 新书严格门 (远程部分): 实测封面高清档与每张详情图的真实像素尺寸,
    # 只查可达不够——可达但小图落位照样糊 (2026-12-22 新书封面糊的教训)
    def fetch_size(url):
        req = urllib.request.Request(
            urllib.parse.quote(url, safe=":/?&=#%"),
            headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-524287"})
        # 2026-12-29: 限流截断不抛异常只会解析失败(no-sof/unknown), 旧逻辑 break 后直接误报;
        # 改为解析失败也重试(退避), 判定标准不变。
        import time as _time
        last = "unknown-format"
        for _try in range(4):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = r.read(524288)
                    _exp = r.headers.get("Content-Length")
                    if _exp and len(data) < min(int(_exp), 524288):
                        raise IOError(f"truncated {len(data)}/{_exp}")
            except Exception as e:  # noqa: BLE001
                last = getattr(e, "code", str(e))
                _time.sleep(1 + _try)
                continue
            if data[:3] == b"\xff\xd8\xff":  # JPEG: 扫 SOF 段
                i = 2
                while i + 9 < len(data):
                    if data[i] != 0xFF:
                        i += 1; continue
                    marker = data[i + 1]
                    if marker in (0xC0, 0xC1, 0xC2):
                        return (int.from_bytes(data[i + 7:i + 9], "big"),
                                int.from_bytes(data[i + 5:i + 7], "big"), 200)
                    if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                        i += 2; continue
                    i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
                last = "jpeg-no-sof"
            elif data[:8] == b"\x89PNG\r\n\x1a\n":
                return (int.from_bytes(data[16:20], "big"),
                        int.from_bytes(data[20:24], "big"), 200)
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                w, h = _webp_size(data)
                return (w, h, 200)
            else:
                last = "unknown-format"
            _time.sleep(1 + _try)
        return (0, 0, last)

    # 2026-12-24: 严格门原串行逐张 fetch_size (250本约2363张) 跑>25min被中断;
    # 改32并发预取到缓存, 下面的判定/输出顺序与逻辑不变。
    _size_urls = []
    for _c in _new_cases:
        _cov = _c.get("cover")
        if isinstance(_cov, str) and _cov.startswith("https://"):
            _size_urls.append(
                re.sub(r"/(small_jpg|medium_jpg|newsletter|large_jpg)/",
                       "/slideshow/", _cov)
                if "images.adsttc.com" in _cov else detail_hi(_cov))
        for _g in _c.get("gallery") or []:
            _s = _g.get("src")
            if isinstance(_s, str) and _s.startswith("https://"):
                _size_urls.append(detail_hi(_s))
    _size_urls = sorted(set(_size_urls))
    print(f"新书严格门实测 {len(_size_urls)} 张图尺寸 (32并发)…", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        _size_cache = dict(zip(_size_urls, ex.map(fetch_size, _size_urls)))

    for _c in _new_cases:
        _tag = f"新书 {_c.get('slug')}"
        _cov = _c.get("cover")
        if isinstance(_cov, str) and _cov.startswith("https://"):
            # 封面落位档: adsttc 用 slideshow, 其余用 detail_hi 原图
            _hi = (re.sub(r"/(small_jpg|medium_jpg|newsletter|large_jpg)/",
                          "/slideshow/", _cov)
                   if "images.adsttc.com" in _cov else detail_hi(_cov))
            _w, _h, _st = _size_cache[_hi]
            _crop_w = min(_w, _h * 3 / 4.15)  # 竖版书面裁切后有效宽
            if _st != 200 or _crop_w < 580:
                problems.append(f"{_tag} 封面高清档 {_w}x{_h} 裁切有效宽 "
                                f"{_crop_w:.0f}<580 [{_st}], 落位必糊: {_hi}")
            else:
                print(f"  {_tag} 封面高清档 {_w}x{_h} 有效宽 {_crop_w:.0f} ✓")
        for _g in _c.get("gallery") or []:
            _s = _g.get("src")
            if isinstance(_s, str) and _s.startswith("https://"):
                _w, _h, _st = _size_cache[detail_hi(_s)]
                if _st != 200 or _w < 800:
                    problems.append(f"{_tag} 详情图 {_w}x{_h} [{_st}] "
                                    f"宽<800 或不可达, 详情显示白/糊: {_s}")
elif _new_cases:
    problems.append("--offline 下新书严格门查不了远程封面/详情图尺寸, "
                    "每日入库必须联网跑 --new-case")

if problems:
    print(f"\n✗ {len(problems)} 个问题:")
    for p in problems:
        print(" ", p)
    sys.exit(1)
print("✓ 全部图片检查通过")
