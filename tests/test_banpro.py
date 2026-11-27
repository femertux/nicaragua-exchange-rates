import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from decimal import Decimal, DecimalException, localcontext
from unittest.mock import Mock, patch

import requests

from src.sources.banpro import BANPRO_PARAMS, BANPRO_URL, fetch_banpro_rates


class BanproTests(unittest.TestCase):
    def setUp(self):
        # Any request not explicitly mocked below must fail instead of using the network.
        network = patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("Network access is forbidden in Banpro tests"),
        )
        network.start()
        self.addCleanup(network.stop)

    def fetch(self, rows, double_serialized=False):
        html = "<table><tbody>" + "".join(
            "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
            for row in rows
        ) + "</tbody></table>"
        value = json.dumps({"obtieneTipoCambioCajaResult": html})
        if double_serialized:
            value = json.dumps(value)
        response = Mock()
        response.json.return_value = {"value": value, "error": False}
        output = io.StringIO()
        with patch("src.sources.banpro.requests.get", return_value=response) as get:
            with redirect_stdout(output):
                rates = fetch_banpro_rates()
        get.assert_called_once_with(BANPRO_URL, params=BANPRO_PARAMS, timeout=30)
        response.raise_for_status.assert_called_once_with()
        return rates, output.getvalue()

    def assert_usd_only(self, rows):
        rates, warning = self.fetch(rows)
        self.assertEqual(len(rates), 1)
        self.assertEqual(rates[0].currency, "USD")
        self.assertEqual(rates[0].buying, Decimal("36.2000"))
        self.assertEqual(rates[0].selling, Decimal("37.1400"))
        self.assertIn("WARNING: BANPRO EUR omitted", warning)

    def test_extracts_and_converts_with_decimal_and_shared_dates(self):
        fixed_date = date(2026, 11, 27)
        fixed_time = datetime(2026, 11, 27, 23, 1, tzinfo=timezone.utc)
        with patch("src.sources.banpro.nicaragua_today", return_value=fixed_date) as today:
            with patch("src.sources.banpro.datetime") as clock:
                clock.now.return_value = fixed_time
                rates, warning = self.fetch([
                    ["Header"],
                    ["Dólar:", "36.2000", "37.1400"],
                    ["Euro:", "1.0459", "1.1500"],
                ])
        today.assert_called_once_with()
        clock.now.assert_called_once_with(timezone.utc)
        self.assertEqual(warning, "")
        self.assertEqual([rate.currency for rate in rates], ["USD", "EUR"])
        self.assertEqual(rates[0].buying, Decimal("36.2000"))
        self.assertEqual(rates[0].selling, Decimal("37.1400"))
        self.assertEqual(str(rates[1].buying), "37.86158000")
        self.assertEqual(str(rates[1].selling), "42.71100000")
        for rate in rates:
            self.assertEqual(rate.bank, "BANPRO")
            self.assertEqual(rate.base_currency, "NIO")
            self.assertIsInstance(rate.buying, Decimal)
            self.assertIsInstance(rate.selling, Decimal)
            self.assertEqual(rate.rate_date, fixed_date)
            self.assertIs(rate.fetched_at, fixed_time)

    def test_double_serialized_json(self):
        rates, warning = self.fetch([
            ["Dólar:", "36.2000", "37.1400"],
            ["Euro:", "1.0459", "1.1500"],
        ], double_serialized=True)
        self.assertEqual(rates[1].buying, Decimal("37.86158000"))
        self.assertEqual(rates[1].selling, Decimal("42.71100000"))
        self.assertEqual(warning, "")

    def test_missing_eur_keeps_usd(self):
        self.assert_usd_only([["Dólar:", "36.2000", "37.1400"]])

    def test_incomplete_eur_keeps_usd(self):
        for eur in (["Euro:"], ["Euro:", "1.0459"], ["Euro:", "", "1.1500"],
                    ["Euro:", "1.0459", ""]):
            with self.subTest(eur=eur):
                self.assert_usd_only([eur, ["Dólar:", "36.2000", "37.1400"]])

    def test_invalid_eur_keeps_usd(self):
        for buying, selling in (
            ("invalid", "1.1500"), ("1.0459", "invalid"),
            ("0", "1.15"), ("1.04", "0"), ("-1", "1.15"),
            ("1.04", "-1"), ("1.15", "1.04"),
            ("NaN", "1.15"), ("1.04", "NaN"),
            ("sNaN", "1.15"), ("Infinity", "Infinity"),
            ("1.04", "Infinity"), ("-Infinity", "1.15"),
        ):
            with self.subTest(buying=buying, selling=selling):
                self.assert_usd_only([
                    ["Euro:", buying, selling],
                    ["Dólar:", "36.2000", "37.1400"],
                ])

    def test_invalid_usd_raises(self):
        for buying, selling in (
            ("invalid", "37.14"), ("36.20", "invalid"),
            ("0", "37.14"), ("36.20", "0"), ("-1", "37.14"),
            ("36.20", "-1"), ("38", "37.14"),
            ("NaN", "37.14"), ("36.20", "NaN"),
            ("Infinity", "Infinity"), ("36.20", "Infinity"),
            ("-Infinity", "37.14"), ("", "37.14"),
        ):
            with self.subTest(buying=buying, selling=selling):
                with self.assertRaises((ValueError, DecimalException)):
                    self.fetch([
                        ["Dólar:", buying, selling],
                        ["Euro:", "1.0459", "1.1500"],
                    ])

    def test_missing_or_incomplete_usd_raises(self):
        for usd_rows in ([], [["Dólar:"]], [["Dólar:", "36.2000"]]):
            with self.subTest(usd_rows=usd_rows):
                with self.assertRaises(ValueError):
                    self.fetch(usd_rows + [["Euro:", "1.0459", "1.1500"]])

    def test_equal_buying_and_selling_is_valid(self):
        rates, warning = self.fetch([
            ["Dólar:", "36.2000", "36.2000"], ["Euro:", "1.1", "1.1"],
        ])
        self.assertEqual(len(rates), 2)
        self.assertEqual(rates[1].buying, rates[1].selling)
        self.assertEqual(warning, "")

    def test_no_added_rounding(self):
        rates, _ = self.fetch([
            ["Dólar:", "36.20000001", "37.14000001"],
            ["Euro:", "1.04590001", "1.15000001"],
        ])
        self.assertEqual(str(rates[1].buying), "37.8615803724590001")
        self.assertEqual(str(rates[1].selling), "42.7110003829000001")

    def test_conversion_overflow_keeps_usd(self):
        with localcontext() as context:
            context.Emax = 1
            self.assert_usd_only([
                ["Dólar:", "36.2000", "37.1400"], ["Euro:", "9", "9"],
            ])

    def test_http_error_propagates(self):
        response = Mock()
        response.raise_for_status.side_effect = requests.HTTPError("Simulated HTTP failure")
        with patch("src.sources.banpro.requests.get", return_value=response):
            with self.assertRaises(requests.HTTPError):
                fetch_banpro_rates()
        response.json.assert_not_called()


if __name__ == "__main__":
    unittest.main()
