import json
from collections import Counter
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from custom.action import battle as battle_action, battle_cores, battle_roster, battle_team, orbit, orbit_wave, general
from custom.reco import battle


class BattleTest(unittest.TestCase):
    def test_manual_and_auto(self):
        image = np.full((720, 1280, 3), 40, np.uint8)
        args = SimpleNamespace(image=image)
        detect = battle.BattleManual()
        self.assertIsNone(detect.analyze(None, args))
        image[20:42, 1152:1190] = 95
        image[20:24, 1152:1190] = 255
        self.assertEqual(battle.battle_mode(image), "手动")
        x, y, w, h = detect.analyze(None, args).box
        self.assertTrue(1090 < x < x+w < 1143 and 20 < y < y+h < 50)
        image[27:49, 1100:1138] = 150
        self.assertEqual(battle.battle_mode(image), "自动")
        self.assertIsNone(detect.analyze(None, args))
        self.assertIsNone(battle.battle_mode(np.zeros((1280, 720, 3), np.uint8)))

    def test_timer_across_halves(self):
        ctx = Mock()
        ctx.override_pipeline.return_value = True
        ctx.get_hit_count.return_value = 4
        ctx.clear_hit_count.return_value = True
        with patch.object(battle_action, "monotonic", return_value=100.0):
            self.assertTrue(battle_action.BattleTimer().run(
                ctx, SimpleNamespace(node_name="战斗开始计时")).success)
        ctx.clear_hit_count.assert_called_once_with("进入下一关战斗")
        ctx.override_pipeline.assert_called_once_with({"战斗超时": {"attach": {"开始时间": 100.0}}})
        ctx.get_node_data.return_value = {"attach": {"开始时间": 100.0, "超时秒数": 360}}
        timeout = battle.BattleTimeout()
        args = SimpleNamespace(node_name="战斗超时")
        with patch.object(battle, "monotonic", side_effect=[459.9, 460.0]):
            self.assertIsNone(timeout.analyze(ctx, args))
            self.assertIsNotNone(timeout.analyze(ctx, args))


class TeamOptionsTest(unittest.TestCase):
    def test_roster_does_not_allocate_the_same_free_card_twice(self):
        def card(name, color, checked=False, occupied=False, level=80):
            return dict(name=name, level=level, color=color, checked=checked, occupied=occupied, x=0, y=0)

        shared = card("共同绿卡", "绿")
        teams = [
            {"cards": [card("甲红", "红", True, level=70), shared, card("备用绿卡", "绿", level=75)],
             "colors": {"红": 1}, "wanted": {"绿": 1}},
            {"cards": [card("乙紫", "紫", True), shared, card("别队绿卡", "绿", occupied=True)],
             "colors": {"紫": 1}, "wanted": {"绿": 1}},
        ]
        plans = battle_roster.plan_teams(teams)
        self.assertEqual(plans[0][0][1].name, "备用绿卡")
        self.assertEqual(plans[1][0][1].name, "共同绿卡")

    def test_core_comparison_requires_complete_stats(self):
        panel = {key: (100, 105) for key in battle_cores.PANEL}
        self.assertGreater(battle_cores.conservative_gain(panel), 0)
        panel["生命"] = (100, 50)
        self.assertLess(battle_cores.conservative_gain(panel), 0)
        del panel["防御"]
        self.assertIsNone(battle_cores.conservative_gain(panel))

    def test_roster_waits_for_slots_to_render(self):
        action = battle_roster.BattleRosterSelect()
        context = Mock()
        context.tasker.stopping = False
        loading = np.zeros((1280, 720, 3), dtype=np.uint8)
        ready = loading.copy()
        with (
            patch.object(action, "frame", return_value=ready),
            patch.object(battle_roster, "swatch", side_effect=lambda frame, x, y: "绿" if frame is ready else None),
            patch.object(battle_roster, "sleep"),
        ):
            self.assertIs(action.wait_for_colors(context, Counter({"绿": 6}), loading), ready)

    def test_swap_respects_level_and_color_deficit(self):
        cards = [
            battle_team.Card(0, 70, "粉", True),
            battle_team.Card(1, 70, "红", True),
            battle_team.Card(2, 69, "蓝", False),
            battle_team.Card(3, 72, "蓝", False),
            battle_team.Card(4, 80, "红", False),
        ]
        team = Counter({"红": 1, "粉": 1})
        wanted = Counter({"红": 1, "蓝": 1})
        self.assertEqual(battle_team.improving_swap(cards, team, wanted), (cards[0], cards[3]))
        self.assertIsNone(battle_team.improving_swap(cards[:3], team, wanted))

    def test_swap_requires_visible_change_before_confirmation(self):
        action = battle_team.BattleTeamSelect()
        context = Mock()
        context.tasker.stopping = False
        context.get_node_data.return_value = {
            "attach": {"限定男主": "沈星回", "优先匹配战场星谱": True}
        }
        context.run_recognition.return_value = SimpleNamespace(hit=True, box=(500, 1190, 70, 30))
        before = np.zeros((1280, 720, 3), dtype=np.uint8)
        removed = before.copy()
        changed = before.copy()
        old = battle_team.Card(0, 70, "红", True)
        new = battle_team.Card(1, 70, "绿", False)

        def color(frame, x, y):
            if y == 148:
                return "绿"
            return "红" if (x, y) == battle_team.SLOTS[-1] and frame is not changed else "绿"

        with (
            patch.object(action, "wait_for", return_value=before),
            patch.object(action, "candidates", return_value=("沈星回", [old, new])),
            patch.object(action, "frame", return_value=removed),
            patch.object(action, "verify_selection", return_value=changed),
            patch.object(action, "click", return_value=True) as click,
            patch.object(battle_team, "swatch", side_effect=color),
            patch.object(battle_team, "selected", side_effect=lambda frame, tile: frame is before and tile == 0),
        ):
            self.assertTrue(action.run(context, SimpleNamespace()).success)
            self.assertEqual(click.call_args.args, (context, 535, 1205))

    def test_battle_hint_requires_landscape(self):
        guard = battle.BattleLandscape()
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        self.assertIsNone(guard.analyze(None, SimpleNamespace(image=frame)))
        self.assertIsNotNone(guard.analyze(None, SimpleNamespace(image=frame.transpose(1, 0, 2))))

    def setUp(self):
        root = ROOT / "assets/resource"
        self.options = {}
        for file in ("Fight_Team.json", "Fight_Orbit.json"):
            self.options.update(json.loads((root / "tasks" / file).read_bytes())["option"])
        base = root / "base/pipeline/fight"
        self.node = json.loads((base / "fight_team.json").read_bytes())["智能编队配置"]
        self.entry = json.loads((base / "orbit" / "orbit.json").read_bytes())["轨道返回关卡详情"]

    def choose(self, option, value):
        case = next(c for c in self.options[option]["cases"] if c["name"] == value)
        change = case["pipeline_override"]["智能编队配置"]
        self.node["attach"].update(change.get("attach", {}))
        self.node["enabled"] = change.get("enabled", self.node["enabled"])
        return case.get("option", [])

    def test_return_and_defaults(self):
        self.assertFalse(self.node["enabled"])
        self.assertEqual(self.entry["next"][-2:], ["智能编队配置", *self.node["next"]])
        self.assertEqual(self.entry["anchor"]["智能编队后续"], "轨道编队分流")
        for name in ("开放轨道编队方式", "定向轨道编队方式"):
            option = self.options[name]
            self.assertEqual(option["default_case"], "空队一键上阵")
            modes = {"空队一键上阵": (True, True, False), "智能编队": (True, False, True),
                     "保留现有编队": (False, False, False)}
            for case in option["cases"]:
                override = case["pipeline_override"]
                self.assertEqual(tuple(override[key]["enabled"] for key in
                                       ("轨道调整编队", "轨道空队一键上阵", "智能编队选卡")),
                                 modes[case["name"]])
            children = self.choose(name, "智能编队")
            self.assertTrue(self.node["enabled"])
            self.assertEqual("智能编队男主范围" in children, name == "开放轨道编队方式")
            core = "智能编队_重新编队后推荐芯核"
            self.assertNotIn(core, children)
            self.assertNotIn("智能编队_优先成套日卡", children)
            self.assertNotIn("智能编队_失败后重新编队", children)
            self.assertEqual(self.choose("智能编队_优先匹配战场星谱", "Yes"), [core])
            self.assertEqual(self.choose("智能编队_优先匹配战场星谱", "No"), [])
            self.choose("智能编队_优先匹配战场星谱", "Yes")
            for key in children:
                if key.startswith("智能编队_"):
                    self.assertEqual(self.node["attach"][key.split("_")[1]],
                                     self.options[key]["default_case"] == "Yes")
            self.assertEqual(self.choose(name, "保留现有编队"), [])
            self.assertFalse(self.node["enabled"])

    def test_multi_select_and_reset(self):
        self.choose("开放轨道编队方式", "智能编队")
        self.assertEqual(self.choose("智能编队男主范围", "指定男主"), ["智能编队指定男主"])
        settings = self.node["attach"]
        self.assertIn("未选择男主", battle_action.team_preview(settings))
        for male in ("祁煜", "夏以昼"):
            self.choose("智能编队指定男主", male)
        self.choose("智能编队_重新编队后推荐芯核", "Yes")
        preview = battle_action.team_preview(settings)
        self.assertIn("祁煜、夏以昼", preview)
        self.assertIn("重新编队后推荐芯核", preview)
        self.choose("智能编队男主范围", "所有男主都用")
        self.assertNotIn("祁煜", battle_action.team_preview(settings))

    def test_directional_rotation(self):
        self.choose("定向轨道编队方式", "智能编队")
        ctx = Mock()
        ctx.tasker.stopping = False
        ctx.run_recognition.return_value = None
        ctx.override_pipeline.return_value = True
        ctx.get_node_data.return_value = self.node
        args = SimpleNamespace(node_name="智能编队配置")
        for male in ("祁煜", "夏以昼"):
            ctx.get_anchor.return_value = "确认定向轨道_" + male
            self.assertTrue(orbit.OrbitFloor().run(ctx, args).success)
            self.node["attach"].update(ctx.override_pipeline.call_args.args[0]["智能编队配置"]["attach"])
            with patch.object(battle_action.logger, "info") as log:
                self.assertTrue(battle_action.BattleTeamPreview().run(ctx, args).success)
                log.assert_called_once_with(f"智能编队，{male}，按星谱换月卡")

    def test_team_log_values_are_readable(self):
        self.assertEqual(battle_roster.format_spectrum(Counter({"绿": 4, "粉": 1, None: 1})),
                         "绿 4、粉 1、未识别 1")
        self.assertEqual(battle_cores.format_gain(0.047), "+4.7%")
        self.assertEqual(battle_cores.format_gain(None), "未确认")


class OrbitTest(unittest.TestCase):
    def setUp(self):
        base = ROOT / "assets/resource/base/pipeline/fight"
        self.nodes = {}
        for file in ("orbit/orbit.json", "orbit/orbit_team.json", "orbit/orbit_wave.json", "orbit/orbit_wave_stars.json",
                     "orbit/orbit_directional.json", "fight_pursue.json"):
            self.nodes.update(json.loads((base / file).read_bytes()))

        self.schedule_args = SimpleNamespace(
            node_name="进入定向轨道", custom_action_param=json.dumps(
                self.nodes["进入定向轨道"]["action"]["param"]["custom_action_param"]
            )
        )

    def test_select_one_open_track(self):
        task = json.loads((ROOT / "assets/resource/tasks/Fight_Orbit.json").read_bytes())
        choices = self.nodes["选择轨道"]["next"]
        cases = task["option"]["开放轨道模式"]["cases"]
        self.assertEqual(len(cases), 2)
        for case in cases:
            override = case["pipeline_override"]
            active = [n for n in choices if override.get(n, {}).get(
                "enabled", self.nodes[n].get("enabled", True))]
            self.assertEqual(active, ["选择开放轨道·" + case["name"]])

    def test_directional_log_lists_only_selected_and_open_tracks(self):
        ctx = Mock()
        ctx.get_node_data.side_effect = lambda name: {
            **self.nodes.get(name, {}), "enabled": name != "选择定向轨道_秦彻"
        }
        ctx.get_hit_count.return_value = 0
        ctx.override_pipeline.return_value = True
        with patch.object(general, "game_weekday", return_value=4), patch.object(general.logger, "info") as log:
            self.assertTrue(general.WeeklySchedule().run(ctx, self.schedule_args).success)
            log.assert_called_once_with("周四开放定向轨道｜沈星回")
            log.reset_mock()
            ctx.get_hit_count.side_effect = lambda name: int(name == "选择定向轨道_沈星回")
            self.assertTrue(general.WeeklySchedule().run(ctx, self.schedule_args).success)
            log.assert_not_called()
        self.assertEqual(self.nodes["选择定向轨道_沈星回"]["focus"],
                         {"Node.Action.Succeeded": "选择定向轨道·沈星回"})

    def test_focus_reports_the_matching_event(self):
        self.assertEqual(self.nodes["轨道空队一键上阵"]["focus"],
                         {"Node.Action.Succeeded": "空队一键上阵"})
        self.assertEqual(self.nodes["轨道今日未开放"]["focus"],
                         {"Node.Recognition.Succeeded": "今日未开放该轨道"})

    def test_wave_star_reader_skips_full_and_uncleared_rows(self):
        frame = np.zeros((1280, 720, 3), np.uint8)
        labels = []
        for level, stars in ((1, 3), (2, 1), (3, 2), (4, 0)):
            y = 384 + (level - 1) * 48
            labels.append(SimpleNamespace(text=f"试炼关卡{level:03d}", box=(503, y, 99, 20)))
            # 一星与两星可能居中，读取不能依赖三颗星的固定横坐标。
            for x in {0: (), 1: (666,), 2: (657, 676), 3: (647, 665, 684)}[stars]:
                frame[y + 5:y + 15, x - 4:x + 4] = (75, 180, 240)
        rows = orbit_wave.wave_rows(frame, labels)
        self.assertEqual([rows[i].stars for i in range(1, 5)], [3, 1, 2, None])
        self.assertEqual(orbit_wave.next_wave_target(rows, {2}).level, 3)
        self.assertIsNone(orbit_wave.next_wave_target(rows, {2, 3}))

    def test_wave_star_page_routes_to_exact_floor(self):
        frame = np.zeros((1280, 720, 3), np.uint8)
        frame[389:399, 643:651] = (75, 180, 240)
        ctx = Mock()
        ctx.tasker.stopping = False
        ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = frame
        ctx.get_node_data.return_value = self.nodes["波动补星读表"]
        ctx.run_recognition.return_value = SimpleNamespace(hit=True, filtered_results=[
            SimpleNamespace(text="试炼关卡001", box=(503, 384, 99, 20))
        ])
        ctx.override_pipeline.return_value = True
        args = SimpleNamespace(node_name="波动补星读表")
        self.assertTrue(orbit_wave.WaveStarPage().run(ctx, args).success)
        changes = ctx.override_pipeline.call_args.args[0]
        self.assertEqual(changes["波动补星读表"]["next"], ["波动补星跳转楼层"])
        self.assertEqual(changes["波动补星读表"]["attach"]["已尝试楼层"], [1])
        for name in ("波动补星跳转楼层", "波动补星地图目标楼层", "波动补星详情楼层"):
            expected, = changes[name]["recognition"]["param"]["expected"]
            self.assertIn("001", expected)

    def test_wave_star_option_uses_list_instead_of_progress_entry(self):
        task = json.loads((ROOT / "assets/resource/tasks/Fight_Orbit.json").read_bytes())
        modes = task["option"]["开放轨道模式"]["cases"]
        self.assertNotIn("option", modes[0])
        self.assertEqual(modes[1]["option"], ["波动轨道玩法"])
        modes = task["option"]["波动轨道玩法"]
        self.assertEqual(modes["default_case"], "继续挑战")
        changes = next(c["pipeline_override"] for c in modes["cases"] if c["name"] == "补星")
        self.assertFalse(changes["进入开放轨道·波动"]["enabled"])
        self.assertTrue(changes["波动补星打开列表"]["enabled"])
        self.assertIn("波动补星打开列表", changes["轨道等待换场"]["next"])

    def test_combined_track_task_routes_by_type(self):
        interface = json.loads((ROOT / "assets/resource/tasks/Fight_Orbit.json").read_bytes())
        task, = interface["task"]
        entry = task["entry"]
        self.assertEqual(self.nodes[entry]["next"], ["进入轨道选择"])
        options = interface["option"]["轨道类型"]
        expected = {
            "开放轨道": ("进入轨道选择", ["开放轨道模式", "开放轨道编队方式"]),
            "定向轨道": ("进入定向轨道", ["定向轨道男主", "定向轨道编队方式"]),
        }
        for case in options["cases"]:
            target, options = expected[case["name"]]
            self.assertEqual(case["pipeline_override"][entry]["next"], [target])
            self.assertEqual(case["option"], options)

    def test_weekday_reset(self):
        for hour, day in [(4, 7), (5, 1)]:
            now = datetime(2026, 12, 28, hour, tzinfo=general.BEIJING)
            self.assertEqual(general.game_weekday(now), day)

        self.assertEqual(general.game_weekday(now.replace(hour=0), 0), 1)

    def test_generic_weekly_schedule(self):
        ctx = Mock()
        ctx.get_node_data.side_effect = lambda name: {"enabled": name != "未勾选"}
        ctx.get_hit_count.side_effect = lambda name: int(name == "已领取")
        ctx.override_pipeline.return_value = True
        args = SimpleNamespace(node_name="周常", custom_action_param=json.dumps({
            "schedule": [{"node": n, "days": [1]} for n in ("未勾选", "已领取", "周常奖励")]
        }))
        with patch.object(general, "game_weekday", return_value=1):
            self.assertTrue(general.WeeklySchedule().run(ctx, args).success)
        ctx.override_pipeline.assert_called_with({"周常": {"next": ["周常奖励"]}})
        with patch.object(general, "game_weekday", return_value=2):
            self.assertTrue(general.WeeklySchedule().run(ctx, args).success)
        ctx.override_pipeline.assert_called_with({"周常": {"next": []}})

    def test_invalid_schedule(self):
        ctx = Mock()
        for day, hour in [(8, 5), (0, 5), (1, 24), (True, 5)]:
            args = SimpleNamespace(node_name="周常", custom_action_param=json.dumps({
                "schedule": [{"node": "领取", "days": [day]}], "reset_hour": hour,
            }))
            self.assertFalse(general.WeeklySchedule().run(ctx, args).success)
        ctx.override_pipeline.assert_not_called()

    def test_weekly_schedule(self):
        task = json.loads((ROOT / "assets/resource/tasks/Fight_Orbit.json").read_bytes())
        cases = task["option"]["定向轨道男主"]["cases"]
        all_names = ["沈星回", "黎深", "祁煜", "秦彻", "夏以昼"]
        week = [
            ["沈星回"], ["黎深", "秦彻"], ["祁煜", "夏以昼"], ["沈星回", "秦彻"],
            ["黎深", "祁煜", "夏以昼"], all_names, all_names,
        ]
        for day, expected in enumerate(week, 1):
            ctx = Mock()
            ctx.override_pipeline.return_value = True
            selected = {n: v for case in cases for n, v in case["pipeline_override"].items()}
            ctx.get_node_data.side_effect = {**self.nodes, **selected}.get
            visited = []
            ctx.get_hit_count.side_effect = visited.count
            with patch.object(general, "game_weekday", return_value=day):
                for _ in range(6):
                    self.assertTrue(general.WeeklySchedule().run(ctx, self.schedule_args).success)
                    changes = ctx.override_pipeline.call_args.args[0]
                    if not changes["开始定向轨道"]["enabled"]:
                        break
                    visited.extend(changes["选择轨道"]["next"])
            self.assertEqual(visited, [f"选择定向轨道_{name}" for name in expected])

    def test_unselected_tracks_are_skipped(self):
        ctx = Mock()
        ctx.get_node_data.side_effect = self.nodes.get
        ctx.override_pipeline.return_value = True
        with patch.object(general, "game_weekday", return_value=7):
            self.assertTrue(general.WeeklySchedule().run(ctx, self.schedule_args).success)
        ctx.override_pipeline.assert_called_once_with({
            "选择轨道": {"next": []}, "开始定向轨道": {"enabled": False}
        })

    def test_shared_battle_exits(self):
        story = self.nodes["进入战斗点击追击"]
        orbit_entry = self.nodes["轨道关卡追击"]
        for entry in (story, orbit_entry):
            self.assertIn("战斗开始计时", entry["next"])
        for result in ("胜利", "失败"):
            self.assertEqual(story["anchor"][f"战斗{result}处理"], f"退出战斗_{result}")
            self.assertEqual(orbit_entry["anchor"][f"战斗{result}处理"], f"轨道战斗{result}")
        self.assertEqual(self.nodes["进入下一关战斗"]["max_hit"], 4)
        self.assertIn("[JumpBack]切换到自动战斗", self.nodes["战斗等待结果"]["next"])

    def test_half_time_and_stop(self):
        self.assertEqual(self.nodes["战斗前往第二半场"]["next"], ["战斗等待换场"])
        self.assertEqual(self.nodes["战斗第二半场开始"]["next"], ["战斗等待结果"])
        self.assertFalse(self.nodes["战斗超时"].get("next"))
        self.assertEqual(self.nodes["战斗等待换场"]["next"][0], "战斗第二半场开始")
        self.assertEqual(self.nodes["战斗等待结果"]["next"][0], "战斗前往第二半场")
        for result in ("战斗胜利识别", "战斗失败识别"):
            for wait in ("轨道等待换场", "战斗等待换场"):
                self.assertNotIn(result, self.nodes[wait]["next"])
        self.assertFalse(self.nodes["轨道需要手动处理"].get("next"))
        self.assertEqual(self.nodes["轨道退出结算"]["next"], ["继续定向轨道", "轨道结束"])
        for stop in ("轨道次数已用尽", "轨道今日未开放", "轨道思念不足", "轨道确认空队"):
            self.assertEqual(self.nodes[stop]["next"], ["继续定向轨道", "轨道结束"])

    def test_limits_and_reset_on_victory(self):
        for remaining, wins, losses, victory, stop in [
            (None, 100, 0, True, False), (None, 0, 2, False, True),
            (3, 1, 1, True, False), (3, 3, 0, True, True),
            (1, 1, 0, True, True), (2, 1, 0, True, False), (3, 0, 2, False, True),
        ]:
            ctx = Mock()
            ctx.get_node_data.return_value = {"attach": {"失败": 2}, "enabled": bool(remaining)}
            ctx.get_hit_count.side_effect = {"轨道战斗胜利": wins, "轨道战斗失败": losses}.get
            ctx.get_anchor.side_effect = {
                "轨道结算操作": "轨道胜利结算" if victory else "轨道失败结算",
                "定向轨道剩余次数": f"轨道剩余{remaining}次",
            }.get
            ctx.clear_hit_count.return_value = ctx.override_pipeline.return_value = True
            args = SimpleNamespace(node_name="轨道检查挑战次数")
            self.assertTrue(orbit.OrbitCount().run(ctx, args).success)
            self.assertEqual(ctx.clear_hit_count.called, bool(victory and losses))
            self.assertEqual(ctx.override_pipeline.call_args.args[0]["轨道达到上限"]["enabled"], stop)

    def test_orbit_floor_and_team(self):
        self.assertEqual(orbit.orbit_floor("40.综合试炼|"), 0)
        self.assertEqual(orbit.orbit_floor("-020.综合试炼"), 20)
        self.assertEqual(orbit.orbit_floor("O99 试炼关卡"), 99)
        self.assertEqual(orbit.orbit_floor("150 综合试炼"), 150)
        self.assertFalse(orbit.double_team(99, "试炼关卡", False))
        self.assertTrue(orbit.double_team(100, "", False))
        self.assertTrue(orbit.double_team(5, "综合试炼", False))
        self.assertTrue(orbit.double_team(5, "", True))
        self.assertEqual(orbit.orbit_floor("试炼关卡"), 0)

    def test_missing_hundreds_digit(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        ctx.get_anchor.return_value = "确认开放轨道·稳定"
        ctx.run_recognition.side_effect = [
            SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="40.综合试炼|")]),
            SimpleNamespace(hit=True, best_result=SimpleNamespace(text="140")),
            None,
        ]
        ctx.override_pipeline.return_value = True
        self.assertTrue(orbit.OrbitFloor().run(ctx, SimpleNamespace()).success)
        changes = ctx.override_pipeline.call_args.args[0]
        self.assertEqual(changes["轨道检查挑战次数"]["attach"]["楼层"], 140)
        self.assertTrue(changes["轨道选择第一队"]["enabled"])

    def test_check_team_again_before_tens(self):
        for level, wave, chain in [(98, False, True), (99, False, False),
                                   (0, False, False), (4, True, False)]:
            ctx = Mock()
            ctx.get_node_data.return_value = {"attach": {"失败": 1, "楼层": level}, "enabled": False}
            ctx.get_hit_count.side_effect = {"轨道战斗胜利": 1, "轨道战斗失败": 0}.get
            ctx.get_anchor.side_effect = {
                "轨道结算操作": "轨道胜利结算",
                "当前轨道": "确认开放轨道·波动" if wave else "确认开放轨道·稳定",
            }.get
            ctx.override_pipeline.return_value = True
            args = SimpleNamespace(node_name="轨道检查挑战次数")
            self.assertTrue(orbit.OrbitCount().run(ctx, args).success)
            changes = ctx.override_pipeline.call_args.args[0]
            self.assertEqual("进入下一关战斗" in changes["轨道胜利结算"]["next"], chain)
            if chain:
                self.assertEqual(changes[args.node_name]["attach"]["楼层"], level + 1)

    def test_fill_only_empty_team(self):
        fill = self.nodes["轨道空队一键上阵"]
        self.assertEqual(fill["recognition"]["param"]["all_of"], ["轨道编队空位提示", "轨道编队操作栏"])
        self.assertEqual(self.nodes["轨道选择第一队"]["anchor"]["轨道检查下一队"], "轨道选择第二队")
        for name in ("轨道检查单队", "轨道选择第二队"):
            self.assertEqual(self.nodes[name]["anchor"]["轨道检查下一队"], "轨道编队追击")
        for name in ("轨道空队一键上阵", "轨道补队后复查"):
            self.assertNotIn("轨道空队一键上阵", self.nodes[name]["next"])
        self.assertNotIn("战斗开始计时", self.nodes["轨道补队后复查"]["next"])



if __name__ == "__main__":
    unittest.main()
