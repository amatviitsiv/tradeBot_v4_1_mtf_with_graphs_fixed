from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


DEFAULT_YEARS = (2022, 2023, 2024, 2025)
SUPPORTED_SUFFIXES = (".csv", ".csv.gz")
MARKETS = ("futures", "spot")


@dataclass(frozen=True)
class DataLayout:
    """Canonical locations for historical market data.

    Existing futures aggTrades stay in data/data_flow for backward compatibility.
    Spot aggTrades use data/data_spot_flow. Derived caches are market-separated.
    """

    project_root: Path
    data_root: Path
    liquidity_root: Path
    futures_flow_root: Path
    spot_flow_root: Path
    derived_flow_root: Path

    @classmethod
    def from_project_root(cls, project_root: Path, data_root: Path | None = None) -> "DataLayout":
        root = project_root.resolve()
        resolved_data_root = (data_root or root / "data").resolve()
        return cls(
            project_root=root,
            data_root=resolved_data_root,
            liquidity_root=resolved_data_root / "data_liquidity",
            futures_flow_root=resolved_data_root / "data_flow",
            spot_flow_root=resolved_data_root / "data_spot_flow",
            derived_flow_root=resolved_data_root / "data_flow_derived",
        )

    @property
    def flow_root(self) -> Path:
        """Backward-compatible alias for existing futures data."""
        return self.futures_flow_root

    def candle_year_dir(self, year: int) -> Path:
        return self.data_root / f"data_{int(year)}"

    def liquidity_symbol_year_dir(self, symbol: str, year: int) -> Path:
        return self.liquidity_root / symbol.upper() / str(int(year))

    def market_flow_root(self, market: str) -> Path:
        market = normalize_market(market)
        return self.futures_flow_root if market == "futures" else self.spot_flow_root

    def flow_symbol_year_dir(self, symbol: str, year: int, market: str = "futures") -> Path:
        return self.market_flow_root(market) / symbol.upper() / str(int(year))

    def derived_symbol_dir(self, symbol: str, market: str) -> Path:
        return self.derived_flow_root / normalize_market(market) / symbol.upper()

    def derived_year_file(self, symbol: str, year: int, market: str) -> Path:
        return self.derived_symbol_dir(symbol, market) / f"{int(year)}_microstructure.csv.gz"

    def discover_flow_files(self, year: int, symbol: str, market: str = "futures") -> list[Path]:
        folder = self.flow_symbol_year_dir(symbol, year, market)
        if not folder.exists():
            return []
        return sorted(
            path for path in folder.rglob("*")
            if path.is_file() and path.suffix.lower() in {".zip", ".csv"}
            and "aggtrades" in path.name.lower()
        )

    def discover_candle_files(self, year: int, symbol: str, interval: str) -> list[Path]:
        folder = self.candle_year_dir(year)
        if not folder.exists():
            return []
        symbol_key = symbol.lower()
        interval_key = interval.lower()
        return sorted(
            path for path in _iter_supported_files(folder)
            if symbol_key in path.name.lower() and interval_key in path.name.lower()
        )

    def discover_liquidity_files(self, year: int, symbol: str) -> list[Path]:
        folder = self.liquidity_symbol_year_dir(symbol, year)
        if not folder.exists():
            return []
        return sorted(_iter_supported_files(folder))


def normalize_market(market: str) -> str:
    value = market.strip().lower()
    aliases = {"future": "futures", "futures": "futures", "um": "futures", "spot": "spot"}
    if value not in aliases:
        raise ValueError(f"unsupported market: {market!r}; expected spot or futures")
    return aliases[value]


def _iter_supported_files(folder: Path) -> Iterable[Path]:
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        lower_name = path.name.lower()
        if any(lower_name.endswith(suffix) for suffix in SUPPORTED_SUFFIXES):
            yield path
