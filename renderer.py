from io import BytesIO
import math
from pathlib import Path
from typing import Optional

import httpx
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from engine import GamePhase, PokerTable
from evaluator import Card

TABLE_W = 1280
TABLE_H = 800

# 9 个椭圆外缘黄金座位坐标：(seat_cx, seat_cy, bet_cx, bet_cy)
# 顺时针排列，从底部正中（0号）开始
SEAT_LAYOUT_9: list[tuple[int, int, int, int]] = [
    (640, 712, 640, 565),   # 0: 正下
    (315, 678, 395, 545),   # 1: 左下
    (128, 495, 290, 460),   # 2: 左偏下
    (148, 268, 305, 325),   # 3: 左上
    (410, 102, 470, 240),   # 4: 上偏左
    (870, 102, 810, 240),   # 5: 上偏右
    (1132, 268, 975, 325),  # 6: 右上
    (1152, 495, 990, 460),  # 7: 右偏下
    (965, 678, 885, 545),   # 8: 右下
]

# 不同人数映射到最对称的座位坐标（基于 9 座位，2/3/4 人使用正顶中点保证完美镜像对称）
TOP_CENTER_SEAT = (640, 102, 640, 235)
SEAT_SUBSETS: dict[int, list[int]] = {
    1: [0],
    2: [0, -1],                 # 正下 + 正上
    3: [0, 3, 6],               # 正下 + 左上 + 右上
    4: [0, 2, -1, 7],           # 正下 + 左中 + 正上 + 右中
    5: [0, 2, 4, 5, 7],         # 正下 + 左中 + 顶左 + 顶右 + 右中
    6: [1, 3, 4, 5, 6, 8],      # 左右顶底 100% 镜像对称
    7: [0, 1, 3, 4, 5, 6, 8],
    8: [1, 2, 3, 4, 5, 6, 7, 8],
    9: [0, 1, 2, 3, 4, 5, 6, 7, 8],
}

AVATAR_FALLBACK_COLORS = [
    (52, 152, 219),
    (231, 76, 60),
    (46, 204, 113),
    (155, 89, 182),
    (241, 196, 15),
    (26, 188, 156),
    (230, 126, 34),
    (236, 112, 99),
    (93, 173, 226),
]


def _find_font_path(bold: bool = False) -> Optional[str]:
    candidates = (
        [
            "C:/Windows/Fonts/msyhbd.ttc",
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            return path
    return None


class FontCache:
    def __init__(self) -> None:
        self.regular_path = _find_font_path(bold=False)
        self.bold_path = _find_font_path(bold=True) or self.regular_path
        self._cache: dict[tuple[int, bool], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}

    def get(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        key = (size, bold)
        if key not in self._cache:
            path = self.bold_path if bold else self.regular_path
            if path:
                self._cache[key] = ImageFont.truetype(path, size=size)
            else:
                self._cache[key] = ImageFont.load_default()
        return self._cache[key]


def generate_table_background(output_path: Path) -> Image.Image:
    """
    程序化生成 1280x800 豪华赌场俯视德扑牌桌底图（保存至 assets/table_bg.png，只生成一次）。
    用户也可随时用任意 1280x800 俯视牌桌图片替换该文件。
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    w, h = TABLE_W, TABLE_H

    # 1. 深色暖调赌场环境底色 + 中心径向聚光
    img = Image.new("RGBA", (w, h), (16, 19, 25, 255))
    cx, cy = w // 2, h // 2

    # 构造平滑径向光晕（缩小计算后双线性放大，极快且无色带）
    small_w, small_h = 320, 200
    bg_small = Image.new("RGBA", (small_w, small_h))
    px = bg_small.load()
    scx, scy = small_w / 2.0, small_h / 2.0
    for y in range(small_h):
        for x in range(small_w):
            dx = (x - scx) / (small_w * 0.52)
            dy = (y - scy) / (small_h * 0.55)
            d = min(1.0, math.hypot(dx, dy))
            r = int(34 - 22 * d)
            g = int(42 - 28 * d)
            b = int(50 - 30 * d)
            px[x, y] = (r, g, b, 255)
    img = bg_small.resize((w, h), Image.Resampling.BILINEAR)

    # 2. 牌桌外投影
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([185, 165, w - 185, h - 155], radius=240, fill=(0, 0, 0, 175))
    shadow = shadow.filter(ImageFilter.GaussianBlur(26))
    img = Image.alpha_composite(img, shadow)

    draw = ImageDraw.Draw(img)

    # 3. 外圈深红木桌沿
    draw.rounded_rectangle([190, 160, w - 190, h - 160], radius=240, fill=(58, 28, 18, 255), outline=(96, 52, 32, 255), width=4)

    # 4. 豪华深色皮革软垫扶手
    draw.rounded_rectangle([206, 176, w - 206, h - 176], radius=224, fill=(32, 26, 28, 255), outline=(66, 54, 58, 255), width=3)
    draw.rounded_rectangle([238, 208, w - 238, h - 208], radius=192, fill=(22, 18, 20, 255))

    # 5. 内层祖母绿赌场绒布（带中心聚光径向渐变）
    felt_box = [248, 218, w - 248, h - 218]
    felt_mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(felt_mask).rounded_rectangle(felt_box, radius=182, fill=255)

    felt_small = Image.new("RGBA", (small_w, small_h))
    fpx = felt_small.load()
    for y in range(small_h):
        for x in range(small_w):
            dx = (x - scx) / (small_w * 0.36)
            dy = (y - scy) / (small_h * 0.34)
            d = min(1.0, math.hypot(dx, dy))
            r = int(22 - 14 * d)
            g = int(116 - 52 * d)
            b = int(76 - 34 * d)
            fpx[x, y] = (r, g, b, 255)
    felt_layer = felt_small.resize((w, h), Image.Resampling.BILINEAR)
    img.paste(felt_layer, (0, 0), felt_mask)

    # 6. 绒布内缘柔和内阴影 + 金色下注椭圆线
    inner_overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(inner_overlay)
    od.rounded_rectangle(felt_box, radius=182, outline=(8, 42, 28, 200), width=8)
    od.rounded_rectangle([282, 250, w - 282, h - 250], radius=150, outline=(214, 178, 96, 120), width=2)
    od.rounded_rectangle([289, 257, w - 289, h - 257], radius=143, outline=(214, 178, 96, 55), width=1)
    img = Image.alpha_composite(img, inner_overlay)

    # 7. 中央 5 张公共牌优雅暗槽位
    slot_overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sld = ImageDraw.Draw(slot_overlay)
    card_w, card_h, gap = 82, 116, 14
    total_cw = 5 * card_w + 4 * gap
    start_x = cx - total_cw // 2
    top_y = cy - card_h // 2 + 6
    for i in range(5):
        x0 = start_x + i * (card_w + gap)
        sld.rounded_rectangle(
            [x0, top_y, x0 + card_w, top_y + card_h],
            radius=9,
            fill=(0, 0, 0, 38),
            outline=(214, 178, 96, 68),
            width=2,
        )
    img = Image.alpha_composite(img, slot_overlay)

    img.convert("RGB").save(output_path, format="PNG")
    return img.convert("RGBA")


def _draw_suit_shape(draw: ImageDraw.ImageDraw, suit: int, cx: float, cy: float, size: float, color: tuple[int, int, int, int]) -> None:
    """纯矢量绘制高清扑克花色，跨 Windows/Linux 零字体差异。"""
    s = size
    if suit == 3:  # ♦ 方块
        pts = [(cx, cy - s), (cx + s * 0.78, cy), (cx, cy + s), (cx - s * 0.78, cy)]
        draw.polygon(pts, fill=color)
    elif suit == 1:  # ♥ 红桃
        r = s * 0.44
        draw.ellipse([cx - s * 0.84, cy - s * 0.85, cx + s * 0.04, cy + s * 0.03], fill=color)
        draw.ellipse([cx - s * 0.04, cy - s * 0.85, cx + s * 0.84, cy + s * 0.03], fill=color)
        pts = [(cx - s * 0.78, cy - s * 0.22), (cx + s * 0.78, cy - s * 0.22), (cx, cy + s * 0.95)]
        draw.polygon(pts, fill=color)
    elif suit == 0:  # ♠ 黑桃
        pts = [(cx, cy - s * 0.96), (cx + s * 0.82, cy + s * 0.14), (cx - s * 0.82, cy + s * 0.14)]
        draw.polygon(pts, fill=color)
        draw.ellipse([cx - s * 0.84, cy - s * 0.16, cx + s * 0.04, cy + s * 0.62], fill=color)
        draw.ellipse([cx - s * 0.04, cy - s * 0.16, cx + s * 0.84, cy + s * 0.62], fill=color)
        stem = [(cx, cy + s * 0.28), (cx + s * 0.34, cy + s * 0.95), (cx - s * 0.34, cy + s * 0.95)]
        draw.polygon(stem, fill=color)
    else:  # ♣ 梅花
        r = s * 0.42
        draw.ellipse([cx - r, cy - s * 0.92, cx + r, cy - s * 0.08], fill=color)
        draw.ellipse([cx - s * 0.88, cy - s * 0.28, cx - s * 0.04, cy + s * 0.56], fill=color)
        draw.ellipse([cx + s * 0.04, cy - s * 0.28, cx + s * 0.88, cy + s * 0.56], fill=color)
        draw.rectangle([cx - s * 0.25, cy - s * 0.15, cx + s * 0.25, cy + s * 0.25], fill=color)
        stem = [(cx, cy + s * 0.25), (cx + s * 0.34, cy + s * 0.95), (cx - s * 0.34, cy + s * 0.95)]
        draw.polygon(stem, fill=color)


def render_card_image(card: Optional[Card], width: int, height: int, fonts: FontCache) -> Image.Image:
    """2x 超采样绘制高清扑克牌（card=None 时绘制深蓝菱格牌背）。"""
    scale = 2
    W, H = width * scale, height * scale
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    radius = max(10, int(W * 0.11))

    if card is None:
        # 优雅深蓝金边牌背
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=radius, fill=(248, 248, 250, 255), outline=(180, 185, 195, 255), width=2)
        pad = max(8, int(W * 0.08))
        d.rounded_rectangle([pad, pad, W - pad, H - pad], radius=max(6, radius - 4), fill=(26, 56, 118, 255), outline=(212, 175, 92, 220), width=3)
        # 交叉菱形纹理
        step = max(16, int(W * 0.22))
        for x in range(pad + 6, W - pad, step):
            for y in range(pad + 6, H - pad, step):
                d.polygon([(x, y - 5), (x + 5, y), (x, y + 5), (x - 5, y)], fill=(52, 92, 168, 170))
    else:
        # 洁白高对比度牌面
        d.rounded_rectangle([2, 2, W - 3, H - 3], radius=radius, fill=(252, 252, 253, 255), outline=(188, 194, 202, 255), width=3)
        color = (212, 34, 42, 255) if card.is_red else (24, 28, 36, 255)

        rank_font = fonts.get(int(H * 0.26), bold=True)
        rank_text = card.rank_str
        # 左上角点数
        d.text((int(W * 0.11), int(H * 0.05)), rank_text, fill=color, font=rank_font)
        # 左上角小花色（适当下移留出与数字的间距）
        _draw_suit_shape(d, card.suit, W * 0.23 if len(rank_text) == 1 else W * 0.27, H * 0.44, W * 0.10, color)
        # 中央大花色
        _draw_suit_shape(d, card.suit, W * 0.57, H * 0.68, W * 0.27, color)

    return im.resize((width, height), Image.Resampling.LANCZOS)


def _make_circular_avatar(
    raw_img: Optional[Image.Image],
    name: str,
    size: int,
    color_idx: int,
    fonts: FontCache,
    dim: bool = False,
) -> Image.Image:
    if raw_img is None:
        bg_color = AVATAR_FALLBACK_COLORS[color_idx % len(AVATAR_FALLBACK_COLORS)]
        av = Image.new("RGBA", (size, size), (*bg_color, 255))
        d = ImageDraw.Draw(av)
        ch = (name.strip()[:1] or "?").upper()
        font = fonts.get(int(size * 0.48), bold=True)
        bbox = d.textbbox((0, 0), ch, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        d.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]), ch, fill=(255, 255, 255, 255), font=font)
    else:
        av = raw_img.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)

    if dim:
        av = Image.blend(av, Image.new("RGBA", (size, size), (18, 20, 26, 255)), 0.5)

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(av, (0, 0), mask)
    return out


class TableRenderer:
    """毫秒级德州扑克牌桌与私聊手牌图渲染器。"""

    def __init__(self, assets_dir: Path, data_dir: Path) -> None:
        self.assets_dir = assets_dir
        self.avatar_dir = data_dir / "avatars"
        self.avatar_dir.mkdir(parents=True, exist_ok=True)
        self.fonts = FontCache()

        bg_path = self.assets_dir / "table_bg.png"
        if bg_path.exists():
            self.base_bg = Image.open(bg_path).convert("RGBA").resize((TABLE_W, TABLE_H), Image.Resampling.LANCZOS)
        else:
            self.base_bg = generate_table_background(bg_path)

        # 预缓存常用尺寸牌面
        self._card_cache: dict[tuple[Optional[Card], int, int], Image.Image] = {}

    def _get_card(self, card: Optional[Card], w: int, h: int) -> Image.Image:
        key = (card, w, h)
        if key not in self._card_cache:
            self._card_cache[key] = render_card_image(card, w, h, self.fonts)
        return self._card_cache[key]

    async def ensure_avatars(self, user_ids: list[int]) -> None:
        """异步预拉取未缓存的玩家 QQ 头像（失败自动忽略并用首字母兜底）。"""
        missing = [uid for uid in user_ids if not (self.avatar_dir / f"{uid}.jpg").exists()]
        if not missing:
            return
        async with httpx.AsyncClient(timeout=5.0) as client:
            for uid in missing:
                try:
                    url = f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=100"
                    resp = await client.get(url)
                    if resp.status_code == 200 and len(resp.content) > 200:
                        (self.avatar_dir / f"{uid}.jpg").write_bytes(resp.content)
                except Exception:
                    pass

    def _load_avatar(self, user_id: int) -> Optional[Image.Image]:
        p = self.avatar_dir / f"{user_id}.jpg"
        if p.exists():
            try:
                return Image.open(p).convert("RGBA")
            except Exception:
                return None
        return None

    def _draw_centered_text(
        self,
        draw: ImageDraw.ImageDraw,
        cx: float,
        cy: float,
        text: str,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        fill: tuple[int, int, int, int],
    ) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]), text, fill=fill, font=font)

    def render_table(self, table: PokerTable, banner_text: str = "") -> bytes:
        """渲染完整 1280x800 牌桌图，返回 PNG 二进制。"""
        canvas = self.base_bg.copy()
        draw = ImageDraw.Draw(canvas)
        cx, cy = TABLE_W // 2, TABLE_H // 2

        # 1. 顶部 WSOP 信息横幅
        level, sb, bb, ante = table.current_blind_info()
        ante_str = f" / Ante {ante}" if ante else ""
        if table.phase == GamePhase.LOBBY:
            header = f"WSOP Texas Hold'em  ·  Waiting ({len(table.players)}/{table.MAX_PLAYERS})  ·  Start: {table.starting_chips:,}"
        else:
            header = f"WSOP Level {level}  ·  Blinds {sb}/{bb}{ante_str}  ·  Hand #{table.hand_number}  ·  {table.phase.value.upper()}"

        draw.rounded_rectangle([cx - 330, 12, cx + 330, 48], radius=16, fill=(14, 18, 26, 205), outline=(214, 178, 96, 140), width=1)
        self._draw_centered_text(draw, cx, 30, header, self.fonts.get(18, bold=True), (242, 224, 176, 255))

        # 2. 中央总底池显示
        if table.phase != GamePhase.LOBBY:
            pot_text = f"POT: {table.total_pot:,}"
            draw.rounded_rectangle([cx - 125, cy - 114, cx + 125, cy - 72], radius=20, fill=(10, 26, 18, 215), outline=(232, 196, 102, 210), width=2)
            self._draw_centered_text(draw, cx, cy - 93, pot_text, self.fonts.get(23, bold=True), (255, 224, 120, 255))

        # 3. 中央 5 张公共牌
        card_w, card_h, gap = 82, 116, 14
        total_cw = 5 * card_w + 4 * gap
        start_x = cx - total_cw // 2
        top_y = cy - card_h // 2 + 6
        for i, card in enumerate(table.community[:5]):
            x0 = start_x + i * (card_w + gap)
            c_img = self._get_card(card, card_w, card_h)
            canvas.alpha_composite(c_img, (x0, top_y))

        # 4. 牌桌中下部提示条（例如跑马中 / 获胜播报）
        if banner_text:
            draw.rounded_rectangle([cx - 280, cy + 80, cx + 280, cy + 116], radius=14, fill=(16, 22, 30, 210), outline=(255, 206, 94, 180), width=1)
            self._draw_centered_text(draw, cx, cy + 98, banner_text[:44], self.fonts.get(18, bold=True), (255, 236, 175, 255))

        # 5. 绘制每位玩家座位
        n = len(table.players)
        if n > 0:
            subset = SEAT_SUBSETS.get(min(n, 9), SEAT_SUBSETS[9])
            for idx, player in enumerate(table.players[:9]):
                slot = subset[idx]
                seat_pos = TOP_CENTER_SEAT if slot == -1 else SEAT_LAYOUT_9[slot]
                self._draw_player_seat(canvas, draw, table, idx, seat_pos)

        buf = BytesIO()
        canvas.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    def _draw_player_seat(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        table: PokerTable,
        idx: int,
        seat_pos: tuple[int, int, int, int],
    ) -> None:
        sx, sy, bx, by = seat_pos
        player = table.players[idx]
        is_turn = (idx == table.turn_idx and table.phase in (GamePhase.PREFLOP, GamePhase.FLOP, GamePhase.TURN, GamePhase.RIVER))
        is_dim = player.folded or player.eliminated

        # 玩家信息底卡
        card_w, card_h = 204, 84
        x0, y0 = sx - card_w // 2, sy - card_h // 2
        if is_turn:
            # 当前行动者金色高亮发光外框
            glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            ImageDraw.Draw(glow).rounded_rectangle([x0 - 5, y0 - 5, x0 + card_w + 5, y0 + card_h + 5], radius=18, fill=(255, 206, 70, 150))
            glow = glow.filter(ImageFilter.GaussianBlur(8))
            canvas.alpha_composite(glow)
            fill_bg = (34, 42, 58, 240)
            outline_col = (255, 214, 84, 255)
            outline_w = 3
        elif is_dim:
            fill_bg = (22, 24, 30, 195)
            outline_col = (72, 76, 86, 170)
            outline_w = 2
        else:
            fill_bg = (24, 32, 44, 232)
            outline_col = (118, 138, 162, 210)
            outline_w = 2

        draw.rounded_rectangle([x0, y0, x0 + card_w, y0 + card_h], radius=15, fill=fill_bg, outline=outline_col, width=outline_w)

        # 圆形头像（左侧）
        av_size = 58
        raw_av = self._load_avatar(player.user_id)
        av_img = _make_circular_avatar(raw_av, player.name, av_size, idx, self.fonts, dim=is_dim)
        av_x, av_y = x0 + 10, sy - av_size // 2
        canvas.alpha_composite(av_img, (av_x, av_y))
        ring_col = (255, 214, 84, 255) if is_turn else (170, 182, 198, 200)
        draw.ellipse([av_x, av_y, av_x + av_size, av_y + av_size], outline=ring_col, width=2)

        # 昵称 & 筹码 & 动作标签（右侧）
        text_x = av_x + av_size + 10
        short_name = player.name[:8] + ("…" if len(player.name) > 8 else "")
        name_col = (155, 160, 170, 255) if is_dim else (246, 248, 252, 255)
        draw.text((text_x, y0 + 8), short_name, fill=name_col, font=self.fonts.get(17, bold=True))

        chips_col = (140, 145, 155, 255) if is_dim else (255, 214, 96, 255)
        draw.text((text_x, y0 + 32), f"$ {player.chips:,}", fill=chips_col, font=self.fonts.get(16, bold=True))

        if player.last_action:
            act_col = (255, 120, 110, 255) if "ALL-IN" in player.last_action else (
                (140, 145, 155, 255) if player.last_action in ("FOLD", "OUT") else (120, 232, 172, 255)
            )
            draw.text((text_x, y0 + 55), player.last_action, fill=act_col, font=self.fonts.get(14, bold=True))

        # 玩家两张手牌（显示在头像卡片上方/靠桌心侧）
        if player.hole_cards and not player.eliminated:
            mini_w, mini_h = 44, 62
            show_face = table.reveal_all_holes and not player.folded
            # 座位在下半桌则牌放上方，在上半桌放下方，避免出画布边界
            cards_y = (y0 - mini_h + 10) if sy > TABLE_H // 2 else (y0 + card_h - 10)
            cards_x = sx + 8
            for ci, c in enumerate(player.hole_cards[:2]):
                c_img = self._get_card(c if show_face else None, mini_w, mini_h)
                if player.folded:
                    c_img = Image.blend(c_img, Image.new("RGBA", c_img.size, (15, 15, 20, 255)), 0.55)
                canvas.alpha_composite(c_img, (cards_x + ci * 36, cards_y))

        # 庄家 BTN / SB / BB 筹码徽章
        badges: list[tuple[str, tuple[int, int, int, int], tuple[int, int, int, int]]] = []
        if idx == table.dealer_idx:
            badges.append(("D", (248, 248, 250, 255), (25, 28, 36, 255)))
        if idx == table.sb_idx:
            badges.append(("SB", (56, 142, 230, 255), (255, 255, 255, 255)))
        if idx == table.bb_idx:
            badges.append(("BB", (226, 132, 34, 255), (255, 255, 255, 255)))

        for bi, (label, bg_c, fg_c) in enumerate(badges):
            rx = x0 + 6 + bi * 32
            ry = y0 - 15
            draw.ellipse([rx, ry, rx + 28, ry + 28], fill=bg_c, outline=(255, 255, 255, 210), width=2)
            self._draw_centered_text(draw, rx + 14, ry + 14, label, self.fonts.get(12, bold=True), fg_c)

        # 跑马实时胜率角标（如 78.4%）
        if player.user_id in table.equities and not player.folded:
            eq = table.equities[player.user_id]
            eq_text = f"{eq:.1f}%"
            ex0, ey0 = x0 + card_w - 68, y0 - 16
            draw.rounded_rectangle([ex0, ey0, ex0 + 70, ey0 + 24], radius=10, fill=(214, 52, 62, 240), outline=(255, 224, 130, 255), width=2)
            self._draw_centered_text(draw, ex0 + 35, ey0 + 12, eq_text, self.fonts.get(13, bold=True), (255, 255, 255, 255))

        # 本街桌面下注筹码胶囊（位于玩家与桌心之间）
        if player.bet > 0:
            bet_text = f"{player.bet:,}"
            bw = max(62, 24 + len(bet_text) * 10)
            draw.rounded_rectangle([bx - bw // 2, by - 14, bx + bw // 2, by + 14], radius=14, fill=(14, 24, 20, 215), outline=(240, 198, 92, 230), width=2)
            # 红色筹码小圆点
            draw.ellipse([bx - bw // 2 + 6, by - 7, bx - bw // 2 + 20, by + 7], fill=(224, 62, 62, 255), outline=(255, 255, 255, 220), width=2)
            self._draw_centered_text(draw, bx + 8, by, bet_text, self.fonts.get(14, bold=True), (255, 232, 150, 255))

    def render_hole_cards(self, player_name: str, hole_cards: list[Card], hand_number: int, blinds_str: str) -> bytes:
        """渲染私聊发给玩家的精美两张底牌图（420x250）。"""
        w, h = 420, 250
        im = Image.new("RGBA", (w, h), (16, 68, 46, 255))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([8, 8, w - 9, h - 9], radius=18, fill=(18, 86, 56, 255), outline=(218, 182, 98, 200), width=3)

        title = f"Hand #{hand_number}  ·  {blinds_str}"
        self._draw_centered_text(d, w // 2, 32, title, self.fonts.get(17, bold=True), (245, 226, 168, 255))

        cw, ch = 112, 158
        c1 = self._get_card(hole_cards[0], cw, ch)
        c2 = self._get_card(hole_cards[1], cw, ch)
        im.alpha_composite(c1, (w // 2 - cw - 12, 56))
        im.alpha_composite(c2, (w // 2 + 12, 56))

        suit_cn = ("黑桃", "红桃", "梅花", "方块")
        c1_txt = f"{suit_cn[hole_cards[0].suit]}{hole_cards[0].rank_str}"
        c2_txt = f"{suit_cn[hole_cards[1].suit]}{hole_cards[1].rank_str}"
        footer = f"{player_name[:12]}  |  {c1_txt} · {c2_txt}"
        self._draw_centered_text(d, w // 2, h - 22, footer, self.fonts.get(15, bold=True), (235, 245, 240, 255))

        buf = BytesIO()
        im.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()
