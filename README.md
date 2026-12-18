# poe2-skills

独立管理的 **Path of Exile 2 (1.0.0)** Agent Skills 与零依赖 CLI 工具仓，支持 **快速估价、抗性/血量/符文配平、中英官方词缀检索、预填官方交易链接生成**，以及**带防限流护栏的受控实时核验**。

## 核心特点

- **零第三方依赖**：仅需 Python 3.10+ 标准库，Linux / macOS / Windows 通用。
- **完全匿名、合规安全**：**绝不索取或保存 `POESESSID` / 登录 Cookie**，对游戏账号零风控风险。
- **内置 5 道防 429 / 防封护栏**：
  1. 默认离线生成官方预填链接（`mode: "links"`，**0 次网络请求**）；
  2. 仅显式开启 `mode: "live"` 才联网核验，单次硬上限最多 **3 条搜索**、每条最多取 10 件（1 次 `fetch`）；
  3. 跨进程共享用户级限流状态锁，实时解析 GGG `X-Rate-Limit-Ip` 响应头并留安全余量；
  4. 遇到 `429` / `403` **立即熔断不死等、不重试**，自动退回离线预填链接；
  5. 查询结果本地缓存 10 分钟、poe.ninja 汇率缓存 30 分钟、中英官方词缀/底材静态字典缓存 72 小时。
- **兼容 `weight` 加权总分搜装**：需按 PoB 权重/局部抗性总和/双增伤合计搜装时，用 `mode: "links"`（0 请求）一键生成带 `weight` 组的官方链接，直接在你已登录的浏览器中打开即可（无需把 Cookie 交给脚本）。

## 目录结构

```text
poe2-skills/
├── install.py                              # 一键软链/复制到各 Agent 全局 skills 目录
├── skills/
│   └── poe2-trade/
│       ├── SKILL.md                        # 技能说明、估价 SOP 与防限流规则
│       ├── references/
│       │   └── filters-and-stats.md        # 完整筛选字段与词缀别名表
│       └── scripts/
│           └── poe2_trade.py               # 跨平台纯标准库工具（CLI + 可选 --mcp）
└── tests/
    └── test_poe2_trade.py                  # 离线单元测试
```

## 快速上手（Linux / macOS / Windows）

### 1. 克隆并安装为全局 Agent Skill（推荐）

```bash
git clone https://github.com/rickytheoldtree/poe2-skills.git
cd poe2-skills

# Linux / macOS
python3 install.py --force

# Windows (PowerShell / CMD)
python install.py --force
```

默认将 `skills/*` 软链到：
- Antigravity：`~/.gemini/config/skills/`
- 通用 Agent Skills：`~/.agents/skills/`

如需同步到 Claude Code 或自定义目录：

```bash
python3 install.py --target claude --force
python3 install.py --dest /path/to/your/skills --force
```

Windows 下若未开启开发者模式无法创建软链，`install.py` 会自动回退为复制（也可直接传 `--copy`）。

### 2. 常用 CLI 命令示例

```bash
# ① 中英官方词缀 ID 与英文底材检索（72 小时本地缓存，0 搜索配额）
python3 skills/poe2-trade/scripts/poe2_trade.py lookup --stat "幽影" --item "prospero" --pretty

# ② 解析游戏 Ctrl+C 复制的物品文本（支持中/英文与 Alt 区间），生成 3 档估价查询
python3 skills/poe2-trade/scripts/poe2_trade.py parse --pretty --file item.txt

# ③ 本地抗性 / 血量 / 属性 / 符文 / 20% 混沌催化剂配平（0 网络请求）
python3 skills/poe2-trade/scripts/poe2_trade.py balance --pretty --json '{
  "current": {"fire": 86, "cold": 17, "lightning": 24, "chaos": 29, "life": 2745},
  "remove": [{"fire": 33, "life": 122}, {"fire": 34, "lightning": 26}],
  "add": [{"fire": 58, "lightning": 46, "chaos": 19}],
  "runeSlots": 2,
  "runeValue": 18
}'

# ④ 生成带 weight 加权总分的官方链接（0 请求，浏览器已登录态直接打开）
python3 skills/poe2-trade/scripts/poe2_trade.py --pretty --json '{
  "mode": "links",
  "searches": [{
    "label": "冰+雷抗合计>=75% 且 <=3D 戒指",
    "category": "ring",
    "rarity": "rare",
    "price": {"max": 3, "currency": "divine"},
    "statGroups": [{
      "type": "weight",
      "min": 75,
      "filters": [
        {"stat": "cold_resistance", "weight": 1},
        {"stat": "lightning_resistance", "weight": 1}
      ]
    }]
  }]
}'

# ⑤ 受控实时查价（mode: "live"，单次最多 3 条，返回每件 ageHours 与 priceSummary）
python3 skills/poe2-trade/scripts/poe2_trade.py --pretty --json '{
  "mode": "live",
  "fetchLimit": 8,
  "searches": [{
    "label": "高 roll Prospero Coin",
    "baseType": "Prospero'\''s Coin",
    "stats": [
      {"stat": "explicit.stat_1310194496", "min": 25},
      {"stat": "explicit.stat_218095694", "min": 55}
    ]
  }]
}'

# ⑥ 查看本地限流窗口余量、静态字典缓存与汇率（0 GGG 请求）
python3 skills/poe2-trade/scripts/poe2_trade.py status --pretty
```

### 3. 可选 MCP 模式（仅无终端客户端需要）

```bash
python3 /abs/path/to/poe2-skills/skills/poe2-trade/scripts/poe2_trade.py --mcp
```

## 缓存与限流共享目录

实时缓存、静态字典与 GGG 限流锁默认保存在用户级目录（跨多仓库与 Git 工作树共享配额）：
- Linux / macOS：`$XDG_CACHE_HOME/poe2-trade`（默认 `~/.cache/poe2-trade`）
- Windows：`%LOCALAPPDATA%\poe2-trade\cache`
- 可通过环境变量 `POE2_TRADE_CACHE_DIR` 覆盖。

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```
