from decimal import Decimal
import unittest

from backend.rules import PriceLevelRule, PriceMoveRule, Tick


class PriceLevelTests(unittest.TestCase):
    def test_up_crossing_includes_exact_target_and_captures_both_ticks(self):
        rule = PriceLevelRule("r1", "m1", "up", target=Decimal("100"))
        self.assertIsNone(rule.evaluate(Tick("1", Decimal("99"), 10_000)))
        event = rule.evaluate(Tick("2", Decimal("100"), 10_100))
        self.assertEqual(event.direction, "up")
        self.assertEqual(event.previous.price, Decimal("99"))
        self.assertEqual(event.current.price, Decimal("100"))

    def test_range_jump_over_does_not_trigger_without_an_inside_trade(self):
        rule = PriceLevelRule(
            "r1", "m1", "enter_range", lower=Decimal("100"), upper=Decimal("110")
        )
        rule.evaluate(Tick("1", Decimal("99"), 1_000))
        self.assertIsNone(rule.evaluate(Tick("2", Decimal("111"), 2_000)))
        event = rule.evaluate(Tick("3", Decimal("105"), 3_000))
        self.assertEqual(event.current.price, Decimal("105"))

    def test_first_price_only_establishes_crossing_baseline(self):
        rule = PriceLevelRule("r1", "m1", "up", target=Decimal("100"))
        self.assertIsNone(rule.evaluate(Tick("1", Decimal("101"), 1_000)))
        self.assertIsNone(rule.evaluate(Tick("2", Decimal("102"), 2_000)))
        self.assertEqual(rule.evaluate(Tick("3", Decimal("99"), 3_000)), None)
        self.assertEqual(rule.evaluate(Tick("4", Decimal("100"), 4_000)).direction, "up")

    def test_repeating_price_rule_requires_return_before_second_crossing(self):
        rule = PriceLevelRule("r1", "m1", "up", target=Decimal("100"), repeat=True)
        self.assertIsNone(rule.evaluate(Tick("1", Decimal("99"), 1_000)))
        first = rule.evaluate(Tick("2", Decimal("100"), 2_000))
        self.assertEqual(first.current.trade_id, "2")
        self.assertIsNone(rule.evaluate(Tick("3", Decimal("101"), 3_000)))
        self.assertIsNone(rule.evaluate(Tick("4", Decimal("99"), 4_000)))
        second = rule.evaluate(Tick("5", Decimal("100"), 5_000))
        self.assertEqual(second.current.trade_id, "5")

    def test_any_direction_rule_triggers_on_upward_or_downward_touch(self):
        rule = PriceLevelRule("r1", "m1", "any", target=Decimal("100"))
        self.assertIsNone(rule.evaluate(Tick("1", Decimal("99"), 1_000)))
        upward = rule.evaluate(Tick("2", Decimal("101"), 2_000))
        self.assertEqual(upward.direction, "any")

        rule.reset()
        self.assertIsNone(rule.evaluate(Tick("3", Decimal("101"), 3_000)))
        downward = rule.evaluate(Tick("4", Decimal("99"), 4_000))
        self.assertEqual(downward.direction, "any")


class PriceMoveTests(unittest.TestCase):
    def test_v_shape_uses_window_low_for_upward_reference(self):
        rule = PriceMoveRule("r1", "m1", 60, up_pct=Decimal("5"))
        prices = [(100, 100), (120, 105), (130, 98), (150, 106)]
        for trade_id, (timestamp, price) in enumerate(prices):
            event = rule.evaluate(Tick(str(trade_id), Decimal(price), timestamp * 1_000))
        self.assertEqual(len(event), 1)
        self.assertEqual(event[0].reference.price, Decimal("98"))
        self.assertEqual(event[0].current.price, Decimal("106"))

    def test_rejects_duplicate_and_out_of_order_trades(self):
        rule = PriceMoveRule("r1", "m1", 60, up_pct=Decimal("1"))
        rule.evaluate(Tick("2", Decimal("100"), 2_000))
        self.assertEqual(rule.evaluate(Tick("2", Decimal("101"), 3_000)), [])
        self.assertEqual(rule.evaluate(Tick("1", Decimal("102"), 1_000)), [])

    def test_trigger_second_extreme_is_excluded_from_next_anchor(self):
        rule = PriceMoveRule("r1", "m1", 60, up_pct=Decimal("5"), cooldown_seconds=60)
        first_event = []
        for index in range(60):
            first_event = rule.evaluate(Tick(str(index), Decimal("100"), (100 + index) * 1_000))
        self.assertEqual(first_event, [])
        self.assertEqual(rule.evaluate(Tick("low", Decimal("90"), 160_000)), [])
        first_event = rule.evaluate(Tick("rise", Decimal("100"), 160_100))
        self.assertEqual(len(first_event), 1)
        self.assertEqual(first_event[0].reference.price, Decimal("90"))
        second_event = []
        for second in range(161, 221):
            second_event = rule.evaluate(Tick(f"post-anchor-{second}", Decimal("95"), second * 1_000))
        self.assertEqual(second_event, [])
        second_event = rule.evaluate(Tick("second-rise", Decimal("100"), 221_000))
        self.assertEqual(len(second_event), 1)
        self.assertEqual(second_event[0].reference.price, Decimal("95"))


if __name__ == "__main__":
    unittest.main()
