from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


@dataclass(frozen=True)
class AggTrade:
    agg_trade_id: int
    price: float
    quantity: float
    first_trade_id: int
    last_trade_id: int
    timestamp: int  # normalized milliseconds UTC
    buyer_is_maker: bool

    @property
    def signed_quantity(self) -> float:
        return -self.quantity if self.buyer_is_maker else self.quantity


def normalize_timestamp_ms(value: int) -> int:
    """Normalize Binance millisecond/microsecond timestamps to milliseconds.

    Spot public data from 2025 onward may use microseconds. Values above 1e14 are
    treated as microseconds; historical millisecond values are left unchanged.
    """
    if value < 0:
        raise ValueError("negative timestamp")
    if value >= 100_000_000_000_000:
        return value // 1000
    return value


def iter_aggtrades(path: Path, skip_invalid_rows: bool = False) -> Iterator[AggTrade]:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if len(csv_names) != 1:
                raise ValueError(f"expected exactly one CSV in {path}, found {len(csv_names)}")
            with archive.open(csv_names[0]) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                yield from _iter_csv(text, path, skip_invalid_rows=skip_invalid_rows)
        return
    with path.open("r", encoding="utf-8", newline="") as handle:
        yield from _iter_csv(handle, path, skip_invalid_rows=skip_invalid_rows)


def _iter_csv(handle, source: Path, skip_invalid_rows: bool = False) -> Iterator[AggTrade]:
    reader = csv.reader(handle)
    first = next(reader, None)
    if first is None:
        return
    rows = reader if _looks_like_header(first) else _prepend(first, reader)
    for line_number, row in enumerate(rows, start=2):
        if not row:
            continue
        try:
            yield _parse_trade(row, source, line_number)
        except ValueError:
            if skip_invalid_rows:
                continue
            raise


def _parse_trade(row: list[str], source: Path, line_number: int) -> AggTrade:
    if len(row) < 7:
        raise ValueError(f"{source}: line {line_number} has {len(row)} columns; expected at least 7")
    try:
        raw_ts = int(row[5])
        trade = AggTrade(
            agg_trade_id=int(row[0]),
            price=float(row[1]),
            quantity=float(row[2]),
            first_trade_id=int(row[3]),
            last_trade_id=int(row[4]),
            timestamp=normalize_timestamp_ms(raw_ts),
            buyer_is_maker=_parse_bool(row[6]),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{source}: invalid row at line {line_number}: {exc}") from exc
    if trade.price <= 0:
        raise ValueError(f"{source}: non-positive price at line {line_number}")
    if trade.quantity <= 0:
        raise ValueError(f"{source}: non-positive quantity at line {line_number}")
    if trade.first_trade_id > trade.last_trade_id:
        raise ValueError(f"{source}: first_trade_id exceeds last_trade_id at line {line_number}")
    return trade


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
