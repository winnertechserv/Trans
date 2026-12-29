# SPDX-License-Identifier: Apache-2.0
"""The broker-neutral way in: any CSV, from any broker, with no integration.

Most people who clone this will not hold accounts at the brokers it ships integrations
for, so this path is not a fallback — it is the main road. What it has to get right is
not breadth of format support but refusal: a CSV is an untyped pile of strings, and
every ambiguity in one has a reading that produces plausible, wrong numbers. A date
read as 6 January instead of 1 June moves a trade between quarters. A price read as
4550 instead of 45.50 inflates cost basis a hundredfold. Neither looks wrong afterwards.

So most of what follows checks that an ambiguous file is *rejected*, and that the two
whole-file decisions — which way round the dates are, which character is the decimal
point — are made from the whole file rather than one row at a time.
"""
import os
import tempfile
import unittest

from tests.fixtures import TempDB  # noqa: F401
import import_csv as IC


def csv_file(text):
    fh = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="")
    fh.write(text.lstrip("\n"))
    fh.close()
    return fh.name


def read(text, **kw):
    path = csv_file(text)
    try:
        return IC.read_csv(path, log=lambda *a: None, **kw)
    finally:
        os.unlink(path)


US = """
Run Date,Action,Symbol,Quantity,Price,Amount
01/15/2024,YOU BOUGHT,ACME,10,150.25,-1502.50
06/01/2024,YOU SOLD,ACME,4,180.00,720.00
"""

EURO = """
TradeDate;Instrument;Side;Qty;AvgPrice
15-01-2024;ZZC;B;100;45,50
06-02-2024;ZZC;S;40;52,00
"""


class DateOrder(unittest.TestCase):
    def test_the_whole_file_settles_the_order_not_one_row(self):
        # 06/01/2024 is readable either way. 01/15/2024 is not — a 15 can only be a
        # day — and that one row fixes the reading of every other.
        rows, probs, _ = read(US)
        self.assertEqual(probs, [])
        self.assertEqual([r["date"] for r in rows], ["2024-01-15", "2024-06-01"])

    def test_a_day_first_file_is_read_day_first(self):
        rows, probs, _ = read(EURO)
        self.assertEqual(probs, [])
        self.assertEqual([r["date"] for r in rows], ["2024-01-15", "2024-02-06"])

    def test_a_file_that_never_says_is_refused_rather_than_guessed(self):
        rows, probs, _ = read("""
Date,Symbol,Action,Quantity,Price
01/02/2024,ACME,Buy,10,100
03/04/2024,ACME,Sell,5,120
""")
        self.assertEqual(rows, [])
        self.assertIn("day/month or month/day", probs[0])

    def test_the_user_can_state_the_order_the_file_cannot(self):
        rows, probs, _ = read("""
Date,Symbol,Action,Quantity,Price
01/02/2024,ACME,Buy,10,100
""", date_order="dmy")
        self.assertEqual(probs, [])
        self.assertEqual(rows[0]["date"], "2024-02-01")

    def test_a_file_disagreeing_with_itself_is_refused(self):
        rows, probs, _ = read("""
Date,Symbol,Action,Quantity,Price
15/01/2024,ACME,Buy,10,100
01/15/2024,ACME,Buy,10,100
""")
        self.assertEqual(rows, [])
        self.assertIn("inconsistent", probs[0])

    def test_an_iso_file_needs_no_decision_at_all(self):
        rows, probs, _ = read("""
Date,Symbol,Action,Quantity,Price
2024-02-01,ACME,Buy,10,100
""")
        self.assertEqual(probs, [])
        self.assertEqual(rows[0]["date"], "2024-02-01")

    def test_a_timestamp_keeps_only_its_date(self):
        rows, _, _ = read("""
Date,Symbol,Action,Quantity,Price
2024-02-01T09:30:00,ACME,Buy,10,100
""")
        self.assertEqual(rows[0]["date"], "2024-02-01")


class DecimalMark(unittest.TestCase):
    def test_a_comma_decimal_is_not_read_as_thousands(self):
        # The hundredfold error: "45,50" stripped of its comma is 4550.
        rows, _, _ = read(EURO)
        self.assertEqual([r["price"] for r in rows], [45.5, 52.0])

    def test_a_thousands_comma_is_still_thousands(self):
        rows, _, _ = read("""
Date,Symbol,Action,Quantity,Price
2024-02-01,ACME,Buy,"1,200",10.50
""")
        self.assertEqual(rows[0]["quantity"], 1200.0)
        self.assertEqual(rows[0]["price"], 10.5)

    def test_both_characters_in_one_value_settle_it(self):
        self.assertEqual(IC.detect_decimal(["1.234,56"]), ",")
        self.assertEqual(IC.detect_decimal(["1,234.56"]), ".")

    def test_a_file_using_both_conventions_is_refused(self):
        # The worst case, because half the numbers come out right either way.
        with self.assertRaises(ValueError):
            IC.detect_decimal(["45,50", "1.20"])

    def test_parentheses_mean_negative(self):
        self.assertEqual(IC.parse_num("(1,502.50)"), -1502.5)

    def test_an_empty_cell_is_none_not_zero(self):
        for blank in ("", "  ", "-", "N/A", None):
            self.assertIsNone(IC.parse_num(blank))


class Columns(unittest.TestCase):
    def test_a_header_is_claimed_by_only_one_field(self):
        # With both present, "Amount" must not also be read as the price.
        cols, _ = IC.guess_columns(["Date", "Symbol", "Action", "Qty", "Price",
                                    "Amount"])
        self.assertEqual(cols["price"], "Price")
        self.assertEqual(cols["amount"], "Amount")

    def test_an_unrecognisable_file_says_which_column_is_missing(self):
        rows, probs, _ = read("""
Col1,Col2,Col3
a,b,c
""")
        self.assertEqual(rows, [])
        self.assertIn("date", probs[0])
        self.assertIn("--map", probs[0])

    def test_an_explicit_mapping_overrides_the_guess(self):
        rows, probs, _ = read("""
When,What,Which,HowMany,HowMuch
2024-02-01,ACME,Buy,10,100
""", mapping={"date": "When", "ticker": "What", "type": "Which",
              "quantity": "HowMany", "price": "HowMuch"})
        self.assertEqual(probs, [])
        self.assertEqual(rows[0], {"date": "2024-02-01", "ticker": "ACME",
                                   "type": "buy", "quantity": 10.0, "price": 100.0})

    def test_a_semicolon_file_is_read_as_columns_not_one_field(self):
        _rows, _probs, cols = read(EURO)
        self.assertEqual(cols["ticker"], "Instrument")


class Rows(unittest.TestCase):
    def test_direction_words_are_understood_not_matched_exactly(self):
        for word, want in (("YOU BOUGHT", "buy"), ("Sell to close", "sell"),
                           ("Dividend Reinvestment", "dividend"), ("B", "buy"),
                           ("S", "sell")):
            self.assertEqual(IC.classify(word), want, word)

    def test_an_unrecognised_direction_is_refused_not_assumed(self):
        # Guessing the direction of a trade wrong inverts a position.
        self.assertIsNone(IC.classify("Wibble"))

    def test_a_negative_quantity_means_a_sale_when_nothing_else_says(self):
        self.assertEqual(IC.classify("", -5), "sell")
        self.assertEqual(IC.classify("", 5), "buy")

    def test_a_bad_row_is_reported_with_its_line_number_and_the_rest_imported(self):
        rows, probs, _ = read("""
Date,Symbol,Action,Quantity,Price
2024-01-15,ACME,Buy,10,100
2024-01-16,,Buy,10,100
nonsense,ACME,Buy,10,100
2024-01-18,ACME,Wibble,10,100
""")
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(probs), 3)
        self.assertTrue(all(p.startswith("line ") for p in probs))
        self.assertIn("line 3", probs[0])

    def test_a_dividend_needs_no_quantity_or_price(self):
        rows, probs, _ = read("""
Date,Symbol,Action,Quantity,Price,Amount
2024-01-15,ACME,Dividend,,,12.40
""")
        self.assertEqual(probs, [])
        self.assertEqual(rows[0]["type"], "dividend")
        self.assertEqual(rows[0]["amount"], 12.4)

    def test_a_trade_with_neither_price_nor_amount_is_refused(self):
        rows, probs, _ = read("""
Date,Symbol,Action,Quantity
2024-01-15,ACME,Buy,10
""")
        self.assertEqual(rows, [])
        self.assertIn("quantity and price", probs[0])

    def test_amount_keeps_its_sign_and_everything_else_does_not(self):
        # Money out of the account is negative; a quantity never is.
        rows, _, _ = read(US)
        self.assertEqual(rows[0]["amount"], -1502.5)
        self.assertEqual(rows[0]["quantity"], 10.0)


class IntoTheDatabase(unittest.TestCase):
    """The generic envelope, which is what the importer actually writes."""

    def test_a_csv_import_lands_as_transactions(self):
        import ingest as I
        with TempDB() as db:
            rows, _, _ = read(US)
            n = I.ingest_envelope(db.conn, {"kind": "transactions",
                                            "broker": "acme_broker", "data": rows})
            self.assertEqual(n, 2)
            got = db.conn.execute("SELECT ticker,type,quantity,price,broker"
                                  " FROM transactions ORDER BY date").fetchall()
            self.assertEqual([r["broker"] for r in got], ["acme_broker"] * 2)
            self.assertEqual([r["type"] for r in got], ["buy", "sell"])

    def test_re_importing_an_overlapping_export_adds_nothing(self):
        # Exports get re-downloaded over a wider date range all the time. The dedupe
        # key is derived from the row's contents, not its position, so the second
        # import contributes only what is new.
        import ingest as I
        with TempDB() as db:
            rows, _, _ = read(US)
            env = {"kind": "transactions", "broker": "acme_broker", "data": rows}
            self.assertEqual(I.ingest_envelope(db.conn, env), 2)
            self.assertEqual(I.ingest_envelope(db.conn, dict(env)), 0)

    def test_a_row_with_its_own_id_dedupes_on_that(self):
        import ingest as I
        with TempDB() as db:
            row = {"date": "2024-01-15", "ticker": "ACME", "type": "buy",
                   "quantity": 1, "price": 10.0, "id": "T1"}
            env = {"kind": "transactions", "broker": "b", "data": [row]}
            I.ingest_envelope(db.conn, env)
            # Same id, different figures: still the same trade, not a second one.
            I.ingest_envelope(db.conn, {**env, "data": [{**row, "price": 99.0}]})
            self.assertEqual(db.count(), 1)

    def test_an_envelope_with_no_broker_is_refused(self):
        # It would otherwise land under a default and be invisible in its own market.
        import ingest as I
        with TempDB() as db:
            with self.assertRaises(ValueError):
                I.ingest_envelope(db.conn, {"kind": "transactions", "data": [
                    {"date": "2024-01-15", "ticker": "A", "type": "buy",
                     "quantity": 1, "price": 1.0}]})

    def test_a_positions_envelope_must_name_its_broker_too(self):
        # upsert_positions deletes that broker's whole snapshot first, so one that
        # cannot say whose it is would wipe somebody else's holdings.
        import ingest as I
        with TempDB() as db:
            with self.assertRaises(ValueError):
                I.ingest_envelope(db.conn, {"kind": "positions", "data": [
                    {"ticker": "A", "quantity": 1, "price": 1.0}]})

    def test_a_bad_row_does_not_abort_the_good_ones(self):
        import ingest as I
        with TempDB() as db:
            n = I.ingest_envelope(db.conn, {"kind": "transactions", "broker": "b",
                "data": [{"date": "2024-01-15", "ticker": "A", "type": "buy",
                          "quantity": 1, "price": 1.0},
                         {"date": "nope", "ticker": "B", "type": "buy",
                          "quantity": 1, "price": 1.0},
                         {"date": "2024-01-16", "ticker": "C", "type": "sell",
                          "quantity": 1, "price": 2.0}]})
            self.assertEqual(n, 2)

    def test_the_amount_is_derived_with_the_sign_convention_of_the_table(self):
        import ingest as I
        with TempDB() as db:
            I.ingest_envelope(db.conn, {"kind": "transactions", "broker": "b", "data": [
                {"date": "2024-01-15", "ticker": "A", "type": "buy",
                 "quantity": 10, "price": 100.0, "fees": 1.0},
                {"date": "2024-01-16", "ticker": "A", "type": "sell",
                 "quantity": 5, "price": 120.0, "fees": 1.0}]})
            got = [r["amount"] for r in db.conn.execute(
                "SELECT amount FROM transactions ORDER BY date")]
            self.assertAlmostEqual(got[0], -1001.0)   # money out, fees included
            self.assertAlmostEqual(got[1], 599.0)     # money in, fees deducted
