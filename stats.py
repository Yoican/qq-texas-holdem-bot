from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Optional

from engine import HandSettlement, Player


@dataclass
class PlayerStats:
    user_id: int
    name: str
    games_played: int
    championships: int
    hands_played: int
    hands_won: int
    net_chips: int
    biggest_pot: int
    allin_wins: int


class StatsStore:
    """按 QQ 群持久化记录德州扑克历史战绩榜。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS player_stats (
                    group_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    games_played INTEGER NOT NULL DEFAULT 0,
                    championships INTEGER NOT NULL DEFAULT 0,
                    hands_played INTEGER NOT NULL DEFAULT 0,
                    hands_won INTEGER NOT NULL DEFAULT 0,
                    net_chips INTEGER NOT NULL DEFAULT 0,
                    biggest_pot INTEGER NOT NULL DEFAULT 0,
                    allin_wins INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (group_id, user_id)
                )
                """
            )
            conn.commit()

    def record_game_start(self, group_id: int, players: list[Player]) -> None:
        with sqlite3.connect(self.db_path) as conn:
            for p in players:
                conn.execute(
                    """
                    INSERT INTO player_stats (group_id, user_id, name, games_played)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(group_id, user_id) DO UPDATE SET
                        name = excluded.name,
                        games_played = games_played + 1
                    """,
                    (group_id, p.user_id, p.name),
                )
            conn.commit()

    def record_hand_settlement(
        self,
        group_id: int,
        players: list[Player],
        settlement: HandSettlement,
    ) -> None:
        pot_won_by_uid: dict[int, int] = {}
        allin_winner_uids: set[int] = set()
        for pr in settlement.pot_results:
            if pr.pot_name == "未跟注退还":
                continue
            for uid in pr.winner_ids:
                pot_won_by_uid[uid] = max(pot_won_by_uid.get(uid, 0), pr.amount)
                if settlement.allin_runout:
                    allin_winner_uids.add(uid)

        with sqlite3.connect(self.db_path) as conn:
            for p in players:
                if p.user_id not in settlement.net_changes:
                    continue
                net = settlement.net_changes[p.user_id]
                won_hand = 1 if p.user_id in pot_won_by_uid else 0
                big_pot = pot_won_by_uid.get(p.user_id, 0)
                champ = 1 if settlement.champion_id == p.user_id else 0
                allin_w = 1 if p.user_id in allin_winner_uids else 0

                conn.execute(
                    """
                    INSERT INTO player_stats (
                        group_id, user_id, name,
                        championships, hands_played, hands_won,
                        net_chips, biggest_pot, allin_wins
                    )
                    VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)
                    ON CONFLICT(group_id, user_id) DO UPDATE SET
                        name = excluded.name,
                        championships = championships + excluded.championships,
                        hands_played = hands_played + 1,
                        hands_won = hands_won + excluded.hands_won,
                        net_chips = net_chips + excluded.net_chips,
                        biggest_pot = MAX(biggest_pot, excluded.biggest_pot),
                        allin_wins = allin_wins + excluded.allin_wins
                    """,
                    (group_id, p.user_id, p.name, champ, won_hand, net, big_pot, allin_w),
                )
            conn.commit()

    def record_champions(self, group_id: int, champions: list[Player]) -> None:
        """用于自定义终局（！结算 / ！结束德扑）时为筹码最高者记冠军。"""
        with sqlite3.connect(self.db_path) as conn:
            for p in champions:
                conn.execute(
                    """
                    INSERT INTO player_stats (group_id, user_id, name, championships)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(group_id, user_id) DO UPDATE SET
                        name = excluded.name,
                        championships = championships + 1
                    """,
                    (group_id, p.user_id, p.name),
                )
            conn.commit()

    def get_leaderboard(self, group_id: int, limit: int = 10) -> list[PlayerStats]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT user_id, name, games_played, championships, hands_played,
                       hands_won, net_chips, biggest_pot, allin_wins
                FROM player_stats
                WHERE group_id = ?
                ORDER BY championships DESC, net_chips DESC, hands_won DESC
                LIMIT ?
                """,
                (group_id, limit),
            ).fetchall()
        return [PlayerStats(*r) for r in rows]

    def get_player_stats(self, group_id: int, user_id: int) -> Optional[PlayerStats]:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT user_id, name, games_played, championships, hands_played,
                       hands_won, net_chips, biggest_pot, allin_wins
                FROM player_stats
                WHERE group_id = ? AND user_id = ?
                """,
                (group_id, user_id),
            ).fetchone()
        return PlayerStats(*row) if row else None

    def format_leaderboard(self, group_id: int, limit: int = 10) -> str:
        board = self.get_leaderboard(group_id, limit=limit)
        if not board:
            return "📊 本群还没有德州扑克历史战绩，发 `！德扑` 开第一桌吧！"
        lines = ["🏆 本群德州扑克历史战绩榜（按冠军数 / 净盈亏排序）："]
        for i, st in enumerate(board, start=1):
            win_rate = (st.hands_won / st.hands_played * 100.0) if st.hands_played else 0.0
            sign = "+" if st.net_chips >= 0 else ""
            lines.append(
                f"{i}. {st.name} | 👑{st.championships}冠({st.games_played}场) | "
                f"盈亏 {sign}{st.net_chips:,} | 手牌胜率 {win_rate:.0f}%({st.hands_won}/{st.hands_played}) | "
                f"最大底池 {st.biggest_pot:,}"
            )
        return "\n".join(lines)
