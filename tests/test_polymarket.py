"""Unit test parsing market Polymarket (tanpa network)."""

import json
import unittest
from pathlib import Path

from btc_updown.feeds.polymarket import (
    MARKET_PAIRS,
    aligned_start,
    market_slug,
    parse_market,
)

FIXTURE = Path(__file__).parent / "fixtures" / "gamma_market.json"


class TestPolymarketParsing(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads(FIXTURE.read_text())

    def test_slug_is_aligned_to_5m(self):
        self.assertEqual(aligned_start(1783674612), 1783674600)
        self.assertEqual(market_slug(1783674612), "btc-updown-5m-1783674600")

    def test_slug_for_other_pairs(self):
        for pair in ("eth", "sol", "xrp", "doge", "hype", "bnb"):
            self.assertIn(pair, MARKET_PAIRS)
            self.assertEqual(
                market_slug(1783674612, pair), f"{pair}-updown-5m-1783674600"
            )

    def test_parse_market_fields(self):
        m = parse_market(self.raw)
        self.assertEqual(m.slug, "btc-updown-5m-1783674600")
        self.assertEqual(m.start_ts, 1783674600)
        self.assertEqual(m.end_ts, 1783674900)
        self.assertEqual(m.outcomes, ["Up", "Down"])
        self.assertEqual(len(m.token_ids), 2)
        self.assertEqual(m.outcome_prices, [0.74, 0.26])
        self.assertTrue(m.active)
        self.assertFalse(m.closed)
        self.assertIsNone(m.resolved_outcome)

    def test_token_and_price_lookup(self):
        m = parse_market(self.raw)
        self.assertEqual(m.token_for("Up"), m.token_ids[0])
        self.assertEqual(m.token_for("Down"), m.token_ids[1])
        self.assertIsNone(m.token_for("Sideways"))
        self.assertEqual(m.price_for("Down"), 0.26)

    def test_resolved_outcome(self):
        raw = dict(self.raw, closed=True, outcomePrices='["1", "0"]')
        self.assertEqual(parse_market(raw).resolved_outcome, "Up")
        raw = dict(self.raw, closed=True, outcomePrices='["0", "1"]')
        self.assertEqual(parse_market(raw).resolved_outcome, "Down")

    def test_closed_but_unresolved(self):
        raw = dict(self.raw, closed=True)
        self.assertIsNone(parse_market(raw).resolved_outcome)

    def test_bad_json_fields_are_tolerated(self):
        raw = dict(self.raw, outcomes="not-json", clobTokenIds=None, outcomePrices="[]")
        m = parse_market(raw)
        self.assertEqual(m.outcomes, [])
        self.assertEqual(m.token_ids, [])
        self.assertEqual(m.outcome_prices, [])


if __name__ == "__main__":
    unittest.main()
