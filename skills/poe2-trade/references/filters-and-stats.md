# PoE2 Trade CLI Reference (PoE2 1.0.0)

Full reference for [poe2_trade.py](../scripts/poe2_trade.py).

## CLI Subcommands

- `python3 poe2_trade.py [search] [--json '...'] [--file path] [--pretty]`
  Runs trade search (reads stdin JSON when `--json`/`--file` omitted). Live results include per-item `ageHours` and aggregate `priceSummary` (`min/p25/median/p75`, `freshCount24h`, `staleCount72h`).
- `python3 poe2_trade.py lookup [--stat '...'] [--item '...'] [--domain explicit] [--lang auto|en|tw|both] [--limit 15] [--refresh] [--pretty]`
  Searches cached official GGG trade2 stats & items catalogs (EN + TW joined by exact stat ID, 72h disk cache, 0 trade search quota).
- `python3 poe2_trade.py parse [--text '...' | --file path | stdin] [--base-type '...'] [--category '...'] [--league '...'] [--pretty]`
  Parses PoE2 `Ctrl+C` clipboard text (EN or TW, including Alt-inspect `(min-max)` ranges) into official stat IDs and ready-to-run 3-tier price-check queries.
- `python3 poe2_trade.py balance [--json '...'] [--file path] [--pretty]`
  Runs pure-local resistance, rune, catalyst, life, and attribute balancer (0 requests).
- `python3 poe2_trade.py status [--refresh-rates] [--pretty]`
  Shows active GGG rate-limit windows, cooldown timers, cached query count, cached static catalogs, and poe.ninja rates.
- `python3 poe2_trade.py --mcp`
  Optional stdio JSON-RPC 2.0 MCP server exposing `poe2_trade_search`, `poe2_balance_calc`, `poe2_trade_status`, `poe2_trade_lookup`, and `poe2_parse_item`.

## Cache & Rate-Limit State Location

Resolved in priority order:
1. `POE2_TRADE_CACHE_DIR` environment variable
2. Windows: `%LOCALAPPDATA%\poe2-trade\cache` (fallback `~/.cache/poe2-trade`)
3. Linux / macOS: `$XDG_CACHE_HOME/poe2-trade` or `~/.cache/poe2-trade`

Sharing one user-level cache directory ensures separate character repos and git worktrees share the exact same GGG rate-limit lock file (`trade-rate-limit.json`).

## Search Payload Fields

Top-level keys:
- `league` (string, default `"Conquerors of Wraeclast"`)
- `mode`: `"links"` (default, 0 requests, 1–10 searches) or `"live"` (1–3 searches, rate-limited + cached)
- `fetchLimit`: `1..10` (default `8`, strictly 1 `fetch` request per search)
- `cacheTtlSeconds`: `60..3600` (default `600`)
- `includeRates`: bool (default `true`, fetches/caches poe.ninja currency rates for 30 min)
- `searches`: array of search objects

Per-search fields:
- `label`, `baseType`, `uniqueName`
- `category`: alias or official ID
- `rarity`: `normal | magic | rare | unique | nonunique | uniquefoil`
- `status`: `available | securable | onlineleague | online | any` (default `available`)
- `ilvl`, `quality`: `{"min"?, "max"?}` (mapped to `type_filters`)
- `requirements`: `{"level"|"lvl", "str"|"strength", "dex"|"dexterity", "int"|"intelligence"}` each `{"min"?, "max"?}` (mapped to `req_filters`)
- `equipment`: `{"armour"|"ar", "evasion"|"ev", "es"|"energy_shield", "ward", "block", "spirit", "damage", "aps", "crit", "dps", "pdps", "edps", "rune_sockets", "total_augment_sockets"}` each `{"min"?, "max"?}` (mapped to `equipment_filters`)
- Misc booleans (`misc_filters`): `corrupted`, `mirrored`, `fractured_item`, `desecrated`, `crafted`, `sanctified`, `identified`
- `price`: `{"min"?, "max"?, "currency"?}` (e.g. `chaos`, `divine`, `exalted`)
- `indexed`: `1hour | 3hours | 12hours | 1day | 3days | 1week | 2weeks | 1month | 2months`
- `collapse`: bool
- `sort`: e.g. `{"price": "asc"}` (live mode)
- `stats`: array of `{"stat", "min"?, "max"?, "weight"?, "includeVariants"?}`
  - When `includeVariants: true` on an `explicit.stat_*` filter (or alias), expands into a `count(min=1)` group over `explicit` + `fractured` + `desecrated`.
- `statGroups`: array of official groups (`type`: `and | count | weight | not | if`, `min?`, `max?`, `filters`) or presets:
  - `{"preset": "any_attack_flat"}` — at least 1 of Phys/Cold/Fire/Lightning attack flat across explicit/fractured/desecrated
  - `{"preset": "phys_or_cold_attack_flat"}` — at least 1 of Phys/Cold attack flat across explicit/fractured/desecrated
  - **Note on `weight` groups (anonymous-only compliance)**: this tool never uses `POESESSID` cookies. Unauthenticated GGG trade2 live API rejects `weight` groups (`Query is too complex`), so use `weight` with **`mode: "links"` (0 requests)** and open the generated URL in your own logged-in browser (filter items in a `weight` group default to `weight: 1` if omitted). For `mode: "live"`, use 2–3 tiered `and` searches instead.

## Built-In Aliases

### Categories
| Alias | Official ID |
|---|---|
| `ring` / `belt` / `amulet` / `accessory` | `accessory.ring` / `accessory.belt` / `accessory.amulet` / `accessory` |
| `boots` / `gloves` / `helmet` / `body_armour` (`chest`) / `shield` / `armour` | `armour.boots` / `armour.gloves` / `armour.helmet` / `armour.chest` / `armour.shield` / `armour` |
| `two_hand_sword` / `one_hand_sword` / `two_hand_melee` / `one_hand_melee` / `weapon` | `weapon.twosword` / `weapon.onesword` / `weapon.twomelee` / `weapon.onemelee` / `weapon` |
| `jewel` / `charm` | `jewel` / `flask.charm` |

### Stats
| Alias | Official Stat ID |
|---|---|
| `life` | `pseudo.pseudo_total_life` |
| `fire_resistance` / `cold_resistance` / `lightning_resistance` / `chaos_resistance` | `pseudo.pseudo_total_*_resistance` |
| `elemental_resistance` / `total_resistance` / `all_elemental_resistances` | `pseudo.pseudo_total_elemental_resistance` / `pseudo.pseudo_total_resistance` / `pseudo.pseudo_total_all_elemental_resistances` |
| `strength` / `dexterity` / `intelligence` / `all_attributes` | `pseudo.pseudo_total_*` |
| `movement_speed` | `pseudo.pseudo_increased_movement_speed` |
| `charm_slots` | `implicit.stat_1416292992` |
| `melee_skills` | `explicit.stat_9187492` |
| `armour_applies_to_elemental` | `explicit.stat_3362812763` |
| `attack_speed` | `explicit.stat_681332047` |
| `attack_phys` / `attack_cold` / `attack_fire` / `attack_lightning` | `explicit.stat_3032590688` / `explicit.stat_4067062424` / `explicit.stat_1573130764` / `explicit.stat_1754445556` |

## Balance Calculator Payload

- `current`: `{"fire", "cold", "lightning", "chaos", "life"?, "str"?, "dex"?, "int"?}`
- `target`: optional resistance targets (default 75 each)
- `remove`: array of unequipped item stat objects
- `add`: array of candidate item stat objects (supports `"chaosCatalyst20": true` to apply `floor(chaos * 1.2)`)
- `runeSlots`: integer (default `0`), `runeValue`: number (default `18`), `fixedRunes`: optional `{"fire"?, "cold"?, "lightning"?}`
