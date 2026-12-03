"""Holdings import (docs/design/holdings.md §4): broker files of every shape read by column meaning.

Offline: the XLSX files are built here with zipfile (the shapes of Zerodha Console and Groww downloads), the
CSV / pasted text inline. Symbols resolve against the bundled NSE equity list.
"""

import datetime as dt
import io
import json
import unittest
import zipfile
from xml.sax.saxutils import escape

from nsetrader import holdingsimport as HI

TODAY = dt.date(2026, 12, 3)


def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def build_xlsx(sheets, shared=False):
    """sheets = [(name, rows)], rows = lists of str / float / None. shared=True writes text as shared strings."""
    strings = []

    def cell(ri, ci, v):
        ref = "%s%d" % (_col(ci), ri + 1)
        if v is None:
            return ""
        if isinstance(v, (int, float)):
            return '<c r="%s"><v>%r</v></c>' % (ref, float(v))
        if shared:
            strings.append(v)
            return '<c r="%s" t="s"><v>%d</v></c>' % (ref, len(strings) - 1)
        return '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, escape(v))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        wb = ['<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
              'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
        rels = ['<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
        for i, (name, rows) in enumerate(sheets):
            wb.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name), i + 1, i + 1))
            rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                        'relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, i + 1))
            body = "".join('<row r="%d">%s</row>' % (ri + 1, "".join(cell(ri, ci, v) for ci, v in enumerate(r)))
                           for ri, r in enumerate(rows))
            z.writestr("xl/worksheets/sheet%d.xml" % (i + 1),
                       '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       '<sheetData>%s</sheetData></worksheet>' % body)
        wb.append("</sheets></workbook>")
        rels.append("</Relationships>")
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(rels))
        if shared:
            z.writestr("xl/sharedStrings.xml",
                       '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">%s</sst>'
                       % "".join("<si><t>%s</t></si>" % escape(s) for s in strings))
        z.writestr("[Content_Types].xml", "<Types/>")
    return buf.getvalue()


def zerodha_console():
    pre = [["Client ID", "AB1234"], ["Holdings Statement for Stocks as on 2026-12-02"], [], ["Name", "Karan Example"]]
    pre += [[] for _ in range(18)]
    header = ["", "Symbol", "ISIN", "Sector", "Quantity Available", "Quantity Discrepant", "Quantity Long Term",
              "Quantity Pledged (Margin)", "Quantity Pledged (Loan)", "Average Price", "Previous Closing Price",
              "Unrealized P&L", "Unrealized P&L Pct."]
    rows = [["", "RELIANCE", "INE002A01018", "ENERGY", 30.0, 0.0, 30.0, 10.0, 0.0, 1287.5, 1351.0, 2540.0, 4.93],
            ["", "M&M", "INE101A01026", "AUTO", 12.0, 0.0, 0.0, 0.0, 0.0, 2990.0, 3487.4, 5968.8, 16.6],
            ["", "BAJAJ-AUTO", "INE917I01010", "AUTO", 2.0, 0.0, 0.0, 0.0, 0.0, 8500.25, 9000.0, 999.5, 5.9]]
    mf = [["Client ID", "AB1234"], [], ["Scheme Name", "ISIN", "Quantity Available", "Average Price"],
          ["Some Flexi Cap Fund", "INF204KB14I2", 100.5, 10.0]]
    return build_xlsx([("Equity", pre + [header] + rows), ("Mutual Funds", mf)], shared=True)


class Formats(unittest.TestCase):
    def test_zerodha_console_xlsx_with_preamble_and_pledges(self):
        p = HI.parse("holdings-AB1234.xlsx", data=zerodha_console(), today=TODAY)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["format"], "xlsx")
        self.assertEqual(p["sheet"], "Equity")
        self.assertEqual(p["header_row"], 23)
        self.assertEqual(p["columns"]["symbol"], "Symbol")
        self.assertEqual(p["columns"]["qty"], ["Quantity Available", "Quantity Pledged (Margin)",
                                               "Quantity Pledged (Loan)"])
        self.assertEqual(p["columns"]["avg_price"], "Average Price")
        self.assertEqual(p["holdings"], [
            {"symbol": "RELIANCE.NS", "qty": 40, "avg_price": 1287.5, "buy_date": None},
            {"symbol": "M&M.NS", "qty": 12, "avg_price": 2990.0, "buy_date": None},
            {"symbol": "BAJAJ-AUTO.NS", "qty": 2, "avg_price": 8500.25, "buy_date": None}])
        self.assertEqual(p["counts"]["ok"], 3)

    def test_nothing_personal_leaves_the_parser(self):
        p = HI.parse("holdings.xlsx", data=zerodha_console(), today=TODAY)
        text = json.dumps(p)
        for secret in ("AB1234", "Karan", "2540", "5968"):           # values, not header names
            self.assertNotIn(secret, text.replace("holdings-AB1234", ""))
        self.assertIn("not stored", p["privacy"])

    def test_kite_web_csv(self):
        csv = ('"Instrument","Qty.","Avg. cost","LTP","Invested","Cur. val","P&L","Net chg.","Day chg."\n'
               '"RELIANCE",40,1287.5,1351,51500,54040,2540,4.93,-1.92\n'
               '"INFY-BE",5,"1,500.00",1,1,1,1,1,1\n'
               '"Total",,,,,,,,\n')
        p = HI.parse("holdings.csv", data=csv.encode(), today=TODAY)
        self.assertTrue(p["ok"])
        self.assertEqual(p["columns"]["symbol"], "Instrument")
        self.assertEqual(p["columns"]["avg_price"], "Avg. cost")
        self.assertEqual([h["symbol"] for h in p["holdings"]], ["RELIANCE.NS", "INFY.NS"])
        self.assertEqual(p["holdings"][1]["avg_price"], 1500.0)
        self.assertEqual(p["counts"]["skipped_blank"], 1)

    def test_groww_xlsx_name_isin_and_buy_value(self):
        rows = [["Name", "Karan Example"], ["Unique Client Code", "1234567"], [],
                ["Holdings statement as on 02-12-2026"], [],
                ["Stock Name", "ISIN", "Quantity", "Average buy price", "Buy value", "Closing price"],
                ["HDFC Bank Ltd", "INE040A01034", 10.0, 1600.0, 16000.0, 1001.0],
                ["Tata Consultancy Services", None, 3.0, None, 10500.0, 3400.0],
                ["Some Fund", "INF204KB14I2", 100.0, 10.0, 1000.0, 11.0]]
        p = HI.parse("Stocks_Holdings_Statement.xlsx", data=build_xlsx([("Sheet1", rows)]), today=TODAY)
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["columns"]["name"], "Stock Name")
        self.assertEqual(p["columns"]["isin"], "ISIN")
        by = {r["source"]["name"]: r for r in p["rows"]}
        self.assertEqual(by["HDFC Bank Ltd"]["symbol"], "HDFCBANK.NS")
        self.assertEqual(by["Tata Consultancy Services"]["symbol"], "TCS.NS")
        self.assertEqual(by["Tata Consultancy Services"]["avg_price"], 3500.0)      # buy value / quantity
        self.assertEqual(by["Some Fund"]["status"], "skipped")
        self.assertIn("mutual fund", by["Some Fund"]["reason"])
        self.assertNotIn("1234567", json.dumps(p))

    def test_semicolon_csv_with_indian_numbers_and_dates(self):
        csv = ("Scrip Name;ISIN;Qty;Avg. Price (Rs.);Buy Date\n"
               "Larsen & Toubro;INE018A01030;8;₹3,605.00;01-12-2025\n"
               "State Bank of India;INE062A01020;1,000;Rs. 802.10;2024-03-15\n")
        p = HI.parse("upstox.csv", data=csv.encode("utf-8"), today=TODAY)
        self.assertTrue(p["ok"], p)
        h = {x["symbol"]: x for x in p["holdings"]}
        self.assertEqual(h["LT.NS"]["avg_price"], 3605.0)
        self.assertEqual(h["LT.NS"]["buy_date"], "2025-12-01")
        self.assertEqual(h["SBIN.NS"]["qty"], 1000)
        self.assertEqual(h["SBIN.NS"]["buy_date"], "2024-03-15")

    def test_pasted_tab_separated_rows(self):
        text = "Symbol\tQuantity\tAverage Price\nTCS\t15\t3410\nNSE:ITC\t200\t418.25\n"
        p = HI.parse(None, text=text, today=TODAY)
        self.assertTrue(p["ok"])
        self.assertEqual(p["format"], "pasted")
        self.assertEqual([h["symbol"] for h in p["holdings"]], ["TCS.NS", "ITC.NS"])

    def test_cp1252_and_utf16_text(self):
        csv = "Symbol,Qty,Avg Price\nSBIN,10,700\n"
        self.assertTrue(HI.parse("a.csv", data=csv.encode("utf-16"), today=TODAY)["ok"])
        self.assertTrue(HI.parse("a.csv", data=("Symbol,Qty,Avg Price\nSBIN,10,700 \x80\n").encode("latin-1"),
                                 today=TODAY)["ok"])

    def test_excel_serial_dates_and_future_dates(self):
        rows = [["Symbol", "Qty", "Avg Price", "Purchase Date"], ["TCS", 1.0, 3000.0, 45658.0],
                ["INFY", 1.0, 1500.0, "2027-01-01"]]
        p = HI.parse("x.xlsx", data=build_xlsx([("S", rows)]), today=TODAY)
        h = {x["symbol"]: x for x in p["holdings"]}
        self.assertEqual(h["TCS.NS"]["buy_date"], "2025-01-01")
        self.assertIsNone(h["INFY.NS"]["buy_date"])


class Rows(unittest.TestCase):
    def test_bse_codes_and_unknown_symbols(self):
        csv = "Symbol,Qty,Avg Price\n500325,3,100\nZZZZNOTREAL,1,10\n"
        p = HI.parse("a.csv", data=csv.encode(), today=TODAY)
        st = [(r["source"]["symbol"], r["status"]) for r in p["rows"]]
        self.assertEqual(st[0], ("500325", "skipped"))
        self.assertIn("BSE scrip code", p["rows"][0]["reason"])
        self.assertEqual(st[1][1], "review")                       # maybe an ETF or a new listing
        self.assertEqual(p["holdings"], [])

    def test_merging_lots_of_one_stock(self):
        csv = "Symbol,Qty,Avg Price,Buy Date\nTCS,10,3000,2025-05-01\nTCS.NS,30,3400,2024-02-01\n"
        p = HI.parse("a.csv", data=csv.encode(), today=TODAY)
        self.assertEqual(p["holdings"], [{"symbol": "TCS.NS", "qty": 40, "avg_price": 3300.0,
                                          "buy_date": "2024-02-01"}])
        self.assertEqual(p["counts"]["merged"], 1)
        self.assertTrue(any("merged" in w for w in p["warnings"]))

    def test_problem_rows_go_to_review(self):
        csv = "Symbol,Qty,Avg Price\nTCS,2.5,3000\nINFY,4,\nITC,0,400\nSBIN,abc,10\n"
        p = HI.parse("a.csv", data=csv.encode(), today=TODAY)
        by = {r["source"]["symbol"]: r for r in p["rows"]}
        self.assertEqual(by["TCS"]["status"], "review")
        self.assertIn("whole number", by["TCS"]["reason"])
        self.assertEqual(by["INFY"]["status"], "review")
        self.assertIn("average buying price", by["INFY"]["reason"])
        self.assertNotIn("ITC", by)                              # quantity 0: sold out, skipped silently
        self.assertEqual(by["SBIN"]["status"], "review")
        self.assertEqual(p["holdings"], [])

    def test_ambiguous_names_offer_candidates(self):
        csv = "Company,Shares,Cost Price\nBajaj,5,100\n"
        p = HI.parse("a.csv", data=csv.encode(), today=TODAY)
        r = p["rows"][0]
        self.assertEqual(r["status"], "review")
        self.assertTrue(r["candidates"])
        self.assertTrue(all(c["symbol"].endswith(".NS") for c in r["candidates"]))


class Mapping(unittest.TestCase):
    CSV = "Stock code,Held,Cost per share\nRELIANCE,4,1200\n"

    def test_unknown_layout_returns_headers(self):
        p = HI.parse("a.csv", data=self.CSV.encode(), today=TODAY)
        self.assertFalse(p["ok"])
        self.assertEqual(p["headers"], ["Stock code", "Held", "Cost per share"])
        self.assertIn("Pick the columns", p["error"])

    def test_mapping_picks_the_columns(self):
        p = HI.parse("a.csv", data=self.CSV.encode(), today=TODAY,
                     mapping={"symbol": "Stock code", "qty": "Held", "avg_price": "Cost per share"})
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["holdings"], [{"symbol": "RELIANCE.NS", "qty": 4, "avg_price": 1200.0, "buy_date": None}])

    def test_mapping_can_unset_a_wrong_guess(self):
        csv = "Symbol,Qty,Avg Price,Rate\nTCS,1,3000,9\n"
        p = HI.parse("a.csv", data=csv.encode(), today=TODAY, mapping={"avg_price": "Rate"})
        self.assertEqual(p["holdings"][0]["avg_price"], 9.0)

    def test_bad_mapping_raises(self):
        with self.assertRaises(HI.ImportError_):
            HI.parse("a.csv", data=self.CSV.encode(), mapping={"colour": "Held"})
        with self.assertRaises(HI.ImportError_):
            HI.parse("a.csv", data=self.CSV.encode(), mapping={"symbol": ["a", "b"]})

    def test_mapping_header_missing(self):
        p = HI.parse("a.csv", data=self.CSV.encode(), mapping={"qty": "Nope", "symbol": "Stock code"})
        self.assertFalse(p["ok"])
        self.assertIn("not found", p["error"])


class Refusals(unittest.TestCase):
    def test_other_formats(self):
        for data, word in ((b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 100, ".xls"), (b"%PDF-1.7 ...", "PDF")):
            p = HI.parse("x", data=data)
            self.assertFalse(p["ok"])
            self.assertIn(word, p["error"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        self.assertIn(".ods", HI.parse("x.ods", data=buf.getvalue())["error"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("hello.txt", "hi")
        self.assertIn("not an Excel workbook", HI.parse("x.zip", data=buf.getvalue())["error"])
        self.assertIn("damaged", HI.parse("x.xlsx", data=b"PK\x03\x04garbage")["error"])

    def test_size_limits(self):
        big = b"Symbol,Qty,Avg\n" + b"TCS,1,1\n" * (HI.MAX_FILE_BYTES // 8 + 10)
        self.assertIn("2 MB", HI.parse("a.csv", data=big)["error"])
        self.assertIn("empty", HI.parse("a.csv", data=b"")["error"])

    def test_zip_bomb_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "<workbook/>")
            z.writestr("xl/sharedStrings.xml", b"<sst>" + b" " * (HI.MAX_XLSX_UNCOMPRESSED + 10) + b"</sst>")
        data = buf.getvalue()
        self.assertLess(len(data), HI.MAX_FILE_BYTES)
        p = HI.parse("bomb.xlsx", data=data)
        self.assertFalse(p["ok"])
        self.assertIn("too large", p["error"])

    def test_entities_are_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/workbook.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><workbook/>')
        self.assertIn("safely", HI.parse("x.xlsx", data=buf.getvalue())["error"])


if __name__ == "__main__":
    unittest.main()
