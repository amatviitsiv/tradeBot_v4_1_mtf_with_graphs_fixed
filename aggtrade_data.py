from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


AGGTRADE_COLUMNS = (
    "agg_trade_id",
    "price",
    "quantity",
    "first_trade_id",
    "last_trade_id",
    "timestamp",
    "buyer_is_maker",
)


@dataclass(frozen=True)
class AggTrade:
    agg_trade_id: int
    price: float
    quantity: float
    first_trade_id: int
    last_trade_id: int
    timestamp: int
    buyer_is_maker: bool

    @property
    def signed_quantity(self) -> float:
        # buyer_is_maker=True means the aggressive side was the seller.
        return -self.quantity if self.buyer_is_maker else self.quantity


def iter_aggtrades(path: Path) -> Iterator[AggTrade]:
    """Stream Binance USD-M aggTrades from CSV or ZIP without loading all rows."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if len(csv_names) != 1:
                raise ValueError(f"expected exactly one CSV in {path}, found {len(csv_names)}")
            with archive.open(csv_names[0]) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                yield from _iter_csv(text, path)
        return

    with path.open("r", encoding="utf-8", newline="") as handle:
        yield from _iter_csv(handle, path)


def _iter_csv(handle, source: Path) -> Iterator[AggTrade]:
    reader = csv.reader(handle)
    first = next(reader, None)
    if first is None:
        return

    rows = reader
    if not _looks_like_header(first):
        rows = _prepend(first, reader)

    previous_id: int | None = None
    previous_timestamp: int | None = None
    for line_number, row in enumerate(rows, start=2):
        if not row:
            continue
        if len(row) < 7:
            raise ValueError(f"{source}: line {line_number} has {len(row)} columns; expected at least 7")
        trade = AggTrade(
            agg_trade_id=int(row[0]),
            price=float(row[1]),
            quantity=float(row[2]),
            first_trade_id=int(row[3]),
            last_trade_id=int(row[4]),
            timestamp=int(row[5]),
            buyer_is_maker=_parse_bool(row[6]),
        )
        if previous_id is not None and trade.agg_trade_id <= previous_id:
            raise ValueError(f"{source}: aggregate trade IDs are not strictly increasing")
        if previous_timestamp is not None and trade.timestamp < previous_timestamp:
            raise ValueError(f"{source}: timestamps are not monotonic")
        previous_id = trade.agg_trade_id
        previous_timestamp = trade.timestamp
        yield trade


def _looks_like_header(row: list[str]) -> bool:
    normalized = {value.strip().lower().replace(" ", "_") for value in row}
    return bool(normalized & {"agg_trade_id", "aggtradeid", "price", "timestamp", "transact_time"})


def _prepend(first: list[str], reader: Iterator[list[str]]) -> Iterator[list[str]]:
    yield first
    yield from reader


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"true", "1"}:
        return True
    if normalized in {"false", "0"}:
        return False
    raise ValueError(f"unsupported boolean value: {value!r}")
