from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from data_layout import DataLayout
from historical_data import inspect_csv, iter_dict_rows


class HistoricalDataTests(unittest.TestCase):
    def test_discovers_expected_structure_and_reads_header_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candles = root / "data" / "data_2022"
            funding = root / "data" / "data_liquidity" / "BTCUSDT" / "2022"
            candles.mkdir(parents=True)
            funding.mkdir(parents=True)
            candle_file = candles / "BTCUSDT_15m.csv"
            candle_file.write_text("open_time,open,high,low,close,volume\n1,1,2,0,1.5,10\n", encoding="utf-8")
            funding_file = funding / "funding.csv"
            funding_file.write_text("timestamp,funding_rate\n1,0.0001\n", encoding="utf-8")

            layout = DataLayout.from_project_root(root)
            self.assertEqual(layout.discover_candle_files(2022, "BTCUSDT", "15m"), [candle_file])
            self.assertEqual(layout.discover_liquidity_files(2022, "BTCUSDT"), [funding_file])
            self.assertTrue(inspect_csv(candle_file).valid)
            self.assertEqual(inspect_csv(funding_file).kind, "funding")

    def test_headerless_binance_klines_are_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "BTCUSDT_1h.csv"
            path.write_text("1640995200000,47000,47500,46500,47200,123,1640998799999,1,2,3,4,0\n", encoding="utf-8")
            inspection = inspect_csv(path)
            self.assertTrue(inspection.valid)
            self.assertEqual(inspection.kind, "candles")
            rows = list(iter_dict_rows(path))
            self.assertEqual(rows[0]["close"], "47200")

    def test_binance_camel_case_funding_time_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "funding_rate.csv"
            path.write_text(
                "symbol,fundingTime,fundingRate,markPrice,indexPrice,extra\n"
                "BTCUSDT,1640995200000,0.0001,47000,46995,x\n",
                encoding="utf-8",
            )
            inspection = inspect_csv(path)
            self.assertTrue(inspection.valid)
            self.assertEqual(inspection.kind, "funding")


if __name__ == "__main__":
    unittest.main()
