from pathlib import Path
import io
import zipfile

from aggtrade_stream import normalize_timestamp_ms, iter_aggtrades
from data_layout import DataLayout
from research.download_market_aggtrades import remote_name


def test_timestamp_normalizes_microseconds():
    assert normalize_timestamp_ms(1735689600010866) == 1735689600010
    assert normalize_timestamp_ms(1735689600010) == 1735689600010


def test_market_paths_are_separate(tmp_path):
    layout=DataLayout.from_project_root(tmp_path)
    assert layout.flow_symbol_year_dir("BTCUSDT",2025,"futures") == tmp_path/"data"/"data_flow"/"BTCUSDT"/"2025"
    assert layout.flow_symbol_year_dir("BTCUSDT",2025,"spot") == tmp_path/"data"/"data_spot_flow"/"BTCUSDT"/"2025"
    assert layout.derived_year_file("ETHUSDT",2025,"spot") == tmp_path/"data"/"data_flow_derived"/"spot"/"ETHUSDT"/"2025_microstructure.csv.gz"


def test_remote_name_common_to_spot_and_futures():
    assert remote_name("ethusdt",2024,3)=="ETHUSDT-aggTrades-2024-03.zip"


def test_spot_eight_column_row_is_accepted(tmp_path):
    path=tmp_path/"spot.zip"
    row="1,2000.0,0.5,10,10,1735689600010866,False,True\n"
    with zipfile.ZipFile(path,"w") as z:z.writestr("ETHUSDT-aggTrades-2025-01.csv",row)
    trades=list(iter_aggtrades(path))
    assert len(trades)==1
    assert trades[0].timestamp==1735689600010
