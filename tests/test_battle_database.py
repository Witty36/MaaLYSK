import json
from dataclasses import replace
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from custom.action import battle_database as db, battle_roster as roster, battle_roster_scan as archive_scan
from custom.action import battle_fingerprint as art
from custom.action import battle_cores


def memories(names, level=60):
    return {name: roster.Memory(name, level, "绿", True, False, 42, 66) for name in names}


class BattleDatabaseTest(unittest.TestCase):
    def test_fingerprint_ignores_card_badges_and_survives_save(self):
        frame = np.random.default_rng(42).integers(0, 256, (158, 158, 3), dtype=np.uint8)
        key = art.fingerprint(frame, 0, 0, 158)
        self.assertRegex(key, r"^[0-9a-f]{16}$")
        frame[:40] = 0
        frame[115:] = 255
        self.assertEqual(key, art.fingerprint(frame, 0, 0, 158))
        card = roster.Memory("祁煜雾海离歌", 80, "黄", False, False, 0, 0, 5, 3, fingerprint=key)
        people = {"祁煜": {"日卡": {card.name: db.card_record(card)}, "月卡": {}}}
        self.assertTrue(db.save_archive(self.path, people))
        self.assertEqual(db.read_archive(self.path)[1]["祁煜"]["日卡"][card.name]["卡面指纹"], key)

    def test_duplicate_title_needs_matching_art_and_color(self):
        action = roster.BattleRosterSelect()
        action.read = Mock(return_value=SimpleNamespace(
            hit=True, best_result=SimpleNamespace(text="沈星回·弦光浅呓", score=.98)))
        reads = roster.defaultdict(list)
        card = roster.Memory("沈星回弦光浅吃", 1, "黄", False, False, 0, 0, 4, 3, fingerprint="abcd"*4)
        record = lambda item: action.record_archive_card(Mock(), reads, None, 94, 442, item)
        record(card)
        record(replace(card, name="沈星回弦光浅呓", fingerprint="abcd"*3+"abce"))
        self.assertEqual(list(reads), ["沈星回弦光浅呓"])
        self.assertEqual(len(reads["沈星回弦光浅呓"]), 2)
        record(replace(card, name="沈星回弦光浅语", fingerprint="0123"*4))
        record(replace(card, name="沈星回弦光浅梦", color="蓝"))
        self.assertEqual(len(reads), 3)

    def test_editor_fingerprint_fallback_is_unique_and_independent_of_level(self):
        frame = np.random.default_rng(9).integers(0, 256, (1280, 720, 3), dtype=np.uint8)
        star = art.star_templates()[4]
        frame[824:824+len(star), 186:250] = star[:, :, None]
        frame[720:739, 122:140] = (10, 205, 249)
        key = art.fingerprint(frame, 113, 709, 138)
        attrs = {"卡面指纹": key, "等级": 1, "阶数": 0, "星谱": "黄", "星级": 4}
        name = "沈星回弦光浅呓"
        def locate(targets):
            return art.match_editor_card(frame, 108, 855, "沈星回弦光浅吃", targets)
        self.assertEqual(locate({name: attrs}), name)
        self.assertEqual(locate({name: dict(attrs, 等级=80, 阶数=3)}), name)
        self.assertIsNone(locate({name: attrs, "沈星回弦光浅语": attrs}))
        self.assertIsNone(locate({name: dict(attrs, 星谱="粉")}))
        self.assertIsNone(locate({name: dict(attrs, 星级=5)}))
        self.assertIsNone(locate({"黎深弦光浅呓": attrs}))
        self.assertIsNone(locate({name: {"等级": 1}}))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = patch.object(db, "directory", return_value=Path(tmp.name) / "db")
        directory.start()
        self.addCleanup(directory.stop)
        self.policy = {"思念档案": "主号", "男主范围": "所有男主都用", "更新思念数据库": True}
        self.path = db.roster_path(self.policy, "祁煜")
        self.suns = memories(["祁煜雾海离歌", "祁煜雾海神临"])
        self.moons = memories(["祁煜月一", "祁煜月二", "祁煜月三", "祁煜月四"])

    def test_archive_name_is_local(self):
        self.assertEqual(db.roster_path({}, "祁煜").name, "默认档案.json")
        self.assertEqual(db.roster_path({"思念档案": "../不同账号"}, "祁煜").parent, db.directory())
        self.assertEqual(db.roster_path(self.policy, "黎深"), self.path)
        self.assertNotEqual(db.roster_path({"思念档案": "小号"}, "祁煜"), self.path)

    def test_verified_archive_saves_account_with_only_one_card_category(self):
        suns = {name: replace(card, stars=4) for name, card in self.suns.items()}
        result, updated, _ = db.refresh_archive({}, {"日卡": {"祁煜": suns}, "月卡": {}}, verified=True)
        self.assertEqual(updated, {"祁煜": ["日卡"]})
        self.assertEqual(result["祁煜"]["月卡"], {})
        self.assertTrue(db.save_archive(self.path, result))
        self.assertEqual(db.read_archive(self.path), ("有效", result))

    def test_update_keeps_other_males_and_valid_archive(self):
        self.assertEqual(db.read_archive(self.path), ("缺档", {}))
        self.assertTrue(db.save_roster(self.path, "祁煜", self.suns, self.moons, {}))
        status, saved = db.read_archive(self.path)
        self.assertEqual(status, "有效")
        other_sun = memories(["黎深日一", "黎深日二"])
        other_moon = memories(["黎深月一", "黎深月二"])
        self.assertTrue(db.save_roster(self.path, "黎深", other_sun, other_moon, saved))
        status, saved = db.read_archive(self.path)
        self.assertEqual(status, "有效")
        self.assertEqual(set(saved), {"祁煜", "黎深"})
        self.assertFalse(db.save_roster(self.path, "祁煜", self.suns, memories(["祁煜月一"]), saved))
        self.assertEqual(db.read_archive(self.path)[1], saved)
        self.path.write_text("{}", encoding="utf-8")
        self.assertEqual(db.read_archive(self.path), ("损坏", {}))

    def test_archive_scan_saves_only_after_both_slots_are_read(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        state = {}

        def override(changes):
            for key, node in changes.items():
                state.setdefault(key, {}).update(node.get("attach", {}))
            return True

        ctx.override_pipeline.side_effect = override
        ctx.get_node_data.side_effect = lambda name: {"attach": state[name]}
        action = roster.BattleRosterSelect()
        suns = {name: replace(card, stars=4) for name, card in self.suns.items()}
        moons = {name: replace(card, stars=5) for name, card in self.moons.items()}
        action.read_open_pool = Mock(side_effect=[roster.ArchivePool(suns, []), None, roster.ArchivePool(moons, [])])
        self.assertTrue(action.check_archive(ctx, self.policy))
        self.assertTrue(action.read_archive_slot(ctx, "日卡"))
        self.assertFalse(action.read_archive_slot(ctx, "月卡"))
        self.assertTrue(action.finish_archive(ctx, self.policy))
        self.assertFalse(self.path.exists())

        self.assertTrue(action.read_archive_slot(ctx, "月卡"))
        self.assertTrue(action.finish_archive(ctx, self.policy))
        self.assertEqual([call.args[1] for call in action.read_open_pool.call_args_list], ["日卡", "月卡", "月卡"])
        ctx.run_task.assert_not_called()
        self.assertEqual(len(db.read_archive(self.path)[1]["祁煜"]["日卡"]), 2)

    def test_refresh_updates_only_category_with_enough_reads(self):
        suns = {name: replace(card, stars=5) for name, card in memories(f"祁煜日{i}" for i in range(12)).items()}
        moons = {name: replace(card, stars=4) for name, card in memories(f"祁煜月{i}" for i in range(12)).items()}
        self.assertTrue(db.save_roster(self.path, "祁煜", suns, moons, {}))
        _, previous = db.read_archive(self.path)
        reread = dict(list(suns.items())[:9])
        reread["祁煜日0"] = replace(suns["祁煜日0"], level=70)
        reread["祁煜日1"] = replace(suns["祁煜日1"], level=None)
        reread["祁煜新日卡"] = replace(suns["祁煜日0"], name="祁煜新日卡", level=None)
        result, updated, retained = db.refresh_archive(previous, {
            "日卡": {"祁煜": reread}, "月卡": {"祁煜": dict(list(moons.items())[:5])},
        })
        self.assertEqual(updated, {"祁煜": ["日卡"]})
        self.assertEqual(retained, {"祁煜": ["日卡", "月卡"]})
        self.assertEqual(result["祁煜"]["月卡"], previous["祁煜"]["月卡"])
        self.assertEqual(len(result["祁煜"]["日卡"]), 13)
        self.assertEqual(result["祁煜"]["日卡"]["祁煜日0"]["等级"], 70)
        self.assertEqual(result["祁煜"]["日卡"]["祁煜日1"]["等级"], 60)
        self.assertEqual(result["祁煜"]["日卡"]["祁煜新日卡"]["等级"], 1)
        self.assertTrue(result["祁煜"]["日卡"]["祁煜新日卡"]["等级估算"])
        self.assertNotIn("等级估算", result["祁煜"]["日卡"]["祁煜日1"])
        self.assertTrue(db.save_archive(self.path, result))
        self.assertEqual(db.read_archive(self.path), ("有效", result))

        no_moon_reads, changes, _ = db.refresh_archive(previous, {"日卡": {"祁煜": reread}, "月卡": {}})
        self.assertEqual(no_moon_reads, result)
        self.assertEqual(changes, updated)

    def test_cached_candidates_never_replace_live_state(self):
        cards = memories(["祁煜月一"])
        stored = {"祁煜月一": {"等级": 1, "星谱": "黄"}, "祁煜月五": {"等级": 70, "星谱": "绿"}}
        self.assertFalse(roster.merge_candidates(cards, stored))
        self.assertTrue(roster.merge_candidates(self.moons, stored))
        self.assertEqual(self.moons["祁煜月一"].level, 60)
        self.assertTrue(self.moons["祁煜月一"].checked)
        self.assertFalse(self.moons["祁煜月五"].checked)

    def test_locating_archive_target_reads_name_and_occupancy_without_level_ocr(self):
        action = roster.BattleRosterSelect()
        name = "黎深永恒心役"
        action.read = Mock(side_effect=[
            SimpleNamespace(hit=True, filtered_results=[
                SimpleNamespace(text="黎深·永恒心役", box=(292, 858, 137, 24)),
            ]),
            SimpleNamespace(hit=True),
        ])
        frame = np.zeros((1280, 720, 3), dtype=np.uint8)
        attrs = {"等级": 10, "星谱": "蓝", "星级": 5, "阶数": 0}
        _, cards, _ = action.read_page(Mock(), frame, "黎深", targets={name: attrs})
        self.assertEqual(cards[name].level, 10)
        self.assertTrue(cards[name].occupied)
        self.assertEqual(action.read.call_count, 2)

    def test_partner_selection_only_saves_after_verifying_identity(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        action = roster.BattleRosterSelect()
        action.run_step = Mock(return_value=True)
        action.frame = Mock(return_value=object())
        action.click = Mock(return_value=True)
        action.cancel = Mock(return_value=True)
        action.read = Mock(return_value=SimpleNamespace(hit=True, filtered_results=[
            SimpleNamespace(text="祁煜·赤霄武神", box=(120, 1080, 144, 24)),
        ]))
        action.wait_for_partner = Mock(side_effect=["利莫里亚海神", ""])

        self.assertTrue(action.choose_partner(ctx, "祁煜", "赤霄武神"))
        action.run_step.assert_called_once_with(ctx, "智能编队打开搭档页")
        action.cancel.assert_called_once_with(ctx)

        action.run_step.reset_mock()
        action.cancel.reset_mock()
        action.wait_for_partner.side_effect = ["利莫里亚海神", "赤霄武神"]
        self.assertTrue(action.choose_partner(ctx, "祁煜", "赤霄武神"))
        self.assertEqual([call.args[1] for call in action.run_step.call_args_list],
                         ["智能编队打开搭档页", "智能编队保存搭档"])
        action.cancel.assert_not_called()

    def test_partner_requires_consecutive_matches_after_animation(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        action = roster.BattleRosterSelect()
        action.partner_name = Mock(side_effect=["深海潜行者", "赤霄武神", "", "赤霄武神", "赤霄武神"])
        with patch.object(roster, "sleep") as delay:
            self.assertEqual(action.wait_for_partner(ctx, "祁煜", "赤霄武神"), "赤霄武神")
        self.assertEqual(delay.call_args_list[0].args, (1.2,))
        self.assertEqual(action.partner_name.call_count, 5)

    def test_first_challenge_uses_planned_partner_only_for_resumed_team(self):
        ctx = Mock()
        ctx.get_node_data.return_value = {"enabled": False}
        ctx.get_hit_count.return_value = 0
        ctx.override_pipeline.return_value = True
        action = roster.BattleRosterSelect()
        action.switch_team = Mock(return_value=True)
        action.apply_lineup = Mock(return_value=(True, True))
        action.choose_partner = Mock(return_value=True)
        action.alternate_partner = Mock()
        self.assertTrue(action.apply_detail_lineups(ctx, {
            "续战": True,
            "轨道档案计划": json.dumps([(0, "黎深", {}), (1, "祁煜", {})]),
            "轨道计划搭档": json.dumps({0: "终末之神", 1: "赤霄武神"}),
        }))
        action.switch_team.assert_called_once_with(ctx, 1)
        action.apply_lineup.assert_called_once_with(ctx, "祁煜", {})
        action.choose_partner.assert_called_once_with(ctx, "祁煜", "赤霄武神")
        action.alternate_partner.assert_not_called()

    def test_same_male_can_use_two_different_partners(self):
        ctx = Mock()
        ctx.get_node_data.return_value = {"enabled": True}
        ctx.get_hit_count.return_value = 0
        ctx.override_pipeline.return_value = True
        action = roster.BattleRosterSelect()
        action.switch_team = Mock(return_value=True)
        action.apply_lineup = Mock(return_value=(True, True))
        action.choose_partner = Mock(return_value=True)
        self.assertTrue(action.apply_detail_lineups(ctx, {
            "轨道档案计划": json.dumps([(1, "祁煜", {}), (0, "祁煜", {})]),
            "轨道计划搭档": json.dumps({0: "利莫里亚海神", 1: "赤霄武神"}),
        }))
        self.assertEqual([call.args[2] for call in action.choose_partner.call_args_list],
                         ["赤霄武神", "利莫里亚海神"])

    def test_partner_switch_failure_keeps_both_saved_teams(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        ctx.get_node_data.return_value = {"enabled": True}
        ctx.get_hit_count.return_value = 0
        ctx.override_pipeline.return_value = True
        ctx.run_recognition.side_effect = lambda name, frame: SimpleNamespace(hit=name == "轨道编队追击")
        action = roster.BattleRosterSelect()
        action.frame = Mock(return_value=np.zeros((1280, 720, 3), np.uint8))
        action.wait_for = action.frame
        action.switch_team = Mock(side_effect=[True, True, False, True, True])
        action.apply_lineup = Mock(return_value=(True, True))
        action.choose_partner = Mock()
        self.assertTrue(action.apply_detail_lineups(ctx, {
            "轨道档案计划": json.dumps([(1, "祁煜", {}), (0, "祁煜", {})]),
            "轨道计划搭档": json.dumps({0: "利莫里亚海神", 1: "赤霄武神"}),
        }))
        self.assertEqual(action.apply_lineup.call_count, 2)
        action.choose_partner.assert_not_called()
        self.assertEqual([c.args[1] for c in action.switch_team.call_args_list], [1, 0, 1, 0, 1])

    def test_core_recovery_cancels_and_checks_only_resumed_team(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        ctx.get_node_data.return_value = {"enabled": False, "attach": {"续战": True}}
        action = battle_cores.BattleCoreSelect()
        action.optimize = Mock(return_value=action.RunResult(success=False))
        action.frame = Mock(return_value=np.zeros((1280, 720, 3), np.uint8))
        action.wait_for = Mock(return_value=action.frame())
        action.run_step = Mock(return_value=True)
        action.switch_team = Mock()
        def recognize(name, frame):
            expected = ("智能编队芯核应用提示", "智能编队芯核面板", "轨道编队追击")[action.run_step.call_count]
            return SimpleNamespace(hit=name == expected)
        ctx.run_recognition.side_effect = recognize
        with patch("custom.action.battle_team.sleep"):
            self.assertTrue(action.run(ctx, Mock()).success)
        self.assertEqual([c.args[1] for c in action.run_step.call_args_list],
                         ["智能编队取消应用芯核", "智能编队取消芯核推荐"])
        action.switch_team.assert_not_called()
        ctx.run_recognition.side_effect = lambda name, frame: SimpleNamespace(hit=True)
        self.assertFalse(action.verify_teams(ctx, False, True))
        ctx.tasker.stopping = True
        self.assertFalse(action.run(ctx, Mock()).success)

    def test_failed_replace_keeps_previous_save(self):
        self.assertTrue(db.save_roster(self.path, "祁煜", self.suns, self.moons, {}))
        before = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError):
            people = db.read_archive(self.path)[1]
            self.assertFalse(db.save_roster(self.path, "祁煜", self.suns, memories(self.moons, 80), people))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_unconfirmed_tab_aborts_scan(self):
        action = roster.BattleRosterSelect()
        action.wait_for_slot = Mock(return_value=None)
        action.scroll = Mock()
        self.assertIsNone(action.read_open_pool(Mock(), "日卡"))
        action.scroll.assert_not_called()

    def test_archive_stuck_uses_median_of_shared_names(self):
        prev = {"甲": 100, "乙": 200, "丙": 300}
        self.assertEqual(archive_scan.count_stuck(prev, {"甲": 102, "乙": 206, "丙": 350}, 1), 2)
        self.assertEqual(archive_scan.count_stuck(prev, {"甲": 107}, 1), 0)
        self.assertEqual(archive_scan.count_stuck(prev, {"丁": 100}, 1), 0)
        self.assertEqual(archive_scan.count_stuck(prev, {}, 1), 2)

    @patch.object(roster, "sleep")
    def test_archive_first_page_twice_and_only_forward_swipes(self, wait):
        action = roster.BattleRosterSelect()
        ctx = Mock()
        ctx.tasker.stopping = False
        action.album_top = Mock(return_value="正方形")
        action.album_step = Mock(return_value=True)
        action.archive_positions = Mock(side_effect=[{(94, "祁煜纯白入夜"): y}
                                                     for y in (900, 900, 900, 750, 750, 750, 750)])
        action.archive_card = Mock()
        with patch.object(roster, "album_level_y", return_value=442):
            self.assertTrue(action.read_album_group(ctx, 4, roster.defaultdict(list)))
        self.assertEqual([c.args[1] for c in action.album_step.call_args_list],
                         ["向下翻页", "换位翻页", "向下翻页", "换位翻页", "换位翻页"])
        wait.assert_called_once_with(1)

    def test_album_restores_layout_on_success_and_scan_error(self):
        for original in ("长方形", "正方形"):
            for ok in (True, False):
                with self.subTest(original=original, ok=ok):
                    ctx = Mock()
                    ctx.tasker.stopping = False
                    action = roster.BattleRosterSelect()
                    action.frame = Mock(return_value=np.zeros((1280, 720, 3), np.uint8))
                    action.album_top = Mock()
                    action.current_album_layout = Mock(side_effect=[original, "正方形", "正方形", original])
                    action.album_step = Mock(return_value=True)
                    action.read_archive_slot = Mock(side_effect=[True, ok])
                    self.assertEqual(action.scan_album(ctx), ok)
                    action.album_top.assert_not_called()
                    steps = [c.args[1] for c in action.album_step.call_args_list]
                    self.assertEqual(steps.count("切换布局"), 2 if original == "长方形" else 0)
                    self.assertEqual(steps.count("初始化筛选"), 1)
                    self.assertEqual(steps[0], "初始化筛选")
                    self.assertNotIn("清空筛选", steps)
                    self.assertNotIn("重新进入", steps)
                    self.assertFalse(any("排序" in name for name in steps))

    def test_album_layout_unknown_does_not_toggle(self):
        self.assertEqual(archive_scan.album_layout({"甲": 392, "乙": 608, "丙": 824}), "正方形")
        self.assertEqual(archive_scan.album_layout({"甲": 473, "乙": 844}), "长方形")
        self.assertEqual(archive_scan.album_layout({"甲": 473}), "正方形")
        self.assertEqual(archive_scan.album_layout({"甲": 626}), "长方形")
        self.assertIsNone(archive_scan.album_layout({"甲": 566}))
        action = roster.BattleRosterSelect()
        action.album_step = Mock(return_value=True)
        action.current_album_layout = Mock(return_value=None)
        self.assertFalse(action.restore_album(Mock(), archive_scan.ROLE_TABS[0], True))
        action.album_step.assert_called_once()

    def test_album_only_scans_filtered_four_and_five_stars(self):
        action = roster.BattleRosterSelect()
        ctx = Mock()
        ctx.tasker.stopping = False
        action.album_step = Mock(return_value=True)
        action.read_album_group = Mock(return_value=True)
        for slot, point in zip(("日卡", "月卡"), archive_scan.ATTRIBUTES):
            with patch.object(roster, "checked_items", side_effect=[
                (), (point, archive_scan.ATTRIBUTES[2]), (point, archive_scan.ATTRIBUTES[2]), (point, archive_scan.ATTRIBUTES[3])
            ]):
                self.assertEqual(action.read_open_pool(ctx, slot), roster.ArchivePool({}, []))
        self.assertEqual([c.args[1] for c in action.read_album_group.call_args_list], [5, 4, 5, 4])

    @patch.object(roster, "sleep")
    def test_album_waits_for_delayed_four_star_checkbox(self, wait):
        action = roster.BattleRosterSelect()
        action.album_step = Mock(return_value=True)
        ctx = Mock()
        ctx.tasker.stopping = False
        sun, _, five, four, _ = archive_scan.ATTRIBUTES
        with patch.object(roster, "checked_items", side_effect=[(sun, five), (sun,), (sun,), (sun, four)]):
            self.assertTrue(action.select_album_filters(ctx, (sun, four)))
        self.assertEqual([c.args[1] for c in action.album_step.call_args_list], ["打开筛选", "勾选五星", "勾选四星"])
        self.assertEqual(wait.call_count, 2)

    def test_archive_ocr_preserves_full_star_marks_and_level_digits(self):
        self.assertEqual(archive_scan.archive_name("夏以昼·远空棠雨"), "夏以昼远空棠雨")
        self.assertEqual(archive_scan.archive_name("夏以昼·会心一击 夏以昼·满分苹果"), "")
        self.assertEqual(roster.card_level("—1"), 1)
        self.assertEqual(roster.card_level("20,"), 20)
        self.assertIsNone(roster.card_level("T0"))

    def test_archive_does_not_confirm_tied_rarity_or_level(self):
        four = roster.Memory("祁煜点染晨曦", 20, "粉", False, False, 42, 66, 4)
        five = replace(four, stars=5)
        self.assertIsNone(roster.BattleRosterSelect.confirm_archive_cell([four, five]))
        confirmed = roster.BattleRosterSelect.confirm_archive_cell([four, replace(four, level=1)])
        self.assertEqual(confirmed.stars, 4)
        self.assertIsNone(confirmed.level)

    def test_day_tab_waits_past_the_transition(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        ctx.run_task.return_value.status.succeeded = True
        action = roster.BattleRosterSelect()
        old_frame, new_frame = object(), object()
        action.wait_for = Mock(side_effect=[old_frame, old_frame, new_frame])
        action.click = Mock(return_value=True)
        with patch.object(roster, "editor_slot", side_effect=["月卡", None, "日卡"]), patch.object(roster, "sleep"):
            self.assertTrue(action.select_slots(ctx, "日卡"))
        ctx.run_task.assert_called_once_with("智能编队选择日冕位")
        action.click.assert_not_called()

    def test_cancel_discards_unsaved_cards(self):
        ctx = Mock()
        ctx.run_task.return_value.status.succeeded = True
        action = roster.BattleRosterSelect()
        self.assertTrue(action.cancel(ctx))
        ctx.run_task.assert_called_once_with("智能编队退出编辑")

    def test_clear_clicks_once_and_checks_all_six_slots(self):
        ctx = Mock()
        ctx.tasker.stopping = False
        action = roster.BattleRosterSelect()
        before, after = object(), object()
        action.wait_for = Mock(side_effect=[before, after])
        action.slot_empty = Mock(side_effect=lambda ctx, frame, index, archive=False: frame is after)
        ctx.run_task.return_value.status.succeeded = True
        self.assertTrue(action.clear_lineup(ctx))
        ctx.run_task.assert_called_once_with("智能编队一键清空")
        self.assertEqual([call.args[2] for call in action.slot_empty.call_args_list if call.args[1] is after],
                         list(range(6)))

    def test_read_level_with_the_icon_prefix_from_the_scan_log(self):
        self.assertEqual(roster.card_level("180"), 80)
        self.assertEqual(roster.card_level("1"), 1)
        self.assertIsNone(roster.card_level("801"))

    def test_resume_rebuilds_only_second_team(self):
        self.assertTrue(db.save_roster(self.path, "祁煜", self.suns, self.moons, {}))
        _, archive = db.read_archive(self.path)
        for restriction in ("", "沈星回"):
            with self.subTest(restriction=restriction):
                policy = {
                    "优先匹配战场星谱": True, "续战": True, "限定男主": restriction,
                    "启用男主优先级": True, "男主顺位1": "祁煜", "已战败男主": "沈星回",
                    "男主范围": "所有男主都用",
                }
                ctx = Mock()
                ctx.get_node_data.side_effect = [{"attach": policy}, {"enabled": False}]
                ctx.get_hit_count.return_value = 1
                ctx.override_pipeline.return_value = True
                action = roster.BattleRosterSelect()
                action.scan = Mock(return_value=(True, {
                    "male": "沈星回", "archive": archive, "wanted": {"绿": 6},
                }))
                action.switch_team = Mock()
                action.apply_lineup = Mock(return_value=(True, True))
                action.alternate_partner = Mock(return_value=True)
                edits = Mock()
                action.open_editor = edits.open_editor
                action.clear_lineup = edits.clear_lineup
                action.place_lineup = edits.place_lineup
                action.confirm = edits.confirm
                action.confirm.return_value = (True, True)
                action.read_page = Mock(return_value=("沈星回", {}, set()))
                with (patch.object(roster, "plan_teams", return_value={}),
                      patch.object(roster, "swatch", return_value="绿"),
                      patch.object(roster, "read_archive", return_value=("有效", archive)) as read):
                    edits.attach_mock(read, "read_archive")
                    self.assertTrue(action.run(ctx, Mock()).success)
                action.switch_team.assert_not_called()
                if restriction:
                    action.apply_lineup.assert_not_called()
                    action.alternate_partner.assert_called_once_with(ctx, "沈星回")
                else:
                    self.assertEqual([call[0] for call in edits.mock_calls], [
                        "open_editor", "read_archive", "clear_lineup", "place_lineup", "confirm",
                    ])
                    action.place_lineup.assert_called_once_with(ctx, "祁煜", archive["祁煜"], rejected=set())
                    action.scan.assert_not_called()
                    action.alternate_partner.assert_not_called()

    def test_rebuild_rejects_a_card_occupied_by_first_team(self):
        context = Mock()
        action = roster.BattleRosterSelect()
        action.open_editor = Mock(return_value=object())
        action.clear_lineup = Mock(return_value=True)
        action.select_slots = Mock(return_value=True)
        action.wait_for_slot = Mock(return_value=object())
        action.slot_empty = Mock(return_value=True)
        action.locate_any = Mock(return_value=roster.Memory("祁煜月一", 60, "绿", False, True, 42, 66))
        action.click = Mock()
        action.confirm = Mock()
        action.cancel = Mock(return_value=True)
        lineup = {"月卡": {name: {"等级": 60, "星谱": "绿"} for name in self.moons}}
        self.assertEqual(action.apply_lineup(context, "祁煜", lineup), (True, False))
        action.click.assert_not_called()
        action.confirm.assert_not_called()
        action.cancel.assert_called_once_with(context)
        action.locate_any.assert_called_once_with(context, "祁煜", lineup["月卡"], forward=True)

    def test_place_lineup_clicks_updated_position_only_after_card_stops_moving(self):
        context = Mock()
        context.tasker.stopping = False
        context.run_task.return_value.status.succeeded = True
        action = roster.BattleRosterSelect()
        action.select_slots = Mock(return_value=True)
        first = roster.Memory("祁煜坠浪盈波", 7, "绿", False, False, 357, 1020)
        settled = replace(first, y=1064)
        action.locate_any = Mock(return_value=first)
        before = object()
        action.wait_for_slot = Mock(return_value=before)
        reads = [replace(first, y=1045), settled, settled]
        action.read_page = Mock(side_effect=[("祁煜", {card.name: card}, {}) for card in reads])
        action.click = Mock(return_value=True)
        action.wait_for_card_selected = Mock(return_value=True)
        action.wait_for = Mock(return_value=object())
        action.wait_for_colors = Mock(return_value=object())
        lineup = {"日卡": {first.name: {"等级": 7, "星谱": "绿"}}}

        with patch.object(roster, "sleep"):
            self.assertTrue(action.place_lineup(context, "祁煜", lineup))
        action.click.assert_called_once_with(context, 357, 1064)
        action.wait_for_card_selected.assert_called_once_with(context, "日卡", settled, before)

        action.click.reset_mock()
        action.read_page.side_effect = None
        action.read_page.return_value = ("祁煜", {}, {})
        with patch.object(roster, "sleep"):
            self.assertFalse(action.place_lineup(context, "祁煜", lineup))
        action.click.assert_not_called()
