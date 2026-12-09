from pathlib import Path
import tempfile

from bot import parse_poker_action
from engine import GamePhase, PokerTable
from evaluator import estimate_equities, evaluate_best_hand, format_hand_name, parse_card
from renderer import TableRenderer
from stats import StatsStore


def cards(spec: str):
    return [parse_card(tok) for tok in spec.split()]


def test_hand_evaluator():
    # 皇家同花顺 > 同花顺 > 四条 > 葫芦 > 同花 > 顺子 > Wheel顺子 > 三条 > 两对 > 一对 > 高牌
    samples = [
        ("As Ks Qs Js Ts 2d 3c", 9),
        ("9h 8h 7h 6h 5h As Kd", 8),
        ("Ah 2h 3h 4h 5h Kd Qc", 8),  # 最小同花顺
        ("Ac Ad Ah As 2c 9d 3h", 7),
        ("Kc Kd Kh 9s 9d 2c 3h", 6),
        ("As Qs 9s 6s 2s Kd Jh", 5),
        ("9c 8d 7h 6s 5c 2d Ah", 4),
        ("As 2d 3c 4h 5s Kd Qs", 4),  # A-2-3-4-5 Wheel
        ("Jc Jd Jh 9s 4c 2d 3h", 3),
        ("As Ah Kd Kc 7s 3d 2c", 2),
        ("As Ah Kd Qs 9c 4d 2h", 1),
        ("As Kd Qs 9c 7h 3d 2c", 0),
    ]
    prev_score = None
    for spec, expected_cat in samples:
        sc, best5 = evaluate_best_hand(cards(spec))
        assert sc[0] == expected_cat, f"{spec}: got {sc}, expected cat {expected_cat}"
        assert len(best5) == 5
        if prev_score is not None:
            assert prev_score > sc, f"Expected {prev_score} > {sc} for {spec}"
        prev_score = sc

    # AA vs KK 翻前跑马胜率应在 78%~86% 左右
    eqs = estimate_equities([cards("As Ah"), cards("Ks Kh")], [], iterations=1500)
    assert 76.0 <= eqs[0] <= 87.0 and abs(sum(eqs) - 100.0) <= 0.2, f"Unexpected AA vs KK equity: {eqs}"
    print("[PASS] Evaluator & equity tests")


def test_heads_up_and_min_raise():
    t = PokerTable(group_id=1, host_id=101, starting_chips=10000, hands_per_level=6)
    t.add_player(101, "Alice")
    t.add_player(102, "Bob")
    ok, _, needs_runout = t.start_new_hand()
    assert ok and not needs_runout
    assert t.dealer_idx == t.sb_idx  # WSOP Heads-Up: BTN == SB
    assert t.turn_idx == t.sb_idx    # 翻前小盲（庄家）先行动

    sb_uid = t.players[t.sb_idx].user_id
    bb_uid = t.players[t.bb_idx].user_id

    # 小于最小加注（200 + 200 = 400）必须被拒
    bad = t.apply_action(sb_uid, "raise", 300)
    assert not bad.ok

    # 合法加注到 600
    r1 = t.apply_action(sb_uid, "raise", 600)
    assert r1.ok and t.current_bet == 600 and t.min_raise_size == 400
    assert t.current_player.user_id == bb_uid

    # BB 跟注 -> 进入 Flop，翻后 BB 先行动
    r2 = t.apply_action(bb_uid, "call")
    assert r2.ok and r2.street_changed and t.phase == GamePhase.FLOP and len(t.community) == 3
    assert t.current_player.user_id == bb_uid

    # 双方过牌 -> Turn -> River -> Showdown，总筹码守恒
    for _ in range(3):
        p1 = t.current_player.user_id
        assert t.apply_action(p1, "check").ok
        p2 = t.current_player.user_id
        res = t.apply_action(p2, "check")
        assert res.ok
    assert t.phase == GamePhase.SHOWDOWN
    assert sum(p.chips for p in t.players) == 20000
    print("[PASS] Heads-Up, min-raise & full hand flow tests")


def test_multiway_side_pots_and_allin_runout():
    t = PokerTable(group_id=2, host_id=1, starting_chips=10000)
    t.add_player(1, "Short")
    t.add_player(2, "Mid")
    t.add_player(3, "Deep")
    t.players[0].chips = 500
    t.players[1].chips = 2000
    t.players[2].chips = 5000

    t.dealer_idx = 2  # 让 0=SB(50), 1=BB(100), 2=UTG 先动
    t.start_new_hand()

    # 强行设定确定牌面验证精确拆池结算：
    # Short: AA (赢主池 500*3 = 1500)
    # Mid:   KK (赢边池 1500*2 = 3000)
    # Deep:  QQ (输光主池+边池，剩余 3000 保留)
    t.players[0].hole_cards = cards("As Ah")
    t.players[1].hole_cards = cards("Ks Kh")
    t.players[2].hole_cards = cards("Qs Qh")
    t.community = []

    # 依次全下，确保三人分别投入 500, 2000, 2000（Deep投入5000后3000溢额退还）
    order = []
    while t.current_player is not None:
        uid = t.current_player.user_id
        order.append(uid)
        res = t.apply_action(uid, "allin")
        assert res.ok
        if res.needs_runout:
            break

    assert t.runout_active
    # 设定无帮助公共牌 2c 4d 7h 9s Jc
    t.community = cards("2c 4d 7h 9s Jc")
    t.phase = GamePhase.RIVER
    settlement = t.settle_showdown()

    assert t.players[0].chips == 1500, f"Short expected 1500, got {t.players[0].chips}"
    assert t.players[1].chips == 3000, f"Mid expected 3000, got {t.players[1].chips}"
    assert t.players[2].chips == 3000, f"Deep expected 3000, got {t.players[2].chips}"
    assert sum(p.chips for p in t.players) == 7500
    assert len(settlement.pot_results) == 3  # 主池 + 边池 #1 + 未跟注退还
    print("[PASS] Multiway side pots & chip conservation tests")


def test_stats_and_renderer_sample():
    base = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        stats = StatsStore(Path(tmp) / "stats.db")
        t = PokerTable(group_id=99, host_id=10001, starting_chips=10000)
        for i, name in enumerate(["张三", "李四", "王五", "赵六", "小明", "小红"], start=1):
            t.add_player(10000 + i, name)
        stats.record_game_start(99, t.players)
        t.start_new_hand()

        # 模拟翻牌圈并产生几个动作 + 跑马胜率展示
        t.phase = GamePhase.FLOP
        t.community = cards("As Kd 10h")
        t.players[0].last_action = "RAISE 600"
        t.players[0].bet = 600
        t.players[0].total_bet = 600
        t.players[0].chips = 9400
        t.players[1].last_action = "CALL 600"
        t.players[1].bet = 600
        t.players[1].total_bet = 600
        t.players[1].chips = 9400
        t.players[2].folded = True
        t.players[2].last_action = "FOLD"
        t.players[3].last_action = "ALL-IN 2,400"
        t.players[3].bet = 2400
        t.players[3].total_bet = 2400
        t.players[3].chips = 0
        t.players[3].all_in = True
        t.turn_idx = 4

        # 渲染样图到 scratch 目录供视觉验收
        renderer = TableRenderer(base / "assets", Path(tmp))
        table_png = renderer.render_table(t, banner_text="FLOP · Waiting for 小明 to act")
        hole_png = renderer.render_hole_cards("张三", cards("As Ah"), 1, "L1 50/100")

        out_dir = Path(r"C:\Users\28462\.gemini\antigravity\brain\d7ecb0e0-21d7-402e-bb3b-29dcf2cd7340\scratch")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "sample_poker_table.png").write_bytes(table_png)
        (out_dir / "sample_hole_cards.png").write_bytes(hole_png)

        # 验证英文指令解析
        assert parse_poker_action("check", t) == ("check", None)
        assert parse_poker_action("CALL", t) == ("call", None)
        assert parse_poker_action("raise 1200", t) == ("raise", 1200)
        assert parse_poker_action("r 800", t) == ("raise", 800)
        assert parse_poker_action("All-In", t) == ("allin", None)
        assert parse_poker_action("f", t) == ("fold", None)
        assert parse_poker_action("随便聊天", t) is None

    print("[PASS] Stats, command parser & Pillow table renderer tests")


if __name__ == "__main__":
    test_hand_evaluator()
    test_heads_up_and_min_raise()
    test_multiway_side_pots_and_allin_runout()
    test_stats_and_renderer_sample()
    print("\nALL TESTS PASSED!")
