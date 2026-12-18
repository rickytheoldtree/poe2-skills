#!/usr/bin/env python3
"""Cross-platform PoE2 1.0.0 trade link builder, rate-limited live checker, and balance calculator.

Supports both CLI usage (stdin JSON / subcommands) and JSON-RPC 2.0 MCP server (`--mcp`).
Default search mode is `links` (0 network requests). Live mode enforces strict rate-limit
header tracking, cross-process state locking, disk caching, and fail-fast circuit breaking.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl  # type: ignore[attr-defined]
except ImportError:
    fcntl = None  # Windows fallback


DEFAULT_LEAGUE = "Conquerors of Wraeclast"
USER_AGENT = "poe2-gear-helper/2.0 (local-mcp; strict-rate-limit)"

# Hard safety limits for live GGG trade API queries
MAX_LINKS_SEARCHES = 10
MAX_LIVE_SEARCHES = 3
MAX_LIVE_FETCH_LIMIT = 10
DEFAULT_LIVE_FETCH_LIMIT = 8
MIN_CACHE_TTL_SEC = 60
MAX_CACHE_TTL_SEC = 3600
DEFAULT_CACHE_TTL_SEC = 600
CURRENCY_CACHE_TTL_SEC = 1800
CATALOG_CACHE_TTL_SEC = 72 * 3600
MIN_GGG_SPACING_SEC = 1.5
MAX_PREFLIGHT_WAIT_SEC = 6.0
DEFAULT_COOLDOWN_ON_429_SEC = 60
COOLDOWN_MARGIN_SEC = 5
COOLDOWN_ON_403_SEC = 300

# Conservative bootstrap rules before first server X-Rate-Limit headers are observed:
# (max_hits, window_seconds, penalty_seconds)
DEFAULT_POLICY_RULES: dict[str, list[tuple[int, int, int]]] = {
    "search": [(4, 10, 60), (10, 60, 300), (20, 300, 600)],
    "fetch": [(6, 4, 60), (12, 12, 60), (20, 60, 300)],
}

CATEGORIES: dict[str, str] = {
    "ring": "accessory.ring",
    "belt": "accessory.belt",
    "amulet": "accessory.amulet",
    "accessory": "accessory",
    "boots": "armour.boots",
    "gloves": "armour.gloves",
    "helmet": "armour.helmet",
    "body_armour": "armour.chest",
    "chest": "armour.chest",
    "shield": "armour.shield",
    "armour": "armour",
    "two_hand_sword": "weapon.twosword",
    "one_hand_sword": "weapon.onesword",
    "two_hand_melee": "weapon.twomelee",
    "one_hand_melee": "weapon.onemelee",
    "weapon": "weapon",
    "jewel": "jewel",
    "charm": "flask.charm",
}

STAT_ALIASES: dict[str, str] = {
    "life": "pseudo.pseudo_total_life",
    "fire_resistance": "pseudo.pseudo_total_fire_resistance",
    "cold_resistance": "pseudo.pseudo_total_cold_resistance",
    "lightning_resistance": "pseudo.pseudo_total_lightning_resistance",
    "chaos_resistance": "pseudo.pseudo_total_chaos_resistance",
    "elemental_resistance": "pseudo.pseudo_total_elemental_resistance",
    "total_resistance": "pseudo.pseudo_total_resistance",
    "all_elemental_resistances": "pseudo.pseudo_total_all_elemental_resistances",
    "strength": "pseudo.pseudo_total_strength",
    "dexterity": "pseudo.pseudo_total_dexterity",
    "intelligence": "pseudo.pseudo_total_intelligence",
    "all_attributes": "pseudo.pseudo_total_all_attributes",
    "movement_speed": "pseudo.pseudo_increased_movement_speed",
    "charm_slots": "implicit.stat_1416292992",
    "melee_skills": "explicit.stat_9187492",
    "armour_applies_to_elemental": "explicit.stat_3362812763",
    "attack_speed": "explicit.stat_681332047",
    "attack_phys": "explicit.stat_3032590688",
    "attack_cold": "explicit.stat_4067062424",
    "attack_fire": "explicit.stat_1573130764",
    "attack_lightning": "explicit.stat_1754445556",
}

STAT_GROUP_PRESETS: dict[str, dict[str, Any]] = {
    "any_attack_flat": {
        "type": "count",
        "min": 1,
        "stats": ["attack_phys", "attack_cold", "attack_fire", "attack_lightning"],
        "includeVariants": True,
    },
    "phys_or_cold_attack_flat": {
        "type": "count",
        "min": 1,
        "stats": ["attack_phys", "attack_cold"],
        "includeVariants": True,
    },
}

VARIANT_DOMAINS = ("explicit", "fractured", "desecrated")
STATUS_OPTIONS = ("available", "securable", "onlineleague", "online", "any")
RARITY_OPTIONS = ("normal", "magic", "rare", "unique", "nonunique", "uniquefoil")
GROUP_TYPES = ("and", "count", "weight", "not", "if")
SORT_ORDERS = ("asc", "desc")
INDEXED_OPTIONS = (
    "1hour",
    "3hours",
    "12hours",
    "1day",
    "3days",
    "1week",
    "2weeks",
    "1month",
    "2months",
)

EQUIPMENT_FIELD_MAP: dict[str, str] = {
    "armour": "ar",
    "ar": "ar",
    "evasion": "ev",
    "ev": "ev",
    "es": "es",
    "energy_shield": "es",
    "ward": "ward",
    "block": "block",
    "spirit": "spirit",
    "damage": "damage",
    "aps": "aps",
    "crit": "crit",
    "dps": "dps",
    "pdps": "pdps",
    "edps": "edps",
    "rune_sockets": "rune_sockets",
    "total_augment_sockets": "total_augment_sockets",
}

REQ_FIELD_MAP: dict[str, str] = {
    "level": "lvl",
    "lvl": "lvl",
    "str": "str",
    "strength": "str",
    "dex": "dex",
    "dexterity": "dex",
    "int": "int",
    "intelligence": "int",
}

MISC_BOOL_FIELDS = (
    "corrupted",
    "mirrored",
    "fractured_item",
    "desecrated",
    "crafted",
    "sanctified",
    "identified",
)

INSTRUCTIONS = (
    "Defaults to offline link generation (mode='links', 0 HTTP requests). "
    "Use mode='live' only when verifying active listings or prices; live mode enforces "
    "strict GGG rate-limit header tracking, local caching, max 3 searches per call, and "
    "immediate fallback to prefilled official links on rate limit or access errors. "
    "Use poe2_balance_calc for local resistance/life/attribute balancing math with 0 requests."
)

STAT_ID_RE = re.compile(r"^[a-z_]+\.[a-z_0-9]+$")
CATEGORY_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
CURRENCY_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
WIKI_MARKUP_RE = re.compile(r"\[(?:[^|\]]+\|)?([^\]]+)\]")


def get_cache_dir() -> Path:
    env_dir = os.environ.get("POE2_TRADE_CACHE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(local_app) / "poe2-trade" / "cache"
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg_cache:
        return Path(xdg_cache).expanduser() / "poe2-trade"
    return Path.home() / ".cache" / "poe2-trade"


def assert_finite_number(value: Any, field: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number.")
    if math.isnan(value) or math.isinf(value):
        raise ValueError(f"{field} must be a finite number.")
    return value


def parse_range_dict(obj: Any, field: str, allow_empty: bool = False) -> dict[str, int | float]:
    if not isinstance(obj, dict):
        raise ValueError(f"{field} must be an object with min/max.")
    allowed = {"min", "max"}
    unknown = set(obj.keys()) - allowed
    if unknown:
        raise ValueError(f"Unknown {field} fields: {', '.join(sorted(unknown))}")
    out: dict[str, int | float] = {}
    for bound in ("min", "max"):
        if obj.get(bound) is not None:
            out[bound] = assert_finite_number(obj[bound], f"{field}.{bound}")
    if not out and not allow_empty:
        raise ValueError(f"Set min or max for {field}.")
    if "min" in out and "max" in out and out["min"] > out["max"]:
        raise ValueError(f"Minimum exceeds maximum for {field}.")
    return out


def resolve_stat_id(stat: str) -> str:
    sid = STAT_ALIASES.get(stat, stat)
    if not STAT_ID_RE.match(sid):
        raise ValueError(f"Unknown trade stat: {stat}")
    return sid


def expand_stat_variants(stat_id: str) -> list[str]:
    if "." not in stat_id:
        return [stat_id]
    domain, suffix = stat_id.split(".", 1)
    if domain in VARIANT_DOMAINS:
        return [f"{d}.{suffix}" for d in VARIANT_DOMAINS]
    return [stat_id]


def build_stat_filter_entry(item: dict[str, Any], allow_empty_range: bool = False) -> tuple[str, dict[str, Any], bool]:
    if not isinstance(item, dict):
        raise ValueError("Each stat filter must be an object.")
    allowed = {"stat", "min", "max", "weight", "includeVariants"}
    unknown = set(item.keys()) - allowed
    if unknown:
        raise ValueError(f"Unknown stat filter fields: {', '.join(sorted(unknown))}")
    raw_stat = item.get("stat")
    if not isinstance(raw_stat, str) or not raw_stat.strip():
        raise ValueError("Stat filter requires a non-empty 'stat' field.")
    sid = resolve_stat_id(raw_stat.strip())
    value: dict[str, int | float] = {}
    for bound in ("min", "max", "weight"):
        if item.get(bound) is not None:
            value[bound] = assert_finite_number(item[bound], f"{sid}.{bound}")
    if "min" in value and "max" in value and value["min"] > value["max"]:
        raise ValueError(f"Minimum exceeds maximum for {sid}.")
    if not allow_empty_range and "min" not in value and "max" not in value and "weight" not in value:
        raise ValueError(f"Set a minimum, maximum, or weight for {sid}.")
    include_variants = bool(item.get("includeVariants", False))
    if item.get("includeVariants") is not None and not isinstance(item["includeVariants"], bool):
        raise ValueError("includeVariants must be a boolean.")
    return sid, value, include_variants


def build_trade_query(search: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(search, dict):
        raise ValueError("Each search must be an object.")
    allowed_fields = {
        "label",
        "category",
        "baseType",
        "uniqueName",
        "rarity",
        "status",
        "corrupted",
        "mirrored",
        "fractured_item",
        "desecrated",
        "crafted",
        "sanctified",
        "identified",
        "ilvl",
        "quality",
        "requirements",
        "equipment",
        "stats",
        "statGroups",
        "price",
        "indexed",
        "collapse",
        "sort",
    }
    unknown = set(search.keys()) - allowed_fields
    if unknown:
        raise ValueError(f"Unknown search fields: {', '.join(sorted(unknown))}")

    status = search.get("status", "available")
    if status not in STATUS_OPTIONS:
        raise ValueError(f"Invalid trade status: {status}")

    query: dict[str, Any] = {"status": {"option": status}}
    if search.get("baseType"):
        query["type"] = str(search["baseType"])
    if search.get("uniqueName"):
        query["name"] = str(search["uniqueName"])

    and_filters: list[dict[str, Any]] = []
    extra_groups: list[dict[str, Any]] = []

    raw_stats = search.get("stats")
    if raw_stats is not None:
        if not isinstance(raw_stats, list):
            raise ValueError("stats must be an array.")
        for entry in raw_stats:
            sid, val, include_variants = build_stat_filter_entry(entry, allow_empty_range=False)
            if include_variants:
                variants = expand_stat_variants(sid)
                if len(variants) > 1:
                    extra_groups.append(
                        {
                            "type": "count",
                            "value": {"min": 1},
                            "filters": [{"id": v, "value": val} for v in variants],
                        }
                    )
                    continue
            and_filters.append({"id": sid, "value": val})

    raw_groups = search.get("statGroups")
    if raw_groups is not None:
        if not isinstance(raw_groups, list):
            raise ValueError("statGroups must be an array.")
        for grp in raw_groups:
            if not isinstance(grp, dict):
                raise ValueError("Each statGroup must be an object.")
            if grp.get("preset"):
                preset_name = str(grp["preset"])
                if preset_name not in STAT_GROUP_PRESETS:
                    raise ValueError(f"Unknown statGroup preset: {preset_name}")
                preset = STAT_GROUP_PRESETS[preset_name]
                g_filters: list[dict[str, Any]] = []
                for alias in preset["stats"]:
                    sid = resolve_stat_id(alias)
                    for v in expand_stat_variants(sid):
                        g_filters.append({"id": v})
                g_val = {}
                if grp.get("min") is not None:
                    g_val["min"] = assert_finite_number(grp["min"], "statGroup.min")
                elif preset.get("min") is not None:
                    g_val["min"] = preset["min"]
                if grp.get("max") is not None:
                    g_val["max"] = assert_finite_number(grp["max"], "statGroup.max")
                extra_groups.append({"type": preset["type"], "value": g_val, "filters": g_filters})
                continue

            g_type = grp.get("type", "and")
            if g_type not in GROUP_TYPES:
                raise ValueError(f"Invalid statGroup type: {g_type}")
            g_raw_filters = grp.get("filters")
            if not isinstance(g_raw_filters, list) or not g_raw_filters:
                raise ValueError("statGroup.filters must be a non-empty array.")
            g_filters = []
            allow_empty = g_type in ("count", "not", "weight")
            for f_entry in g_raw_filters:
                sid, val, include_variants = build_stat_filter_entry(f_entry, allow_empty_range=allow_empty)
                if g_type == "weight" and "weight" not in val:
                    val = dict(val, weight=1)
                ids = expand_stat_variants(sid) if include_variants else [sid]
                for target_id in ids:
                    filt: dict[str, Any] = {"id": target_id}
                    if val:
                        filt["value"] = val
                    g_filters.append(filt)
            group_obj: dict[str, Any] = {"type": g_type, "filters": g_filters}
            if g_type in ("count", "weight"):
                g_val: dict[str, int | float] = {}
                if grp.get("min") is not None:
                    g_val["min"] = assert_finite_number(grp["min"], "statGroup.min")
                if grp.get("max") is not None:
                    g_val["max"] = assert_finite_number(grp["max"], "statGroup.max")
                if not g_val and g_type == "count":
                    g_val["min"] = 1
                if g_val:
                    if "min" in g_val and "max" in g_val and g_val["min"] > g_val["max"]:
                        raise ValueError("statGroup.min exceeds statGroup.max.")
                    group_obj["value"] = g_val
            extra_groups.append(group_obj)

    stat_groups_out: list[dict[str, Any]] = []
    if and_filters or not extra_groups:
        stat_groups_out.append({"type": "and", "filters": and_filters})
    stat_groups_out.extend(extra_groups)
    query["stats"] = stat_groups_out

    filters: dict[str, Any] = {}

    # Type filters (category, rarity, ilvl, quality)
    type_filters: dict[str, Any] = {}
    if search.get("category"):
        cat = str(search["category"]).strip()
        cat = CATEGORIES.get(cat, cat)
        if not CATEGORY_RE.match(cat):
            raise ValueError(f"Invalid category: {search['category']}")
        type_filters["category"] = {"option": cat}
    if search.get("rarity"):
        if search["rarity"] not in RARITY_OPTIONS:
            raise ValueError(f"Invalid rarity: {search['rarity']}")
        type_filters["rarity"] = {"option": search["rarity"]}
    if search.get("ilvl") is not None:
        type_filters["ilvl"] = parse_range_dict(search["ilvl"], "ilvl")
    if search.get("quality") is not None:
        type_filters["quality"] = parse_range_dict(search["quality"], "quality")
    if type_filters:
        filters["type_filters"] = {"filters": type_filters}

    # Equipment filters (ar, ev, es, dps, pdps, edps, rune_sockets, etc.)
    if search.get("equipment") is not None:
        eq = search["equipment"]
        if not isinstance(eq, dict):
            raise ValueError("equipment must be an object.")
        eq_filters: dict[str, Any] = {}
        for k, v in eq.items():
            if k not in EQUIPMENT_FIELD_MAP:
                raise ValueError(f"Unknown equipment filter: {k}")
            eq_filters[EQUIPMENT_FIELD_MAP[k]] = parse_range_dict(v, f"equipment.{k}")
        if eq_filters:
            filters["equipment_filters"] = {"filters": eq_filters}

    # Requirement filters (lvl, str, dex, int)
    if search.get("requirements") is not None:
        req = search["requirements"]
        if not isinstance(req, dict):
            raise ValueError("requirements must be an object.")
        req_filters: dict[str, Any] = {}
        for k, v in req.items():
            if k not in REQ_FIELD_MAP:
                raise ValueError(f"Unknown requirements filter: {k}")
            req_filters[REQ_FIELD_MAP[k]] = parse_range_dict(v, f"requirements.{k}")
        if req_filters:
            filters["req_filters"] = {"filters": req_filters}

    # Misc boolean filters
    misc_filters: dict[str, Any] = {}
    for flag in MISC_BOOL_FIELDS:
        if search.get(flag) is None:
            continue
        if not isinstance(search[flag], bool):
            raise ValueError(f"{flag} must be a boolean.")
        misc_filters[flag] = {"option": "true" if search[flag] else "false"}
    if misc_filters:
        filters["misc_filters"] = {"filters": misc_filters}

    # Trade filters (price min/max/currency, indexed, collapse)
    trade_filters: dict[str, Any] = {}
    if search.get("price") is not None:
        pr = search["price"]
        if not isinstance(pr, dict):
            raise ValueError("price must be an object.")
        unknown_p = set(pr.keys()) - {"min", "max", "currency"}
        if unknown_p:
            raise ValueError(f"Unknown price fields: {', '.join(sorted(unknown_p))}")
        price_obj: dict[str, Any] = {}
        for bound in ("min", "max"):
            if pr.get(bound) is not None:
                val = assert_finite_number(pr[bound], f"price.{bound}")
                if val < 0:
                    raise ValueError(f"price.{bound} must be nonnegative.")
                price_obj[bound] = val
        if not price_obj:
            raise ValueError("price requires at least min or max.")
        if "min" in price_obj and "max" in price_obj and price_obj["min"] > price_obj["max"]:
            raise ValueError("price.min exceeds price.max.")
        if pr.get("currency"):
            cur = str(pr["currency"]).strip()
            if not CURRENCY_RE.match(cur):
                raise ValueError(f"Invalid price currency: {cur}")
            price_obj["option"] = cur
        trade_filters["price"] = price_obj
    if search.get("indexed") is not None:
        idx = str(search["indexed"])
        if idx not in INDEXED_OPTIONS:
            raise ValueError(f"Invalid indexed window: {idx}")
        trade_filters["indexed"] = {"option": idx}
    if search.get("collapse") is not None:
        if not isinstance(search["collapse"], bool):
            raise ValueError("collapse must be a boolean.")
        trade_filters["collapse"] = {"option": "true" if search["collapse"] else "false"}
    if trade_filters:
        filters["trade_filters"] = {"filters": trade_filters}

    if filters:
        query["filters"] = filters
    return query


def encode_trade_url(league: str, query: dict[str, Any]) -> str:
    league_seg = urllib.parse.quote(league.strip(), safe="")
    raw = json.dumps(query, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    blob = base64.urlsafe_b64encode(gzip.compress(raw, mtime=0)).decode("ascii").rstrip("=")
    return f"https://pathofexile2.com/trade/search/poe2/{league_seg}/{blob}"


def clean_mod_text(text: str) -> str:
    return WIKI_MARKUP_RE.sub(r"\1", text)


class RateLimitBlocked(Exception):
    def __init__(self, retry_after: int, reason: str, message: str):
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))
        self.reason = reason


def parse_rate_limit_header(header_val: str | None) -> list[tuple[int, int, int]]:
    if not header_val:
        return []
    parsed: list[tuple[int, int, int]] = []
    for part in header_val.split(","):
        pieces = part.strip().split(":")
        if len(pieces) != 3:
            continue
        try:
            parsed.append((int(pieces[0]), int(pieces[1]), int(pieces[2])))
        except ValueError:
            continue
    return parsed


class RateLimiter:
    """Cross-process adaptive GGG trade API rate limiter backed by a locked JSON state file."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.state_path = cache_dir / "trade-rate-limit.json"
        self.lock_path = cache_dir / "trade-rate-limit.lock"

    def _default_state(self) -> dict[str, Any]:
        return {
            "global_cooldown_until": 0.0,
            "global_reason": "",
            "last_request_at": 0.0,
            "policies": {
                name: {
                    "rules": [list(r) for r in rules],
                    "timestamps": [],
                    "server_state": [],
                    "server_updated_at": 0.0,
                    "cooldown_until": 0.0,
                }
                for name, rules in DEFAULT_POLICY_RULES.items()
            },
        }

    def _with_lock(self, fn):
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+") as lock_fp:
            if fcntl is not None:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
            try:
                state = self._load_unlocked()
                result = fn(state)
                self._save_unlocked(state)
                return result
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return self._default_state()
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("policies"), dict):
                return data
        except (OSError, ValueError):
            pass
        return self._default_state()

    def _save_unlocked(self, state: dict[str, Any]) -> None:
        tmp_fd, tmp_name = tempfile.mkstemp(dir=str(self.cache_dir), prefix=".rl-", suffix=".tmp")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fp:
                json.dump(state, fp, indent=2)
            os.replace(tmp_name, self.state_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _ensure_policy(self, state: dict[str, Any], policy: str) -> dict[str, Any]:
        pol = state["policies"].get(policy)
        if not isinstance(pol, dict):
            pol = {
                "rules": [list(r) for r in DEFAULT_POLICY_RULES.get(policy, [(4, 10, 60), (10, 60, 300)])],
                "timestamps": [],
                "server_state": [],
                "server_updated_at": 0.0,
                "cooldown_until": 0.0,
            }
            state["policies"][policy] = pol
        return pol

    def acquire(self, policy: str) -> float:
        """Reserve a single request slot for `policy`, or raise RateLimitBlocked immediately."""
        now = time.time()

        def _plan(state: dict[str, Any]) -> float:
            global_cd = float(state.get("global_cooldown_until", 0.0))
            if now < global_cd:
                rem = math.ceil(global_cd - now)
                reason = state.get("global_reason") or "cooldown_active"
                raise RateLimitBlocked(
                    rem,
                    reason,
                    f"GGG trade API is in cooldown ({reason}); retry after {rem}s.",
                )

            pol = self._ensure_policy(state, policy)
            pol_cd = float(pol.get("cooldown_until", 0.0))
            if now < pol_cd:
                rem = math.ceil(pol_cd - now)
                raise RateLimitBlocked(
                    rem,
                    "policy_cooldown_active",
                    f"GGG trade API '{policy}' policy is in cooldown; retry after {rem}s.",
                )

            rules = [tuple(r) for r in pol.get("rules", []) if len(r) == 3]
            max_window = max((w for _, w, _ in rules), default=300)
            timestamps = [float(t) for t in pol.get("timestamps", []) if now - float(t) <= max_window + 5]
            pol["timestamps"] = timestamps

            server_updated = float(pol.get("server_updated_at", 0.0))
            server_by_win: dict[int, tuple[int, int]] = {}
            for hits, win, active_pen in pol.get("server_state", []):
                if now - server_updated < win:
                    server_by_win[int(win)] = (int(hits), int(active_pen))

            required_wait = 0.0
            last_req = float(state.get("last_request_at", 0.0))
            if now - last_req < MIN_GGG_SPACING_SEC:
                required_wait = max(required_wait, MIN_GGG_SPACING_SEC - (now - last_req))

            for max_hits, win, _penalty in rules:
                if max_hits <= 0 or win <= 0:
                    continue
                # Reserve a 1-hit safety margin on windows with >= 3 quota
                safe_cap = max(1, max_hits - 1) if max_hits >= 3 else max_hits
                in_win = sorted(t for t in timestamps if now - t < win)
                local_hits = len(in_win)
                srv_hits, srv_pen = server_by_win.get(win, (0, 0))
                if srv_pen > 0 and now < server_updated + srv_pen:
                    rem = math.ceil((server_updated + srv_pen) - now)
                    raise RateLimitBlocked(
                        rem,
                        "server_penalty_active",
                        f"Server rate-limit penalty active for {rem}s.",
                    )
                effective_hits = max(local_hits, srv_hits)
                if effective_hits >= safe_cap:
                    if in_win and len(in_win) >= safe_cap:
                        oldest_blocking = in_win[len(in_win) - safe_cap]
                        wait_for_win = (oldest_blocking + win + 0.5) - now
                    else:
                        wait_for_win = max(1.0, (server_updated + win + 0.5) - now)
                    if wait_for_win > MAX_PREFLIGHT_WAIT_SEC:
                        raise RateLimitBlocked(
                            math.ceil(wait_for_win),
                            "preventive_budget_guard",
                            (
                                f"Preventive rate-limit guard for '{policy}' "
                                f"({effective_hits}/{max_hits} in {win}s window); "
                                f"wait ~{math.ceil(wait_for_win)}s before next live query."
                            ),
                        )
                    required_wait = max(required_wait, wait_for_win)

            planned_time = now + required_wait
            timestamps.append(planned_time)
            pol["timestamps"] = timestamps
            state["last_request_at"] = planned_time
            return required_wait

        wait_sec = self._with_lock(_plan)
        if wait_sec > 0:
            time.sleep(wait_sec)
        return wait_sec

    def record_response(self, policy: str, headers: dict[str, str]) -> None:
        now = time.time()
        lower = {k.lower(): v for k, v in headers.items()}
        rule_names = [r.strip().lower() for r in lower.get("x-rate-limit-rules", "ip").split(",") if r.strip()]

        all_rules: list[tuple[int, int, int]] = []
        all_states: list[tuple[int, int, int]] = []
        for rname in rule_names:
            all_rules.extend(parse_rate_limit_header(lower.get(f"x-rate-limit-{rname}")))
            all_states.extend(parse_rate_limit_header(lower.get(f"x-rate-limit-{rname}-state")))

        def _update(state: dict[str, Any]) -> None:
            pol = self._ensure_policy(state, policy)
            if all_rules:
                # Keep tightest max_hits per window if multiple rule sets exist
                by_win: dict[int, tuple[int, int, int]] = {}
                for mh, w, pen in all_rules:
                    prev = by_win.get(w)
                    if prev is None or mh < prev[0]:
                        by_win[w] = (mh, w, pen)
                pol["rules"] = [list(v) for _, v in sorted(by_win.items())]
            if all_states:
                pol["server_state"] = [list(s) for s in all_states]
                pol["server_updated_at"] = now
                max_pen = max((pen for _, _, pen in all_states), default=0)
                if max_pen > 0:
                    pol["cooldown_until"] = max(float(pol.get("cooldown_until", 0.0)), now + max_pen + COOLDOWN_MARGIN_SEC)

        self._with_lock(_update)

    def record_error(self, policy: str, status_code: int, headers: dict[str, str]) -> int:
        now = time.time()
        lower = {k.lower(): v for k, v in headers.items()}
        self.record_response(policy, headers)

        retry_after = 0
        ra_raw = lower.get("retry-after")
        if ra_raw:
            try:
                retry_after = int(float(ra_raw))
            except ValueError:
                retry_after = 0

        max_pen = 0
        for k, v in lower.items():
            if k.startswith("x-rate-limit-") and k.endswith("-state"):
                for _, _, pen in parse_rate_limit_header(v):
                    max_pen = max(max_pen, pen)

        if status_code == 429:
            cooldown = max(retry_after, max_pen, DEFAULT_COOLDOWN_ON_429_SEC) + COOLDOWN_MARGIN_SEC
            reason = "http_429_rate_limited"
        elif status_code == 403:
            cooldown = max(retry_after, COOLDOWN_ON_403_SEC)
            reason = "http_403_market_blocked"
        else:
            return 0

        def _trip(state: dict[str, Any]) -> None:
            until = now + cooldown
            state["global_cooldown_until"] = max(float(state.get("global_cooldown_until", 0.0)), until)
            state["global_reason"] = reason
            pol = self._ensure_policy(state, policy)
            pol["cooldown_until"] = max(float(pol.get("cooldown_until", 0.0)), until)

        self._with_lock(_trip)
        return cooldown

    def get_status(self) -> dict[str, Any]:
        now = time.time()

        def _read(state: dict[str, Any]) -> dict[str, Any]:
            global_rem = max(0, math.ceil(float(state.get("global_cooldown_until", 0.0)) - now))
            pol_summary: dict[str, Any] = {}
            for name, pol in state.get("policies", {}).items():
                rules = [tuple(r) for r in pol.get("rules", []) if len(r) == 3]
                timestamps = [float(t) for t in pol.get("timestamps", [])]
                windows = []
                for mh, w, pen in rules:
                    local_hits = sum(1 for t in timestamps if now - t < w)
                    safe_cap = max(1, mh - 1) if mh >= 3 else mh
                    windows.append(
                        {
                            "windowSeconds": w,
                            "maxHits": mh,
                            "safeCap": safe_cap,
                            "localHitsInWindow": local_hits,
                            "penaltySeconds": pen,
                        }
                    )
                pol_rem = max(0, math.ceil(float(pol.get("cooldown_until", 0.0)) - now))
                pol_summary[name] = {
                    "cooldownRemainingSeconds": pol_rem,
                    "windows": windows,
                }
            return {
                "globalCooldownRemainingSeconds": global_rem,
                "globalCooldownReason": state.get("global_reason", "") if global_rem > 0 else "",
                "policies": pol_summary,
            }

        return self._with_lock(_read)


class DiskCache:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.query_dir = cache_dir / "queries"
        self.currency_path = cache_dir / "currency.json"

    def _key_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return self.query_dir / f"{digest}.json"

    def get_query(self, key: str, ttl_sec: int) -> dict[str, Any] | None:
        path = self._key_path(key)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - float(data.get("cachedAt", 0)) <= ttl_sec:
                return data.get("payload")
        except (OSError, ValueError):
            return None
        return None

    def put_query(self, key: str, payload: dict[str, Any]) -> None:
        self.query_dir.mkdir(parents=True, exist_ok=True)
        path = self._key_path(key)
        tmp_fd, tmp_name = tempfile.mkstemp(dir=str(self.query_dir), prefix=".q-", suffix=".tmp")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fp:
                json.dump({"cachedAt": time.time(), "payload": payload}, fp, ensure_ascii=False)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

    def get_currency_rates(self, league: str, refresh: bool = False) -> dict[str, Any] | None:
        now = time.time()
        if not refresh and self.currency_path.exists():
            try:
                cached = json.loads(self.currency_path.read_text(encoding="utf-8"))
                if (
                    cached.get("league") == league
                    and now - float(cached.get("cachedAt", 0)) <= CURRENCY_CACHE_TTL_SEC
                ):
                    return cached
            except (OSError, ValueError):
                pass
        league_q = urllib.parse.quote_plus(league.strip())
        url = f"https://poe.ninja/poe2/api/economy/exchange/current/overview?league={league_q}&type=Currency"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except Exception:
            # Return stale cache if present
            if self.currency_path.exists():
                try:
                    cached = json.loads(self.currency_path.read_text(encoding="utf-8"))
                    if cached.get("league") == league:
                        cached["stale"] = True
                        return cached
                except (OSError, ValueError):
                    pass
            return None

        rates_div = (raw.get("core") or {}).get("rates") or {}
        chaos_per_div = rates_div.get("chaos")
        exalted_per_div = rates_div.get("exalted")
        chaos_per_currency: dict[str, float] = {"chaos": 1.0}
        if isinstance(chaos_per_div, (int, float)) and chaos_per_div > 0:
            chaos_per_currency["divine"] = round(float(chaos_per_div), 4)
            if isinstance(exalted_per_div, (int, float)) and exalted_per_div > 0:
                chaos_per_currency["exalted"] = round(float(chaos_per_div) / float(exalted_per_div), 6)
            for line in raw.get("lines", []):
                cid = line.get("id")
                pval = line.get("primaryValue")
                if cid and cid not in chaos_per_currency and isinstance(pval, (int, float)) and pval > 0:
                    chaos_per_currency[cid] = round(float(pval) * float(chaos_per_div), 6)

        record = {
            "league": league,
            "source": "poe.ninja",
            "cachedAt": now,
            "fetchedAtUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            "chaosPerDivine": chaos_per_div,
            "exaltedPerDivine": exalted_per_div,
            "chaosPerCurrency": chaos_per_currency,
        }
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            tmp_fd, tmp_name = tempfile.mkstemp(dir=str(self.cache_dir), prefix=".cur-", suffix=".tmp")
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fp:
                json.dump(record, fp, indent=2)
            os.replace(tmp_name, self.currency_path)
        except OSError:
            pass
        return record

    def count_cached_queries(self) -> int:
        if not self.query_dir.exists():
            return 0
        return sum(1 for p in self.query_dir.glob("*.json"))


def ggg_http_json(
    url: str,
    policy: str,
    limiter: RateLimiter,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    limiter.acquire(policy)
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            limiter.record_response(policy, dict(resp.headers.items()))
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        hdrs = dict(exc.headers.items()) if exc.headers else {}
        cd = limiter.record_error(policy, exc.code, hdrs)
        if exc.code == 429:
            raise RateLimitBlocked(cd or DEFAULT_COOLDOWN_ON_429_SEC, "http_429_rate_limited", f"HTTP 429 from GGG trade API; cooldown {cd}s.") from exc
        if exc.code == 403:
            raise RateLimitBlocked(cd or COOLDOWN_ON_403_SEC, "http_403_market_blocked", f"HTTP 403 from GGG trade API; market inaccessible (cooldown {cd}s).") from exc
        body = exc.read().decode("utf-8", "ignore")[:240]
        raise RuntimeError(f"GGG trade API HTTP {exc.code}: {body}") from exc


def parse_iso_age_hours(indexed: str | None, now: float | None = None) -> float | None:
    if not indexed or not isinstance(indexed, str):
        return None
    try:
        dt = datetime.fromisoformat(indexed.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref = time.time() if now is None else now
        return round(max(0.0, (ref - dt.timestamp()) / 3600.0), 1)
    except ValueError:
        return None


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * p
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def summarize_prices(items: list[dict[str, Any]], chaos_per_divine: float | None) -> dict[str, Any]:
    chaos_vals = sorted(
        float(it["chaosEquivalent"])
        for it in items
        if isinstance(it.get("chaosEquivalent"), (int, float)) and not math.isnan(it["chaosEquivalent"])
    )
    ages = [float(it["ageHours"]) for it in items if isinstance(it.get("ageHours"), (int, float))]
    summary: dict[str, Any] = {
        "sampleSize": len(items),
        "pricedCount": len(chaos_vals),
        "unpricedCount": len(items) - len(chaos_vals),
        "freshCount24h": sum(1 for a in ages if a <= 24.0),
        "staleCount72h": sum(1 for a in ages if a >= 72.0),
    }
    if chaos_vals:
        c_min = round(chaos_vals[0], 1)
        c_p25 = round(_percentile(chaos_vals, 0.25), 1)
        c_med = round(_percentile(chaos_vals, 0.50), 1)
        c_p75 = round(_percentile(chaos_vals, 0.75), 1)
        c_max = round(chaos_vals[-1], 1)
        summary.update(
            {
                "minChaos": c_min,
                "p25Chaos": c_p25,
                "medianChaos": c_med,
                "p75Chaos": c_p75,
                "maxChaos": c_max,
            }
        )
        if isinstance(chaos_per_divine, (int, float)) and chaos_per_divine > 0:
            div = float(chaos_per_divine)
            summary.update(
                {
                    "minDivine": round(c_min / div, 2),
                    "medianDivine": round(c_med / div, 2),
                    "p75Divine": round(c_p75 / div, 2),
                }
            )
    return summary


def summarize_listing(entry: dict[str, Any], chaos_rates: dict[str, float] | None, now: float | None = None) -> dict[str, Any]:
    listing = entry.get("listing") or {}
    item = entry.get("item") or {}
    price = listing.get("price") or {}
    amount = price.get("amount")
    currency = price.get("currency")
    chaos_eq: float | None = None
    if amount is not None and currency and chaos_rates and currency in chaos_rates:
        chaos_eq = round(float(amount) * float(chaos_rates[currency]), 1)

    reqs = {}
    for r in item.get("requirements", []):
        vals = r.get("values") or []
        if vals and vals[0]:
            reqs[clean_mod_text(str(r.get("name", "")))] = vals[0][0]

    props = {}
    for p in item.get("properties", []):
        vals = p.get("values") or []
        if vals and vals[0]:
            props[clean_mod_text(str(p.get("name", "")))] = vals[0][0]

    mods: list[str] = []
    for key in ("enchantMods", "implicitMods", "fracturedMods", "runeMods", "explicitMods", "desecratedMods"):
        for m in item.get(key, []):
            if isinstance(m, dict):
                dom = m.get("domain") or key.replace("Mods", "")
                desc = clean_mod_text(str(m.get("description", "")))
                flags = [k for k, v in (m.get("flags") or {}).items() if v and k != dom]
                tag = f"{dom}({','.join(flags)})" if flags else dom
                mods.append(f"[{tag}] {desc}")
            else:
                mods.append(f"[{key.replace('Mods', '')}] {clean_mod_text(str(m))}")

    indexed = listing.get("indexed")
    return {
        "name": item.get("name") or "",
        "base": item.get("baseType") or item.get("typeLine") or "",
        "ilvl": item.get("ilvl"),
        "corrupted": bool(item.get("corrupted", False)),
        "mirrored": bool(item.get("mirrored", False)),
        "sockets": len(item.get("sockets") or []),
        "price": f"{amount} {currency}" if amount is not None and currency else "unpriced",
        "chaosEquivalent": chaos_eq,
        "indexed": indexed,
        "ageHours": parse_iso_age_hours(indexed, now=now),
        "method": listing.get("method"),
        "requirements": reqs,
        "properties": props,
        "mods": mods,
    }


def run_trade_search(arguments: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise ValueError("request must be an object.")
    allowed_top = {"league", "mode", "fetchLimit", "cacheTtlSeconds", "includeRates", "searches"}
    unknown = set(arguments.keys()) - allowed_top
    if unknown:
        raise ValueError(f"Unknown request fields: {', '.join(sorted(unknown))}")

    mode = arguments.get("mode", "links")
    if mode not in ("links", "live"):
        raise ValueError("mode must be 'links' or 'live'.")

    searches = arguments.get("searches")
    if not isinstance(searches, list) or not searches:
        raise ValueError("Provide a non-empty 'searches' array.")
    if mode == "links" and len(searches) > MAX_LINKS_SEARCHES:
        raise ValueError(f"links mode allows at most {MAX_LINKS_SEARCHES} searches.")
    if mode == "live" and len(searches) > MAX_LIVE_SEARCHES:
        raise ValueError(
            f"live mode allows at most {MAX_LIVE_SEARCHES} searches per call to protect GGG rate limits; "
            f"use mode='links' for larger batches."
        )

    league = str(arguments.get("league") or "").strip() or DEFAULT_LEAGUE
    fetch_limit = int(arguments.get("fetchLimit", DEFAULT_LIVE_FETCH_LIMIT))
    if fetch_limit < 1 or fetch_limit > MAX_LIVE_FETCH_LIMIT:
        raise ValueError(f"fetchLimit must be between 1 and {MAX_LIVE_FETCH_LIMIT}.")

    raw_ttl = arguments.get("cacheTtlSeconds", DEFAULT_CACHE_TTL_SEC)
    ttl_sec = int(assert_finite_number(raw_ttl, "cacheTtlSeconds"))
    ttl_sec = max(MIN_CACHE_TTL_SEC, min(MAX_CACHE_TTL_SEC, ttl_sec))

    built: list[tuple[dict[str, Any], dict[str, Any], dict[str, str], str]] = []
    for s in searches:
        query = build_trade_query(s)
        sort_raw = s.get("sort")
        sort_obj = {"price": "asc"}
        if sort_raw is not None:
            if not isinstance(sort_raw, dict) or not sort_raw:
                raise ValueError("sort must be a non-empty object.")
            sort_obj = {}
            for sk, sv in sort_raw.items():
                if sv not in SORT_ORDERS:
                    raise ValueError(f"Invalid sort direction for {sk}: {sv}")
                sort_obj[str(sk)] = sv
        url = encode_trade_url(league, query)
        built.append((s, query, sort_obj, url))

    if mode == "links":
        return {
            "league": league,
            "mode": "links",
            "listingsChecked": False,
            "searches": [
                {"label": s.get("label"), "url": url}
                for s, _, _, url in built
            ],
        }

    # Live mode with strict rate-limit guardrails + caching
    cache_dir = get_cache_dir()
    limiter = RateLimiter(cache_dir)
    cache = DiskCache(cache_dir)

    include_rates = bool(arguments.get("includeRates", True))
    rate_info = cache.get_currency_rates(league) if include_rates else None
    chaos_rates = rate_info.get("chaosPerCurrency") if rate_info else None

    league_enc = urllib.parse.quote(league, safe="")
    results_out: list[dict[str, Any]] = []
    any_checked = False
    circuit_tripped: RateLimitBlocked | None = None

    for s, query, sort_obj, offline_url in built:
        label = s.get("label")
        if any(g.get("type") == "weight" for g in query.get("stats", [])):
            results_out.append(
                {
                    "label": label,
                    "url": offline_url,
                    "listingsChecked": False,
                    "cached": False,
                    "requiresBrowserLogin": True,
                    "error": (
                        "Anonymous GGG trade2 live API rejects 'weight' stat groups ('Query is too complex'). "
                        "This tool stays strictly anonymous (no POESESSID): open the prefilled official URL in your "
                        "logged-in browser, or use 2-3 tiered 'and' searches in live mode."
                    ),
                }
            )
            continue

        cache_key = json.dumps(
            {"league": league, "query": query, "sort": sort_obj, "fetchLimit": fetch_limit},
            sort_keys=True,
            separators=(",", ":"),
        )
        cached = cache.get_query(cache_key, ttl_sec)
        if cached is not None:
            any_checked = True
            entry = dict(cached)
            entry["label"] = label
            entry["cached"] = True
            # Refresh ageHours relative to current time on cache hit
            now_ts = time.time()
            if isinstance(entry.get("items"), list):
                refreshed_items = []
                for it in entry["items"]:
                    it_copy = dict(it)
                    it_copy["ageHours"] = parse_iso_age_hours(it_copy.get("indexed"), now=now_ts)
                    refreshed_items.append(it_copy)
                entry["items"] = refreshed_items
                entry["priceSummary"] = summarize_prices(
                    refreshed_items, rate_info.get("chaosPerDivine") if rate_info else None
                )
            results_out.append(entry)
            continue

        if circuit_tripped is not None:
            results_out.append(
                {
                    "label": label,
                    "url": offline_url,
                    "listingsChecked": False,
                    "cached": False,
                    "rateLimited": True,
                    "reason": circuit_tripped.reason,
                    "retryAfterSeconds": circuit_tripped.retry_after,
                    "note": "Skipped live query because GGG rate-limit circuit breaker is active; use prefilled URL.",
                }
            )
            continue

        try:
            search_res = ggg_http_json(
                f"https://www.pathofexile.com/api/trade2/search/poe2/{league_enc}",
                policy="search",
                limiter=limiter,
                payload={"query": query, "sort": sort_obj},
            )
            qid = search_res.get("id") or ""
            live_url = f"https://pathofexile2.com/trade/search/poe2/{league_enc}/{qid}" if qid else offline_url
            ids = (search_res.get("result") or [])[:fetch_limit]
            items: list[dict[str, Any]] = []
            now_ts = time.time()
            if ids:
                id_param = ",".join(ids)
                fetch_res = ggg_http_json(
                    f"https://www.pathofexile.com/api/trade2/fetch/{id_param}?query={qid}&realm=poe2",
                    policy="fetch",
                    limiter=limiter,
                )
                items = [summarize_listing(ent, chaos_rates, now=now_ts) for ent in fetch_res.get("result", [])]
                if chaos_rates and sort_obj == {"price": "asc"}:
                    items.sort(key=lambda x: x["chaosEquivalent"] if x["chaosEquivalent"] is not None else float("inf"))

            payload = {
                "label": label,
                "url": live_url,
                "listingsChecked": True,
                "cached": False,
                "checkedAtUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
                "total": search_res.get("total", 0),
                "fetched": len(items),
                "priceSummary": summarize_prices(items, rate_info.get("chaosPerDivine") if rate_info else None),
                "items": items,
            }
            cache.put_query(cache_key, payload)
            any_checked = True
            results_out.append(payload)
        except RateLimitBlocked as blk:
            circuit_tripped = blk
            results_out.append(
                {
                    "label": label,
                    "url": offline_url,
                    "listingsChecked": False,
                    "cached": False,
                    "rateLimited": True,
                    "reason": blk.reason,
                    "retryAfterSeconds": blk.retry_after,
                    "note": str(blk),
                }
            )
        except Exception as exc:
            results_out.append(
                {
                    "label": label,
                    "url": offline_url,
                    "listingsChecked": False,
                    "cached": False,
                    "error": str(exc),
                }
            )

    response: dict[str, Any] = {
        "league": league,
        "mode": "live",
        "listingsChecked": any_checked,
        "searches": results_out,
        "rateLimitStatus": limiter.get_status(),
    }
    if rate_info:
        response["currencyRates"] = {
            "source": rate_info.get("source"),
            "fetchedAtUtc": rate_info.get("fetchedAtUtc"),
            "chaosPerDivine": rate_info.get("chaosPerDivine"),
            "exaltedPerDivine": rate_info.get("exaltedPerDivine"),
            "stale": bool(rate_info.get("stale", False)),
        }
    return response


def min_raw_for_20_catalyst(target_need: int) -> int:
    if target_need <= 0:
        return 0
    raw = math.ceil(target_need / 1.2)
    while math.floor(raw * 1.2) < target_need:
        raw += 1
    return raw


def calculate_balance(arguments: dict[str, Any]) -> dict[str, Any]:
    """Pure-local PoE2 resistance, life, and attribute balancing calculator (0 network requests)."""
    if not isinstance(arguments, dict):
        raise ValueError("balance input must be an object.")
    current = arguments.get("current")
    if not isinstance(current, dict):
        raise ValueError("current must be an object with fire/cold/lightning/chaos resistances.")

    res_keys = ("fire", "cold", "lightning", "chaos")
    stat_keys = ("life", "str", "dex", "int")

    target_in = arguments.get("target") or {}
    target = {k: int(assert_finite_number(target_in.get(k, 75), f"target.{k}")) for k in res_keys}

    base_res = {k: int(assert_finite_number(current.get(k, 0), f"current.{k}")) for k in res_keys}
    base_stats = {
        k: int(assert_finite_number(current[k], f"current.{k}"))
        for k in stat_keys
        if current.get(k) is not None
    }

    def sum_items(items: Any, label: str) -> tuple[dict[str, int], dict[str, int]]:
        r_sum = {k: 0 for k in res_keys}
        s_sum = {k: 0 for k in stat_keys}
        if items is None:
            return r_sum, s_sum
        if not isinstance(items, list):
            raise ValueError(f"{label} must be an array.")
        for idx, it in enumerate(items):
            if not isinstance(it, dict):
                raise ValueError(f"{label}[{idx}] must be an object.")
            for k in res_keys:
                if it.get(k) is not None:
                    val = int(assert_finite_number(it[k], f"{label}[{idx}].{k}"))
                    if k == "chaos" and it.get("chaosCatalyst20"):
                        val = math.floor(val * 1.2)
                    r_sum[k] += val
            for k in stat_keys:
                if it.get(k) is not None:
                    s_sum[k] += int(assert_finite_number(it[k], f"{label}[{idx}].{k}"))
        return r_sum, s_sum

    rem_res, rem_stats = sum_items(arguments.get("remove"), "remove")
    add_res, add_stats = sum_items(arguments.get("add"), "add")

    after_swap_res = {k: base_res[k] - rem_res[k] + add_res[k] for k in res_keys}
    stat_deltas = {k: add_stats[k] - rem_stats[k] for k in stat_keys}

    rune_slots = int(assert_finite_number(arguments.get("runeSlots", 0), "runeSlots"))
    if rune_slots < 0 or rune_slots > 10:
        raise ValueError("runeSlots must be between 0 and 10.")
    rune_value = int(assert_finite_number(arguments.get("runeValue", 18), "runeValue"))

    fixed = arguments.get("fixedRunes")
    candidate_allocs: list[tuple[int, int, int]] = []
    if fixed is not None:
        if not isinstance(fixed, dict):
            raise ValueError("fixedRunes must be an object.")
        candidate_allocs.append(
            (
                int(assert_finite_number(fixed.get("fire", 0), "fixedRunes.fire")),
                int(assert_finite_number(fixed.get("cold", 0), "fixedRunes.cold")),
                int(assert_finite_number(fixed.get("lightning", 0), "fixedRunes.lightning")),
            )
        )
    else:
        for f_n in range(rune_slots + 1):
            for c_n in range(rune_slots - f_n + 1):
                l_n = rune_slots - f_n - c_n
                candidate_allocs.append((f_n, c_n, l_n))

    scored: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
    for f_n, c_n, l_n in candidate_allocs:
        final_res = {
            "fire": after_swap_res["fire"] + f_n * rune_value,
            "cold": after_swap_res["cold"] + c_n * rune_value,
            "lightning": after_swap_res["lightning"] + l_n * rune_value,
            "chaos": after_swap_res["chaos"],
        }
        need = {k: max(0, target[k] - final_res[k]) for k in res_keys}
        total_ele_need = need["fire"] + need["cold"] + need["lightning"]
        max_single_ele_need = max(need["fire"], need["cold"], need["lightning"])
        min_surplus = min(final_res[k] - target[k] for k in ("fire", "cold", "lightning"))
        # Prefer smallest total ele deficit, then smallest max single ele deficit, then highest min surplus
        score = (total_ele_need, max_single_ele_need, -min_surplus)
        scored.append(
            (
                score,
                {
                    "runes": {"fire": f_n, "cold": c_n, "lightning": l_n},
                    "finalUncapped": final_res,
                    "allCapped": all(final_res[k] >= target[k] for k in res_keys),
                    "remainingNeed": need,
                    "remainingNeedChaosRawWith20Catalyst": min_raw_for_20_catalyst(need["chaos"]),
                },
            )
        )

    scored.sort(key=lambda x: x[0])
    best = scored[0][1]

    final_stats = {k: base_stats[k] + stat_deltas[k] for k in base_stats}
    out: dict[str, Any] = {
        "target": target,
        "afterSwapBeforeRunes": after_swap_res,
        "best": best,
        "statDeltas": stat_deltas,
        "finalStats": final_stats,
    }
    if len(scored) > 1:
        out["alternatives"] = [item for _, item in scored[1:4]]
    return out


CATALOG_URLS: dict[str, str] = {
    "en_stats": "https://www.pathofexile.com/api/trade2/data/stats",
    "en_items": "https://www.pathofexile.com/api/trade2/data/items",
    "tw_stats": "https://pathofexile.tw/api/trade2/data/stats",
    "tw_items": "https://pathofexile.tw/api/trade2/data/items",
}

DOMAIN_PRIORITY: dict[str, int] = {
    "explicit": 0,
    "pseudo": 1,
    "implicit": 2,
    "fractured": 3,
    "desecrated": 4,
    "crafted": 5,
    "enchant": 6,
    "rune": 7,
}

ITEM_CLASS_TO_CATEGORY: dict[str, str] = {
    "rings": "ring",
    "belts": "belt",
    "amulets": "amulet",
    "boots": "boots",
    "gloves": "gloves",
    "helmets": "helmet",
    "body armours": "body_armour",
    "shields": "shield",
    "two hand swords": "two_hand_sword",
    "one hand swords": "one_hand_sword",
    "jewels": "jewel",
    "charms": "charm",
    "戒指": "ring",
    "腰帶": "belt",
    "項鍊": "amulet",
    "鞋子": "boots",
    "手套": "gloves",
    "頭部": "helmet",
    "胸甲": "body_armour",
    "盾": "shield",
    "雙手劍": "two_hand_sword",
    "單手劍": "one_hand_sword",
    "珠寶": "jewel",
    "護符": "charm",
}

RARITY_MAP: dict[str, str] = {
    "normal": "normal",
    "magic": "magic",
    "rare": "rare",
    "unique": "unique",
    "普通": "normal",
    "魔法": "magic",
    "稀有": "rare",
    "傳奇": "unique",
}

MOD_TAG_DOMAIN_MAP: dict[str, str] = {
    "implicit": "implicit",
    "fractured": "fractured",
    "desecrated": "desecrated",
    "crafted": "crafted",
    "enchant": "enchant",
    "rune": "rune",
    "augmented": "rune",
    "固定": "implicit",
    "破裂": "fractured",
    "褻瀆": "desecrated",
    "工藝": "crafted",
    "附魔": "enchant",
    "符文": "rune",
}

ALT_RANGE_RE = re.compile(r"\(\s*[-+]?\d+(?:\.\d+)?\s*[-–—]\s*[-+]?\d+(?:\.\d+)?\s*\)")
MOD_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
MOD_TRAILING_TAG_RE = re.compile(r"\s*\(([^()]+)\)\s*$")


def has_non_ascii(text: str) -> bool:
    return any(ord(ch) > 127 for ch in text)


def normalize_mod_template(text: str) -> str:
    """Convert a concrete mod line or official template into a canonical matching key."""
    cleaned = clean_mod_text(text)
    cleaned = ALT_RANGE_RE.sub("", cleaned)
    cleaned = MOD_NUM_RE.sub("#", cleaned)
    # Remove +/- immediately before # (e.g., '+#%' vs '#%') and collapse whitespace
    cleaned = re.sub(r"[+\-]\s*#", "#", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    # For CJK text, remove spaces around punctuation/# so '增加 #% 幽影' matches '增加#%幽影'
    if has_non_ascii(cleaned):
        cleaned = re.sub(r"\s+", "", cleaned)
    return cleaned


class CatalogCache:
    """72-hour local disk cache for GGG official static trade2 stats and items catalogs."""

    def __init__(self, cache_dir: Path):
        self.catalog_dir = cache_dir / "catalog"

    def _path(self, name: str) -> Path:
        return self.catalog_dir / f"{name}.json"

    def get(self, name: str, refresh: bool = False) -> dict[str, Any]:
        if name not in CATALOG_URLS:
            raise ValueError(f"Unknown catalog: {name}")
        path = self._path(name)
        now = time.time()
        if not refresh and path.exists():
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if now - float(cached.get("cachedAt", 0)) <= CATALOG_CACHE_TTL_SEC and "result" in cached:
                    return cached
            except (OSError, ValueError):
                pass

        req = urllib.request.Request(
            CATALOG_URLS[name],
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            # Graceful fallback to stale cache if offline
            if path.exists():
                try:
                    cached = json.loads(path.read_text(encoding="utf-8"))
                    if "result" in cached:
                        cached["stale"] = True
                        return cached
                except (OSError, ValueError):
                    pass
            raise RuntimeError(f"Failed to fetch catalog '{name}': {exc}") from exc

        record = {
            "name": name,
            "cachedAt": now,
            "fetchedAtUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            "result": raw.get("result", []),
        }
        self.catalog_dir.mkdir(parents=True, exist_ok=True)
        try:
            tmp_fd, tmp_name = tempfile.mkstemp(dir=str(self.catalog_dir), prefix=f".{name}-", suffix=".tmp")
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fp:
                json.dump(record, fp, ensure_ascii=False)
            os.replace(tmp_name, path)
        except OSError:
            pass
        return record

    def list_cached_names(self) -> list[str]:
        if not self.catalog_dir.exists():
            return []
        return sorted(p.stem for p in self.catalog_dir.glob("*.json"))


def lookup_catalog(arguments: dict[str, Any]) -> dict[str, Any]:
    """Search official GGG trade2 stats and items catalogs (72h local cache, 0 trade search quota)."""
    if not isinstance(arguments, dict):
        raise ValueError("lookup input must be an object.")
    stat_q = str(arguments.get("stat") or "").strip()
    item_q = str(arguments.get("item") or "").strip()
    if not stat_q and not item_q:
        raise ValueError("Provide at least 'stat' or 'item' search text.")

    domain_filter = str(arguments.get("domain") or "").strip().lower()
    lang = str(arguments.get("lang") or "auto").strip().lower()
    if lang not in ("auto", "en", "tw", "both"):
        raise ValueError("lang must be 'auto', 'en', 'tw', or 'both'.")
    limit = int(assert_finite_number(arguments.get("limit", 15), "limit"))
    limit = max(1, min(50, limit))
    refresh = bool(arguments.get("refresh", False))

    need_tw = lang in ("tw", "both") or has_non_ascii(stat_q) or has_non_ascii(item_q)
    catalog = CatalogCache(get_cache_dir())
    out: dict[str, Any] = {}

    if stat_q:
        en_stats = catalog.get("en_stats", refresh=refresh)
        tw_by_id: dict[str, str] = {}
        if need_tw:
            try:
                tw_stats = catalog.get("tw_stats", refresh=refresh)
                for g in tw_stats.get("result", []):
                    for e in g.get("entries", []):
                        if e.get("id") and e.get("text"):
                            tw_by_id[e["id"]] = str(e["text"])
            except Exception as exc:
                out["twStatsWarning"] = str(exc)

        alias_by_id = {v: k for k, v in STAT_ALIASES.items()}
        tokens = [t for t in re.split(r"\s+", stat_q.lower()) if t]
        scored: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
        for g in en_stats.get("result", []):
            dom = str(g.get("id") or g.get("label") or "").lower()
            if domain_filter and dom != domain_filter:
                continue
            for e in g.get("entries", []):
                eid = str(e.get("id") or "")
                txt_en = str(e.get("text") or "")
                txt_tw = tw_by_id.get(eid, "")
                alias = alias_by_id.get(eid, "")
                hay = f"{txt_en} {txt_tw} {eid} {alias}".lower()
                if all(tok in hay for tok in tokens):
                    q_low = stat_q.lower()
                    exact_rank = 0 if (q_low == txt_en.lower() or q_low == txt_tw.lower() or q_low == eid.lower() or q_low == alias.lower()) else 1
                    dom_rank = DOMAIN_PRIORITY.get(dom, 99)
                    row: dict[str, Any] = {
                        "id": eid,
                        "domain": dom,
                        "textEn": txt_en,
                    }
                    if txt_tw:
                        row["textTw"] = txt_tw
                    if alias:
                        row["alias"] = alias
                    scored.append(((exact_rank, dom_rank, len(txt_en)), row))
        scored.sort(key=lambda x: x[0])
        out["stats"] = [r for _, r in scored[:limit]]
        out["statsTotalMatched"] = len(scored)

    if item_q:
        en_items = catalog.get("en_items", refresh=refresh)
        tokens = [t for t in re.split(r"\s+", item_q.lower()) if t]

        def search_items(cat_data: dict[str, Any]) -> list[dict[str, Any]]:
            hits: list[tuple[tuple[int, int], dict[str, Any]]] = []
            for g in cat_data.get("result", []):
                cat_id = str(g.get("id") or "")
                for e in g.get("entries", []):
                    btype = str(e.get("type") or "")
                    uname = str(e.get("name") or "")
                    txt = str(e.get("text") or btype)
                    hay = f"{uname} {btype} {txt}".lower()
                    if all(tok in hay for tok in tokens):
                        q_low = item_q.lower()
                        exact_rank = 0 if (q_low == btype.lower() or q_low == uname.lower() or q_low == txt.lower()) else 1
                        is_unique = bool((e.get("flags") or {}).get("unique", False))
                        row: dict[str, Any] = {
                            "group": cat_id,
                            "baseType": btype,
                            "text": txt,
                            "unique": is_unique,
                        }
                        if uname:
                            row["uniqueName"] = uname
                        hits.append(((exact_rank, len(txt)), row))
            hits.sort(key=lambda x: x[0])
            return [r for _, r in hits[:limit]]

        out["itemsEn"] = search_items(en_items)
        if need_tw:
            try:
                tw_items = catalog.get("tw_items", refresh=refresh)
                out["itemsTw"] = search_items(tw_items)
            except Exception as exc:
                out["twItemsWarning"] = str(exc)

    return out


def _build_template_index(
    en_stats: dict[str, Any], tw_stats: dict[str, Any] | None
) -> dict[tuple[str, str], list[dict[str, str]]]:
    """Map (domain, normalized_template) -> list of stat entries."""
    tw_by_id: dict[str, str] = {}
    if tw_stats:
        for g in tw_stats.get("result", []):
            for e in g.get("entries", []):
                if e.get("id") and e.get("text"):
                    tw_by_id[str(e["id"])] = str(e["text"])

    index: dict[tuple[str, str], list[dict[str, str]]] = {}
    for g in en_stats.get("result", []):
        dom = str(g.get("id") or "").lower()
        for e in g.get("entries", []):
            eid = str(e.get("id") or "")
            txt_en = str(e.get("text") or "")
            txt_tw = tw_by_id.get(eid, "")
            entry = {"id": eid, "domain": dom, "textEn": txt_en, "textTw": txt_tw}
            if txt_en:
                key_en = (dom, normalize_mod_template(txt_en))
                index.setdefault(key_en, []).append(entry)
            if txt_tw:
                key_tw = (dom, normalize_mod_template(txt_tw))
                index.setdefault(key_tw, []).append(entry)
    return index


def _scale_stat_min(val: float, factor: float) -> int | float:
    if val <= 0:
        return val
    scaled = val * factor
    if float(val).is_integer():
        return max(1, math.floor(scaled))
    return round(scaled, 1)


def parse_clipboard_item(arguments: dict[str, Any]) -> dict[str, Any]:
    """Parse PoE2 Ctrl+C item text (EN or TW) into official stat IDs and 3-tier price-check queries."""
    if not isinstance(arguments, dict):
        raise ValueError("parse input must be an object.")
    raw_text = str(arguments.get("text") or "").strip()
    if not raw_text:
        raise ValueError("Provide non-empty PoE2 item 'text'.")

    league = str(arguments.get("league") or "").strip() or DEFAULT_LEAGUE
    override_base = str(arguments.get("baseType") or "").strip()
    override_cat = str(arguments.get("category") or "").strip()
    refresh = bool(arguments.get("refresh", False))

    text_is_tw = has_non_ascii(raw_text)
    catalog = CatalogCache(get_cache_dir())
    en_stats = catalog.get("en_stats", refresh=refresh)
    tw_stats = None
    if text_is_tw:
        try:
            tw_stats = catalog.get("tw_stats", refresh=refresh)
        except Exception:
            tw_stats = None
    tmpl_index = _build_template_index(en_stats, tw_stats)

    blocks = [
        [ln.strip() for ln in blk.splitlines() if ln.strip()]
        for blk in re.split(r"(?m)^\s*-{4,}\s*$", raw_text)
    ]
    blocks = [b for b in blocks if b]

    item_class = ""
    rarity = ""
    name = ""
    base_type = ""
    ilvl: int | None = None
    corrupted = False
    mirrored = False
    mod_candidates: list[tuple[str, str]] = []

    skip_prefixes = (
        "item class:",
        "物品類別:",
        "rarity:",
        "稀有度:",
        "item level:",
        "物品等級:",
        "requirements:",
        "需求:",
        "level:",
        "等級:",
        "str:",
        "dex:",
        "int:",
        "力量:",
        "敏捷:",
        "智慧:",
        "quality:",
        "品質:",
        "sockets:",
        "插槽:",
        "armour:",
        "evasion",
        "energy shield:",
        "护甲:",
        "護甲:",
        "閃避",
        "能量護盾:",
        "physical damage:",
        "elemental damage:",
        "critical",
        "attacks per second:",
        "weapon range:",
        "note:",
        "備註:",
        "limited to:",
        "限制:",
        "place into",
        "右鍵",
        "可鑲嵌",
        "stack size:",
        "堆疊數量:",
        "charm slots:",
        "護符欄位:",
    )

    for b_idx, lines in enumerate(blocks):
        if b_idx == 0:
            header_names: list[str] = []
            for ln in lines:
                low = ln.lower()
                if low.startswith("item class:") or ln.startswith("物品類別:"):
                    item_class = ln.split(":", 1)[1].strip()
                elif low.startswith("rarity:") or ln.startswith("稀有度:"):
                    r_raw = ln.split(":", 1)[1].strip().lower()
                    rarity = RARITY_MAP.get(r_raw, r_raw)
                else:
                    header_names.append(ln)
            if len(header_names) >= 2:
                name = header_names[0]
                base_type = header_names[1]
            elif len(header_names) == 1:
                base_type = header_names[0]
            continue

        # Skip pure requirements/flavor/status blocks
        first_low = lines[0].lower()
        if first_low.startswith("requirements:") or lines[0].startswith("需求:"):
            continue

        for ln in lines:
            low = ln.lower()
            if low in ("corrupted", "已汙染", "已污染"):
                corrupted = True
                continue
            if low in ("mirrored", "已複製", "已复制"):
                mirrored = True
                continue
            if low in ("unidentified", "未鑑定", "未鉴定"):
                continue
            m_ilvl = re.match(r"^(?:item level|物品等級|物品等级)\s*[:：]\s*(\d+)", ln, re.IGNORECASE)
            if m_ilvl:
                ilvl = int(m_ilvl.group(1))
                continue
            if any(low.startswith(p) or ln.startswith(p) for p in skip_prefixes):
                continue

            domain = "explicit"
            body = ln
            m_tag = MOD_TRAILING_TAG_RE.search(body)
            if m_tag:
                tag_key = m_tag.group(1).strip().lower()
                if tag_key in MOD_TAG_DOMAIN_MAP:
                    domain = MOD_TAG_DOMAIN_MAP[tag_key]
                    body = body[: m_tag.start()].strip()
            mod_candidates.append((domain, body))

    parsed_mods: list[dict[str, Any]] = []
    unmatched_mods: list[str] = []

    for dom, raw_mod in mod_candidates:
        no_range = ALT_RANGE_RE.sub("", raw_mod)
        nums = [float(x) if "." in x else int(x) for x in MOD_NUM_RE.findall(no_range)]
        key = normalize_mod_template(raw_mod)
        hits = tmpl_index.get((dom, key))
        if not hits and dom == "explicit":
            # Also try implicit / desecrated / fractured fallback if clipboard omitted tag
            for alt_dom in ("desecrated", "fractured", "implicit", "crafted"):
                hits = tmpl_index.get((alt_dom, key))
                if hits:
                    break
        if hits:
            best = hits[0]
            avg_val = round(sum(nums) / len(nums), 2) if nums else None
            entry: dict[str, Any] = {
                "raw": raw_mod,
                "statId": best["id"],
                "domain": best["domain"],
                "textEn": best["textEn"],
                "values": nums,
                "avgValue": avg_val,
            }
            if best.get("textTw"):
                entry["textTw"] = best["textTw"]
            parsed_mods.append(entry)
        else:
            unmatched_mods.append(raw_mod)

    # Determine category / baseType for international server query
    effective_category = override_cat or ITEM_CLASS_TO_CATEGORY.get(item_class.lower(), "") or ITEM_CLASS_TO_CATEGORY.get(item_class, "")
    effective_base = override_base or (base_type if base_type and not has_non_ascii(base_type) else "")
    effective_unique = name if (rarity == "unique" and name and not has_non_ascii(name)) else ""

    # Build 3-tier price-check queries (Loose -20%, Mid -10%, Tight -3%/exact), strictly `and` groups (no weight!)
    tier_specs = [
        ("Tier 1 - Loose (-20% rolls)", 0.80),
        ("Tier 2 - Mid (-10% rolls)", 0.90),
        ("Tier 3 - Tight (near-exact)", 0.97),
    ]
    numeric_mods = [m for m in parsed_mods if m.get("avgValue") is not None and m["domain"] in ("explicit", "fractured", "desecrated", "implicit")]
    searches: list[dict[str, Any]] = []
    for label, factor in tier_specs:
        s_obj: dict[str, Any] = {"label": label}
        if effective_unique:
            s_obj["uniqueName"] = effective_unique
        elif effective_base:
            s_obj["baseType"] = effective_base
        elif effective_category:
            s_obj["category"] = effective_category
        if rarity == "unique":
            s_obj["rarity"] = "unique"
        elif rarity in ("rare", "magic") and not effective_base:
            s_obj["rarity"] = rarity
        # Never lock ilvl on already-corrupted items (avoids over-filtering like PoE Overlay II)
        stats_list = []
        for m in numeric_mods:
            min_v = _scale_stat_min(float(m["avgValue"]), factor)
            st_entry: dict[str, Any] = {"stat": m["statId"], "min": min_v}
            if m["domain"] in VARIANT_DOMAINS:
                st_entry["includeVariants"] = False
            stats_list.append(st_entry)
        if stats_list:
            s_obj["stats"] = stats_list
        searches.append(s_obj)

    suggested_payload = {
        "league": league,
        "mode": "live",
        "fetchLimit": 10,
        "searches": searches,
    }
    preview_links = [
        {"label": s["label"], "url": encode_trade_url(league, build_trade_query(s))}
        for s in searches
    ]

    result: dict[str, Any] = {
        "parsed": {
            "itemClass": item_class,
            "rarity": rarity,
            "name": name,
            "baseType": base_type,
            "ilvl": ilvl,
            "corrupted": corrupted,
            "mirrored": mirrored,
            "mods": parsed_mods,
            "unmatchedMods": unmatched_mods,
        },
        "suggestedPriceCheck": suggested_payload,
        "offlinePreviewLinks": preview_links,
    }
    if text_is_tw and not effective_base and not effective_unique:
        result["note"] = (
            "Detected non-ASCII base/unique name; pass --base-type '<English Base>' (find via `lookup --item`) "
            "for exact International-server base matching."
        )
    return result


def get_tool_status(arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    args = arguments or {}
    league = str(args.get("league") or "").strip() or DEFAULT_LEAGUE
    refresh_rates = bool(args.get("refreshRates", False))
    cache_dir = get_cache_dir()
    limiter = RateLimiter(cache_dir)
    cache = DiskCache(cache_dir)
    catalog = CatalogCache(cache_dir)
    rates = cache.get_currency_rates(league, refresh=refresh_rates) if refresh_rates or cache.currency_path.exists() else None
    return {
        "cacheDir": str(cache_dir),
        "cachedQueryCount": cache.count_cached_queries(),
        "cachedCatalogs": catalog.list_cached_names(),
        "rateLimit": limiter.get_status(),
        "currencyRates": rates,
    }


MCP_TOOLS = [
    {
        "name": "poe2_trade_search",
        "description": (
            f"Build PoE2 1.0.0 official trade links (mode='links', default, 0 HTTP requests) or "
            f"safely check live listings (mode='live', max {MAX_LIVE_SEARCHES} searches/call, strict "
            f"rate-limit header guard, caching, automatic fallback to links on 429/403). "
            f"Default league: {DEFAULT_LEAGUE}. {INSTRUCTIONS}"
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["searches"],
            "properties": {
                "league": {"type": "string", "description": f"League name (default: {DEFAULT_LEAGUE})."},
                "mode": {"type": "string", "enum": ["links", "live"], "default": "links"},
                "fetchLimit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_LIVE_FETCH_LIMIT,
                    "default": DEFAULT_LIVE_FETCH_LIMIT,
                },
                "cacheTtlSeconds": {
                    "type": "integer",
                    "minimum": MIN_CACHE_TTL_SEC,
                    "maximum": MAX_CACHE_TTL_SEC,
                    "default": DEFAULT_CACHE_TTL_SEC,
                },
                "includeRates": {"type": "boolean", "default": True},
                "searches": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_LINKS_SEARCHES,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "label": {"type": "string"},
                            "category": {
                                "type": "string",
                                "description": "Alias (ring, belt, amulet, boots, gloves, helmet, body_armour, shield, two_hand_sword, one_hand_sword, jewel, charm) or official category ID.",
                            },
                            "baseType": {"type": "string"},
                            "uniqueName": {"type": "string"},
                            "rarity": {"type": "string", "enum": list(RARITY_OPTIONS)},
                            "status": {"type": "string", "enum": list(STATUS_OPTIONS), "default": "available"},
                            "corrupted": {"type": "boolean"},
                            "mirrored": {"type": "boolean"},
                            "fractured_item": {"type": "boolean"},
                            "desecrated": {"type": "boolean"},
                            "crafted": {"type": "boolean"},
                            "sanctified": {"type": "boolean"},
                            "identified": {"type": "boolean"},
                            "ilvl": {
                                "type": "object",
                                "properties": {"min": {"type": "number"}, "max": {"type": "number"}},
                            },
                            "quality": {
                                "type": "object",
                                "properties": {"min": {"type": "number"}, "max": {"type": "number"}},
                            },
                            "requirements": {
                                "type": "object",
                                "description": "Attribute/level requirement bounds: level/lvl, str, dex, int.",
                                "additionalProperties": {
                                    "type": "object",
                                    "properties": {"min": {"type": "number"}, "max": {"type": "number"}},
                                },
                            },
                            "equipment": {
                                "type": "object",
                                "description": "Equipment stat bounds: armour/ar, evasion/ev, es, dps, pdps, edps, aps, crit, spirit, rune_sockets, total_augment_sockets.",
                                "additionalProperties": {
                                    "type": "object",
                                    "properties": {"min": {"type": "number"}, "max": {"type": "number"}},
                                },
                            },
                            "stats": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "required": ["stat"],
                                    "additionalProperties": False,
                                    "properties": {
                                        "stat": {
                                            "type": "string",
                                            "description": "Alias (life, fire_resistance, cold_resistance, lightning_resistance, chaos_resistance, elemental_resistance, movement_speed, strength, dexterity, intelligence, charm_slots, melee_skills, armour_applies_to_elemental, attack_phys, attack_cold, attack_fire, attack_lightning, attack_speed) or official stat ID.",
                                        },
                                        "min": {"type": "number"},
                                        "max": {"type": "number"},
                                        "weight": {"type": "number"},
                                        "includeVariants": {
                                            "type": "boolean",
                                            "description": "Expand explicit.stat_X into explicit+fractured+desecrated count>=1 group.",
                                        },
                                    },
                                },
                            },
                            "statGroups": {
                                "type": "array",
                                "description": "Additional stat groups (count/weight/not/if/and) or presets ('any_attack_flat', 'phys_or_cold_attack_flat').",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "preset": {"type": "string", "enum": list(STAT_GROUP_PRESETS.keys())},
                                        "type": {"type": "string", "enum": list(GROUP_TYPES)},
                                        "min": {"type": "number"},
                                        "max": {"type": "number"},
                                        "filters": {
                                            "type": "array",
                                            "items": {
                                                "type": "object",
                                                "required": ["stat"],
                                                "properties": {
                                                    "stat": {"type": "string"},
                                                    "min": {"type": "number"},
                                                    "max": {"type": "number"},
                                                    "weight": {"type": "number"},
                                                    "includeVariants": {"type": "boolean"},
                                                },
                                            },
                                        },
                                    },
                                },
                            },
                            "price": {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "min": {"type": "number", "minimum": 0},
                                    "max": {"type": "number", "minimum": 0},
                                    "currency": {"type": "string"},
                                },
                            },
                            "indexed": {"type": "string", "enum": list(INDEXED_OPTIONS)},
                            "collapse": {"type": "boolean"},
                            "sort": {
                                "type": "object",
                                "additionalProperties": {"type": "string", "enum": list(SORT_ORDERS)},
                            },
                        },
                    },
                },
            },
        },
    },
    {
        "name": "poe2_balance_calc",
        "description": (
            "Pure-local PoE2 gear balancing calculator (0 network requests). Computes exact uncapped "
            "resistances, optimal rune allocation across Fire/Cold/Lightning rune slots, life/attribute "
            "deltas, and minimum remaining thresholds (including 20% Chaos catalyst raw values)."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["current"],
            "properties": {
                "current": {
                    "type": "object",
                    "description": "Current uncapped permanent resistances and optional life/str/dex/int.",
                    "properties": {
                        "fire": {"type": "number"},
                        "cold": {"type": "number"},
                        "lightning": {"type": "number"},
                        "chaos": {"type": "number"},
                        "life": {"type": "number"},
                        "str": {"type": "number"},
                        "dex": {"type": "number"},
                        "int": {"type": "number"},
                    },
                },
                "target": {
                    "type": "object",
                    "properties": {
                        "fire": {"type": "number"},
                        "cold": {"type": "number"},
                        "lightning": {"type": "number"},
                        "chaos": {"type": "number"},
                    },
                },
                "remove": {"type": "array", "items": {"type": "object"}},
                "add": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "description": "Item stats; set chaosCatalyst20=true to apply floor(chaos * 1.2).",
                    },
                },
                "runeSlots": {"type": "integer", "minimum": 0, "maximum": 10, "default": 0},
                "runeValue": {"type": "number", "default": 18},
                "fixedRunes": {
                    "type": "object",
                    "properties": {
                        "fire": {"type": "integer"},
                        "cold": {"type": "integer"},
                        "lightning": {"type": "integer"},
                    },
                },
            },
        },
    },
    {
        "name": "poe2_trade_status",
        "description": (
            "Inspect local GGG rate-limit window budgets, active cooldown timers, query cache count, "
            "cached static catalogs, and cached poe.ninja currency rates (0 GGG requests)."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "league": {"type": "string"},
                "refreshRates": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "poe2_trade_lookup",
        "description": (
            "Search cached official PoE2 trade2 stat IDs and item base/unique names (EN + TW joined by exact stat ID, "
            "72h disk cache, 0 trade search rate-limit quota)."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "stat": {"type": "string", "description": "Stat keyword in English or Traditional Chinese."},
                "item": {"type": "string", "description": "Item base or unique name keyword."},
                "domain": {"type": "string", "description": "Optional stat domain filter (explicit, pseudo, implicit, fractured, desecrated)."},
                "lang": {"type": "string", "enum": ["auto", "en", "tw", "both"], "default": "auto"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 15},
                "refresh": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "poe2_parse_item",
        "description": (
            "Parse PoE2 Ctrl+C clipboard item text (English or Traditional Chinese, including Alt-inspect ranges) "
            "into official stat IDs and ready-to-run 3-tier price-check queries."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["text"],
            "properties": {
                "text": {"type": "string", "description": "Raw item text copied from PoE2 (Ctrl+C)."},
                "league": {"type": "string"},
                "baseType": {"type": "string", "description": "Optional English baseType override for TW clipboard text."},
                "category": {"type": "string", "description": "Optional category override."},
                "refresh": {"type": "boolean", "default": False},
            },
        },
    },
]


def dispatch_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "poe2_trade_search":
        return run_trade_search(arguments)
    if name == "poe2_balance_calc":
        return calculate_balance(arguments)
    if name == "poe2_trade_status":
        return get_tool_status(arguments)
    if name == "poe2_trade_lookup":
        return lookup_catalog(arguments)
    if name == "poe2_parse_item":
        return parse_clipboard_item(arguments)
    raise ValueError(f"Unknown tool: {name}")


def serve_mcp() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        response: dict[str, Any] = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
        except ValueError:
            response["error"] = {"code": -32700, "message": "Parse error"}
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if (
            not isinstance(request, dict)
            or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)
        ):
            response["error"] = {"code": -32600, "message": "Invalid request"}
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if "id" not in request:
            # Notification (e.g. notifications/initialized) - no response
            continue
        response["id"] = request["id"]
        method = request["method"]
        params = request.get("params") or {}

        if method == "initialize":
            proto = params.get("protocolVersion")
            if proto not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
                proto = "2025-11-25"
            response["result"] = {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "poe2-trade", "version": "2.0.0"},
                "instructions": INSTRUCTIONS,
            }
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {"tools": MCP_TOOLS}
        elif method == "tools/call":
            try:
                tname = params.get("name")
                targs = params.get("arguments") or {}
                data = dispatch_tool(str(tname), targs)
                response["result"] = {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
                }
            except Exception as exc:
                response["result"] = {
                    "isError": True,
                    "content": [{"type": "text", "text": str(exc)}],
                }
        else:
            response["error"] = {"code": -32601, "message": f"Method not found: {method}"}

        sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


def read_json_input(json_str: str | None, file_path: str | None) -> dict[str, Any]:
    if json_str is not None:
        raw = json_str
    elif file_path is not None:
        raw = Path(file_path).read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    raw = raw.strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Input JSON must be an object.")
    return data


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass
    parser = argparse.ArgumentParser(
        description="PoE2 1.0.0 trade search, rate-limited live checker, and gear balance calculator."
    )
    parser.add_argument("--mcp", action="store_true", help="Run as a stdio JSON-RPC 2.0 MCP server.")
    parser.add_argument(
        "command",
        nargs="?",
        default="search",
        choices=("search", "balance", "status", "lookup", "parse"),
        help="CLI command (default: search, reads JSON from stdin or --json/--file).",
    )
    parser.add_argument("--json", dest="json_str", help="Inline JSON payload.")
    parser.add_argument("--file", dest="file_path", help="Path to JSON payload or item text file.")
    parser.add_argument("--stat", dest="stat_query", help="For 'lookup': stat keyword (EN or TW).")
    parser.add_argument("--item", dest="item_query", help="For 'lookup': item base/unique keyword.")
    parser.add_argument("--domain", help="For 'lookup': filter stat domain (e.g. explicit, pseudo).")
    parser.add_argument("--lang", default="auto", choices=("auto", "en", "tw", "both"), help="For 'lookup': catalog language.")
    parser.add_argument("--limit", type=int, default=15, help="For 'lookup': max results per section.")
    parser.add_argument("--refresh", action="store_true", help="For 'lookup'/'parse': refresh cached static catalogs.")
    parser.add_argument("--text", help="For 'parse': raw PoE2 Ctrl+C item text.")
    parser.add_argument("--base-type", dest="base_type", help="For 'parse': English baseType override.")
    parser.add_argument("--category", help="For 'parse': category override.")
    parser.add_argument("--league", help="For 'parse'/'status': league override.")
    parser.add_argument("--refresh-rates", action="store_true", help="For 'status': refresh poe.ninja rates.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    args = parser.parse_args(argv)

    if args.mcp:
        return serve_mcp()

    try:
        if args.command == "status":
            payload = read_json_input(args.json_str, args.file_path) if (args.json_str or args.file_path) else {}
            if args.refresh_rates:
                payload["refreshRates"] = True
            if args.league:
                payload["league"] = args.league
            out = get_tool_status(payload)
        elif args.command == "balance":
            payload = read_json_input(args.json_str, args.file_path)
            out = calculate_balance(payload)
        elif args.command == "lookup":
            payload = read_json_input(args.json_str, args.file_path) if (args.json_str or args.file_path) else {}
            if args.stat_query:
                payload["stat"] = args.stat_query
            if args.item_query:
                payload["item"] = args.item_query
            if args.domain:
                payload["domain"] = args.domain
            if args.lang != "auto" or "lang" not in payload:
                payload["lang"] = args.lang
            if "limit" not in payload:
                payload["limit"] = args.limit
            if args.refresh:
                payload["refresh"] = True
            out = lookup_catalog(payload)
        elif args.command == "parse":
            if args.json_str:
                payload = read_json_input(args.json_str, None)
            else:
                raw_item = args.text
                if raw_item is None and args.file_path:
                    raw_item = Path(args.file_path).read_text(encoding="utf-8")
                if raw_item is None:
                    raw_item = sys.stdin.read()
                payload = {"text": raw_item}
            if args.base_type:
                payload["baseType"] = args.base_type
            if args.category:
                payload["category"] = args.category
            if args.league:
                payload["league"] = args.league
            if args.refresh:
                payload["refresh"] = True
            out = parse_clipboard_item(payload)
        else:
            payload = read_json_input(args.json_str, args.file_path)
            out = run_trade_search(payload)
        indent = 2 if args.pretty else None
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=indent) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
