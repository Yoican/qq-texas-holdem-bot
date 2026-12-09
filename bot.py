import asyncio
import base64
import json
import logging
import re
from typing import Any, Optional

import websockets

from config import load_settings
from engine import ActionResult, GamePhase, HandSettlement, PokerTable
from renderer import TableRenderer
from stats import StatsStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("texas-bot")

CMD_PREFIXES = ("！", "!", "/")


def extract_plain_text(event: dict) -> str:
    msg = event.get("message")
    if isinstance(msg, list):
        parts = [seg.get("data", {}).get("text", "") for seg in msg if seg.get("type") == "text"]
        return "".join(parts).strip()
    raw = str(event.get("raw_message") or msg or "")
    cleaned = re.sub(r"\[CQ:[^\]]+\]", "", raw)
    return cleaned.strip()


def parse_command(text: str) -> tuple[Optional[str], str]:
    text = text.strip()
    for p in CMD_PREFIXES:
        if text.startswith(p):
            body = text[len(p):].strip()
            parts = body.split(maxsplit=1)
            if not parts:
                return None, ""
            return parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
    return None, ""


def parse_poker_action(text: str, table: PokerTable) -> Optional[tuple[str, Optional[int]]]:
    """
    解析英文德扑行动指令（大小写不敏感，支持超短单字母简写）：
    - c            -> 智能过牌/跟注（无需跟注时 check，面临下注时 call）
    - check        -> 过牌
    - call         -> 跟注
    - fold / f     -> 弃牌
    - allin / ai   -> 全下
    - r 500 / r500 / raise 500 / bet 500 / r pot -> 加注/下注到指定筹码
    """
    t = text.strip().lower()
    if not t:
        return None
    if t == "c":
        cur = table.current_player
        if cur and cur.bet < table.current_bet:
            return ("call", None)
        return ("check", None)
    if t == "check":
        return ("check", None)
    if t == "call":
        return ("call", None)
    if t in ("fold", "f"):
        return ("fold", None)
    if t in ("allin", "all-in", "all in", "ai"):
        return ("allin", None)

    m = re.fullmatch(r"(?:raise|bet|r|b)\s*(\d+|pot)", t)
    if m:
        val = m.group(1)
        if val == "pot":
            amt = max(table.total_pot, table.current_bet + table.min_raise_size)
        else:
            amt = int(val)
        return ("raise", amt)
    return None


class TexasHoldemBot:
    def __init__(self) -> None:
        self.settings = load_settings()
        self.renderer = TableRenderer(self.settings.assets_dir, self.settings.data_dir)
        self.stats = StatsStore(self.settings.stats_db_path)

        self.tables: dict[int, PokerTable] = {}
        self.group_locks: dict[int, asyncio.Lock] = {}
        self.turn_timers: dict[int, asyncio.Task] = {}
        self.next_hand_timers: dict[int, asyncio.Task] = {}

        self._ws = None
        self._echo_counter = 0
        self._pending_echoes: dict[str, asyncio.Future] = {}
        self._friend_ids: set[int] = set()

    def _lock_for(self, group_id: int) -> asyncio.Lock:
        if group_id not in self.group_locks:
            self.group_locks[group_id] = asyncio.Lock()
        return self.group_locks[group_id]

    def _cancel_timer(self, mapping: dict[int, asyncio.Task], group_id: int) -> None:
        task = mapping.pop(group_id, None)
        cur = asyncio.current_task()
        if task and task is not cur and not task.done():
            task.cancel()

    # ==================== OneBot v11 通信封装 ====================

    async def _call_api(self, action: str, params: dict, timeout: float = 8.0) -> Optional[dict]:
        if self._ws is None:
            return None
        self._echo_counter += 1
        echo = f"tx_{self._echo_counter}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_echoes[echo] = fut
        try:
            payload = {"action": action, "params": params, "echo": echo}
            await self._ws.send(json.dumps(payload, ensure_ascii=False))
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception as exc:
            logger.warning("OneBot API %s 调用失败: %s", action, exc)
            return None
        finally:
            self._pending_echoes.pop(echo, None)

    async def refresh_friend_list(self) -> None:
        resp = await self._call_api("get_friend_list", {})
        if resp and resp.get("retcode") == 0 and isinstance(resp.get("data"), list):
            self._friend_ids = {int(item["user_id"]) for item in resp["data"] if "user_id" in item}
            logger.info("已同步好友列表：%d 位好友", len(self._friend_ids))

    async def send_group_msg(
        self,
        group_id: int,
        text: str = "",
        image_bytes: Optional[bytes] = None,
        at_user_id: Optional[int] = None,
    ) -> None:
        segments: list[dict[str, Any]] = []
        if image_bytes:
            b64 = base64.b64encode(image_bytes).decode("ascii")
            segments.append({"type": "image", "data": {"file": f"base64://{b64}"}})
        if at_user_id is not None:
            segments.append({"type": "at", "data": {"qq": str(at_user_id)}})
            segments.append({"type": "text", "data": {"text": " "}})
        if text:
            segments.append({"type": "text", "data": {"text": text}})
        if not segments:
            return
        await self._call_api("send_group_msg", {"group_id": group_id, "message": segments})

    async def send_private_cards(
        self,
        user_id: int,
        group_id: int,
        player_name: str,
        hole_cards: list,
        hand_number: int,
        blinds_str: str,
    ) -> bool:
        card_img = self.renderer.render_hole_cards(player_name, hole_cards, hand_number, blinds_str)
        b64 = base64.b64encode(card_img).decode("ascii")
        text = (
            f"🃏 [群 {group_id}] 第 {hand_number} 手（{blinds_str}）\n"
            f"你的底牌：{hole_cards[0]}  {hole_cards[1]}"
        )
        segments = [
            {"type": "image", "data": {"file": f"base64://{b64}"}},
            {"type": "text", "data": {"text": text}},
        ]
        resp = await self._call_api("send_private_msg", {"user_id": user_id, "message": segments})
        return bool(resp and resp.get("retcode") == 0)

    # ==================== 帮助文案 ====================

    def help_text(self) -> str:
        return (
            "🃏 WSOP 德州扑克机器人指令说明\n"
            "【开桌与管理（支持 ！ / !）】\n"
            "• ！德扑 —— 开设一桌新局（WSOP 赛制，初始筹码 "
            f"{self.settings.starting_chips:,}）\n"
            "• ！加入 / ！退出 —— 报名入座 / 离座（2~9 人）\n"
            "• ！开始 —— 正式发牌开局\n"
            "• ！看牌 —— 私聊补发本手底牌\n"
            "• ！桌况 —— 重发当前牌桌图\n"
            "• ！战绩 —— 查看本群历史战绩排行榜\n"
            "• ！结束德扑 —— 提前散桌\n\n"
            "【轮到你行动时直接发英文指令】\n"
            "• check（或 c）—— 过牌\n"
            "• call —— 跟注\n"
            "• raise 500（或 bet 500 / r 500 / raise pot）—— 加注到指定筹码\n"
            "• allin（或 ai）—— 全下\n"
            "• fold（或 f）—— 弃牌\n\n"
            "💡 请先添加机器人小号为好友（自动通过），确保私聊稳定收到两张底牌！"
        )

    # ==================== 牌局流程控制 ====================

    async def _begin_hand_flow(self, group_id: int) -> None:
        table = self.tables.get(group_id)
        if not table:
            return
        self._cancel_timer(self.next_hand_timers, group_id)
        self._cancel_timer(self.turn_timers, group_id)

        await self.renderer.ensure_avatars([p.user_id for p in table.players])
        ok, summary, needs_runout = table.start_new_hand()
        if not ok:
            await self.send_group_msg(group_id, summary)
            return

        level, sb, bb, ante = table.current_blind_info()
        blinds_str = f"L{level} {sb}/{bb}" + (f" (Ante {ante})" if ante else "")

        # 并发私信发底牌给所有未淘汰玩家
        active_players = [table.players[i] for i in table.active_indices()]
        send_tasks = [
            self.send_private_cards(p.user_id, group_id, p.name, p.hole_cards, table.hand_number, blinds_str)
            for p in active_players
        ]
        results = await asyncio.gather(*send_tasks, return_exceptions=True)
        failed_players = [
            p for p, ok_flag in zip(active_players, results) if ok_flag is not True
        ]

        warn_lines = ""
        if failed_players:
            names = "、".join(p.name for p in failed_players)
            warn_lines = (
                f"\n⚠️ 私聊发牌失败：{names}（请先加机器人小号为好友，通过后发 `！看牌` 领取本手底牌）"
            )

        if needs_runout:
            await self.send_group_msg(group_id, summary + warn_lines)
            await self._run_allin_runout(group_id)
            return

        cur = table.current_player
        table_img = self.renderer.render_table(table)
        if cur:
            hint = table.get_legal_actions_hint(cur)
            msg = f"{summary}{warn_lines}\n👉 轮到 {cur.name} 行动（{hint}）"
            await self.send_group_msg(group_id, msg, image_bytes=table_img, at_user_id=cur.user_id)
            self._schedule_turn_timer(group_id, table.hand_number, table.phase, cur.user_id)
        else:
            await self.send_group_msg(group_id, summary + warn_lines, image_bytes=table_img)

    async def _run_allin_runout(self, group_id: int) -> None:
        table = self.tables.get(group_id)
        if not table:
            return
        self._cancel_timer(self.turn_timers, group_id)

        def _equity_lines() -> str:
            lines = []
            for idx in table.in_hand_indices():
                p = table.players[idx]
                cards_s = f"{p.hole_cards[0]} {p.hole_cards[1]}"
                eq = table.equities.get(p.user_id, 0.0)
                lines.append(f"• {p.name}: {cards_s}（胜率 {eq:.1f}%）")
            return "\n".join(lines)

        # 1. 亮牌 + 初始胜率
        img = self.renderer.render_table(table, banner_text="ALL-IN SHOWDOWN! Running out the board...")
        await self.send_group_msg(
            group_id,
            f"🔥 触发 All-in 跑马亮牌！\n{_equity_lines()}",
            image_bytes=img,
        )

        # 2. 逐街发牌并更新胜率
        while len(table.community) < 5:
            await asyncio.sleep(self.settings.runout_delay_seconds)
            if self.tables.get(group_id) is not table:
                return
            street_title, done = table.advance_runout_street()
            board_str = " ".join(str(c) for c in table.community)
            clean_banner = f"ALL-IN RUNOUT · {table.phase.value.upper()} ({len(table.community)}/5)"
            img = self.renderer.render_table(table, banner_text=clean_banner)
            await self.send_group_msg(
                group_id,
                f"{street_title}：{board_str}\n{_equity_lines()}",
                image_bytes=img,
            )
            if done:
                break

        await asyncio.sleep(1.5)
        if self.tables.get(group_id) is not table:
            return
        settlement = table.settle_showdown()
        await self._announce_settlement(group_id, settlement)

    async def _announce_settlement(self, group_id: int, settlement: HandSettlement) -> None:
        table = self.tables.get(group_id)
        if not table:
            return
        self._cancel_timer(self.turn_timers, group_id)

        # 持久化历史战绩
        self.stats.record_hand_settlement(group_id, table.players, settlement)

        lines = [f"🏁 第 {settlement.hand_number} 手结算："]
        if settlement.showdown and table.community:
            lines.append("公共牌：" + " ".join(str(c) for c in table.community))
            for idx in table.in_hand_indices():
                p = table.players[idx]
                hname = settlement.player_hand_names.get(p.user_id, "")
                lines.append(f"• {p.name}: {p.hole_cards[0]} {p.hole_cards[1]} → {hname}")

        lines.append("")
        for pr in settlement.pot_results:
            winners_str = " & ".join(pr.winner_names)
            if pr.pot_name == "未跟注退还":
                lines.append(f"↩️ 退还溢额 {pr.amount:,} 给 {winners_str}")
            elif pr.hand_name:
                lines.append(f"💰 {pr.pot_name} ({pr.amount:,}) → 赢家：{winners_str}【{pr.hand_name}】")
            else:
                lines.append(f"💰 {pr.pot_name} ({pr.amount:,}) → 赢家：{winners_str}（其余玩家弃牌）")

        if settlement.eliminated_ids:
            elim_names = [table.get_player(uid).name for uid in settlement.eliminated_ids if table.get_player(uid)]
            lines.append(f"💀 本手淘汰：{'、'.join(elim_names)}")

        banner = ""
        if settlement.champion_id is not None:
            champ = table.get_player(settlement.champion_id)
            champ_name = champ.name if champ else str(settlement.champion_id)
            banner = f"CHAMPION: {champ_name}!"
            lines.append(f"\n👑 恭喜 {champ_name} 赢得本场 WSOP 德州扑克冠军！！")
            lines.append("发送 `！战绩` 查看群历史排行榜，或发 `！德扑` 再开新桌！")
        else:
            main_winners = " & ".join(settlement.pot_results[0].winner_names) if settlement.pot_results else ""
            banner = f"Winner: {main_winners}"
            lines.append(
                "\n⏸️ 休整中：未参赛的新玩家可发 `！加入` 中途上桌，老玩家可发 `！退出` 离座（淘汰者本场不可复活）。\n"
                "👉 准备好后发 `！下一手`（或 `！开始`）继续发牌；想收摊结算冠军发 `！结算`（或 `！结束德扑`）。"
            )

        img = self.renderer.render_table(table, banner_text=banner)
        await self.send_group_msg(group_id, "\n".join(lines), image_bytes=img)

        if settlement.champion_id is not None:
            self.tables.pop(group_id, None)

    def _schedule_next_hand(self, group_id: int, finished_hand: int) -> None:
        self._cancel_timer(self.next_hand_timers, group_id)

        async def _auto_next() -> None:
            try:
                await asyncio.sleep(5.0)
                async with self._lock_for(group_id):
                    t = self.tables.get(group_id)
                    if t and t.phase == GamePhase.SHOWDOWN and t.hand_number == finished_hand:
                        await self._begin_hand_flow(group_id)
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("自动发下一手出错")

        self.next_hand_timers[group_id] = asyncio.create_task(_auto_next())

    def _schedule_turn_timer(self, group_id: int, hand_no: int, phase: GamePhase, user_id: int) -> None:
        self._cancel_timer(self.turn_timers, group_id)
        total = self.settings.action_timeout_seconds
        warn = min(self.settings.action_warn_seconds, total - 5)

        async def _watchdog() -> None:
            try:
                await asyncio.sleep(total - warn)
                async with self._lock_for(group_id):
                    t = self.tables.get(group_id)
                    if (
                        not t
                        or t.hand_number != hand_no
                        or t.phase != phase
                        or not t.current_player
                        or t.current_player.user_id != user_id
                    ):
                        return
                    hint = t.get_legal_actions_hint(t.current_player)
                    await self.send_group_msg(
                        group_id,
                        f"⏰ 仅剩 {warn} 秒超时！请尽快行动（{hint}）",
                        at_user_id=user_id,
                    )

                await asyncio.sleep(warn)
                async with self._lock_for(group_id):
                    t = self.tables.get(group_id)
                    if (
                        not t
                        or t.hand_number != hand_no
                        or t.phase != phase
                        or not t.current_player
                        or t.current_player.user_id != user_id
                    ):
                        return
                    p = t.current_player
                    auto_act = "check" if p.bet == t.current_bet else "fold"
                    res = t.apply_action(user_id, auto_act)
                    await self._handle_action_result(
                        group_id,
                        res,
                        prefix_note=f"⏱️ {p.name} 行动超时，系统自动执行 `{auto_act}`。\n",
                    )
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("超时守卫出错")

        self.turn_timers[group_id] = asyncio.create_task(_watchdog())

    async def _handle_action_result(self, group_id: int, res: ActionResult, prefix_note: str = "") -> None:
        table = self.tables.get(group_id)
        if not table:
            return
        if not res.ok:
            await self.send_group_msg(group_id, f"⚠️ {res.message}")
            return

        self._cancel_timer(self.turn_timers, group_id)
        action_text = f"{prefix_note}{res.message}"

        if res.hand_finished and res.settlement:
            await self.send_group_msg(group_id, action_text)
            await self._announce_settlement(group_id, res.settlement)
            return

        if res.needs_runout:
            await self.send_group_msg(group_id, action_text)
            await self._run_allin_runout(group_id)
            return

        cur = table.current_player
        street_banner = ""
        if res.street_changed and table.community:
            board_str = " ".join(str(c) for c in table.community)
            street_banner = f"\n🎴 进入 {table.phase.value.upper()}，公共牌：{board_str}"

        img = self.renderer.render_table(table)
        if cur:
            hint = table.get_legal_actions_hint(cur)
            msg = f"{action_text}{street_banner}\n👉 轮到 {cur.name} 行动（{hint}）"
            await self.send_group_msg(group_id, msg, image_bytes=img, at_user_id=cur.user_id)
            self._schedule_turn_timer(group_id, table.hand_number, table.phase, cur.user_id)
        else:
            await self.send_group_msg(group_id, action_text + street_banner, image_bytes=img)

    # ==================== 事件分发 ====================

    async def handle_group_message(self, event: dict) -> None:
        group_id = event.get("group_id")
        user_id = event.get("user_id")
        if not isinstance(group_id, int) or not isinstance(user_id, int):
            return
        if self.settings.allowed_groups and group_id not in self.settings.allowed_groups:
            return
        if user_id == event.get("self_id"):
            return

        text = extract_plain_text(event)
        if not text:
            return

        sender = event.get("sender") or {}
        player_name = (sender.get("card") or sender.get("nickname") or str(user_id)).strip()

        cmd, arg = parse_command(text)

        async with self._lock_for(group_id):
            table = self.tables.get(group_id)

            # 1. 帮助与战绩（随时可查）
            if cmd in ("德扑帮助", "pokerhelp", "德州帮助"):
                await self.send_group_msg(group_id, self.help_text())
                return

            if cmd in ("战绩", "德扑战绩", "stats", "rank"):
                await self.send_group_msg(group_id, self.stats.format_leaderboard(group_id))
                return

            # 2. 开桌
            if cmd in ("德扑", "德州", "poker"):
                if table is not None:
                    await self.send_group_msg(
                        group_id,
                        f"本群已有一桌德州扑克（状态：{table.phase.value}，{len(table.players)}人）。\n"
                        "发 `！加入` 入座、`！桌况` 看桌面，或发 `！结束德扑` 散桌。",
                    )
                    return
                chips = self.settings.starting_chips
                if arg.isdigit() and 500 <= int(arg) <= 1000000:
                    chips = int(arg)
                new_table = PokerTable(
                    group_id=group_id,
                    host_id=user_id,
                    starting_chips=chips,
                    hands_per_level=self.settings.hands_per_blind_level,
                )
                new_table.add_player(user_id, player_name)
                self.tables[group_id] = new_table
                await self.renderer.ensure_avatars([user_id])
                img = self.renderer.render_table(new_table)

                friend_tip = ""
                if self._friend_ids and user_id not in self._friend_ids:
                    friend_tip = "\n⚠️ 检测到你尚未加机器人小号为好友，请先加好友（自动通过）以确保收到私聊底牌！"

                await self.send_group_msg(
                    group_id,
                    f"🃏 {player_name} 开设了一桌 WSOP 德州扑克！（初始筹码 {chips:,}，每 {self.settings.hands_per_blind_level} 手涨盲）\n"
                    "• 想玩的群友发送 `！加入` 入座（2~9 人）\n"
                    "• 人齐后发送 `！开始` 正式发牌\n"
                    "• 请先加机器人小号好友，方便私信发底牌" + friend_tip,
                    image_bytes=img,
                )
                return

            if table is None:
                return

            # 3. 桌内管理指令
            if cmd in ("加入", "join", "上桌"):
                is_mid_join = (table.phase == GamePhase.SHOWDOWN)
                was_new = (table.get_player(user_id) is None)
                ok, msg = table.add_player(user_id, player_name)
                if ok:
                    if is_mid_join and was_new:
                        p = table.get_player(user_id)
                        if p:
                            self.stats.record_game_start(group_id, [p])
                    await self.renderer.ensure_avatars([user_id])
                    if self._friend_ids and user_id not in self._friend_ids:
                        msg += "\n⚠️ 请先加机器人小号为好友（自动通过），否则可能收不到私聊底牌！"
                    img = self.renderer.render_table(table)
                    await self.send_group_msg(group_id, msg, image_bytes=img)
                else:
                    await self.send_group_msg(group_id, msg)
                return

            if cmd in ("退出", "leave", "离座"):
                ok, msg = table.remove_player(user_id)
                if ok and len(table.active_indices()) == 0:
                    self.tables.pop(group_id, None)
                    msg += "\n牌桌已无人，自动解散。"
                await self.send_group_msg(group_id, msg)
                return

            if cmd in ("开始", "start", "发牌", "下一手", "next"):
                if table.phase == GamePhase.LOBBY:
                    if len(table.active_indices()) < 2:
                        await self.send_group_msg(group_id, "至少需要 2 名玩家入座才能开始！请发 `！加入`。")
                        return
                    self.stats.record_game_start(group_id, table.players)
                    await self._begin_hand_flow(group_id)
                elif table.phase == GamePhase.SHOWDOWN:
                    if len(table.active_indices()) < 2:
                        await self.send_group_msg(group_id, "当前在座人数不足 2 人，请等待新玩家发 `！加入` 后再发 `！下一手`。")
                        return
                    await self._begin_hand_flow(group_id)
                else:
                    cur = table.current_player
                    tip = f"当前第 {table.hand_number} 手正在进行中，轮到 {cur.name} 行动。" if cur else f"当前状态：{table.phase.value}"
                    await self.send_group_msg(group_id, tip)
                return

            if cmd in ("看牌", "cards", "hand"):
                p = table.get_player(user_id)
                if not p or not p.hole_cards:
                    await self.send_group_msg(group_id, "你当前没有未结束的手牌。")
                    return
                level, sb, bb, ante = table.current_blind_info()
                blinds_str = f"L{level} {sb}/{bb}" + (f" (Ante {ante})" if ante else "")
                sent = await self.send_private_cards(user_id, group_id, p.name, p.hole_cards, table.hand_number, blinds_str)
                if sent:
                    await self.send_group_msg(group_id, f"📩 已重新私信发送底牌给 {p.name}。")
                else:
                    await self.send_group_msg(group_id, f"⚠️ 私信发送失败，请先加机器人小号为好友后再发 `！看牌`。")
                return

            if cmd in ("桌况", "table"):
                img = self.renderer.render_table(table)
                cur = table.current_player
                extra = f"当前轮到 {cur.name}（{table.get_legal_actions_hint(cur)}）" if cur else f"当前阶段：{table.phase.value}"
                await self.send_group_msg(group_id, extra, image_bytes=img)
                return

            if cmd in ("结算", "结束德扑", "散桌", "finish", "end", "stoppoker"):
                # 若当前正有一手牌打到一半，提醒先打完本手再结算（避免半路结算丢失当前底池筹码）
                if table.phase in (GamePhase.PREFLOP, GamePhase.FLOP, GamePhase.TURN, GamePhase.RIVER):
                    await self.send_group_msg(
                        group_id,
                        f"⚠️ 第 {table.hand_number} 手牌正在进行中，请打完本手后再发 `！结算`（否则底池筹码未分配）。\n"
                        "如需无冠军直接强制散桌，请发 `！强制散桌`。",
                    )
                    return

                self._cancel_timer(self.turn_timers, group_id)
                self._cancel_timer(self.next_hand_timers, group_id)
                self.tables.pop(group_id, None)

                # 未开打过（0 手）或仅剩 0 人：直接解散不计冠军
                if table.hand_number == 0 or not table.players:
                    await self.send_group_msg(group_id, f"🛑 {player_name} 已解散本桌德州扑克（未开局，不计冠军）。")
                    return

                ranked = sorted(table.players, key=lambda p: (-p.chips, p.seat))
                top_chips = ranked[0].chips
                if top_chips <= 0:
                    await self.send_group_msg(group_id, f"🛑 {player_name} 已结束本桌德州扑克。")
                    return

                champions = [p for p in ranked if p.chips == top_chips]
                self.stats.record_champions(group_id, champions)

                champ_names = " & ".join(p.name for p in champions)
                rank_lines = [f"🏁 {player_name} 宣布终局结算！（共进行 {table.hand_number} 手）", ""]
                for i, p in enumerate(ranked, start=1):
                    status = "👑 冠军" if p.chips == top_chips else ("💀 出局" if p.chips == 0 else "")
                    rank_lines.append(f"{i}. {p.name} —— {p.chips:,} 筹码 {status}".strip())
                rank_lines.append(f"\n👑 恭喜 {champ_names} 以 {top_chips:,} 筹码夺得本场冠军！（已记入 `！战绩`）")
                rank_lines.append("发送 `！战绩` 查看群历史排行榜，或发 `！德扑` 再开新桌！")

                img = self.renderer.render_table(table, banner_text=f"CHAMPION: {champ_names} ({top_chips:,})")
                await self.send_group_msg(group_id, "\n".join(rank_lines), image_bytes=img)
                return

            if cmd in ("强制散桌", "forcestop"):
                self._cancel_timer(self.turn_timers, group_id)
                self._cancel_timer(self.next_hand_timers, group_id)
                self.tables.pop(group_id, None)
                await self.send_group_msg(group_id, f"🛑 {player_name} 已强制解散本桌德州扑克（本场不产生冠军）。")
                return

            # 4. 牌局进行中的英文行动指令（仅响应当前轮到行动的玩家）
            if (
                table.phase in (GamePhase.PREFLOP, GamePhase.FLOP, GamePhase.TURN, GamePhase.RIVER)
                and not table.runout_active
                and table.current_player
                and table.current_player.user_id == user_id
            ):
                parsed = parse_poker_action(text, table)
                if parsed is not None:
                    act, amt = parsed
                    res = table.apply_action(user_id, act, amt)
                    await self._handle_action_result(group_id, res)

    async def handle_friend_request(self, event: dict) -> None:
        if not self.settings.auto_accept_friend:
            return
        flag = event.get("flag")
        user_id = event.get("user_id")
        if flag:
            logger.info("收到好友申请（QQ: %s），自动通过中...", user_id)
            await self._call_api("set_friend_add_request", {"flag": flag, "approve": True})
            if isinstance(user_id, int):
                self._friend_ids.add(user_id)

    async def run_forever(self) -> None:
        url = self.settings.onebot_ws_url
        headers = {}
        if self.settings.onebot_ws_token:
            headers["Authorization"] = f"Bearer {self.settings.onebot_ws_token}"

        logger.info("WSOP 德州扑克机器人启动中 | 初始筹码: %d | 每 %d 手升盲", self.settings.starting_chips, self.settings.hands_per_blind_level)
        if self.settings.allowed_groups:
            logger.info("生效群白名单：%s", sorted(self.settings.allowed_groups))
        else:
            logger.info("未设置群白名单，将在机器人所在的全部群生效")

        while True:
            try:
                logger.info("正在连接 OneBot v11 WebSocket: %s ...", url)
                async with websockets.connect(
                    url,
                    additional_headers=headers,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=16 * 1024 * 1024,
                ) as ws:
                    self._ws = ws
                    logger.info("✅ 德州扑克机器人已成功连接到 OneBot WebSocket！")
                    asyncio.create_task(self.refresh_friend_list())

                    async for raw in ws:
                        try:
                            event = json.loads(raw)
                        except json.JSONDecodeError:
                            continue

                        # 处理 API 回调响应
                        echo = event.get("echo")
                        if echo and echo in self._pending_echoes:
                            fut = self._pending_echoes[echo]
                            if not fut.done():
                                fut.set_result(event)
                            continue

                        post_type = event.get("post_type")
                        if post_type == "message" and event.get("message_type") == "group":
                            asyncio.create_task(self.handle_group_message(event))
                        elif post_type == "request" and event.get("request_type") == "friend":
                            asyncio.create_task(self.handle_friend_request(event))
            except Exception as exc:
                self._ws = None
                logger.warning("WebSocket 连接断开或失败 (%s)，5 秒后自动重连...", exc)
                await asyncio.sleep(5)


if __name__ == "__main__":
    bot = TexasHoldemBot()
    try:
        asyncio.run(bot.run_forever())
    except KeyboardInterrupt:
        logger.info("德州扑克机器人已手动停止。")
