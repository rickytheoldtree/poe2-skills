---
name: poe2-trade
description: >-
  Path of Exile 2 (PoE2 1.0.0) equipment search, valuation, gear resistance/life/attribute
  balancing, and rate-limited official trade verification. Use when the user asks to price
  check an item, plan gear upgrades, balance resistances/attributes/runes/catalysts,
  generate prefilled PoE2 official trade links, or check live trade availability.
---

# PoE2 Trade & Gear Balancing Skill

Use the bundled cross-platform Python CLI [poe2_trade.py](./scripts/poe2_trade.py) (stdlib only, Linux/macOS/Windows) for PoE2 1.0.0 valuation, gear balancing, and trade queries.

## Core Rules (Rate-Limit & Anti-Ban Safety)

1. **Calculate locally first (`balance`, 0 requests)**: Always run `balance` before gear-upgrade searches to compute exact resistance deficits, optimal rune splits, life/attribute deltas, and 20% catalyst thresholds.
2. **Resolve unknown mods/bases locally (`lookup` / `parse`, 0 search quota)**: Never guess official stat IDs or English base names. Use `lookup` (72h cached EN + TW official catalogs) or `parse` (parses `Ctrl+C` item text into stat IDs + 3-tier queries).
3. **Default to offline link generation (`mode: "links"`, 0 requests)**: Only switch to `mode: "live"` when actual prices or stock need verification.
4. **Strictly anonymous & rate-limit safe (NO `POESESSID` / login cookies)**:
   - Never ask the user for `POESESSID` or browser session cookies. All live requests stay anonymous.
   - Hard cap in `mode: "live"`: **max 3 searches per call**, max 10 fetched items per search (1 `fetch` call per search).
   - **How to handle `weight` (weighted sum) queries**: unauthenticated GGG trade2 live API rejects `weight` groups (`Query is too complex`). For PoB DPS weights, partial resistance/attribute sums (e.g. Cold+Lightning without Fire), or complementary damage totals, generate a **`mode: "links"` (0-request) prefilled official URL** containing the full `weight` group so the user can open it directly in their own logged-in browser. For `mode: "live"`, use **2–3 tiered `and` searches** instead.
   - Shared cross-repo rate-limit state & disk cache live in `~/.cache/poe2-trade/` (Windows: `%LOCALAPPDATA%\poe2-trade\cache`, override via `POE2_TRADE_CACHE_DIR`).
   - **Never** retry aggressively on `429`/`403`. On rate limit or block, the tool immediately degrades to prefilled official URLs with `listingsChecked: false`; share those links and mark stock/prices unverified.

## Valuation SOP (Fast & Accurate Price Checking)

1. **Identify exact item & stat IDs**:
   - If the user pastes `Ctrl+C` text (EN or TW): run `parse` to map mods to official stat IDs and generate a 3-tier query ladder automatically.
   - If evaluating a screenshot or unknown mod/base (EN or TW): run `lookup --stat "..." --item "..."` to get exact official IDs & English base names (0 search quota).
2. **Avoid over-filtering traps**:
   - Do **not** lock `ilvl` on already-corrupted items (like `Prospero's Coin` or corrupted jewels/uniques) unless `ilvl` affects sockets/implicit value.
   - Do **not** lock exact max rolls on a single search (produces false `0/0` results).
3. **Run a 3-tier `and` ladder in 1 live call** (Loose `-20%` / Mid `-10%` / Tight near-exact):
   - Use `priceSummary` (`min/p25/median/p75` in Chaos & Divine) and each listing's `ageHours` (`freshCount24h` vs `staleCount72h`) to separate active market prices from stale/overpriced outliers.
   - Always cite league, timestamp, exchange rate (`currencyRates`), and distinguish **listing range** from **sold price**.

## Common Commands

Resolve `<script>` as `<skill-dir>/scripts/poe2_trade.py`.

```bash
# 1. Lookup unknown stat IDs or item bases (EN or TW, 72h cached)
python3 <script> lookup --stat "幽影" --item "prospero" --pretty

# 2. Parse PoE2 Ctrl+C item text into stat IDs + 3-tier price-check queries
python3 <script> parse --base-type "Prospero's Coin" --pretty --file item.txt

# 3. Local gear balancing (0 HTTP requests)
python3 <script> balance --pretty --json '{
  "current": {"fire": 86, "cold": 17, "lightning": 24, "chaos": 29, "life": 2745},
  "remove": [{"fire": 33, "life": 122}, {"fire": 34, "lightning": 26}],
  "add": [{"fire": 58, "lightning": 46, "chaos": 19}],
  "runeSlots": 2, "runeValue": 18
}'

# 4. Trade search (default mode="links" [0 req]; add "mode":"live" for up to 3 searches)
python3 <script> --pretty --json '{
  "league": "Conquerors of Wraeclast",
  "searches": [{"label": "2-charm belt", "category": "belt", "rarity": "rare",
    "stats": [{"stat": "charm_slots", "min": 2}, {"stat": "elemental_resistance", "min": 90}]}]
}'

# 5. Check rate-limit budget, cached catalogs, and currency rates (0 GGG requests)
python3 <script> status --pretty
```

## Full Schema & Stat Aliases

Read [filters-and-stats.md](./references/filters-and-stats.md) for all built-in aliases, filter blocks (`ilvl`, `requirements`, `equipment`, `statGroups`, `includeVariants`), and optional `--mcp` flags.
