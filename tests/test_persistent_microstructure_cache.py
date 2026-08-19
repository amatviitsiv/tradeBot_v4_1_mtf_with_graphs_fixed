import zipfile
from research.persistent_microstructure_cache import build_month_cache, cache_path, load_month_cache

def _row(i,p,q,t,m=False): return [i,p,q,i,i,t,str(m).lower()]
def _zip(path, rows):
    with zipfile.ZipFile(path,"w",zipfile.ZIP_DEFLATED) as z:
        z.writestr(path.stem+".csv","\n".join(",".join(map(str,r)) for r in rows)+"\n")

def test_cache_path_layout(tmp_path):
    p=cache_path(tmp_path,"spot","BTCUSDT",2022,3)
    assert p == tmp_path/"spot"/"BTCUSDT"/"2022"/"2022-03_5s.csv.gz"

def test_build_and_resume_cache(tmp_path):
    raw=tmp_path/"BTCUSDT-aggTrades-2022-01.zip"
    _zip(raw,[_row(1,100,1,1000),_row(2,101,1,6000)])
    dst=cache_path(tmp_path/"cache","spot","BTCUSDT",2022,1)
    status,rows=build_month_cache(raw,dst,bucket_seconds=5)
    assert status=="written" and rows==2 and dst.exists()
    status2,rows2=build_month_cache(raw,dst,bucket_seconds=5)
    assert status2=="skipped" and rows2==-1

def test_load_cache(tmp_path):
    raw=tmp_path/"BTCUSDT-aggTrades-2022-01.zip"
    _zip(raw,[_row(1,100,1,1000)])
    dst=cache_path(tmp_path/"cache","spot","BTCUSDT",2022,1)
    build_month_cache(raw,dst)
    x=load_month_cache(dst)
    assert len(x)==1 and "imbalance" in x.columns
