"""思念总览与战斗选卡页共用的卡面指纹。只保存中心图案的 64 位 pHash。"""

from functools import lru_cache
import re

import cv2
import numpy as np

from utils.runtime_paths import get_runtime_paths
from .battle_team import MALES, swatch


MAX_DISTANCE = 8
EDITOR_TOP = 690


def fingerprint(frame, left, top, width):
    # 按卡面宽度归一化，避开左上星谱、套装与队伍标签、底部等级和品阶。
    x1, x2 = left + round(width * .12), left + round(width * .88)
    y1, y2 = top + round(width * .26), top + round(width * .71)
    if x1 < 0 or y1 < 0 or x2 > frame.shape[1] or y2 > frame.shape[0]:
        return ""
    patch = cv2.cvtColor(frame[y1:y2, x1:x2, :3], cv2.COLOR_BGR2GRAY)
    small = cv2.resize(patch, (32, 32), interpolation=cv2.INTER_AREA)
    if small.std() < 5:
        return ""
    low = cv2.dct(small.astype(np.float32))[:8, :8]
    return np.packbits(low > np.median(low)).tobytes().hex()


def matches(first, second):
    if not first or not second:
        return False
    return (int(first, 16) ^ int(second, 16)).bit_count() <= MAX_DISTANCE


def similar_name(first, second):
    """允许同一男主的一个错字、漏字或截断，不能只靠相似名字上阵。"""
    male = next((m for m in MALES if first.startswith(m) and second.startswith(m)), None)
    if not male:
        return False
    a, b = first[len(male):], second[len(male):]
    if a.endswith(("…", "...")) or b.endswith(("…", "...")):
        a, b = a.rstrip("…."), b.rstrip("….")
        return min(len(a), len(b)) >= 2 and (a.startswith(b) or b.startswith(a))
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    if len(a) > len(b):
        a, b = b, a
    return len(b) == len(a) + 1 and any(a == b[:i] + b[i+1:] for i in range(len(b)))


@lru_cache(maxsize=1)
def star_templates():
    paths = get_runtime_paths()
    folder = paths.resource_dir / "base/image/fight/roster"
    if not folder.is_dir():
        folder = paths.project_root / "assets/resource/base/image/fight/roster"
    return {stars: cv2.imdecode(np.fromfile(folder / f"思念{stars}星.png", np.uint8), cv2.IMREAD_GRAYSCALE)
            for stars in (3, 4, 5)}


def match_editor_card(frame, x, label_y, observed, targets):
    """调用方已选定日冕或月晖。只在精确名称未命中时比对同组候选。"""
    if observed in targets:
        return observed
    possible = {name: attrs for name, attrs in targets.items()
                if re.fullmatch(r"[0-9a-f]{16}", attrs.get("卡面指纹") or "")
                and similar_name(observed, name)}
    if not possible or not EDITOR_TOP <= label_y - 148 <= 985:
        return None
    # 用星标定位卡面，避开标题 OCR 框偏移和不同页面的尺寸差异。
    strip = cv2.cvtColor(frame[label_y-42:label_y-8, x+70:x+154, :3], cv2.COLOR_BGR2GRAY)
    results = []
    for stars, template in star_templates().items():
        match = cv2.matchTemplate(strip, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (dx, dy) = cv2.minMaxLoc(match)
        results.append((score, stars, x + dx - 3, label_y - 42 + dy + template.shape[0] // 2))
    results.sort(reverse=True)
    score, stars, left, center = results[0]
    if stars == 3 or score < .70 or score - results[1][0] < .025:
        return None
    color = swatch(frame, left + 18, center - 103)
    if not color:
        return None
    candidates = {name: attrs["卡面指纹"] for name, attrs in possible.items()
                  if attrs.get("星级") == stars and attrs.get("星谱") == color}
    if not candidates:
        return None
    variants = {fingerprint(frame, left, center + offset, 138) for offset in range(-126, -117)}
    hits = [name for name, stored in candidates.items() if any(matches(stored, value) for value in variants)]
    return hits[0] if len(hits) == 1 else None
