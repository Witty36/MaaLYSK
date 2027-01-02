"""家园观星小游戏的图像计算。坐标以 1280x720 为准，只依赖 numpy。"""

from __future__ import annotations

import math

import numpy as np

CENTER = (398, 359)
RADIUS = 340
SAMPLE_CENTER = (128, 243)
SAMPLE_RADIUS = 60
# 例图左下角的放大镜图标 (x, y, 半径)
MAGNIFIER = (76, 290, 20)
LINE_LEVEL = 0.30
FAINT_LEVEL = 0.10
# 连完还没成功时，用更低的亮度补找漏掉的暗线
FAINTEST_LEVEL = 0.07


def gray(img: np.ndarray) -> np.ndarray:
    return img[:, :, :3].astype(np.float32).min(axis=2)


def blobs(mask: np.ndarray) -> list[tuple[float, float, int]]:
    """8 邻域连通块，返回 (x, y, 面积)。"""
    ys, xs = np.nonzero(mask)
    todo = set(zip(xs.tolist(), ys.tolist()))
    out = []
    while todo:
        stack = [todo.pop()]
        pts = []
        while stack:
            x, y = stack.pop()
            pts.append((x, y))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    q = (x + dx, y + dy)
                    if q in todo:
                        todo.remove(q)
                        stack.append(q)
        a = np.array(pts, dtype=np.float32)
        out.append((float(a[:, 0].mean()), float(a[:, 1].mean()), len(pts)))
    return out


def box(a: np.ndarray, r: int) -> np.ndarray:
    """(2r+1) 方框均值。"""
    k = 2 * r + 1
    p = np.pad(a.astype(np.float64), ((r + 1, r), (r + 1, r)))
    c = p.cumsum(0).cumsum(1)
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def lens_mask(shape: tuple[int, ...], lo: float, hi: float) -> np.ndarray:
    yy, xx = np.mgrid[0 : shape[0], 0 : shape[1]]
    d = np.hypot(xx - CENTER[0], yy - CENTER[1]) / RADIUS
    return (d >= lo) & (d <= hi)


def find_arrow(img: np.ndarray) -> tuple[float, float] | None:
    """寻星指针方向的单位向量（指向目标），没有指针返回 None。

    指针是镜头边缘的一段细亮弧，取弧所在圆环内的亮像素。光晕是大片的，用局部均值减掉。
    """
    g = gray(img)
    thin = (g > 170) & (g - box(g, 9) > 45) & lens_mask(img.shape, 0.76, 0.90)
    ys, xs = np.nonzero(thin)
    if len(xs) < 40:
        return None
    ang = np.arctan2(ys - CENTER[1], xs - CENTER[0])
    vx, vy = float(np.cos(ang).mean()), float(np.sin(ang).mean())
    n = math.hypot(vx, vy)
    if n < 0.85:
        return None
    return vx / n, vy / n


def find_target(img: np.ndarray) -> tuple[float, float] | None:
    """寻星时露出来的目标（镜头里最大的亮点），不含圆心准星。"""
    g = gray(img)
    m = (g > 200) & lens_mask(img.shape, 0.10, 0.92)
    c = [b for b in blobs(m) if b[2] >= 8]
    if not c:
        return None
    x, y, _ = max(c, key=lambda b: b[2])
    return x, y


def find_stars(img: np.ndarray) -> list[tuple[float, float]]:
    """星座/星云阶段可以点的星星：带实心核的亮点。"""
    g = gray(img)
    core = box(g, 2) > 185
    ok = lens_mask(img.shape, 0.0, 0.93)
    yy, xx = np.mgrid[0 : img.shape[0], 0 : img.shape[1]]
    ok &= np.hypot(xx - SAMPLE_CENTER[0], yy - SAMPLE_CENTER[1]) > SAMPLE_RADIUS + 22
    ok &= (yy > 62) & (yy < 640)
    out: list[tuple[float, float]] = []
    for x, y, n in blobs(core & ok):
        if 3 <= n <= 400:
            out.append((x, y))
    return out


def sample_shape(img: np.ndarray, faint: float = FAINT_LEVEL) -> tuple[np.ndarray, np.ndarray]:
    """例图的线条掩码：清晰线条用来定位，包含暗线的掩码用来判断两颗星是否相连。"""
    r = SAMPLE_RADIUS
    x0, y0 = SAMPLE_CENTER[0] - r, SAMPLE_CENTER[1] - r
    g = gray(img[y0 : y0 + 2 * r + 1, x0 : x0 + 2 * r + 1])
    yy, xx = np.mgrid[0 : g.shape[0], 0 : g.shape[1]]
    # 星座可以画到贴近圆边，只去掉外框和放大镜。
    inside = np.hypot(xx - r, yy - r) < r - 1
    inside &= np.hypot(xx + x0 - MAGNIFIER[0], yy + y0 - MAGNIFIER[1]) > MAGNIFIER[2]
    d = np.where(inside, g - np.median(g[inside]), 0)
    top = np.percentile(d[inside], 99.7)
    return d > LINE_LEVEL * top, d > faint * top


def edge_ratio(line: np.ndarray, a: tuple[float, float], b: tuple[float, float]) -> float:
    """小图上 a-b 之间有多大比例是线条。"""
    r = line.shape[0] // 2
    n = max(4, int(math.hypot(b[0] - a[0], b[1] - a[1])))
    hit = 0
    for i in range(1, n):
        x = a[0] + (b[0] - a[0]) * i / n + r
        y = a[1] + (b[1] - a[1]) * i / n + r
        xi, yi = int(round(x)), int(round(y))
        hit += bool(line[max(0, yi - 1) : yi + 2, max(0, xi - 1) : xi + 2].any())
    return hit / (n - 1)


def coverage(line: np.ndarray, segs: list[tuple[tuple[float, float], tuple[float, float]]]) -> float:
    """线条像素被这些线段解释掉的比例。"""
    r = line.shape[0] // 2
    ys, xs = np.nonzero(line)
    if not len(xs) or not segs:
        return 0.0
    p = np.stack([xs - r, ys - r], 1).astype(np.float64)
    best = np.full(len(p), 1e9)
    for a, b in segs:
        a_, b_ = np.array(a, float), np.array(b, float)
        ab = b_ - a_
        t = np.clip(((p - a_) @ ab) / max(1e-6, ab @ ab), 0, 1)
        best = np.minimum(best, np.hypot(*(p - a_ - t[:, None] * ab).T))
    return float((best <= 2.6).mean())


def prune_lines(faint: np.ndarray, pts: list, segs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """去掉多余的线：例图里属于它的像素，几乎都已经属于别的线。"""
    r = faint.shape[0] // 2
    ys, xs = np.nonzero(faint)
    p = np.stack([xs - r, ys - r], 1).astype(np.float64)

    def distance(seg: tuple[int, int]) -> np.ndarray:
        a, b = np.array(pts[seg[0]], float), np.array(pts[seg[1]], float)
        ab = b - a
        t = np.clip(((p - a) @ ab) / max(1e-6, ab @ ab), 0, 1)
        return np.hypot(*(p - a - t[:, None] * ab).T)

    dist = {seg: distance(seg) for seg in segs}
    keep = list(segs)
    while len(keep) > 1:
        scores = []
        for seg in keep:
            others = np.min([dist[o] for o in keep if o != seg], axis=0)
            length = math.hypot(pts[seg[0]][0] - pts[seg[1]][0], pts[seg[0]][1] - pts[seg[1]][1])
            scores.append((float(((dist[seg] <= 1.5) & (others > 2.0)).sum()) / max(1.0, length), seg))
        score, seg = min(scores)
        if score >= 0.25:
            break
        keep.remove(seg)
    return keep


def solve_constellation(
    img: np.ndarray, faint_level: float = FAINT_LEVEL
) -> tuple[list[tuple[tuple[float, float], tuple[float, float]]], float]:
    """把天上的星星对到目标小图上，返回要连的线段（屏幕坐标）和可信度 0~1。

    小图只是等比缩小、不旋转。枚举缩放和平移：用任意两颗星去对小图线条的外接框。
    """
    stars = find_stars(img)
    line, faint = sample_shape(img, faint_level)
    r = line.shape[0] // 2
    ys, xs = np.nonzero(line)
    if len(stars) < 2 or len(xs) < 10:
        return [], 0.0
    lx0, lx1, ly0, ly1 = xs.min() - r, xs.max() - r, ys.min() - r, ys.max() - r
    use_x = (lx1 - lx0) >= (ly1 - ly0)
    span = (lx1 - lx0) if use_x else (ly1 - ly0)
    near = box(line.astype(float), 1) > 0
    best: tuple[float, float, list, list] = (0.0, 0.0, [], [])
    for i, a in enumerate(stars):
        for j, b in enumerate(stars):
            k = 0 if use_x else 1
            d = b[k] - a[k]
            if i == j or d < 60:
                continue
            s = d / max(1, span - 2)
            if not 1.5 < s < 9:
                continue
            # a 对应最左/最上端点，b 对应最右/最下端点，另一轴用端点附近的线条位置
            if use_x:
                ay = np.median(ys[xs - r <= lx0 + 1]) - r
                off = (a[0] / s - (lx0 + 1), a[1] / s - ay)
            else:
                ax = np.median(xs[ys - r <= ly0 + 1]) - r
                off = (a[0] / s - ax, a[1] / s - (ly0 + 1))
            for ox in (-1, 0, 1):
                for oy in (-1, 0, 1):
                    pts = [(p[0] / s - off[0] + ox, p[1] / s - off[1] + oy) for p in stars]
                    on = []
                    for q, p in enumerate(pts):
                        xi, yi = int(round(p[0] + r)), int(round(p[1] + r))
                        if 0 <= xi < line.shape[1] and 0 <= yi < line.shape[0] and near[yi, xi]:
                            on.append(q)
                    if len(on) < 2:
                        continue
                    segs = []
                    for u in range(len(on)):
                        for v in range(u + 1, len(on)):
                            pu, pv = pts[on[u]], pts[on[v]]
                            if edge_ratio(faint, pu, pv) < 0.78:
                                continue
                            L = math.hypot(pv[0] - pu[0], pv[1] - pu[1])
                            mid = False
                            for w in on:
                                if w in (on[u], on[v]):
                                    continue
                                pw = pts[w]
                                t = ((pw[0] - pu[0]) * (pv[0] - pu[0]) + (pw[1] - pu[1]) * (pv[1] - pu[1])) / max(1e-6, L * L)
                                h = abs((pw[0] - pu[0]) * (pv[1] - pu[1]) - (pw[1] - pu[1]) * (pv[0] - pu[0])) / max(1e-6, L)
                                if 0.05 < t < 0.95 and h < 2.2:
                                    mid = True
                                    break
                            if not mid:
                                segs.append((on[u], on[v]))
                    if not segs:
                        continue
                    c = coverage(line, [(pts[u], pts[v]) for u, v in segs])
                    # 覆盖差不多时取线少的方案，扣分只用于比较，不影响可信度。
                    rank = c - 0.01 * len(segs)
                    if rank > best[0]:
                        best = (rank, c, segs, pts)
    lines = prune_lines(faint, best[3], best[2])
    return [(stars[u], stars[v]) for u, v in lines], best[1]


def is_connected(img: np.ndarray, a: tuple[float, float], b: tuple[float, float]) -> bool:
    """天上 a-b 之间是否已经连好线。"""
    g = gray(img)
    hit = 0
    for i in range(3, 18):
        x = int(round(a[0] + (b[0] - a[0]) * i / 20))
        y = int(round(a[1] + (b[1] - a[1]) * i / 20))
        near = g[max(0, y - 3) : y + 4, max(0, x - 3) : x + 4]
        around = g[max(0, y - 14) : y + 15, max(0, x - 14) : x + 15]
        hit += bool(near.max() - np.median(around) > 45)
    return hit >= 11


def star_brightness(img: np.ndarray, stars: list[tuple[float, float]], r: int = 11) -> list[float]:
    """每颗星周围的亮度总量，闪烁时会明显变大。"""
    g = gray(img)
    out = []
    for x, y in stars:
        xi, yi = int(round(x)), int(round(y))
        out.append(float(g[max(0, yi - r) : yi + r + 1, max(0, xi - r) : xi + r + 1].sum()))
    return out


def flash_order(series: list[list[float]], times: list[float], min_gain: float = 0.10) -> list[int]:
    """亮度时间序列 -> 闪烁顺序。同一颗星隔开再次闪会算两次。"""
    a = np.array(series, dtype=np.float64)
    if a.size == 0:
        return []
    gain = a / np.maximum(1.0, np.median(a, axis=0)) - 1
    events: list[tuple[float, int]] = []
    for s in range(a.shape[1]):
        up = gain[:, s] > min_gain
        t = 0
        while t < len(up):
            if up[t]:
                e = t
                while e + 1 < len(up) and up[e + 1]:
                    e += 1
                k = t + int(np.argmax(gain[t : e + 1, s]))
                events.append((times[k], s))
                t = e + 1
            else:
                t += 1
    events.sort()
    return [s for _, s in events]
