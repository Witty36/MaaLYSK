"""手动命名的思念档案。上阵和占用状态以游戏画面为准。"""

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
import unicodedata

from utils.runtime_paths import get_runtime_paths

from .battle_team import MALES


def directory():
    return get_runtime_paths().config_dir / "battle_roster"


def roster_path(policy, male=None):
    if male is not None and male not in MALES:
        return None
    name = unicodedata.normalize("NFC", str(policy.get("思念档案") or "").strip())
    if not name or name == "默认档案":
        return directory() / "默认档案.json"
    # 用户输入仅用于定位本地文件，允许任意昵称且不会参与目录拼接。
    key = hashlib.sha256(name.encode("utf-8")).hexdigest()
    return directory() / f"{key}.json"


def valid_cards(male, cards):
    return isinstance(cards, dict) and any(cards.get(slot) for slot in ("日卡", "月卡")) and all(
        isinstance(group, dict) and all(
            isinstance(name, str) and name.startswith(male)
            and isinstance(card, dict) and "等级" in card
            and (card["等级"] is None or type(card["等级"]) is int and 1 <= card["等级"] <= 80)
            and type(card.get("等级估算", False)) is bool
            and ("卡面指纹" not in card or isinstance(card["卡面指纹"], str)
                 and re.fullmatch(r"[0-9a-f]{16}", card["卡面指纹"]))
            and card.get("星谱") in ("红", "黄", "绿", "蓝", "紫", "粉")
            and type(card.get("星级", 0)) is int and card.get("星级", 0) in (0, 3, 4, 5)
            and type(card.get("阶数", 0)) is int and 0 <= card.get("阶数", 0) <= 3
            for name, card in group.items()
        )
        for group in (cards.get("日卡"), cards.get("月卡"))
    ) and not cards["日卡"].keys() & cards["月卡"].keys()


def read_archive(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "缺档", {}
    except OSError:
        return "不可读", {}
    except (UnicodeError, ValueError):
        return "损坏", {}
    if not isinstance(data, dict) or data.get("版本") != 1 or not isinstance(data.get("思念"), dict):
        return "损坏", {}
    people = data["思念"]
    if not people or not all(male in MALES and valid_cards(male, cards) for male, cards in people.items()):
        return "损坏", {}
    return "有效", people


def scanned_cards(male, suns, moons, previous):
    if not suns or not moons:
        return None
    updated = {}
    for kind, cards in (("日卡", suns), ("月卡", moons)):
        if len(cards) < len(previous.get(kind, {})):
            return None
        updated[kind] = {name: card_record(card) for name, card in cards.items()}
    return updated if valid_cards(male, updated) else None


def card_record(card):
    result = {"等级": card.level if card.level is not None else 1,
              "星谱": card.color, "星级": card.stars, "阶数": card.rank}
    if card.level is None:
        result["等级估算"] = True
    if card.fingerprint:
        result["卡面指纹"] = card.fingerprint
    return result


def refresh_archive(people, pools, *, verified=False):
    """按日冕、月晖分别校验扫描覆盖率，保留这次未核实的旧记录。"""
    kinds = ("日卡", "月卡")
    incoming = {kind: {male: {name: card_record(card) for name, card in group.items() if card.stars in (4, 5)}
                       for male, group in pools[kind].items()} for kind in kinds}
    totals = {kind: sum(map(len, incoming[kind].values())) for kind in kinds}
    if not any(totals.values()):
        return people, {}, {}

    refreshing = defaultdict(dict)
    updated = defaultdict(list)
    retained = defaultdict(list)
    for kind in kinds:
        previous = {male: {name: card for name, card in groups[kind].items() if card.get("星级") != 3}
                    for male, groups in people.items()}
        old_count = sum(map(len, previous.values()))
        short_scan = not verified and old_count >= 12 and totals[kind] * 10 < old_count * 7
        for male in MALES:
            old = previous.get(male, {})
            new = incoming[kind].get(male, {})
            if short_scan or not new:
                refreshing[male][kind] = people.get(male, {}).get(kind, {})
                if old:
                    retained[male].append(kind)
                continue
            for name, card in new.items():
                saved = old.get(name, {})
                level = saved.get("等级")
                if card.get("等级估算") and level is not None and not saved.get("等级估算"):
                    card["等级"] = level
                    card.pop("等级估算", None)
            refreshing[male][kind] = new if verified else {**old, **new}
            updated[male].append(kind)
            if not verified and old.keys() - new.keys():
                retained[male].append(kind)

    result = dict(people)
    applied = {}
    for male, changes in updated.items():
        if valid_cards(male, refreshing[male]):
            result[male] = refreshing[male]
            applied[male] = changes
        elif male in people:
            retained[male] = list(kinds)
    return result, applied, dict(retained)


def save_roster(path, male, suns, moons, people):
    updated = scanned_cards(male, suns, moons, people.get(male, {}))
    if updated is None:
        return False
    return save_archive(path, {**people, male: updated})


def save_archive(path, people):
    data = {
        "版本": 1,
        "扫描时间": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "思念": people,
    }
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
            tmp = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2)
        tmp.replace(path)
        return True
    except (OSError, UnicodeError):
        return False
    finally:
        if tmp:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
