import numpy as np
import pandas as pd

from research.persistent_microstructure_builder import (
    add_post_shock_features,
    add_post_shock_reactions,
    post_shock_events,
    summarize_post_shock,
    post_shock_consistency,
)

def _frame(n=400):
    x=pd.DataFrame({
        "ts":np.arange(n)*5000,
        "spot_close":np.full(n,100.0),
        "fut_close":np.full(n,100.0),
        "spot_notional":np.ones(n)*1000,
        "fut_notional":np.ones(n)*1000,
        "basis_bps":np.zeros(n),
    })
    x.loc[200,"spot_close"]=101.0
    x.loc[200,"fut_close"]=100.5
    x.loc[200,"basis_bps"]=-50.0
    x.loc[201:220,"fut_close"]=100.8
    return x

def test_shock_event_created():
    x=add_post_shock_features(_frame(),40)
    e=post_shock_events(x,2.0,2.0,12)
    assert not e.empty

def test_reactions_created():
    x=add_post_shock_features(_frame(),40)
    e=post_shock_events(x,2.0,2.0,12)
    r=add_post_shock_reactions(x,e,5,[15,60])
    assert "continuation_bps_60s" in r.columns
    assert "reversal_bps_60s" in r.columns

def test_summary_and_consistency():
    rows=[]
    for year in [2022,2023,2024]:
        for i in range(40):
            rows.append({
                "symbol":"ETHUSDT","year":year,"leader":"spot","shock_direction":"up",
                "basis_change_bps":12.0,
                "continuation_bps_15s":4.0,"reversal_bps_15s":-4.0,
            })
    e=pd.DataFrame(rows)
    s=summarize_post_shock(e,[15],30)
    c=post_shock_consistency(s,3)
    assert not s.empty and not c.empty
