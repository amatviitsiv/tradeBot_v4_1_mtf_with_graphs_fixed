from __future__ import annotations

import csv
import gzip
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, TextIO


TIME_COLUMNS = (
    "open_time", "opentime", "time", "timestamp", "datetime", "date",
    "funding_time", "fundingtime", "event_time", "eventtime",
    "create_time", "createtime", "calc_time", "calctime",
    "transact_time", "transacttime", "close_time", "closetime",
)
OHLCV_REQUIRED = ("open", "high", "low", "close", "volume")
FUNDING_COLUMNS = ("funding_rate", "fundingrate", "funding", "lastfundingrate")


@dataclass(frozen=True)
class CsvInspection:
    path: Path
    columns: tuple[str, ...]
    delimiter: str
    sample_rows: int
    kind: str
    errors: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return not self.errors


def inspect_csv(path: Path, sample_limit: int = 25) -> CsvInspection:
    errors: list[str] = []
    sample_rows = 0
    try:
        with _open_text(path) as stream:
            sample = stream.read(8192)
            if not sample.strip():
                return CsvInspection(path, (), ",", 0, "empty", ("empty file",))
            delimiter = _detect_delimiter(sample)
            stream.seek(0)
            reader = csv.reader(stream, delimiter=delimiter)
            first = next(reader, None)
            if first is None:
                return CsvInspection(path, (), delimiter, 0, "empty", ("empty file",))
            columns, has_header = _columns_from_first_row(first)
            if not has_header:
                columns = _default_columns(len(first))
                sample_rows = 1
            for _ in reader:
                sample_rows += 1
                if sample_rows >= sample_limit:
                    break
    except (OSError, UnicodeError, csv.Error) as exc:
        return CsvInspection(path, (), ",", 0, "unknown", (str(exc),))

    lowered = {_normalize_column(column) for column in columns}
    has_time = any(_normalize_column(name) in lowered for name in TIME_COLUMNS)
    has_ohlcv = all(_normalize_column(name) in lowered for name in OHLCV_REQUIRED)
    has_funding = any(_normalize_column(name) in lowered for name in FUNDING_COLUMNS)

    if has_ohlcv:
        kind = "candles"
        if not has_time:
            errors.append("OHLCV columns found, but no supported time column")
    elif has_funding:
        kind = "funding"
        if not has_time:
            errors.append("funding column found, but no supported time column")
    else:
        kind = "unknown"
        errors.append("unsupported columns")

    return CsvInspection(path, tuple(columns), delimiter, sample_rows, kind, tuple(errors))


def iter_dict_rows(path: Path) -> Iterator[dict[str, str]]:
    """Stream rows without loading an entire historical file into memory."""
    with _open_text(path) as stream:
        sample = stream.read(8192)
        delimiter = _detect_delimiter(sample)
        stream.seek(0)
        reader = csv.reader(stream, delimiter=delimiter)
        first = next(reader, None)
        if first is None:
            return
        columns, has_header = _columns_from_first_row(first)
        if not has_header:
            columns = _default_columns(len(first))
            yield dict(zip(columns, first))
        for row in reader:
            yield dict(zip(columns, row))


def _open_text(path: Path) -> TextIO:
    if path.name.lower().endswith(".gz"):
        return gzip.open(path, mode="rt", encoding="utf-8-sig", newline="")
    return path.open(mode="r", encoding="utf-8-sig", newline="")


def _detect_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def _columns_from_first_row(row: list[str]) -> tuple[list[str], bool]:
    normalized = [_normalize_column(value) for value in row]
    known = {_normalize_column(value) for value in (set(TIME_COLUMNS) | set(OHLCV_REQUIRED) | set(FUNDING_COLUMNS) | {
        "close_time", "quote_asset_volume", "qav", "trades", "num_trades",
        "taker_buy_base_asset_volume", "tbbav", "tbqav", "symbol",
    })}
    has_header = bool(set(normalized) & known)
    return ([value.strip() for value in row] if has_header else []), has_header


def _default_columns(length: int) -> list[str]:
    canonical = [
        "open_time", "open", "high", "low", "close", "volume",
        "close_time", "qav", "trades", "tbbav", "tbqav", "ignore",
    ]
    if length <= len(canonical):
        return canonical[:length]
    return canonical + [f"extra_{index}" for index in range(length - len(canonical))]


def _normalize_column(value: str) -> str:
    """Normalize snake_case, camelCase, spaces and punctuation to one comparable key."""
    return "".join(character for character in value.strip().lower() if character.isalnum())
