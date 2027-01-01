from collections import Counter
import json
import re
from time import sleep

import cv2
from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils import logger
from utils.logger import plain, success

from .battle_database import read_archive, roster_path
from .battle_roster import report_lineup
from .battle_score import best_partner, detail_lineups


def orbit_floor(text):
    # 只读详情页标题，避免将怪物或队伍编号当成楼层。
    title = re.sub(r"\s+", "", text).replace("O", "0").replace("o", "0")
    # 楼层显示为三位数。整行 OCR 可能将 140 读成 40，不能直接采用残缺数字。
    match = re.search(r"(?<!\d)(\d{3})(?!\d)", title)
    return int(match[1]) if match else 0


def double_team(level, title, team_two):
    return team_two or "综合试炼" in title or (level >= 30 and level % 10 == 0)


def detail_swatch(frame, x, y):
    # 详情页星谱比卡面颜色浅，扩大取样范围并保留低饱和度的粉色。
    patch = frame[y - 7:y + 8, x - 8:x + 9, :3]
    hue, sat, value = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV).reshape(-1, 3).T
    visible = value >= 155
    if visible.sum() < 40:
        return None
    samples = hue[visible & (sat >= 15)]
    if len(samples) < 12:
        return ""
    ranges = {"红": (0, 10), "黄": (12, 33), "绿": (36, 86),
              "蓝": (88, 117), "紫": (120, 149), "粉": (150, 174)}
    counts = {color: int(((samples >= low) & (samples < high)).sum())
              for color, (low, high) in ranges.items()}
    counts["红"] += int((samples >= 174).sum())
    best = max(counts, key=counts.get)
    return best if counts[best] >= 0.6 * len(samples) else ""


def detail_spectra(context, frame, dual, resume):
    if getattr(frame, "shape", None) not in ((1280, 720, 3), (1280, 720, 4)):
        return {}
    result = context.run_recognition("轨道详情战场星谱", frame)
    rows = sorted((y + h // 2 for _, y, _, h in (item.box for item in result.filtered_results))
                  if result and result.hit else ())
    teams = (1,) if resume else ((0, 1) if dual else (0,))
    if len(rows) != (2 if dual or resume else 1):
        return {}
    spectra = {}
    for team in teams:
        colors = Counter(detail_swatch(frame, x, rows[team]) for x in range(476, 607, 26))
        colors.pop(None, None)
        if not colors or "" in colors:
            return {}
        spectra[team] = colors
    return spectra


def stable_detail_spectra(context, frame, dual, resume):
    previous = {}
    for attempt in range(4):
        if attempt:
            sleep(0.25)
            if context.tasker.stopping:
                return {}
            frame = context.tasker.controller.post_screencap().wait().get()
        current = detail_spectra(context, frame, dual, resume)
        if current and current == previous:
            return current
        previous = current
    return {}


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
        resume = context.run_recognition("轨道从第二场追击", frame)
        resume_second = bool(resume and resume.hit)
        if dual and not resume_second:
            locked = context.run_recognition("轨道详情首队已通关", frame)
            resume_second = bool(locked and locked.hit)
        track = context.get_anchor("当前轨道") or ""
        male = track.partition("确认定向轨道_")[2]
        logger.debug(f"{track}，第 {level or '?'} 层，"
                    f"{'双队' if dual else '单队'}")
        changes = {
            "智能编队配置": {"attach": {"限定男主": male, "续战": resume_second, "本场男主": ""}},
            "轨道选择第一队": {"enabled": dual and not resume_second},
            "轨道选择续战队": {"enabled": resume_second},
            "轨道检查单队": {"enabled": not dual and not resume_second},
            "轨道检查挑战次数": {"attach": {"楼层": level}},
        }
        team = context.get_node_data("智能编队选卡") or {}
        changes["轨道应用档案编队"] = {"enabled": False}
        if team.get("enabled") is True:
            changes["轨道调整编队"] = {"enabled": True}
            policy = (context.get_node_data("智能编队配置") or {}).get("attach", {})
            settings = changes["智能编队配置"]["attach"]
            settings["轨道档案计划"] = "[]"
            settings["轨道计划搭档"] = "{}"
            changes["智能编队比较芯核"] = {"enabled": False}
            detail_visible = getattr(frame, "shape", None) in ((1280, 720, 3), (1280, 720, 4))
            spectra = stable_detail_spectra(context, frame, dual, resume_second) if detail_visible else {}
            if spectra:
                _, people = read_archive(roster_path(policy))
                failures = context.get_hit_count("轨道战斗失败")
                mode = "定向轨道" if male else "波动轨道" if track == "确认开放轨道·波动" else "稳定轨道"
                lineups = detail_lineups(people, spectra, {**policy, **settings}, failures, mode)
                settings["轨道档案计划"] = json.dumps(lineups, ensure_ascii=False)
                if lineups:
                    changes["轨道应用档案编队"]["enabled"] = True
                    partners = {}
                    for index, role, cards in sorted(lineups):
                        label = ("第一编队", "第二编队")[index] if dual or resume_second else ""
                        report_lineup(spectra[index], role, cards, label)
                        partner = best_partner(role, people[role]["日卡"], cards["日卡"], mode)
                        if partner:
                            partners[index] = partner.identity
                    settings["轨道计划搭档"] = json.dumps(partners, ensure_ascii=False)
                else:
                    plain("思念档案未能组成完整阵容，保留现有编队")
            elif detail_visible:
                plain("未确认关卡战场星谱，保留现有编队")
        return self.RunResult(success=context.override_pipeline(changes))


@AgentServer.custom_action("OrbitCount")
class OrbitCount(CustomAction):
    """复用当前任务的节点命中次数。双队的半场结算不计层数。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        if argv.node_name == "轨道结束":
            totals = context.get_node_data("轨道检查挑战次数")["attach"]
            plain("深空试炼结束")
            plain(f"通关 {totals.get('累计通关', 0)} 层，失败 {totals.get('累计失败', 0)} 次")
            for key in ("实读奖励", "估算奖励"):
                if totals.get(key):
                    plain(f"{key} {format_rewards(totals[key])}")
            return self.RunResult(success=True)
        limits = context.get_node_data(argv.node_name)["attach"]
        try:
            failures = int(limits["失败"])
            if not (1 <= failures <= 99):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            logger.error("失败次数应为 1～99")
            return self.RunResult(success=False)

        losses = context.get_hit_count("轨道战斗失败")
        won = context.get_anchor("轨道结算操作") == "轨道胜利结算"
        if won and losses:
            if not context.clear_hit_count("轨道战斗失败"):
                return self.RunResult(success=False)
            losses = 0

        directional = context.get_node_data("继续定向轨道")["enabled"]
        total_wins = limits.get("累计通关", 0) + int(won)
        if directional:
            wins = context.get_hit_count("轨道战斗胜利")
            remaining = context.get_anchor("定向轨道剩余次数")
            floors = {f"轨道剩余{i}次": i for i in range(1, 4)}.get(remaining)
            if floors is None:
                logger.error("未确认定向轨道剩余次数")
                return self.RunResult(success=False)
        else:
            try:
                floors = int(limits.get("通关上限", 0)) or None
                if floors is not None and not 1 <= floors <= 999:
                    raise ValueError
            except (TypeError, ValueError):
                logger.error("开放轨道通关上限应为 0～999 层")
                return self.RunResult(success=False)
            wins = total_wins

        level = limits.get("楼层", 0)
        title = f"第 {level} 层" if level else "本层"
        wave = context.get_anchor("当前轨道") == "确认开放轨道·波动"
        if won:
            times = wave_times(context) if wave else ()
            duration = f"，用时 {sum(times)} 秒" if times else ""
            success(f"{title}挑战成功{duration}")
            if len(times) == 2:
                plain(f"第一半场 {times[0]} 秒，第二半场 {times[1]} 秒")
        else:
            plain(f"{title}挑战失败")
        stop = losses >= failures or (floors is not None and wins >= floors)
        changes = {
            "轨道达到上限": {"enabled": stop},
            argv.node_name: {"attach": {
                "累计通关": total_wins,
                "累计失败": limits.get("累计失败", 0) + int(not won),
                "本轨道失败": limits.get("本轨道失败", 0) + int(not won),
            }},
        }
        smart = context.get_node_data("智能编队选卡")["enabled"]
        if smart:
            settings = context.get_node_data("智能编队配置")["attach"]
            tried = settings.get("已战败男主", "").split()
            male = settings.get("本场男主")
            if won:
                tried = []
            elif male:
                tried = [name for name in tried if name != male] + [male]
            changes["智能编队配置"] = {"attach": {"已战败男主": " ".join(tried)}}
        if won:
            for key, rewards in read_rewards(context, level, wave).items():
                if not rewards:
                    continue
                plain(f"{'获得' if key == '实读奖励' else key} {format_rewards(rewards)}")
                total = dict(limits.get(key, {}))
                for item, count in rewards.items():
                    total[item] = total.get(item, 0) + count
                changes[argv.node_name]["attach"][key] = total
        if losses >= failures:
            logger.error(f"{title}连续失败 {losses} 次，停止挑战")
        elif stop and directional:
            plain("今日定向轨道次数已用尽")
        elif stop:
            plain(f"本轮已通关 {wins} 层，达到通关上限")
        if stop and directional:
            track = context.get_anchor("当前轨道") or ""
            male = track.partition("确认定向轨道_")[2]
            if male:
                track_losses = changes[argv.node_name]["attach"]["本轨道失败"]
                plain(f"{male}通关 {wins} 层，失败 {track_losses} 次")
        if won and not stop:
            # 不能确认下一层、即将到整十层或波动模式时，从详情页重新检查。
            chain = bool(level and level % 10 != 9 and not wave and not smart)
            changes["轨道胜利结算"] = {
                "next": ["进入下一关战斗", "轨道退出本关"] if chain else ["轨道退出本关"]
            }
            if chain:
                changes[argv.node_name]["attach"]["楼层"] = level + 1
        return self.RunResult(success=context.override_pipeline(changes))


def wave_times(context):
    """复用胜利标题区域的 OCR，半场用时可能拆成多个文本框。"""
    node = context.tasker.get_latest_node("战斗胜利识别")
    details = node.recognition.raw_detail if node and node.recognition else None
    if not isinstance(details, list) or not details:
        return ()
    items = details[0].get("detail", {}).get("all", [])
    text = re.sub(r"\s+", "", "".join(item["text"] for item in items))
    if "半场" in text:
        halves = dict(re.findall(r"0([12])半场用时[：:]?(\d{1,3})秒", text))
        return (int(halves["1"]), int(halves["2"])) if len(halves) == 2 else ()
    match = re.search(r"战斗用时[：:]?(\d{1,3})秒", text)
    return (int(match[1]),) if match else ()


def format_rewards(rewards):
    return "、".join(f"{name} {amount}" for name, amount in rewards.items())


def read_rewards(context, level, wave):
    frame = context.tasker.controller.post_screencap().wait().get()
    observed, estimated = {}, {}
    if frame is not None and not context.tasker.stopping:
        results = context.run_recognition("轨道结算奖励", frame)
        if results and results.hit:
            for item in results.filtered_results:
                match = re.search(r"(红钻|极空许愿券|金币)\s*[x×]?\s*([\d,，]+)", item.text)
                if match:
                    name, amount = match.groups()
                    observed[name] = int(re.sub(r"[,，]", "", amount))
        for item in ("红钻", "金币"):
            if item in observed:
                continue
            icon = context.run_recognition(f"轨道结算{item}图标", frame)
            if not icon or not icon.hit:
                continue
            x, y, width, height = icon.box
            node = "轨道结算物品数量"
            quantity = context.run_recognition(node, frame, {
                node: {"recognition": {"type": "OCR", "param": {
                    "roi": [x + width // 2, y + height, 64, 33],
                }}},
            })
            if quantity and quantity.hit:
                digits = re.sub(r"[,，]", "", quantity.best_result.text.strip())
                if digits.isdecimal():
                    observed[item] = int(digits)
        # 必须识别首通标志才估算，避免重打已通关楼层时重复记账。
        first_clear = context.run_recognition("轨道首通标志", frame)
        if level and not wave and first_clear and first_clear.hit:
            estimated = {"红钻": 60, "极空许愿券": 1} if level % 10 == 0 else {"红钻": 30}
            estimated = {key: value for key, value in estimated.items() if key not in observed}
    return {"实读奖励": observed, "估算奖励": estimated}
