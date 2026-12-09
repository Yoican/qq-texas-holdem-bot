# 🃏 qq-texas-holdem-bot — QQ 群可视化 WSOP 德州扑克机器人

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Protocol-OneBot%20v11-00B0F0?style=flat-square&logo=qq&logoColor=white" alt="OneBot v11">
  <img src="https://img.shields.io/badge/Rules-WSOP%20Turbo%20Freezeout-D4AF37?style=flat-square" alt="WSOP">
  <img src="https://img.shields.io/badge/Renderer-Pillow%20HD%20(~50ms)-2ECC71?style=flat-square" alt="Pillow">
  <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License">
</p>

一个**零重型框架依赖、纯 Python 毫秒级可视化牌桌渲染**的 QQ 群德州扑克（Texas Hold'em）机器人。  
完整还原 **WSOP 锦标赛规则**，支持 2~9 人同桌、私聊发送高清底牌图、多边池 All-in 拆池结算、跑马逐街实时胜率直播、超短英文指令、休整期新人中途上桌、随时终局定冠与 SQLite 历史战绩排行榜！

> 🔗 姊妹项目：如果你也喜欢 QQ 群文字小游戏，欢迎看看我的另一款中文语义猜词机器人 👉 **[qq-semantle-bot](https://github.com/Yoican/qq-semantle-bot)**（两者可共用同一个 OneBot v11 `3001` 端口同时运行，互不干扰）。

---

## 🖼️ 牌桌与私聊底牌预览

<p align="center">
  <img src="docs/sample_table.png" width="760" alt="WSOP Texas Hold'em Table Preview">
</p>
<p align="center">
  <img src="docs/sample_hole_cards.png" width="340" alt="Private Hole Cards Preview">
</p>

---

## ✨ 核心特性

- **🎨 静态牌桌底图 + 毫秒级动态合成（零生图费用）**：
  - 底图 `assets/table_bg.png` 只需准备一次（已内置豪华赌场俯视底图，也支持随意替换为任意 1280×800 图片）。
  - 每轮行动由 Pillow 在 **~50ms** 内动态合成：玩家圆形 QQ 头像（自动拉取+本地缓存）、昵称、筹码、`D / SB / BB` 筹码徽章、当前行动者金色发光边框、下注额胶囊、矢量自绘高清扑克牌面与总底池。
- **🔒 私聊发底牌（文字 + 高清手牌图）**：
  - 开局自动私信每位玩家发送两张底牌，支持自动同意好友申请，中途忘了底牌随时发 `！看牌` 补发。
- **🔐 正规扑克级真随机洗牌（CSPRNG）**：
  - 使用操作系统密码学安全随机源 `secrets.SystemRandom`（Linux `/dev/urandom`）执行 Fisher-Yates 洗牌 + 随机切牌。
- **🏆 严谨 WSOP Turbo 冻结赛制**：
  - 完整 7 选 5 牌型判定（皇家同花顺 → 高牌，含 `A-2-3-4-5` Wheel 顺子）。
  - 标准 2 人单挑（Heads-Up，BTN=SB 翻前先动、翻后后动）与 3~9 人桌规则。
  - 严格最小加注（Min-Raise）与不完整短筹码全下不重开加注权。
  - 多人 All-in 主池 + 多重边池拆池与 Odd Chip 余数分配。
  - 专为 QQ 群优化的 Turbo 升盲阶梯（初始 `10,000`，起始 `100/200`，每 3 手升盲，第 3 级起加 Ante）。
  - 冻结赛防作弊：支持休整期新人中途 `！加入`，但已淘汰或中途 `！退出` 的玩家本场不可复活/刷筹码。
  - 支持清台自动夺冠，也支持休整期随时发 `！结算` 按当前筹码第一名加冕冠军。
- **🐎 All-in 跑马实时胜率直播**：
  - 触发 All-in 摊牌时立刻亮出底牌，逐街发 Flop / Turn / River 并计算实时胜率百分比。
- **⚡ 超短英文行动指令 + 60 秒防卡桌**：
  - 轮到自己直接发 `c`（自动判断过牌/跟注）、`r 600` / `r pot`、`ai`、`f`，不干扰群里正常聊天；60 秒未操作自动过牌或弃牌。
- **📊 SQLite 群历史战绩榜**：
  - 按群持久化记录冠军次数、参赛场次、手牌胜率、累计净盈亏、最大底池与跑马胜场。

---

## 📖 指令速查

### 开桌与管理（支持 `！` / `!` / `/`）
| 指令 | 说明 |
| :--- | :--- |
| `！德扑 [筹码]` / `!poker` | 开设新桌报名（默认 10,000 筹码） |
| `！加入` / `!join` | 开局前或两手休整期新人上桌（2~9 人） |
| `！退出` / `!leave` | 开局前或休整期离座（开打后离座本场不可重进） |
| `！开始` / `！下一手` | 正式开局 / 休整后手动发下一手 |
| `！结算` / `！结束德扑` | 终局结算，按当前筹码第一名夺冠并记入战绩 |
| `！强制散桌` | 无冠军直接强制解散当前牌桌 |
| `！看牌` / `!cards` | 私聊重新补发本手底牌 |
| `！桌况` / `!table` | 重发当前高清牌桌图 |
| `！战绩` / `!stats` | 查看本群历史战绩排行榜 |
| `！德扑帮助` / `!pokerhelp` | 查看完整指令说明 |

### 轮到你行动时（直接发简写，大小写不敏感）
| 指令 | 完整/其他写法 | 说明 |
| :--- | :--- | :--- |
| `c` | `check` / `call` | 智能过牌/跟注（无人加注自动过牌，有人加注自动跟注） |
| `r 600` | `r600` / `raise 600` / `bet 600` / `r pot` | 加注/下注到指定金额（支持 `pot` 满池） |
| `ai` | `allin` / `all-in` | 全下（触发跑马亮牌 + 实时胜率直播） |
| `f` | `fold` | 弃牌 |

<details>
<summary>📌 点击展开群内一图流游玩指南海报（可直接保存到群公告）</summary>
<p align="center">
  <img src="docs/poker_rules_card.png" width="540" alt="QQ Group Rules Poster">
</p>
</details>

---

## 🚀 3 分钟快速部署

### 1. 克隆项目并安装依赖（Python 3.10+）

```bash
git clone https://github.com/Yoican/qq-texas-holdem-bot.git
cd qq-texas-holdem-bot
pip install -r requirements.txt
```

> Linux 服务器部署建议安装中文字体以正常渲染中文昵称：`sudo apt install -y fonts-wqy-zenhei`

### 2. 配置 `.env`

```bash
cp .env.example .env
```

按需修改 `ONEBOT_WS_URL`（默认 `ws://127.0.0.1:3001`）、`ALLOWED_GROUPS`、初始筹码与升盲手数。

### 3. 连接 OneBot v11 协议端并启动

兼容 **LuckyLilliaBot / Lagrange / NapCat** 等任意支持 OneBot v11 正向 WebSocket 的协议端：

```bash
python bot.py
```

> 💡 建议让参与打牌的群友先添加机器人小号为好友（`.env` 默认 `AUTO_ACCEPT_FRIEND=true` 会自动通过），避免 QQ 群临时会话私聊发底牌被拦截。

---

## 🧪 运行自动化测试

```bash
python test_engine.py
```

覆盖 7 选 5 全牌型比大小、2 人单挑盲注顺序、WSOP 最小加注、3 人多重边池拆池与总筹码守恒、蒙特卡洛胜率与 Pillow 牌桌渲染。

---

## 📁 项目结构

```text
qq-texas-holdem-bot/
├── bot.py             # OneBot v11 WebSocket 客户端、私聊发牌、行动倒计时与跑马直播
├── engine.py          # WSOP 德州扑克状态机（CSPRNG 洗牌、多边池、冻结赛、升盲）
├── evaluator.py       # 7 选 5 牌型评估器 + 蒙特卡洛实时胜率计算
├── renderer.py        # Pillow 毫秒级牌桌与私聊底牌图动态合成器
├── stats.py           # SQLite 群历史战绩榜
├── config.py          # .env 配置加载
├── assets/            # 静态牌桌底图（可自由替换）
├── docs/              # 牌桌预览图与群内规则海报
├── test_engine.py     # 核心引擎与渲染自动化测试
└── requirements.txt   # 轻量依赖（仅 4 个包）
```

---

## 📄 License

本项目基于 [MIT License](LICENSE) 开源，欢迎 Star、提 Issue 或 PR！
