from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from aggtrade_stream import iter_aggtrades
from research.download_market_aggtrades import parse_checksum, remote_name


ROWS = (
    "1,100.0,2.0,10,11,1700000000000,false\n"
    "2,99.5,3.0,12,13,1700000000100,true\n"
)


class AggTradeDataTests(unittest.TestCase):
    def test_reads_headerless_zip_and_signed_quantity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "BTCUSDT-aggTrades-2024-01.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("BTCUSDT-aggTrades-2024-01.csv", ROWS)
            trades = list(iter_aggtrades(path))
            self.assertEqual(len(trades), 2)
            self.assertEqual(trades[0].signed_quantity, 2.0)
            self.assertEqual(trades[1].signed_quantity, -3.0)

    def test_allows_repeated_aggregate_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "repeated.csv"
            path.write_text(ROWS + "2,101,1,14,14,1700000000200,false\n", encoding="utf-8")
            trades = list(iter_aggtrades(path))
            self.assertEqual(len(trades), 3)

    def test_preserves_large_timestamp_disorder_for_bucket_consumer(self) -> None:
        rows = (
            "1,100,1,1,1,1700001000000,false\n"
            "2,101,1,2,2,1700000000000,false\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "disorder.csv"
            path.write_text(rows, encoding="utf-8")
            trades = list(iter_aggtrades(path))
            self.assertEqual([t.timestamp for t in trades], [1700001000000, 1700000000000])

    def test_checksum_parser(self) -> None:
        name = remote_name("BTCUSDT", 2024, 1)
        digest = "a" * 64
        self.assertEqual(parse_checksum(f"{digest}  {name}\n", name), digest)


if __name__ == "__main__":
    unittest.main()
