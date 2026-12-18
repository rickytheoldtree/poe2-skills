---
name: poe2-trade
description: >-
  Path of Exile 2 (PoE2 1.0.0) equipment search, valuation, gear resistance/life/attribute
  balancing, and rate-limited official trade verification. Use when the user asks to price
  check an item, plan gear upgrades, balance resistances/attributes/runes/catalysts,
  generate prefilled PoE2 official trade links, or check live trade availability.
---

# PoE2 Trade & Gear Balancing Skill

Use the bundled cross-platform Python CLI [poe2_trade.py](./scripts/poe2_trade.py) (stdlib only, works on Linux/macOS/Windows) for PoE2 1.0.0 gear balancing and trade queries.

## Core Rules (Rate-Limit & Anti-Ban Safety)

1. **Calculate locally first (`balance`, 0 requests)**: Always run `balance` before searching to determine exact resistance deficits, optimal rune allocation, life/attribute deltas, and 20% catalyst thresholds.
2. **Default to offline link generation (`mode: "links"`, 0 requests)**: Generate prefilled official PoE2 trade URLs unless live listing prices or stock actually need verification.
3. **Keep `mode: "live"` small and cached**:
   - Hard cap: **max 3 searches per call**, max 10 fetched listings per search (1 `fetch` request per search).
   - Shared cross-repo rate-limit state and disk cache live in `~/.cache/poe2-trade/` (Windows: `%LOCALAPPDATA%\poe2-trade\cache`, override via `POE2_TRADE_CACHE_DIR`).
   - **Never** bypass cooldowns or retry aggressively on `429`/`403`. When rate-limited or inaccessible, the script automatically returns prefilled official URLs with `listingsChecked: false`; present those links and mark stock/prices as unverified.
4. **Broad-query + local filter**: Prefer 1 slightly broader live search (up to 10 items) and filter combinations locally rather than issuing many narrow searches.
5. **Cross-currency ranking**: When listings span Divine / Chaos / Exalted, use the `currencyRates` / `chaosEquivalent` returned from cached poe.ninja league rates and cite the rate & timestamp.

## Common Commands

Resolve the script path relative to this `SKILL.md` (`<skill-dir>/scripts/poe2_trade.py`).

### 1. Local Gear Balancing (0 HTTP requests)
```bash
python3 <skill-dir>/scripts/poe2_trade.py balance --pretty --json '{
  "current": {"fire": 86, "cold": 17, "lightning": 24, "chaos": 29, "life": 2745, "dex": 169},
  "remove": [{"name": "Old Ring", "fire": 33, "life": 122}, {"name": "Old Belt", "fire": 34, "lightning": 26}],
  "add": [{"name": "New Belt", "fire": 58, "lightning": 46, "chaos": 19}],
  "runeSlots": 2,
  "runeValue": 18
}'
```

### 2. Offline Prefilled Trade Links (default `mode: "links"`, 0 HTTP requests)
```bash
python3 <skill-dir>/scripts/poe2_trade.py --pretty --json '{
  "league": "Conquerors of Wraeclast",
  "searches": [{
    "label": "Attack ring with catalystable chaos res",
    "category": "ring",
    "rarity": "rare",
    "corrupted": false,
    "stats": [
      {"stat": "cold_resistance", "min": 40},
      {"stat": "lightning_resistance", "min": 13},
      {"stat": "chaos_resistance", "min": 23},
      {"stat": "life", "min": 70}
    ],
    "statGroups": [{"preset": "phys_or_cold_attack_flat"}]
  }]
}'
```

### 3. Controlled Live Listing Check (`mode: "live"`, max 3 searches)
Add `"mode": "live", "fetchLimit": 8` to the same JSON payload. Identical queries hit the 10-minute local cache (0 extra GGG requests).

### 4. Inspect Rate-Limit Budget & Cached Rates (0 GGG requests)
```bash
python3 <skill-dir>/scripts/poe2_trade.py status --pretty
```

## Detailed Filter Schema & Stat Aliases

Read [filters-and-stats.md](./references/filters-and-stats.md) when you need the full list of category aliases, stat aliases, `statGroups` (`count`/`weight`/`not`/`if`/presets), `includeVariants` (`explicit` + `fractured` + `desecrated`), `ilvl`, `requirements`, `equipment`, or optional `--mcp` server flags.
