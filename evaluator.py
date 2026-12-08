from collections import Counter
from dataclasses import dataclass
from itertools import combinations
import random
from typing import Sequence

SUIT_SYMBOLS = ("♠", "♥", "♣", "♦")
SUIT_NAMES = ("spades", "hearts", "clubs", "diamonds")
RANK_LABELS = {
    2: "2", 3: "3", 4: "4", 5: "5", 6: "6", 7: "7", 8: "8",
    9: "9", 10: "10", 11: "J", 12: "Q", 13: "K", 14: "A",
}

HAND_CATEGORY_NAMES = {
    9: ("皇家同花顺", "Royal Flush"),
    8: ("同花顺", "Straight Flush"),
    7: ("四条", "Four of a Kind"),
    6: ("葫芦", "Full House"),
    5: ("同花", "Flush"),
    4: ("顺子", "Straight"),
    3: ("三条", "Three of a Kind"),
    2: ("两对", "Two Pair"),
    1: ("一对", "One Pair"),
    0: ("高牌", "High Card"),
}


@dataclass(frozen=True, order=True)
class Card:
    rank: int  # 2..14 (14 = A)
    suit: int  # 0=♠, 1=♥, 2=♣, 3=♦

    @property
    def rank_str(self) -> str:
        return RANK_LABELS[self.rank]

    @property
    def suit_symbol(self) -> str:
        return SUIT_SYMBOLS[self.suit]

    @property
    def is_red(self) -> bool:
        return self.suit in (1, 3)

    def __str__(self) -> str:
        return f"{self.suit_symbol}{self.rank_str}"


def make_full_deck() -> list[Card]:
    return [Card(rank=r, suit=s) for s in range(4) for r in range(2, 15)]


def parse_card(text: str) -> Card:
    """便于单元测试：支持如 'As', 'Kh', '10d', 'Tc', '♠A' 格式。"""
    t = text.strip()
    suit_map = {"s": 0, "♠": 0, "h": 1, "♥": 1, "c": 2, "♣": 2, "d": 3, "♦": 3}
    rank_map = {
        "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8,
        "9": 9, "10": 10, "T": 10, "J": 11, "Q": 12, "K": 13, "A": 14,
    }
    if t[0] in suit_map:
        suit = suit_map[t[0]]
        rank = rank_map[t[1:].upper()]
    else:
        suit = suit_map[t[-1].lower()]
        rank = rank_map[t[:-1].upper()]
    return Card(rank=rank, suit=suit)


def evaluate_five(cards: Sequence[Card]) -> tuple[int, ...]:
    """评估恰好 5 张牌的强度，返回可直接 > / == 比较的元组。"""
    ranks = sorted((c.rank for c in cards), reverse=True)
    suits = [c.suit for c in cards]
    is_flush = (suits[0] == suits[1] == suits[2] == suits[3] == suits[4])

    # 顺子检测（含 A-2-3-4-5 Wheel 顺子）
    unique_ranks = sorted(set(ranks), reverse=True)
    straight_high = 0
    if len(unique_ranks) == 5:
        if unique_ranks[0] - unique_ranks[4] == 4:
            straight_high = unique_ranks[0]
        elif unique_ranks == [14, 5, 4, 3, 2]:
            straight_high = 5

    if is_flush and straight_high:
        if straight_high == 14:
            return (9, 14)
        return (8, straight_high)

    counts = Counter(ranks)
    # 按 (出现次数降序, 点数降序) 排序
    grouped = sorted(counts.items(), key=lambda x: (x[1], x[0]), reverse=True)
    freq = [g[1] for g in grouped]
    vals = [g[0] for g in grouped]

    if freq[0] == 4:
        return (7, vals[0], vals[1])
    if freq[0] == 3 and freq[1] == 2:
        return (6, vals[0], vals[1])
    if is_flush:
        return (5, *ranks)
    if straight_high:
        return (4, straight_high)
    if freq[0] == 3:
        return (3, vals[0], vals[1], vals[2])
    if freq[0] == 2 and freq[1] == 2:
        return (2, vals[0], vals[1], vals[2])
    if freq[0] == 2:
        return (1, vals[0], vals[1], vals[2], vals[3])
    return (0, *ranks)


def evaluate_best_hand(cards: Sequence[Card]) -> tuple[tuple[int, ...], tuple[Card, ...]]:
    """从 5~7 张牌中找出最强的 5 张牌组合，返回 (score_tuple, best_5_cards)。"""
    if len(cards) < 5:
        raise ValueError(f"至少需要 5 张牌才能评估，当前 {len(cards)} 张")
    if len(cards) == 5:
        t = tuple(cards)
        return evaluate_five(t), t

    best_score: tuple[int, ...] = (-1,)
    best_combo: tuple[Card, ...] = ()
    for combo in combinations(cards, 5):
        score = evaluate_five(combo)
        if score > best_score:
            best_score = score
            best_combo = combo
    return best_score, best_combo


def format_hand_name(score: tuple[int, ...]) -> str:
    cn, en = HAND_CATEGORY_NAMES[score[0]]
    return f"{cn} ({en})"


def estimate_equities(
    player_holes: Sequence[Sequence[Card]],
    community: Sequence[Card],
    iterations: int = 1200,
) -> list[float]:
    """
    计算所有入池玩家的实时胜率百分比（0.0 ~ 100.0，平分计入 1/k）。
    - 剩余 0 张：精确计算
    - 剩余 1 张：精确枚举所有剩余牌
    - 剩余 2 张且人数<=4：精确枚举所有两张组合
    - 其他情况：高速蒙特卡洛模拟
    """
    n_players = len(player_holes)
    if n_players == 0:
        return []
    if n_players == 1:
        return [100.0]

    known: set[Card] = set(community)
    for h in player_holes:
        known.update(h)
    remaining_deck = [c for c in make_full_deck() if c not in known]
    needed = 5 - len(community)

    wins = [0.0] * n_players
    total = 0

    def _score_board(board: Sequence[Card]) -> None:
        nonlocal total
        scores = [evaluate_best_hand(tuple(h) + tuple(board))[0] for h in player_holes]
        best = max(scores)
        winners = [i for i, s in enumerate(scores) if s == best]
        share = 1.0 / len(winners)
        for w in winners:
            wins[w] += share
        total += 1

    if needed <= 0:
        _score_board(community)
    elif needed == 1:
        for c in remaining_deck:
            _score_board((*community, c))
    elif needed == 2 and n_players <= 4:
        for c1, c2 in combinations(remaining_deck, 2):
            _score_board((*community, c1, c2))
    else:
        for _ in range(iterations):
            draw = random.sample(remaining_deck, needed)
            _score_board((*community, *draw))

    if total == 0:
        return [100.0 / n_players] * n_players
    return [round((w / total) * 100.0, 1) for w in wins]
