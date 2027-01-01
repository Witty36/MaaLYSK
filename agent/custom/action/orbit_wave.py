"""波动补星列表的星数识别和本轮进度。页面导航由 Pipeline 执行。"""

from dataclasses import dataclass
import re

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from utils import logger
from utils.logger import plain


FLOOR = re.compile(r"(?:试炼关卡|综合试炼)\s*([0-9Oo]{3})(?![0-9Oo])")


@dataclass(frozen=True)
class WaveRow:
    level: int
    stars: int | None


def wave_rows(frame, results):
    """只统计完整行的金色星星。0 颗或颜色不明确的行不参加补星。"""
    rows = {}
    for item in results:
        floor = FLOOR.search(item.text)
        if not floor:
            continue
        level = int(floor[1].replace("O", "0").replace("o", "0"))
        if not 1 <= level <= 60:
            continue
        _, y, _, height = item.box
        center = y + height // 2
        if not 371 <= center <= 804:
            continue
        patch = frame[center - 9:center + 9, 634:698, :3].astype(np.int16)
        b, g, r = np.moveaxis(patch, -1, 0)
        gold = (r >= 190) & (g >= 135) & (r - g >= 15) & (g - b >= 40)
        spans = np.flatnonzero(np.diff(np.r_[False, gold.sum(axis=0) >= 2, False]))
        counts = [np.count_nonzero(gold[:, left:right]) for left, right in zip(spans[::2], spans[1::2])]
        # 星数会写入 Pipeline 的 attach，必须是可序列化的 Python 整数。
        stars = sum(1 for n in counts if n >= 35)
        confirmed = all(n >= 35 or n <= 10 for n in counts)
        rows[level] = WaveRow(level, stars if 1 <= stars <= 3 and confirmed else None)
    return rows


def next_wave_target(rows, attempted):
    return next((row for row in sorted(rows.values(), key=lambda row: row.level)
                 if row.stars in (1, 2) and row.level not in attempted), None)


def wave_target_override(level):
    expected = [rf"(?:试炼关卡|综合试炼)\s*{level:03d}(?!\d)"]
    digits = [rf"(?<!\d){level:03d}(?!\d)"]
    return {
        name: {"recognition": {"type": "OCR", "param": {"roi": roi, "expected": patterns}}}
        for name, roi, patterns in (
            ("波动补星跳转楼层", [492, 366, 131, 443], expected),
            ("波动补星地图目标楼层", [300, 463, 204, 122], digits),
            ("波动补星详情楼层", [320, 54, 390, 109], digits),
        )
    }


@AgentServer.custom_action("WaveStarPage")
class WaveStarPage(CustomAction):
    """从列表顶部开始扫描，每层在本次任务最多挑战一次。"""

    def run(self, context, argv):
        frame = context.tasker.controller.post_screencap().wait().get()
        if frame is None or frame.shape[:2] != (1280, 720) or context.tasker.stopping:
            return self.RunResult(success=False)
        result = context.run_recognition("波动补星列表楼层", frame)
        items = result.filtered_results if result and result.hit else []
        rows = wave_rows(frame, items)
        if not rows:
            logger.warning("未识别到波动楼层列表，停止补星")
            return self.RunResult(success=False)

        state = context.get_node_data(argv.node_name)["attach"]
        levels = sorted(rows)
        previous = state.get("上一页楼层", [])
        toward_top = state.get("回到顶部", True) and levels[0] != 1
        repeated = state.get("重复页数", 0) + 1 if levels == previous else 0
        passes = state.get("翻页次数", 0) + 1
        attempted = set(state.get("已尝试楼层", []))
        seen = set(state.get("已识别楼层", []))
        if not toward_top:
            seen.update(levels)
        frontier = min((int(floor[1].replace("O", "0").replace("o", "0"))
                        for item in items if (floor := FLOOR.search(item.text))
                        and any("未通过" in marker.text and abs(marker.box[1] - item.box[1]) <= 8
                                for marker in items)), default=0)
        all_cleared_rows_seen = frontier > 0 and set(range(1, frontier)).issubset(seen)
        target = None if toward_top else next_wave_target(rows, attempted)
        pending = state.get("待复查楼层", 0)
        if pending in rows and not toward_top:
            stars = rows[pending].stars
            if stars is not None:
                logger.info(f"波动第{pending:03d}层补星结果 {state['原星数']} → {stars} 星")
                state = {**state, "待复查楼层": 0}

        changes = {}
        if target:
            logger.info(f"选择波动第{target.level:03d}层补星，当前 {target.stars} 星")
            attempted.add(target.level)
            state = {**state, "待复查楼层": target.level, "原星数": target.stars}
            changes.update(wave_target_override(target.level))
            next_nodes = ["波动补星跳转楼层"]
            toward_top, levels, repeated, passes, seen = True, [], 0, 0, set()
        elif repeated >= 2 or passes >= 64 or (not toward_top and (60 in seen or all_cleared_rows_seen)):
            complete = bool(seen) and seen == set(range(1, max(seen) + 1))
            if toward_top or (not all_cleared_rows_seen and (passes >= 64 or not complete)):
                logger.warning("波动楼层列表扫描不完整，结束本轮补星")
            else:
                plain("波动轨道没有其他可补星的楼层" if attempted else "波动轨道没有可补星的楼层")
            next_nodes = ["波动补星关闭列表"]
        else:
            next_nodes = ["波动补星列表向上" if toward_top else "波动补星列表向下"]
        changes[argv.node_name] = {
            "next": next_nodes,
            "attach": {
                **state,
                "回到顶部": toward_top, "上一页楼层": levels,
                "重复页数": repeated, "翻页次数": passes, "已尝试楼层": sorted(attempted),
                "已识别楼层": sorted(seen),
            },
        }
        return self.RunResult(success=context.override_pipeline(changes))
