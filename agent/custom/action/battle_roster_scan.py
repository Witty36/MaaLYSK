"""思念总览的布局、筛选状态和正方形卡片识别。"""

from re import sub

import numpy as np

from .battle_team import MALES


CARD_LEFTS = (94, 281, 467)
LIST_TOP = 301
LIST_BOTTOM = 1155
ROLE_TABS = ((151, 177), (299, 157), (437, 157), (569, 157), (299, 201), (437, 201))
ATTRIBUTES = (
    (149, 409), (407, 409),
    (149, 613), (311, 613), (473, 613),
)


def selected_role(frame):
    # 标签文字两侧是选中底色，避开文字。
    scores = [np.mean(frame[y-9:y+9, x-51:x-40, :3]) for x, y in ROLE_TABS]
    return ROLE_TABS[int(np.argmin(scores))] if min(scores) < 135 else None


def checked_items(frame, points):
    checked = []
    for x, y in points:
        patch = frame[y-7:y+8, x-7:x+8, :3].astype(np.int16)
        if np.count_nonzero(patch[:, :, 2] - patch[:, :, 0] > 48) > 40:
            checked.append((x, y))
    return tuple(checked)


def album_layout(positions):
    """根据相邻卡名行距识别布局，列表停在中间也无需滑动。"""
    rows = []
    for y in sorted(positions.values()):
        if not rows or y - rows[-1] > 24:
            rows.append(y)
    if len(rows) >= 2:
        gaps = np.diff(rows)
        square = any(abs(gap - 216) <= 15 for gap in gaps)
        portrait = any(abs(gap - 371) <= 15 for gap in gaps)
        if square != portrait:
            return "正方形" if square else "长方形"
        return None
    return top_layout(positions)


def top_layout(positions):
    """单独判断首行是否位于列表顶部。"""
    if not positions:
        return None
    first = min(positions.values())
    if abs(first - 473) <= 22:
        return "正方形"
    if abs(first - 626) <= 22:
        return "长方形"
    return None


def album_level_y(frame, left, name_y):
    # 星形横笔的高亮行比 OCR 标题框更稳定，定位等级数字的中心。
    center = name_y - 24
    stripe = frame[center - 10:center + 11, left + 100:left + 151, :3]
    # 滚动停在非整数像素时，星标会被插值变暗，取相邻行的亮度变化。
    edge = np.diff(stripe.min(axis=2).mean(axis=1))
    if edge.max() < 12:
        return None
    return int(edge.argmax()) + 1 + center - 10 - 7


def album_rank(frame, left, y):
    # 三片菱形按左、上、右顺序点亮，暗色底纹不计入品阶。
    rank = 0
    for dx, dy in ((52, 11), (60, 4), (68, 11)):
        patch = frame[y+dy-2:y+dy+3, left+dx-2:left+dx+3, :3]
        if np.count_nonzero(patch.min(axis=2) > 132) < 10:
            break
        rank += 1
    return rank


STUCK_END = 3
MAX_PAGES = 150


def count_stuck(previous, current, stuck):
    """按同名思念纵坐标变化的中位数判断是否滑动，允许 OCR 框抖动。"""
    if not current:
        return stuck + 1
    if not previous:
        return 0
    shifts = sorted(abs(current[name] - previous[name]) for name in current.keys() & previous.keys())
    return stuck + 1 if shifts and shifts[len(shifts) // 2] <= 6 else 0


def archive_name(text):
    name = "".join(text.split())
    male = next((role for role in MALES if name.startswith(role)), None)
    if not male or any(role in name[len(male):] for role in MALES):
        return ""
    name = sub(r"[·•・:：]", "", name)
    if len(name) <= len(male) + 1:
        return ""
    return name
