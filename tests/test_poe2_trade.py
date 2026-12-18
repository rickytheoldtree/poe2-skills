import base64
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "skills" / "poe2-trade" / "scripts" / "poe2_trade.py"
sys.path.insert(0, str(SCRIPT_PATH.parent))
sys.path.insert(0, str(REPO_ROOT))
import install as skill_installer
import poe2_trade as pt


def decode_url_query(url: str) -> dict:
    blob = url.rsplit("/", 1)[-1]
    pad = "=" * (-len(blob) % 4)
    return json.loads(gzip.decompress(base64.urlsafe_b64decode(blob + pad)).decode("utf-8"))


class OfflineQueryBuilderTests(unittest.TestCase):
    def test_links_mode_rich_filters_and_variants(self):
        out = pt.run_trade_search(
            {
                "mode": "links",
                "searches": [
                    {
                        "label": "ilvl81 chest",
                        "category": "body_armour",
                        "rarity": "rare",
                        "ilvl": {"min": 81},
                        "corrupted": False,
                        "requirements": {"int": {"max": 66}, "str": {"max": 252}},
                        "equipment": {"armour": {"min": 2000}},
                        "price": {"min": 10, "max": 5, "currency": "divine"}
                        if False
                        else {"min": 1, "max": 5, "currency": "divine"},
                        "stats": [
                            {"stat": "life", "min": 150},
                            {"stat": "armour_applies_to_elemental", "min": 44, "includeVariants": True},
                        ],
                        "statGroups": [{"preset": "phys_or_cold_attack_flat"}],
                    }
                ],
            }
        )
        self.assertEqual(out["mode"], "links")
        self.assertFalse(out["listingsChecked"])
        url = out["searches"][0]["url"]
        self.assertTrue(url.startswith("https://pathofexile2.com/trade/search/poe2/Conquerors%20of%20Wraeclast/"))
        q = decode_url_query(url)

        self.assertEqual(q["filters"]["type_filters"]["filters"]["category"]["option"], "armour.chest")
        self.assertEqual(q["filters"]["type_filters"]["filters"]["ilvl"], {"min": 81})
        self.assertEqual(q["filters"]["req_filters"]["filters"]["int"], {"max": 66})
        self.assertEqual(q["filters"]["equipment_filters"]["filters"]["ar"], {"min": 2000})
        self.assertEqual(q["filters"]["trade_filters"]["filters"]["price"], {"min": 1, "max": 5, "option": "divine"})
        # Group 0: and (life), Group 1: count(min=1) for explicit/fractured/desecrated armour_applies_to_elemental, Group 2: phys_or_cold preset
        self.assertEqual(len(q["stats"]), 3)
        self.assertEqual(q["stats"][0]["filters"][0]["id"], "pseudo.pseudo_total_life")
        var_ids = [f["id"] for f in q["stats"][1]["filters"]]
        self.assertEqual(
            var_ids,
            [
                "explicit.stat_3362812763",
                "fractured.stat_3362812763",
                "desecrated.stat_3362812763",
            ],
        )
        self.assertEqual(len(q["stats"][2]["filters"]), 6)

    def test_live_mode_rejects_too_many_searches(self):
        with self.assertRaises(ValueError):
            pt.run_trade_search(
                {
                    "mode": "live",
                    "searches": [{"category": "ring"} for _ in range(4)],
                }
            )


class BalanceCalcTests(unittest.TestCase):
    def test_skull_buckle_plus_mind_hold_matches_character_doc(self):
        res = pt.calculate_balance(
            {
                "current": {"fire": 86, "cold": 17, "lightning": 24, "chaos": 29, "life": 2745, "dex": 169},
                "remove": [
                    {"name": "Victory Band", "fire": 33, "life": 122},
                    {"name": "Golem Twine", "fire": 34, "lightning": 26},
                ],
                "add": [
                    {"name": "Skull Buckle", "fire": 58, "lightning": 46, "chaos": 19},
                    {"name": "Mind Hold", "cold": 41, "lightning": 16, "chaos": 33, "life": 138},
                ],
                "runeSlots": 2,
                "runeValue": 18,
            }
        )
        best = res["best"]
        self.assertTrue(best["allCapped"])
        self.assertEqual(best["runes"], {"fire": 0, "cold": 1, "lightning": 1})
        self.assertEqual(best["finalUncapped"], {"fire": 77, "cold": 76, "lightning": 78, "chaos": 81})
        self.assertEqual(res["statDeltas"]["life"], 16)
        self.assertEqual(res["finalStats"]["life"], 2761)

    def test_skull_buckle_open_ring_threshold_and_catalyst(self):
        res = pt.calculate_balance(
            {
                "current": {"fire": 86, "cold": 17, "lightning": 24, "chaos": 29},
                "remove": [
                    {"name": "Victory Band", "fire": 33, "life": 122},
                    {"name": "Golem Twine", "fire": 34, "lightning": 26},
                ],
                "add": [{"name": "Skull Buckle", "fire": 58, "lightning": 46, "chaos": 19}],
                "runeSlots": 2,
                "runeValue": 18,
                "fixedRunes": {"cold": 1, "lightning": 1},
            }
        )
        best = res["best"]
        self.assertFalse(best["allCapped"])
        self.assertEqual(best["remainingNeed"], {"fire": 0, "cold": 40, "lightning": 13, "chaos": 27})
        self.assertEqual(best["remainingNeedChaosRawWith20Catalyst"], 23)


class RateLimiterAndCircuitBreakerTests(unittest.TestCase):
    def test_429_circuit_breaker_and_fallback_to_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"POE2_TRADE_CACHE_DIR": tmp}):
                limiter = pt.RateLimiter(Path(tmp))
                cd = limiter.record_error(
                    "search",
                    429,
                    {"Retry-After": "90", "X-Rate-Limit-Ip-State": "5:10:60"},
                )
                self.assertEqual(cd, 95)

                # Subsequent live search MUST NOT call urlopen; must degrade immediately to prefilled links
                with mock.patch("urllib.request.urlopen") as m_open:
                    out = pt.run_trade_search(
                        {
                            "mode": "live",
                            "includeRates": False,
                            "searches": [{"label": "belt", "category": "belt", "rarity": "rare"}],
                        }
                    )
                    m_open.assert_not_called()
                    self.assertFalse(out["listingsChecked"])
                    self.assertTrue(out["searches"][0]["rateLimited"])
                    self.assertEqual(out["searches"][0]["reason"], "http_429_rate_limited")
                    self.assertGreaterEqual(out["searches"][0]["retryAfterSeconds"], 85)
                    self.assertIn("https://pathofexile2.com/trade/search/poe2/", out["searches"][0]["url"])

    def test_preventive_budget_guard_blocks_before_hitting_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            limiter = pt.RateLimiter(Path(tmp))
            # Simulate server saying 9/10 used in 60s window (safe_cap = 9)
            limiter.record_response(
                "search",
                {
                    "X-Rate-Limit-Rules": "Ip",
                    "X-Rate-Limit-Ip": "5:10:60,10:60:300",
                    "X-Rate-Limit-Ip-State": "1:10:0,9:60:0",
                },
            )
            with self.assertRaises(pt.RateLimitBlocked) as ctx:
                limiter.acquire("search")
            self.assertEqual(ctx.exception.reason, "preventive_budget_guard")
            self.assertGreater(ctx.exception.retry_after, 10)

    def test_cache_hit_avoids_second_network_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"POE2_TRADE_CACHE_DIR": tmp}):
                fake_search = {"id": "H4sI_test", "total": 1, "result": ["item1"]}
                fake_fetch = {
                    "result": [
                        {
                            "listing": {"price": {"amount": 2, "currency": "divine"}, "indexed": "2026-12-18T00:00:00Z"},
                            "item": {
                                "name": "Test Ring",
                                "baseType": "Amethyst Ring",
                                "ilvl": 82,
                                "explicitMods": [{"domain": "explicit", "description": "+40% to [Resistances|Cold Resistance]"}],
                            },
                        }
                    ]
                }
                with mock.patch.object(pt, "ggg_http_json", side_effect=[fake_search, fake_fetch]) as m_http:
                    req = {
                        "mode": "live",
                        "includeRates": False,
                        "searches": [{"label": "ring", "category": "ring", "rarity": "rare"}],
                    }
                    first = pt.run_trade_search(req)
                    self.assertTrue(first["listingsChecked"])
                    self.assertFalse(first["searches"][0]["cached"])
                    self.assertEqual(first["searches"][0]["items"][0]["mods"], ["[explicit] +40% to Cold Resistance"])
                    self.assertEqual(m_http.call_count, 2)

                    # Second identical call hits disk cache: 0 additional GGG calls
                    second = pt.run_trade_search(req)
                    self.assertTrue(second["listingsChecked"])
                    self.assertTrue(second["searches"][0]["cached"])
                    self.assertEqual(m_http.call_count, 2)


class McpStdioProtocolTests(unittest.TestCase):
    def test_mcp_initialize_list_and_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, POE2_TRADE_CACHE_DIR=tmp)
            msgs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "poe2_trade_search",
                        "arguments": {"searches": [{"category": "ring", "rarity": "rare", "stats": [{"stat": "life", "min": 100}]}]},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "poe2_balance_calc",
                        "arguments": {"current": {"fire": 86, "cold": 17, "lightning": 24, "chaos": 29}, "runeSlots": 2},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "poe2_trade_status", "arguments": {}},
                },
            ]
            stdin_data = "\n".join(json.dumps(m) for m in msgs) + "\n"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--mcp"],
                input=stdin_data,
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=True,
            )
            lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
            self.assertEqual([l["id"] for l in lines], [1, 2, 3, 4, 5])
            tool_names = [t["name"] for t in lines[1]["result"]["tools"]]
            self.assertEqual(tool_names, ["poe2_trade_search", "poe2_balance_calc", "poe2_trade_status"])
            search_data = json.loads(lines[2]["result"]["content"][0]["text"])
            self.assertEqual(search_data["mode"], "links")
            self.assertFalse(search_data["listingsChecked"])
            bal_data = json.loads(lines[3]["result"]["content"][0]["text"])
            self.assertIn("best", bal_data)


class CacheAndInstallerTests(unittest.TestCase):
    def test_user_level_cache_dir_resolution(self):
        with mock.patch.dict(os.environ, {"POE2_TRADE_CACHE_DIR": "", "XDG_CACHE_HOME": "/tmp/custom-xdg"}, clear=False):
            with mock.patch.object(sys, "platform", "linux"):
                self.assertEqual(pt.get_cache_dir(), Path("/tmp/custom-xdg/poe2-trade"))

        with mock.patch.dict(os.environ, {"POE2_TRADE_CACHE_DIR": "/tmp/override-poe2"}, clear=False):
            self.assertEqual(pt.get_cache_dir(), Path("/tmp/override-poe2"))

    def test_install_helper_links_skill_into_custom_dest(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "skills"
            rc = skill_installer.main(["--dest", str(dest), "--force"])
            self.assertEqual(rc, 0)
            installed = dest / "poe2-trade"
            self.assertTrue((installed / "SKILL.md").exists())
            self.assertTrue((installed / "scripts" / "poe2_trade.py").exists())


if __name__ == "__main__":
    unittest.main()
