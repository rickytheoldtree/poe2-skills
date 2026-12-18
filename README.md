# poe2-skills

独立管理的 **Path of Exile 2 (1.0.0)** Agent Skills 仓库，与个人角色档案仓解耦，便于跨赛季、跨角色、跨机器复用和持续扩展（交易、配平、后续的 PoB / 做装 / 经济分析等）。

## 目录结构

```text
poe2-skills/
├── install.py                              # 一键软链/复制到各 Agent 全局 skills 目录
├── skills/
│   └── poe2-trade/
│       ├── SKILL.md                        # 技能说明与防限流规则
│       ├── references/
│       │   └── filters-and-stats.md        # 完整筛选字段与词缀别名表
│       └── scripts/
│           └── poe2_trade.py               # 跨平台纯标准库工具（CLI + 可选 --mcp）
└── tests/
    └── test_poe2_trade.py                  # 离线单元测试
```

## 快速启用（Linux / macOS / Windows 通用）

### 方式一：安装为全局 Skill（推荐，无需部署 MCP）

```bash
python3 install.py --force
```

默认将 `skills/*` 软链到：
- Antigravity：`~/.gemini/config/skills/`
- 通用 Agent Skills：`~/.agents/skills/`

如需同步到 Claude Code 或自定义目录：

```bash
python3 install.py --target claude --force
python3 install.py --dest /path/to/your/skills --force
```

Windows 下若未开启开发者模式导致无法建软链，`install.py` 会自动回退为复制（或直接加 `--copy`）。

### 方式二：直接调用 CLI（零配置）

```bash
# 查官方词缀 ID / 英文底材名（支持中英文，72 小时本地缓存，0 搜索配额）
python3 skills/poe2-trade/scripts/poe2_trade.py lookup --stat "幽影" --item "prospero" --pretty

# 解析游戏 Ctrl+C 复制的物品文本，直接生成 3 档估价查询
python3 skills/poe2-trade/scripts/poe2_trade.py parse --pretty --file item.txt

# 本地抗性/血量/符文配平（0 请求）
python3 skills/poe2-trade/scripts/poe2_trade.py balance --pretty --json '{...}'

# 生成官方预填交易链接（默认 links 模式，0 请求；live 模式附带 ageHours 与 priceSummary）
python3 skills/poe2-trade/scripts/poe2_trade.py --pretty --json '{"searches":[...]}'

# 查看本地限流配额、静态字典缓存与汇率（0 GGG 请求）
python3 skills/poe2-trade/scripts/poe2_trade.py status --pretty
```

### 方式三：可选 MCP 模式（仅无终端客户端需要）

```bash
python3 /abs/path/to/poe2-skills/skills/poe2-trade/scripts/poe2_trade.py --mcp
```

## 缓存与限流共享

实时查询缓存与 GGG 限流锁默认保存在用户级目录（跨多个角色仓和 Git 工作树共享同一份配额，防止互相踩 429）：
- Linux / macOS：`$XDG_CACHE_HOME/poe2-trade`（默认 `~/.cache/poe2-trade`）
- Windows：`%LOCALAPPDATA%\poe2-trade\cache`
- 可通过环境变量 `POE2_TRADE_CACHE_DIR` 覆盖。

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```
