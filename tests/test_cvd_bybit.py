from decimal import Decimal
from unittest import TestCase

from backend.cvd.contracts import BAR_MS
from backend.cvd.sources.bybit import Execution
from backend.cvd.sources.stream import BybitBuffer


def trade(id, ms, side="Buy", size="1"):
    return Execution.parse(id, ms, side, "100", size)


class BybitBufferTests(TestCase):
    def test_boundaries_duplicates_ordering_and_conflicts(self):
        buf = BybitBuffer()
        buf.connect(0)
        for execution in (trade("next", BAR_MS), trade("second", BAR_MS - 1, "Sell"),
                          trade("first", 10), trade("first", 10)):
            buf.add(execution, BAR_MS)
        first = buf.bar("BTC", 0, Decimal(2), BAR_MS)
        self.assertEqual((first.buy, first.sell, first.quality), (1, 1, "pending"))
        buf.add(trade("first", 10, size="2"), BAR_MS)
        self.assertEqual(buf.bar("BTC", 0, Decimal(2), BAR_MS).quality, "disputed")

    def test_short_and_long_gaps(self):
        for enough in (True, False):
            buf = BybitBuffer()
            buf.connect(0)
            before, missing, after = trade("a", 100), trade("b", 200), trade("c", 300, "Sell")
            buf.add(before, 100)
            buf.disconnect(150)
            buf.connect(280)
            buf.add(after, 300)
            self.assertEqual(buf.recover([after, missing, *([before] if enough else [])], 300), enough)
            result = buf.bar("BTC", 0, Decimal(3), BAR_MS)
            self.assertEqual(result.quality, "pending" if enough else "gap")
            if enough:
                self.assertEqual((result.buy, result.sell, result.method), (2, 1, "ws_rest"))

    def test_restart_needs_slice_start_and_overlap(self):
        buf = BybitBuffer()
        buf.connect(BAR_MS + 100)
        after = trade("after", BAR_MS + 120)
        buf.add(after, BAR_MS + 120)
        self.assertFalse(buf.recover([after], BAR_MS + 120))
        self.assertTrue(buf.recover([after, trade("previous", BAR_MS - 1)], BAR_MS + 120))
        self.assertEqual(buf.bar("BTC", BAR_MS, Decimal(1), 2 * BAR_MS).method, "ws_rest")

    def test_capacity_exhaustion_fails_closed(self):
        buf = BybitBuffer(limit=1)
        buf.connect(0)
        buf.add(trade("a", 10), 10)
        buf.add(trade("b", 11), 11)
        self.assertEqual(buf.bar("BTC", 0, Decimal(1), BAR_MS).quality, "disputed")

    def test_transport_backlog_taints_affected_slice(self):
        buf = BybitBuffer()
        buf.connect(0)
        buf.frame(BAR_MS - 20_000, BAR_MS)
        self.assertEqual(buf.status, "overloaded")
        self.assertEqual(buf.bar("BTC", 0, Decimal(0), BAR_MS).quality, "disputed")
        buf.frame(BAR_MS, BAR_MS + 1)
        self.assertEqual(buf.status, "live")
        self.assertEqual(buf.bar("BTC", 0, Decimal(0), BAR_MS).quality, "disputed")
