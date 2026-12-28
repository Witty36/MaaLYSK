from time import monotonic

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils import logger


def team_preview(settings):
    males = ("沈星回", "黎深", "祁煜", "秦彻", "夏以昼")
    scope = settings["男主范围"]
    if settings.get("限定男主"):
        scope = settings["限定男主"]
    elif scope == "任务限定":
        scope = "未识别到限定男主"
    elif scope == "指定男主":
        scope = "、".join(name for name in males if settings.get(name)) or "未选择男主"
    enabled = []
    if settings.get("优先匹配战场星谱"):
        enabled.append("按星谱换月卡")
        if settings.get("重新编队后推荐芯核"):
            enabled.append("重新编队后推荐芯核")
    options = "、".join(enabled) or "无启用选项"
    return f"智能编队，{scope}，{options}"


@AgentServer.custom_action("BattleTeamPreview")
class BattleTeamPreview(CustomAction):
    """调用方通过 attach 传入限制，并用智能编队后续锚点接回本任务。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        settings = context.get_node_data(argv.node_name)["attach"]
        logger.info(team_preview(settings))
        return self.RunResult(success=True)


@AgentServer.custom_action("BattleTimer")
class BattleTimer(CustomAction):
    """计时保存在当前任务的节点上，半场切换不重置。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        now = monotonic()
        if argv.node_name == "战斗开始计时":
            if context.get_hit_count("进入下一关战斗") and not context.clear_hit_count("进入下一关战斗"):
                return self.RunResult(success=False)
            return self.RunResult(success=context.override_pipeline({
                "战斗超时": {"attach": {"开始时间": now}}
            }))

        start = context.get_node_data("战斗超时")["attach"]["开始时间"]
        logger.info(f"【战斗】{argv.node_name}，用时 {now - start:.1f} 秒")
        return self.RunResult(success=True)
