"""按战斗模式计算思念评分和多队分配。"""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations, permutations
import json

from utils.runtime_paths import get_runtime_paths
from .battle_team import MALES


@dataclass(frozen=True)
class MythPartner:
    tier: int
    attribute: str
    identity: str


@lru_cache(maxsize=1)
def scoring_data():
    paths = get_runtime_paths()
    folder = paths.resource_dir / "data/battle"
    if not folder.is_dir():
        folder = paths.project_root / "assets/resource/data/battle"
    weights = json.loads((folder / "weights.json").read_bytes())
    partners = json.loads((folder / "partners.json").read_bytes())
    return weights, {
        male: {name: MythPartner(item["代际"], item["主属性"], item["搭档"])
               for name, item in entries.items()}
        for male, entries in partners.items()
    }


@lru_cache(maxsize=8)
def load_weights(mode="通用"):
    data, _ = scoring_data()
    weights = data["通用"].copy()
    for key, value in data[mode].items():
        weights[key] = {**weights[key], **value} if isinstance(value, dict) else value
    return weights


def card_power(card, weights):
    stars = str(card.get("星级"))
    base = weights["星级基础分"].get(stars, 10)
    growth = weights["等级成长"].get(stars, 0)
    rank = min(3, max(0, card.get("阶数", 0)))
    return (base + growth * (card["等级"] or 1)) * (1 + weights["每阶加成"] * rank)


def unlocked_partners(male, suns):
    # 解锁状态只看完整档案，另一队占用卡片不影响搭档。
    series = Counter(name.removeprefix(male)[:2] for name, card in suns.items() if card.get("星级") == 5)
    return sorted((partner for name, partner in scoring_data()[1][male].items()
                   if partner.tier and series[name] >= 2), key=lambda partner: -partner.tier)


def pair_partner(male, pair, unlocked, weights):
    if not unlocked:
        return None
    newest = unlocked[0]
    if not weights.get("近两代同属性优先"):
        return newest
    if len(pair) != 2 or any(card.get("星级") != 5 for _, card in pair):
        return newest
    first, second = (name.removeprefix(male)[:2] for name, _ in pair)
    if first != second:
        return newest
    own = scoring_data()[1][male].get(first)
    if not own:
        return newest
    # 新套自身也在候选中，只有更高代同属性才会替换。旧套无匹配时用最高代。
    return next((p for p in unlocked if p.tier >= newest.tier - 1 and p.attribute == own.attribute), newest)


def best_partner(male, suns, selected=None, mode="通用"):
    unlocked = unlocked_partners(male, suns)
    return pair_partner(male, (selected or {}).items(), unlocked, load_weights(mode))


def lineup_power(male, pair, moons, wanted, partner, weights):
    # 单卡按实际阶数计分，套装进阶另按出战搭档判断。
    cards = (*pair, *moons)
    base = sum(card_power(card, weights) for _, card in cards)
    matched = coverage(Counter(card["星谱"] for _, card in cards), wanted)
    needed = sum(wanted.values())
    full = 1
    if needed and matched >= needed:
        ratio = base / (len(cards) * weights["满谱平均战力基准"])
        full += weights["满谱额外加成"] * min(1, ratio)
    names = [name.removeprefix(male)[:2] for name, _ in pair]
    resonance = 1.0
    if names[0] == names[1]:
        stars = [card.get("星级", 0) for _, card in pair]
        if stars == [5, 5]:
            set_partner = scoring_data()[1][male].get(names[0])
            # 披皮即使主属性相同，也只按零阶套装计算。
            rank = 0
            if partner and set_partner and partner.identity and partner.identity == set_partner.identity:
                rank = min(card.get("阶数", 0) for _, card in pair)
            resonance = weights["五星套装"] * weights["五星套装进阶"][min(3, max(0, rank))]
            if partner and set_partner and set_partner.attribute == partner.attribute:
                resonance *= weights["主属性匹配"]
        elif stars == [4, 4]:
            resonance = weights["四星套装"]
    multiplier = weights["搭档代际"][str(partner.tier if partner else 0)]
    return base * multiplier * resonance * ((1 + weights["单个星谱加成"] * matched) * full)


def coverage(colors, wanted):
    return sum((colors & wanted).values())


def male_order(policy):
    configured = [policy.get(f"男主顺位{index}") for index in range(1, 6)]
    return tuple(dict.fromkeys([name for name in configured if name in MALES] + list(MALES)))


def archive_lineups(people, wanted, reserved=(), mode="通用"):
    """用有完整档案的男主组成候选。空位和重卡都不作为有效方案。"""
    weights = load_weights(mode)
    wanted = Counter(wanted)
    result = {}
    for male, group in people.items():
        suns = [(name, card) for name, card in group["日卡"].items() if name not in reserved and card.get("星级") != 3]
        moons = [(name, card) for name, card in group["月卡"].items() if name not in reserved and card.get("星级") != 3]
        if len(suns) < 2 or len(moons) < 4:
            continue
        unlocked = unlocked_partners(male, group["日卡"])
        pool = sorted(moons, key=lambda item: -card_power(item[1], weights))
        best = None
        for pair in combinations(suns, 2):
            partner = pair_partner(male, pair, unlocked, weights)
            need = wanted - Counter(card["星谱"] for _, card in pair)
            for selected in moon_candidates(pool, need):
                score = lineup_power(male, pair, selected, wanted, partner, weights)
                if best is None or score > best[0]:
                    best = score, {"日卡": dict(pair), "月卡": dict(selected)}
        result[male] = best
    return result


def moon_candidates(pool, need):
    # 参考库逐个比较必配星谱的数量，剩余位置用最高分的月卡补齐。
    remaining = need.copy()
    matching = []
    for entry in pool:
        color = entry[1]["星谱"]
        if remaining[color] > 0:
            matching.append(entry)
            remaining[color] -= 1
        if len(matching) == 4:
            break
    counts = range(len(matching) + 1)
    if sum(need.values()) <= 4:
        counts = (len(matching), *range(len(matching)))
    for count in counts:
        selected = matching[:count]
        used = {name for name, _ in selected}
        yield selected + [entry for entry in pool if entry[0] not in used][:4 - count]


def allocation_score(powers, weights):
    # 比较按目标比例折算后的短板，分数相同时再看总战力。
    targets = weights["队伍权重"]
    ratios = sorted(power / targets[i] for i, power in powers.items())
    return (*ratios, sum(powers.values()))


def detail_lineups(people, spectra, policy, failures, mode="通用"):
    """先按各队星谱独立选卡，只有思念重复时才按队伍权重联合分配。"""
    if not spectra or len(spectra) > 3:
        return ()
    if len(spectra) == 3 and mode == "通用":
        mode = "高级锦标赛"
    weights = load_weights(mode)
    allowed = policy.get("限定男主")
    ranks = {male: index for index, male in enumerate(male_order(policy))}
    tried = set(policy.get("已战败男主", "").split())
    prioritize = policy.get("启用男主优先级") and not allowed
    order = sorted(spectra, reverse=not failures)
    charts = {i: Counter(chart) for i, chart in spectra.items()}
    partners = {m: unlocked_partners(m, group["日卡"]) for m, group in people.items() if not allowed or m == allowed}

    @lru_cache(maxsize=None)
    def pick(i, male, reserved):
        return archive_lineups({male: people[male]}, charts[i], reserved, mode).get(male)

    available = [m for m in partners if pick(order[0], m, frozenset())]
    if tried.issuperset(available):
        tried.clear()
    if not available:
        return ()

    def independent(i):
        def key(m):
            power = pick(i, m, frozenset())[0]
            return (m not in tried, -ranks[m], power) if prioritize else (power,)
        male = max(available, key=key)
        return i, male, pick(i, male, frozenset())[1]

    lineups = tuple(independent(i) for i in order)
    used = set()
    for _, male, cards in lineups:
        names = {(male, name) for group in cards.values() for name in group}
        if not used.isdisjoint(names):
            break
        used.update(names)
    else:
        return lineups

    def evaluate(plan):
        powers = {}
        for i, (male, cards) in plan.items():
            suns, moons = cards["日卡"].items(), cards["月卡"].items()
            partner = pair_partner(male, suns, partners[male], weights)
            power = lineup_power(male, suns, moons, charts[i], partner, weights)
            if "溢出收益" in weights:
                colors = Counter(card["星谱"] for _, card in (*suns, *moons))
                full = bool(charts[i]) and not (charts[i] - colors)
                cap = weights["满谱溢出线" if full else "非满谱溢出线"]
                power = min(power, cap) + max(0, power - cap) * weights["溢出收益"]
            powers[i] = power
        return allocation_score(powers, weights)

    def candidates(indices, plan):
        if not indices:
            yield plan
            return
        i, *rest = indices
        for male in available:
            reserved = frozenset(name for role, cards in plan.values() if role == male
                                 for group in cards.values() for name in group)
            choice = pick(i, male, reserved)
            if choice:
                yield from candidates(rest, {**plan, i: (male, choice[1])})

    def priority(plan):
        return tuple((plan[i][0] not in tried, -ranks[plan[i][0]]) for i in order) if prioritize else ()

    # 相同男主组合保留不同先后顺序的最优起点。男主顺位优先于评分。
    seeds = {}
    # 同分时使用固定的选卡顺序，避免重试仅因执行顺序变化就整队互换。
    for indices in permutations(sorted(spectra)):
        for plan in candidates(indices, {}):
            roles = tuple(plan[i][0] for i in order)
            score = evaluate(plan)
            if roles not in seeds or score > seeds[roles][0]:
                seeds[roles] = score, plan
    if not seeds:
        return ()
    preferred = max(priority(plan) for _, plan in seeds.values())
    best_score, best = None, None
    for score, plan in seeds.values():
        if priority(plan) != preferred:
            continue
        for _ in range(24):
            improved = plan
            for candidate in team_swaps(plan):
                value = evaluate(candidate)
                if value > score:
                    score, improved = value, candidate
            if improved is plan:
                break
            plan = improved
        if best_score is None or score > best_score:
            best_score, best = score, plan
    return tuple((i, *best[i]) for i in order)


def team_swaps(plan):
    """同男主可交换整套日卡或一张月卡，保持卡位类型和思念唯一性。"""
    for i, j in combinations(plan, 2):
        male, left = plan[i]
        other, right = plan[j]
        if male != other:
            continue
        yield {**plan, i: (male, {**left, "日卡": right["日卡"]}),
               j: (male, {**right, "日卡": left["日卡"]})}
        for a in left["月卡"]:
            for b in right["月卡"]:
                first, second = left["月卡"].copy(), right["月卡"].copy()
                first[b], second[a] = second.pop(b), first.pop(a)
                yield {**plan, i: (male, {**left, "月卡": first}),
                       j: (male, {**right, "月卡": second})}
