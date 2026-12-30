import csv
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest import TestCase

from backend.cvd.bars import SourceBar, aggregate, binance_bar, okx_bar
from backend.cvd.contracts import BAR_MS, instrument_id
from backend.cvd.divergence import examine, is_divergence


def fixture(lows=(100200, 99800, 99200, 99600, 99400, 98730, 99000, 99100),
            net=(-15, -15, -12, 4, 3, 5, 1, -2), asset="BTC"):
    return [
        SourceBar(asset, index * BAR_MS, venue, instrument_id(asset, venue),
                  Decimal(max(delta, 0)), Decimal(max(-delta, 0)), Decimal(abs(delta)),
                  "rest" if venue != "bybit" else "ws", "verified",
                  ohlc=(Decimal(110000), Decimal(120000), Decimal(low), Decimal(110000)) if venue == "binance" else None)
        for index, (low, change) in enumerate(zip(lows, net))
        for venue, delta in zip(("binance", "okx", "bybit"), (change, 0, 0))
    ]


class BarTests(TestCase):
    def test_raw_fields_and_tolerance(self):
        row = [0, "4", "5", "3", "4", "10", BAR_MS - 1, "5000", 10, "7", "2000", "0"]
        self.assertEqual(binance_bar("BTC", row).delta, Decimal("4"))
        self.assertEqual(okx_bar("BTC", [0, "3", "7"], Decimal("10.0000001")).quality, "pending")
        self.assertEqual(okx_bar("BTC", [0, "3", "7"], Decimal("10.00000011")).quality, "disputed")
        self.assertEqual(okx_bar("BTC", [0, "3", "7"], Decimal("10")).delta, Decimal("4"))
        for bad in ("11", "NaN", "Infinity", "-1"):
            row[9] = bad
            with self.assertRaises(ValueError):
                binance_bar("BTC", row)

    def test_aggregate_fails_closed(self):
        rows = fixture()
        self.assertEqual(len(aggregate("BTC", 4, rows)), 2)
        self.assertEqual(len(aggregate("BTC", 4, rows[1:])), 1)
        self.assertEqual(len(aggregate("BTC", 4, rows + [rows[0]])), 1)
        self.assertEqual(len(aggregate("BTC", 4, [replace(rows[0], instrument="BTCUSD"), *rows[1:]])), 1)
        self.assertEqual(len(aggregate("BTC", 4, reversed(rows))), 2)

    def test_pivot_confirmation_and_invalidation(self):
        rows = fixture()
        bars = aggregate("BTC", 1, rows)
        candidates, signals = examine(bars[:6])
        self.assertEqual(candidates[0]["right_bars"], 0)
        self.assertFalse(signals)
        candidates, signals = examine(bars[:7])
        self.assertEqual(candidates[0]["right_bars"], 1)
        self.assertFalse(signals)
        _, signals = examine(bars)
        self.assertEqual(len(signals), 1)
        evidence = signals[0].evidence("BTC", "15m", 8 * BAR_MS)
        self.assertEqual((evidence["a"]["cvd_qty"], evidence["b"]["cvd_qty"], evidence["delta_qty"]),
                         ("-42", "-30", "12"))
        _, invalid = examine(aggregate("BTC", 1, fixture(lows=(100200, 99800, 99200, 99600, 99400, 98730, 98700, 99100))))
        self.assertFalse(invalid)
        self.assertFalse(examine(bars[:3] + bars[4:])[1])

    def test_all_research_pairs(self):
        with (Path(__file__).resolve().parents[1] / "research/cvd-2026-12-30/ETH-1h.csv").open(encoding="utf-8-sig") as source:
            records = list(csv.DictReader(source))
        self.assertEqual(len(records), 21)
        for row in records:
            if not row["Bybit净量ETH"]:
                self.assertEqual(row["三所背离"], "缺数据")
                continue
            deltas = [Decimal(row[f"{venue}净量ETH"]) for venue in ("Binance", "OKX", "Bybit")]
            self.assertEqual(sum(deltas), Decimal(row["三所合计ETH"]))
            side = "top" if row["方向"] == "顶" else "bottom"
            self.assertEqual(is_divergence(side, Decimal(row["A价格"]), Decimal(row["B价格"]), sum(deltas)),
                             row["三所背离"] == "是")

    def test_distances_nearest_pivot_and_strict_prices(self):
        for distance in (2, 3, 30, 31):
            lows = [110000] * (distance + 5)
            lows[2], lows[-3] = 99000, 98000
            net = [0] * len(lows)
            net[-3] = 12
            with self.subTest(distance=distance):
                bottom = aggregate("BTC", 1, fixture(lows, net))
                self.assertEqual(bool(examine(bottom)[1]), distance in (3, 30))
                mirrored = [replace(r, ohlc=(Decimal(200000)-r.ohlc[0], Decimal(200000)-r.ohlc[2],
                                             Decimal(200000)-r.ohlc[1], Decimal(200000)-r.ohlc[3]) if r.ohlc else None,
                                    buy=r.sell, sell=r.buy) for r in fixture(lows, net)]
                self.assertEqual([s.side for s in examine(aggregate("BTC", 1, mirrored))[1]],
                                 ["top"] if distance in (3, 30) else [])
        lows = [110000, 110000, 99000, 110000, 110000, 97000, 110000, 110000, 98000, 110000, 110000]
        self.assertFalse(examine(aggregate("BTC", 1, fixture(lows, [1] * 11)))[1])
        for lows, delta in (([110000, 110000, 99000, 110000, 110000, 99000, 110000, 110000], 2),
                            ([110000, 110000, 99000, 110000, 110000, 98000, 98000, 110000], 2),
                            ([110000, 110000, 99000, 110000, 110000, 98000, 110000, 110000], 0)):
            self.assertFalse(examine(aggregate("BTC", 1, fixture(lows, [0, 0, 0, 0, 0, delta, 0, 0])))[1])

    def test_higher_intervals_align_across_midnight_and_reject_coverage_mixing(self):
        start = 20 * 3_600_000
        rows = [replace(row, open_ms=row.open_ms + start) for row in fixture([100000] * 32, [1] * 32)]
        for units in (4, 16):
            bars = aggregate("BTC", units, rows)
            self.assertEqual(len(bars), 32 // units)
            self.assertEqual(bars[0].open_ms, start)
            self.assertEqual(bars[-1].end_ms, 28 * 3_600_000)
            self.assertEqual(bars[0].delta, units)
            amended = [replace(rows[0], coverage="old"), *rows[1:]]
            self.assertEqual(len(aggregate("BTC", units, amended)), len(bars) - 1)
