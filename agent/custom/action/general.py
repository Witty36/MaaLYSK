from __future__ import annotations

from datetime import datetime, timedelta, timezone

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils import logger
from utils.params import parse_params


@AgentServer.custom_action("DisableNode")
class DisableNode(CustomAction):
    """Disable one pipeline node at runtime.

    运行时把 ``{节点名: {"enabled": false}}`` 通过 ``override_pipeline`` 合并进当前
    pipeline，之后 MaaFW 不再执行该节点（跳过识别与动作）。注意只影响后续执行，
    已在队列中/本次已命中的流程不受影响。

    Examples:
        `custom_action_param`::

            {
                "node_name": "NodeName"
            }
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            node_name = parse_params(argv.custom_action_param, "node_name")["node_name"]
        except ValueError as error:
            logger.error("DisableNode: %s", error)
            return CustomAction.RunResult(success=False)

        context.override_pipeline({node_name: {"enabled": False}})
        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("NodeOverride")
class NodeOverride(CustomAction):
    """Pass a pipeline override object directly to context.override_pipeline().

    DisableNode 的通用形态：把整份覆盖配置原样交给 MaaFW，运行时任意改动节点的
    recognition / action / next / timeout 等字段。覆盖字典的 key 就是 pipeline
    节点名，值是该节点要改的字段。

    Examples:
        `custom_action_param`::

            {
                "NodeName": {
                    "enabled": false,
                    "timeout": 1000
                }
            }
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            pipeline_override = parse_params(argv.custom_action_param)
        except ValueError as error:
            logger.error("NodeOverride: %s", error)
            return CustomAction.RunResult(success=False)

        if pipeline_override:
            context.override_pipeline(pipeline_override)
        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("ResetCount")
class ResetCount(CustomAction):
    """Clear hit counters for one or more nodes.

    清空节点的命中计数 hit_count。MaaFW 节点可配 ``max_hit_count`` 限制命中次数
    （常用于"循环 N 次后跳出"）。当流程用 JumpBack 反复回到同一节点时，计数会
    一直累积，需要按场景主动清零才能重新计。

    ``strict=True`` 时任一节点清零失败，整个 action 判定为失败；
    ``strict=False``（默认）只标记失败节点，不影响 action 成功。

    Examples:
        `custom_action_param`::

            {
                "nodes": ["NodeA", "NodeB"],
                "strict": false
            }
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            params = parse_params(argv.custom_action_param)
        except ValueError as error:
            logger.error("ResetCount: %s", error)
            return CustomAction.RunResult(success=False)

        nodes = params.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            logger.error("ResetCount requires non-empty custom_action_param.nodes.")
            return CustomAction.RunResult(success=False)

        strict = params.get("strict", False)
        if not isinstance(strict, bool):
            logger.error("ResetCount requires boolean custom_action_param.strict.")
            return CustomAction.RunResult(success=False)

        has_failure = False
        for node_name in nodes:
            if not isinstance(node_name, str) or not node_name:
                has_failure = True
                continue
            if not context.clear_hit_count(node_name):
                has_failure = True

        return CustomAction.RunResult(success=not (strict and has_failure))


@AgentServer.custom_action("SubTask")
class SubTask(CustomAction):
    """Run sub tasks in order from a custom action node.

    ``run_task`` 以子任务名为入口跑一段独立 pipeline，``task_detail.status.failed``
    表示该段任务是否执行失败。

    ``continue=true``：某个子任务失败后仍继续跑后续子任务；
    ``strict=true``（默认）：任一子任务失败即让本 action 判定失败。

    Examples:
        `custom_action_param`::

            {
                "sub": ["TaskA", "TaskB"],
                "continue": false,
                "strict": true
            }
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            params = parse_params(argv.custom_action_param)
        except ValueError as error:
            logger.error("SubTask: %s", error)
            return CustomAction.RunResult(success=False)

        tasks = params.get("sub")
        if not isinstance(tasks, list) or not tasks:
            logger.error("SubTask requires non-empty custom_action_param.sub.")
            return CustomAction.RunResult(success=False)

        continue_on_failure = bool(params.get("continue", False))
        strict = bool(params.get("strict", True))
        has_failure = False

        for task_name in tasks:
            if not isinstance(task_name, str) or not task_name:
                has_failure = True
                if not continue_on_failure:
                    break
                continue

            task_detail = context.run_task(task_name)
            if task_detail and task_detail.status.failed:
                has_failure = True
                if not continue_on_failure:
                    break

        return CustomAction.RunResult(success=not (has_failure and strict))


BEIJING = timezone(timedelta(hours=8))


def game_weekday(now: datetime, reset_hour: int = 5) -> int:
    return (now.astimezone(BEIJING) - timedelta(hours=reset_hour)).isoweekday()


@AgentServer.custom_action("WeeklySchedule")
class WeeklySchedule(CustomAction):
    """按配置顺序选择本轮未命中的首个开放节点，保留 Interface 的启停设置。

    custom_action_param 示例
        {"schedule": [{"node": "周常领取", "days": [1, 4]}], "reset_hour": 5}

    默认更新当前节点的 next，无候选时结束。需要先导航时，target 指定
    导航后分流的节点，gate 指定有候选时才启用的导航入口。
    每个分支完成后回到调度节点即可继续选择下一项。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            params = parse_params(argv.custom_action_param, "schedule")
            schedule = params["schedule"]
            hour = params.get("reset_hour", 5)
            if type(hour) is not int or not 0 <= hour <= 23:
                raise ValueError("reset_hour 应为 0～23 的整数")
            if not isinstance(schedule, list) or not schedule:
                raise ValueError("schedule 应为非空数组")
            target = params.get("target", argv.node_name)
            gate = params.get("gate")
            report_label = params.get("report_label")
            if not isinstance(target, str) or not target or not context.get_node_data(target):
                raise ValueError(f"无效的分流节点 {target}")
            if gate is not None and (not isinstance(gate, str) or not gate
                                     or gate == target or not context.get_node_data(gate)):
                raise ValueError(f"无效的入口节点 {gate}")
            if report_label is not None and (not isinstance(report_label, str) or not report_label.strip()):
                raise ValueError("report_label 应为非空字符串")

            day = game_weekday(datetime.now(BEIJING), hour)
            selected = None
            available = []
            started = False
            for item in schedule:
                if not isinstance(item, dict):
                    raise ValueError("schedule 的每项应为对象")
                node, days = item.get("node"), item.get("days")
                if not isinstance(node, str) or not node:
                    raise ValueError("缺少候选节点名")
                if not isinstance(days, list) or not days or any(
                    type(d) is not int or not 1 <= d <= 7 for d in days
                ):
                    raise ValueError(f"{node} 的 days 应填写 1～7 的星期序号")
                data = context.get_node_data(node)
                if not data:
                    raise ValueError(f"找不到候选节点 {node}")
                label = item.get("label", node)
                if not isinstance(label, str) or not label.strip():
                    raise ValueError(f"候选节点 {node} 的 label 应为非空字符串")
                if day in days and data.get("enabled", True):
                    available.append(label)
                    if context.get_hit_count(node):
                        started = True
                    elif selected is None:
                        selected = node
        except ValueError as error:
            logger.error("WeeklySchedule: %s", error)
            return self.RunResult(success=False)

        changes = {target: {"next": [selected] if selected else []}}
        if gate is not None:
            changes[gate] = {"enabled": selected is not None}
        if not context.override_pipeline(changes):
            return self.RunResult(success=False)
        if report_label and not started:
            weekday = "一二三四五六日"[day - 1]
            names = "、".join(available) or "无"
            logger.info(f"周{weekday}{report_label}｜{names}")
        return self.RunResult(success=True)
