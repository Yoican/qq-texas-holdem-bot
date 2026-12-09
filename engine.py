from dataclasses import dataclass, field
from enum import Enum
import secrets
from typing import Optional

from evaluator import Card, estimate_equities, evaluate_best_hand, format_hand_name, make_full_deck

# 使用操作系统密码学安全随机源（Linux /dev/urandom），达到正规线上扑克 CSPRNG 洗牌标准
_CSPRNG = secrets.SystemRandom()


class GamePhase(str, Enum):
    LOBBY = "lobby"          # 报名入座中
    PREFLOP = "preflop"      # 翻前
    FLOP = "flop"            # 翻牌圈
    TURN = "turn"            # 转牌圈
    RIVER = "river"          # 河牌圈
    SHOWDOWN = "showdown"    # 摊牌结算
    FINISHED = "finished"    # 锦标赛已决出冠军


# 适合 QQ 群节奏的 WSOP Turbo 盲注阶梯：(level, small_blind, big_blind, ante)
WSOP_BLIND_SCHEDULE: list[tuple[int, int, int, int]] = [
    (1, 100, 200, 0),
    (2, 200, 400, 0),
    (3, 300, 600, 100),
    (4, 500, 1000, 150),
    (5, 800, 1600, 200),
    (6, 1200, 2400, 300),
    (7, 2000, 4000, 500),
    (8, 3000, 6000, 1000),
    (9, 5000, 10000, 1500),
]


@dataclass
class Player:
    user_id: int
    name: str
    chips: int
    seat: int = 0
    hole_cards: list[Card] = field(default_factory=list)
    bet: int = 0              # 本街下注额
    total_bet: int = 0        # 本手累计投入筹码
    folded: bool = False
    all_in: bool = False
    has_acted: bool = False
    eliminated: bool = False
    last_action: str = ""     # 桌面上显示的状态标签（如 CHECK / CALL 200 / RAISE 600 / ALL-IN / FOLD）
    last_acted_full_bet: int = -1  # 用于 WSOP 不完整短筹码 All-in 不重开加注权规则

    def reset_for_hand(self) -> None:
        self.hole_cards = []
        self.bet = 0
        self.total_bet = 0
        self.folded = False
        self.all_in = False
        self.has_acted = False
        self.last_action = ""
        self.last_acted_full_bet = -1


@dataclass
class PotResult:
    pot_name: str
    amount: int
    winner_ids: list[int]
    winner_names: list[str]
    hand_name: str  # 摊牌赢牌型名称；若其他人全弃牌则为空字符串


@dataclass
class HandSettlement:
    hand_number: int
    pot_results: list[PotResult]
    showdown: bool
    player_hand_names: dict[int, str]        # user_id -> 牌型名称（仅摊牌时有）
    net_changes: dict[int, int]              # user_id -> 本手净盈亏筹码
    eliminated_ids: list[int]                # 本手新淘汰的玩家
    champion_id: Optional[int] = None        # 若锦标赛结束，冠军 user_id
    allin_runout: bool = False               # 本手是否经历了 All-in 跑马


@dataclass
class ActionResult:
    ok: bool
    message: str
    hand_finished: bool = False
    needs_runout: bool = False
    street_changed: bool = False
    settlement: Optional[HandSettlement] = None


class PokerTable:
    """单桌 WSOP 德州扑克状态机（支持 2~9 人、Heads-Up 规则、最小加注、多边池、跑马）。"""

    MAX_PLAYERS = 9

    def __init__(
        self,
        group_id: int,
        host_id: int,
        starting_chips: int = 10000,
        hands_per_level: int = 3,
    ) -> None:
        self.group_id = group_id
        self.host_id = host_id
        self.starting_chips = starting_chips
        self.hands_per_level = hands_per_level

        self.phase: GamePhase = GamePhase.LOBBY
        self.players: list[Player] = []
        self.deck: list[Card] = []
        self.community: list[Card] = []

        self.hand_number: int = 0
        self.dealer_idx: int = -1
        self.sb_idx: int = -1
        self.bb_idx: int = -1
        self.turn_idx: int = -1

        self.current_bet: int = 0
        self.min_raise_size: int = 100
        self.last_full_raise_bet: int = 0

        self.reveal_all_holes: bool = False      # 摊牌或跑马时为 True
        self.runout_active: bool = False         # 是否处于 All-in 跑马阶段
        self.equities: dict[int, float] = {}     # 跑马时每位未弃牌玩家的实时胜率
        self.last_settlement: Optional[HandSettlement] = None
        self.eliminated_user_ids: set[int] = set()  # 本场已淘汰（或已离座的已参赛者），禁止本场复活/刷筹码

    # ==================== 报名与基础查询 ====================

    def get_player(self, user_id: int) -> Optional[Player]:
        for p in self.players:
            if p.user_id == user_id:
                return p
        return None

    def active_indices(self) -> list[int]:
        return [i for i, p in enumerate(self.players) if not p.eliminated]

    def in_hand_indices(self) -> list[int]:
        return [i for i, p in enumerate(self.players) if not p.eliminated and not p.folded]

    def actionable_indices(self) -> list[int]:
        return [
            i for i, p in enumerate(self.players)
            if not p.eliminated and not p.folded and not p.all_in
        ]

    @property
    def current_player(self) -> Optional[Player]:
        if 0 <= self.turn_idx < len(self.players):
            return self.players[self.turn_idx]
        return None

    @property
    def total_pot(self) -> int:
        return sum(p.total_bet for p in self.players)

    def current_blind_info(self) -> tuple[int, int, int, int]:
        """返回 (level, sb, bb, ante)"""
        if self.hand_number <= 0:
            return WSOP_BLIND_SCHEDULE[0]
        idx = min((self.hand_number - 1) // self.hands_per_level, len(WSOP_BLIND_SCHEDULE) - 1)
        return WSOP_BLIND_SCHEDULE[idx]

    def add_player(self, user_id: int, name: str) -> tuple[bool, str]:
        if self.phase not in (GamePhase.LOBBY, GamePhase.SHOWDOWN):
            return False, "本手牌正在进行中，请等本手结算后发 `！加入` 即可中途上桌参与下一手！"

        if user_id in self.eliminated_user_ids:
            return False, f"💀 {name} 你在本场牌局已淘汰/离座，按照 WSOP 规则本场不能复活或重复入座，请等待本场结束重开新桌！"

        existing = self.get_player(user_id)
        if existing is not None:
            if existing.eliminated:
                return False, f"💀 {name} 你在本场已被淘汰，必须等待重开新局才能再次参加！"
            return False, f"{name} 你已经在座位上了（当前共 {len(self.active_indices())} 人在座）。"

        if len(self.players) >= self.MAX_PLAYERS:
            return False, f"牌桌已满（最多 {self.MAX_PLAYERS} 人）。"

        p = Player(user_id=user_id, name=name, chips=self.starting_chips, seat=len(self.players))
        self.players.append(p)
        mid_note = "（中途入座，下一手参与发牌）" if self.phase == GamePhase.SHOWDOWN else ""
        return True, f"✅ {name} 入座成功！{mid_note}（座位 #{len(self.players)}，筹码 {self.starting_chips:,}）"

    def remove_player(self, user_id: int) -> tuple[bool, str]:
        if self.phase not in (GamePhase.LOBBY, GamePhase.SHOWDOWN):
            return False, "本手牌正在进行中，请先 `fold` 弃牌，等本手结算后再发 `！退出` 离座。"
        for i, p in enumerate(self.players):
            if p.user_id == user_id:
                name = p.name
                # 若牌局已经打过（非开局前报名阶段），离座即视为退出本场，防止退了再进刷回 10000 筹码
                if self.hand_number > 0:
                    self.eliminated_user_ids.add(user_id)
                self.players.pop(i)
                for idx, rem in enumerate(self.players):
                    rem.seat = idx
                if self.dealer_idx >= len(self.players):
                    self.dealer_idx = len(self.players) - 1
                return True, f"👋 {name} 已离开牌桌（剩余 {len(self.active_indices())} 人在座）。"
        return False, "你不在当前牌桌的座位列表中。"

    # ==================== 开局与发牌 ====================

    def _next_active_from(self, start_idx: int) -> int:
        n = len(self.players)
        for offset in range(1, n + 1):
            idx = (start_idx + offset) % n
            if not self.players[idx].eliminated:
                return idx
        return -1

    def _next_actionable_from(self, start_idx: int) -> int:
        n = len(self.players)
        for offset in range(1, n + 1):
            idx = (start_idx + offset) % n
            p = self.players[idx]
            if not p.eliminated and not p.folded and not p.all_in:
                return idx
        return -1

    def _post_chips(self, player: Player, amount: int) -> int:
        actual = min(amount, player.chips)
        player.chips -= actual
        player.bet += actual
        player.total_bet += actual
        if player.chips == 0:
            player.all_in = True
        return actual

    def start_new_hand(self) -> tuple[bool, str, bool]:
        """
        开始新的一手牌。
        返回 (ok, summary_text, needs_runout_immediately)
        """
        active = self.active_indices()
        if len(active) < 2:
            return False, "至少需要 2 名玩家才能开局！", False

        self.hand_number += 1
        self.phase = GamePhase.PREFLOP
        self.community = []
        self.reveal_all_holes = False
        self.runout_active = False
        self.equities = {}
        self.last_settlement = None

        # 使用操作系统密码学安全随机源（CSPRNG）执行 Fisher-Yates 洗牌 + 随机切牌
        self.deck = make_full_deck()
        _CSPRNG.shuffle(self.deck)
        cut = _CSPRNG.randrange(1, len(self.deck))
        self.deck = self.deck[cut:] + self.deck[:cut]

        for p in self.players:
            p.reset_for_hand()
            if p.eliminated:
                p.last_action = "OUT"

        # 确定 BTN / SB / BB（严格遵循 WSOP 2人单挑与多人桌规则）
        if self.dealer_idx == -1:
            self.dealer_idx = _CSPRNG.choice(active)
        else:
            self.dealer_idx = self._next_active_from(self.dealer_idx)

        if len(active) == 2:
            # WSOP Heads-Up：庄家 = 小盲，对手 = 大盲
            self.sb_idx = self.dealer_idx
            self.bb_idx = self._next_active_from(self.dealer_idx)
        else:
            self.sb_idx = self._next_active_from(self.dealer_idx)
            self.bb_idx = self._next_active_from(self.sb_idx)

        level, sb, bb, ante = self.current_blind_info()

        # 收前注 Ante（如有；Ante 计入 total_bet 但不计入本街 bet 门槛）
        if ante > 0:
            for idx in active:
                p = self.players[idx]
                paid = min(ante, p.chips)
                p.chips -= paid
                p.total_bet += paid
                if p.chips == 0:
                    p.all_in = True

        # 放大小盲
        sb_player = self.players[self.sb_idx]
        bb_player = self.players[self.bb_idx]
        sb_paid = self._post_chips(sb_player, sb)
        bb_paid = self._post_chips(bb_player, bb)
        sb_player.last_action = "ALL-IN" if sb_player.all_in else f"SB {sb_paid}"
        bb_player.last_action = "ALL-IN" if bb_player.all_in else f"BB {bb_paid}"

        self.current_bet = max(sb_player.bet, bb_player.bet)
        self.min_raise_size = bb
        self.last_full_raise_bet = self.current_bet

        # 发底牌（每人 2 张）
        for _ in range(2):
            for idx in active:
                self.players[idx].hole_cards.append(self.deck.pop())

        # 翻前行动顺序：
        # - 2 人单挑：小盲（庄家）先行动
        # - 3+ 人桌：大盲左侧第一位（UTG）先行动
        if len(active) == 2:
            first_start = self.bb_idx  # _next_actionable_from(bb) == sb
        else:
            first_start = self.bb_idx
        self.turn_idx = self._next_actionable_from(first_start)

        level_up_note = ""
        if self.hand_number > 1 and (self.hand_number - 1) % self.hands_per_level == 0:
            ante_str = f" / Ante {ante}" if ante else ""
            level_up_note = f"\n⬆️ 盲注升级！Level {level}：{sb}/{bb}{ante_str}"

        ante_desc = f" + Ante {ante}" if ante else ""
        summary = (
            f"🃏 第 {self.hand_number} 手开始（WSOP Level {level}｜盲注 {sb}/{bb}{ante_desc}）{level_up_note}\n"
            f"BTN: {self.players[self.dealer_idx].name} | "
            f"SB: {sb_player.name} | BB: {bb_player.name}"
        )

        # 极端情况：放完盲注后已经触发 All-in 跑马（例如双方筹码都 <= BB）
        if self._should_enter_runout():
            self.turn_idx = -1
            self._prepare_runout()
            return True, summary, True

        return True, summary, False

    # ==================== 玩家行动处理 ====================

    def get_legal_actions_hint(self, player: Player) -> str:
        to_call = max(0, self.current_bet - player.bet)
        can_reopen = player.last_acted_full_bet < self.last_full_raise_bet
        min_raise_to = self.current_bet + self.min_raise_size

        opts: list[str] = []
        if to_call == 0:
            opts.append("c(过牌)")
            if can_reopen and player.chips > 0:
                opts.append(f"r {min(min_raise_to, player.bet + player.chips)}+")
        else:
            call_amt = min(to_call, player.chips)
            opts.append(f"c/call ({call_amt:,})")
            if can_reopen and player.chips > to_call:
                opts.append(f"r {min(min_raise_to, player.bet + player.chips)}+")
        opts.append("ai")
        opts.append("f")
        return " / ".join(opts)

    def apply_action(self, user_id: int, action: str, amount: Optional[int] = None) -> ActionResult:
        if self.phase not in (GamePhase.PREFLOP, GamePhase.FLOP, GamePhase.TURN, GamePhase.RIVER):
            return ActionResult(False, "当前不在行动阶段。")
        if self.runout_active:
            return ActionResult(False, "正在 All-in 跑马发牌中，请稍候。")

        player = self.current_player
        if player is None or player.user_id != user_id:
            return ActionResult(False, "还没轮到你行动。")

        act = action.strip().lower()
        to_call = max(0, self.current_bet - player.bet)
        can_reopen = player.last_acted_full_bet < self.last_full_raise_bet

        if act == "fold":
            player.folded = True
            player.has_acted = True
            player.last_action = "FOLD"
            desc = f"🏳️ {player.name} 选择 **fold**（弃牌）"

        elif act == "check":
            if to_call > 0:
                return ActionResult(
                    False,
                    f"当前需要跟注 {to_call:,} 筹码，无法 check！请输入 `call`、`raise <金额>`、`allin` 或 `fold`。",
                )
            player.has_acted = True
            player.last_acted_full_bet = self.last_full_raise_bet
            player.last_action = "CHECK"
            desc = f"👌 {player.name} 选择 **check**（过牌）"

        elif act == "call":
            if to_call == 0:
                # 友好容错：无需跟注时输入 call 视作 check
                player.has_acted = True
                player.last_acted_full_bet = self.last_full_raise_bet
                player.last_action = "CHECK"
                desc = f"👌 {player.name} 选择 **check**（过牌）"
            else:
                paid = self._post_chips(player, to_call)
                player.has_acted = True
                player.last_acted_full_bet = self.last_full_raise_bet
                if player.all_in:
                    player.last_action = f"ALL-IN {player.bet:,}"
                    desc = f"🔥 {player.name} **call & ALL-IN**（投入全部 {paid:,}）"
                else:
                    player.last_action = f"CALL {player.bet:,}"
                    desc = f"📞 {player.name} 选择 **call**（跟注 {paid:,}）"

        elif act in ("raise", "bet"):
            if not can_reopen:
                return ActionResult(
                    False,
                    "此前对手的短筹码全下未达到最小加注额，你本轮不能再加注，只能 `call` 或 `fold`。",
                )
            if amount is None or amount <= 0:
                min_to = min(self.current_bet + self.min_raise_size, player.bet + player.chips)
                return ActionResult(False, f"请指定金额，例如 `raise {min_to}`。")

            max_possible_bet = player.bet + player.chips
            if amount >= max_possible_bet:
                # 输入金额 >= 自己全部筹码时直接转为 All-in
                return self.apply_action(user_id, "allin")

            if amount <= self.current_bet:
                return ActionResult(
                    False,
                    f"加注目标金额必须大于当前最高注 {self.current_bet:,}（最小加注到 {self.current_bet + self.min_raise_size:,}）。",
                )

            min_required = self.current_bet + self.min_raise_size
            if amount < min_required:
                return ActionResult(
                    False,
                    f"不符合 WSOP 最小加注规则！最小需要加注到 **{min_required:,}**（或直接 `allin`）。",
                )

            raise_delta = amount - self.current_bet
            need = amount - player.bet
            self._post_chips(player, need)
            self.min_raise_size = max(self.min_raise_size, raise_delta)
            self.current_bet = player.bet
            self.last_full_raise_bet = self.current_bet

            for other in self.players:
                if other.user_id != player.user_id and not other.eliminated and not other.folded and not other.all_in:
                    other.has_acted = False

            player.has_acted = True
            player.last_acted_full_bet = self.last_full_raise_bet
            label = "BET" if to_call == 0 else "RAISE"
            player.last_action = f"{label} {player.bet:,}"
            desc = f"⬆️ {player.name} **{label.lower()} to {player.bet:,}**"

        elif act == "allin":
            if player.chips <= 0:
                return ActionResult(False, "你已经没有剩余筹码了。")
            if not can_reopen and player.bet + player.chips > self.current_bet:
                return ActionResult(
                    False,
                    "此前短筹码全下未重新开启加注权，本轮只能 `call` 或 `fold`。",
                )

            added = self._post_chips(player, player.chips)
            player.has_acted = True
            player.last_action = f"ALL-IN {player.bet:,}"

            if player.bet > self.current_bet:
                raise_delta = player.bet - self.current_bet
                self.current_bet = player.bet
                if raise_delta >= self.min_raise_size:
                    # 完整加注：重开所有人加注权
                    self.min_raise_size = raise_delta
                    self.last_full_raise_bet = self.current_bet
                player.last_acted_full_bet = self.last_full_raise_bet
                # 所有未弃牌未全下的玩家至少需要再次表态（跟注或弃牌）
                for other in self.players:
                    if other.user_id != player.user_id and not other.eliminated and not other.folded and not other.all_in:
                        other.has_acted = False
            else:
                player.last_acted_full_bet = self.last_full_raise_bet

            desc = f"🔥 {player.name} **ALL-IN**！（投入 {added:,}，本街共 {player.bet:,}）"

        else:
            return ActionResult(False, "未知操作，支持：`check` / `call` / `raise <金额>` / `allin` / `fold`。")

        # 1. 检查是否只剩 1 名未弃牌玩家 -> 立刻直接结算
        in_hand = self.in_hand_indices()
        if len(in_hand) == 1:
            settlement = self._settle_uncontested(in_hand[0])
            return ActionResult(True, desc, hand_finished=True, settlement=settlement)

        # 2. 检查本街下注是否已全部闭合
        if self._is_betting_round_over():
            if self._should_enter_runout():
                if len(self.community) == 5:
                    settlement = self.settle_showdown()
                    return ActionResult(True, desc, hand_finished=True, settlement=settlement)
                self.turn_idx = -1
                self._prepare_runout()
                return ActionResult(True, desc, needs_runout=True, street_changed=True)

            if self.phase == GamePhase.RIVER:
                settlement = self.settle_showdown()
                return ActionResult(True, desc, hand_finished=True, settlement=settlement)

            self._advance_normal_street()
            return ActionResult(True, desc, street_changed=True)

        # 3. 轮到下一位可行动玩家
        self.turn_idx = self._next_actionable_from(self.turn_idx)
        return ActionResult(True, desc)

    def _is_betting_round_over(self) -> bool:
        for idx in self.actionable_indices():
            p = self.players[idx]
            if not p.has_acted or p.bet != self.current_bet:
                return False
        return True

    def _should_enter_runout(self) -> bool:
        """
        当未弃牌人数 >= 2，且仍可下注（未 All-in）的玩家 <= 1 且本街已闭合时，
        后续不再有下注可能，进入 All-in 跑马亮牌阶段！
        """
        in_hand = self.in_hand_indices()
        if len(in_hand) < 2:
            return False
        actionable = self.actionable_indices()
        if len(actionable) == 0:
            return True
        if len(actionable) == 1:
            sole = self.players[actionable[0]]
            if sole.bet >= self.current_bet:
                return True
        return False

    def _advance_normal_street(self) -> None:
        _, _, bb, _ = self.current_blind_info()
        for p in self.players:
            p.bet = 0
            p.has_acted = False
            p.last_acted_full_bet = -1
            if not p.eliminated and not p.folded and not p.all_in:
                p.last_action = ""
        self.current_bet = 0
        self.min_raise_size = bb
        self.last_full_raise_bet = 0

        if self.phase == GamePhase.PREFLOP:
            self.deck.pop()  # burn card
            self.community.extend([self.deck.pop() for _ in range(3)])
            self.phase = GamePhase.FLOP
        elif self.phase == GamePhase.FLOP:
            self.deck.pop()  # burn card
            self.community.append(self.deck.pop())
            self.phase = GamePhase.TURN
        elif self.phase == GamePhase.TURN:
            self.deck.pop()  # burn card
            self.community.append(self.deck.pop())
            self.phase = GamePhase.RIVER

        # 翻后永远从庄家左侧第一位未弃牌未全下玩家开始（2人单挑时即大盲先动）
        self.turn_idx = self._next_actionable_from(self.dealer_idx)

    # ==================== All-in 跑马逻辑 ====================

    def _prepare_runout(self) -> None:
        self.runout_active = True
        self.reveal_all_holes = True
        self._refresh_equities()

    def _refresh_equities(self) -> None:
        in_hand = [self.players[i] for i in self.in_hand_indices()]
        holes = [p.hole_cards for p in in_hand]
        eqs = estimate_equities(holes, self.community, iterations=1200)
        self.equities = {p.user_id: eq for p, eq in zip(in_hand, eqs)}

    def advance_runout_street(self) -> tuple[str, bool]:
        """
        跑马阶段逐街发牌：返回 (本街标题, 是否已发完 5 张公共牌)
        """
        if self.phase == GamePhase.PREFLOP:
            self.deck.pop()
            self.community.extend([self.deck.pop() for _ in range(3)])
            self.phase = GamePhase.FLOP
            title = "🎴 Flop（翻牌）"
        elif self.phase == GamePhase.FLOP:
            self.deck.pop()
            self.community.append(self.deck.pop())
            self.phase = GamePhase.TURN
            title = "🎴 Turn（转牌）"
        elif self.phase == GamePhase.TURN:
            self.deck.pop()
            self.community.append(self.deck.pop())
            self.phase = GamePhase.RIVER
            title = "🎴 River（河牌）"
        else:
            title = "🎴 Showdown"

        self._refresh_equities()
        return title, len(self.community) >= 5

    # ==================== 多边池拆池与结算 ====================

    def _build_side_pots(self) -> list[tuple[int, list[int]]]:
        """
        严谨 WSOP 多边池拆池算法。
        返回 [(pot_amount, [eligible_player_indices]), ...]，合并相邻相同资格池。
        """
        levels = sorted(set(p.total_bet for p in self.players if p.total_bet > 0))
        raw_pots: list[tuple[int, list[int]]] = []
        prev = 0
        for lvl in levels:
            contributors = [i for i, p in enumerate(self.players) if p.total_bet >= lvl]
            amount = (lvl - prev) * len(contributors)
            eligible = [i for i in contributors if not self.players[i].folded]
            if amount > 0:
                if raw_pots and raw_pots[-1][1] == eligible:
                    raw_pots[-1] = (raw_pots[-1][0] + amount, eligible)
                else:
                    raw_pots.append((amount, eligible))
            prev = lvl
        return raw_pots

    def _order_by_odd_chip_priority(self, indices: list[int]) -> list[int]:
        """WSOP Odd Chip 规则：余数筹码优先分给庄家顺时针左侧最近的赢家。"""
        n = len(self.players)
        return sorted(indices, key=lambda idx: (idx - self.dealer_idx - 1) % n)

    def _finalize_hand(
        self,
        pot_results: list[PotResult],
        showdown: bool,
        player_hand_names: dict[int, str],
        winnings_by_uid: dict[int, int],
    ) -> HandSettlement:
        net_changes: dict[int, int] = {}
        eliminated_ids: list[int] = []

        for p in self.players:
            if p.eliminated:
                continue
            won = winnings_by_uid.get(p.user_id, 0)
            net_changes[p.user_id] = won - p.total_bet
            if p.chips == 0:
                p.eliminated = True
                p.last_action = "OUT"
                eliminated_ids.append(p.user_id)
                self.eliminated_user_ids.add(p.user_id)

        remaining = self.active_indices()
        champion_id: Optional[int] = None
        if len(remaining) == 1:
            champion_id = self.players[remaining[0]].user_id
            self.phase = GamePhase.FINISHED
        else:
            self.phase = GamePhase.SHOWDOWN

        self.turn_idx = -1
        settlement = HandSettlement(
            hand_number=self.hand_number,
            pot_results=pot_results,
            showdown=showdown,
            player_hand_names=player_hand_names,
            net_changes=net_changes,
            eliminated_ids=eliminated_ids,
            champion_id=champion_id,
            allin_runout=self.runout_active,
        )
        self.last_settlement = settlement
        return settlement

    def _settle_uncontested(self, winner_idx: int) -> HandSettlement:
        pot = self.total_pot
        winner = self.players[winner_idx]
        winner.chips += pot
        pot_res = PotResult(
            pot_name="主池",
            amount=pot,
            winner_ids=[winner.user_id],
            winner_names=[winner.name],
            hand_name="",
        )
        return self._finalize_hand(
            pot_results=[pot_res],
            showdown=False,
            player_hand_names={},
            winnings_by_uid={winner.user_id: pot},
        )

    def settle_showdown(self) -> HandSettlement:
        self.reveal_all_holes = True
        pots = self._build_side_pots()

        # 评估所有未弃牌玩家的最终 7 选 5 最强牌型
        scores: dict[int, tuple[int, ...]] = {}
        player_hand_names: dict[int, str] = {}
        for idx in self.in_hand_indices():
            p = self.players[idx]
            sc, _ = evaluate_best_hand(p.hole_cards + self.community)
            scores[idx] = sc
            player_hand_names[p.user_id] = format_hand_name(sc)

        pot_results: list[PotResult] = []
        winnings_by_uid: dict[int, int] = {}

        side_counter = 0
        for pot_idx, (amount, eligible) in enumerate(pots):
            if not eligible:
                continue
            if len(eligible) == 1:
                # 无人跟注的溢额自动原路退还
                sole = self.players[eligible[0]]
                sole.chips += amount
                winnings_by_uid[sole.user_id] = winnings_by_uid.get(sole.user_id, 0) + amount
                pot_results.append(
                    PotResult(
                        pot_name="未跟注退还",
                        amount=amount,
                        winner_ids=[sole.user_id],
                        winner_names=[sole.name],
                        hand_name="",
                    )
                )
                continue

            best_sc = max(scores[i] for i in eligible)
            winners = [i for i in eligible if scores[i] == best_sc]
            ordered_winners = self._order_by_odd_chip_priority(winners)

            share, remainder = divmod(amount, len(ordered_winners))
            for pos, w_idx in enumerate(ordered_winners):
                gain = share + (1 if pos < remainder else 0)
                wp = self.players[w_idx]
                wp.chips += gain
                winnings_by_uid[wp.user_id] = winnings_by_uid.get(wp.user_id, 0) + gain

            if pot_idx == 0:
                pot_name = "主池"
            else:
                side_counter += 1
                pot_name = f"边池 #{side_counter}"

            pot_results.append(
                PotResult(
                    pot_name=pot_name,
                    amount=amount,
                    winner_ids=[self.players[i].user_id for i in ordered_winners],
                    winner_names=[self.players[i].name for i in ordered_winners],
                    hand_name=format_hand_name(best_sc),
                )
            )

        return self._finalize_hand(
            pot_results=pot_results,
            showdown=True,
            player_hand_names=player_hand_names,
            winnings_by_uid=winnings_by_uid,
        )
