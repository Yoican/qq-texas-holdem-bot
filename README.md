# 🃏 qq-texas-holdem-bot — QQ 群可视化 WSOP 德州扑克机器人

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Protocol-OneBot%20v11-00B0F0?style=flat-square" alt="OneBot v11">
  <img src="https://img.shields.io/badge/Rules-WSOP%20SNG-D4AF37?style=flat-square" alt="WSOP">
  <img src="https://img.shields.io/badge/Renderer-Pillow%20HD-2ECC71?style=flat-square" alt="Pillow">
  <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License">
</p>

一个**零重型框架依赖、纯 Python 毫秒级可视化牌桌渲染**的 QQ 群德州扑克（Texas Hold'em）机器人。  
遵循 **WSOP 锦标赛标准规则**，支持 2~9 人同桌、私聊发送底牌图、多边池 All-in 拆池结算、跑马实时胜率直播、超时防卡桌以及 SQLite 历史战绩排行榜。

---

## 🖼️ 牌桌与私聊底牌预览

<p align="center">
  <img src="docs/sample_table.png" width="760" alt="WSOP Texas Hold'em Table Preview">
</p>
<p align="center">
  <img src="docs/sample_hole_cards.png" width="320" alt="Private Hole Cards Preview">
</p>

---

## ✨ 核心特性

- **🎨 静态牌桌底图 + 毫秒级动态合成（0 生图费用）**：预设高清赌场俯视底图 `assets/table_bg.png`（可自由替换），每轮行动由 Pillow 在 ~50ms 内动态拼接玩家圆形 QQ 头像、昵称、筹码、BTN/SB/BB 徽章、行动高亮光圈、下注额、公共牌与总底池。
- **🔒 私聊发底牌（文字 + 高清手牌图）**：开局自动私信每位玩家发送两张底牌，支持自动同意好友申请与 `！看牌` 随时补发。
- **🏆 严谨 WSOP 规则引擎**：
  - 完整 7 选 5 牌型判定（皇家同花顺 → 高牌）
  - 标准 2 人单挑（Heads-Up，BTN=SB 翻前先动、翻后后动）与 3~9 人桌规则
  - 严格最小加注（Min-Raise）与不完整短筹码全下不重开加注权
  - 多人 All-in 主池 + 多重边池拆池与 Odd Chip 余数分配
  - 自动升盲阶梯（Level 1 `50/100` → Level 12 `5000/10000 + Ante 1000`）
- **🐎 All-in 跑马实时胜率**：进入 All-in 摊牌时立刻亮出底牌，逐街发 Flop / Turn / River 并计算实时胜率百分比。
- **⏱️ 超时防卡桌**：默认 60 秒行动倒计时，剩 15 秒 `@` 提醒，超时自动 `check` 或 `fold`。
- **📊 SQLite 群历史战绩榜**：记录每位玩家的冠军次数、参赛场次、手牌胜率、累计净盈亏、最大底池和跑马胜场。
- **🔌 通用 OneBot v11 协议**：兼容 LuckyLilliaBot / Lagrange / NapCat，可与猜词机器人共用同一个 `3001` WebSocket 端口。

---

## 📖 指令一览

### 开桌与管理（支持 `！` / `!` / `/`）
| 指令 | 说明 |
| :--- | :--- |
| `！德扑` / `!poker` | 开桌报名（支持自定义筹码如 `！德扑 20000`） |
| `！加入` / `!join` | 报名入座（2~9 人） |
| `！退出` / `!leave` | 开局前离座 |
| `！开始` / `!start` | 正式发牌开局 |
| `！看牌` / `!cards` | 私聊重新补发本手底牌 |
| `！桌况` / `!table` | 重发当前高清牌桌图 |
| `！战绩` / `!stats` | 查看本群历史战绩排行榜 |
| `！下一手` / `!next` | 结算后立刻发下一手（默认 5 秒自动发） |
| `！结束德扑` / `!stoppoker` | 提前散桌 |
| `！德扑帮助` / `!pokerhelp` | 查看指令说明 |

### 轮到你行动时（直接发英文指令，大小写不敏感）
| 指令 | 简写 | 说明 |
| :--- | :--- | :--- |
| `check` | `c` | 过牌 |
| `call` | - | 跟注 |
| `raise 500` / `bet 500` | `r 500` / `b 500` / `raise pot` | 加注/下注到指定金额（支持 `pot` 满池） |
| `allin` / `all-in` | `ai` | 全下 |
| `fold` | `f` | 弃牌 |

---

## 🚀 快速部署

```bash
pip install -r requirements.txt
cp .env.example .env
python bot.py
```

> 建议让参与打牌的群友先添加机器人小号为好友（`.env` 默认 `AUTO_ACCEPT_FRIEND=true` 会自动同意），避免 QQ 群临时会话私聊被拦截。

---

## 📄 License

MIT License
