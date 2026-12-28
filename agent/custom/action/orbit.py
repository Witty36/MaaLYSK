import re

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils import logger


def orbit_floor(text):
    # 只读详情页标题，避免将怪物或队伍编号当成楼层。
    title = re.sub(r"\s+", "", text).replace("O", "0").replace("o", "0")
    # 楼层显示为三位数。整行 OCR 可能将 140 读成 40，不能直接采用残缺数字。
    match = re.search(r"(?<!\d)(\d{3})(?!\d)", title)
    return int(match[1]) if match else 0


def double_team(level, title, team_two):
    return team_two or "综合试炼" in title or (level >= 30 and level % 10 == 0)


@AgentServer.custom_action("OrbitFloor")
class OrbitFloor(CustomAction):
    """详情页重新核对楼层与队伍数。波动轨道也可能在非整十层要求双队。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        frame = context.tasker.controller.post_screencap().wait().get()
        if frame is None or context.tasker.stopping:
            return self.RunResult(success=False)
        header = context.run_recognition("轨道楼层标题", frame)
        title = "".join(item.text for item in header.filtered_results) if header and header.hit else ""
        level = orbit_floor(title)
        if not level:
            digits = context.run_recognition("轨道楼层数字", frame)
            if digits and digits.hit:
                level = orbit_floor(digits.best_result.text)
        second = context.run_recognition("轨道第二队标志", frame)
        dual = double_team(level, title, bool(second and second.hit))
        track = context.get_anchor("当前轨道") or ""
        male = track.partition("确认定向轨道_")[2]
        logger.info(f"{track}，第 {level or '?'} 层，"
                    f"{'双队' if dual else '单队'}")
        changes = {
            "智能编队配置": {"attach": {"限定男主": male}},
            "轨道选择第一队": {"enabled": dual},
            "轨道检查单队": {"enabled": not dual},
            "轨道检查挑战次数": {"attach": {"楼层": level}},
        }
        team = context.get_node_data("智能编队选卡") or {}
        if team.get("enabled") is True:
            changes["轨道调整编队"] = {"enabled": True}
            changes["智能编队配置"]["attach"]["第一队卡表"] = ""
            changes["智能编队比较芯核"] = {"enabled": False}
        return self.RunResult(success=context.override_pipeline(changes))


@AgentServer.custom_action("OrbitCount")
class OrbitCount(CustomAction):
    """复用当前任务的节点命中次数。双队的半场结算不计层数。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        limits = context.get_node_data(argv.node_name)["attach"]
        try:
            failures = int(limits["失败"])
            if not (1 <= failures <= 99):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            logger.error("失败次数应为 1～99")
            return self.RunResult(success=False)

        wins = context.get_hit_count("轨道战斗胜利")
        losses = context.get_hit_count("轨道战斗失败")
        won = context.get_anchor("轨道结算操作") == "轨道胜利结算"
        if won and losses:
            if not context.clear_hit_count("轨道战斗失败"):
                return self.RunResult(success=False)
            losses = 0

        floors = None
        if context.get_node_data("继续定向轨道")["enabled"]:
            remaining = context.get_anchor("定向轨道剩余次数")
            floors = {f"轨道剩余{i}次": i for i in range(1, 4)}.get(remaining)
            if floors is None:
                logger.error("未确认定向轨道剩余次数")
                return self.RunResult(success=False)

        progress = f"{wins}/{floors}" if floors else str(wins)
        logger.info(f"已通关 {progress} 层，连续失败 {losses}/{failures} 次")
        stop = losses >= failures or (floors is not None and wins >= floors)
        changes = {"轨道达到上限": {"enabled": stop}}
        if floors is not None:
            logger.info(f"【定向轨道】剩余 {max(0, floors - wins)}/3 次")
        if won and not stop:
            level = limits.get("楼层", 0)
            wave = context.get_anchor("当前轨道") == "确认开放轨道·波动"
            # 不能确认下一层、即将到整十层或波动模式时，从详情页重新检查。
            chain = bool(level and level % 10 != 9 and not wave)
            changes["轨道胜利结算"] = {
                "next": ["进入下一关战斗", "轨道退出本关"] if chain else ["轨道退出本关"]
            }
            if chain:
                changes[argv.node_name] = {"attach": {"楼层": level + 1}}
        return self.RunResult(success=context.override_pipeline(changes))
