"""Paper trading (Fix 4): follow every VALIDATED strategy forward from the day it was validated.

    python scripts/paper_track.py              (run daily or weekly; appends one 'paper' event per strategy)

A strategy is only 'live-ready' after ~2-3 months of paper performance that does not contradict its holdout.
Uses the same sandbox, costs and execution delay as the research backtest, on the latest prices.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from nexus import backtest as bt  # noqa: E402
from nexus.agents.personas import AGENTS  # noqa: E402
from nexus.config import CONFIG  # noqa: E402
from nexus.data import load_macro, load_prices  # noqa: E402
from nexus.events import EventStore  # noqa: E402
from nexus.sandbox import run_full_period  # noqa: E402

MIN_DAYS = 63  # ~3 months before calling it live-ready


def main():
    store = EventStore(CONFIG.events_file)
    gen = {e["lineage_root"]: e["payload"] for e in store.all() if e["event_type"] == "generated" and e["version"] == 1}
    validated_at = {e["lineage_root"]: e["timestamp"] for e in store.all()
                    if e["event_type"] == "verdict" and e["payload"].get("verdict") == "VALIDATED"}
    macro = load_macro(CONFIG)
    cache = {}
    for L in store.lineages().values():
        if L["status"] != "VALIDATED":
            continue
        uni = gen.get(L["id"], {}).get("universe") or (AGENTS[L["agent"]].universe if L["agent"] in AGENTS else "CSI")
        if uni not in cache:
            cache[uni] = load_prices(uni, CONFIG)
        px = cache[uni]
        start = pd.Timestamp(validated_at[L["id"]][:10])
        days = int((px.index > start).sum())
        v = next((v for v in L["versions"] if v["status"] == "PASSED"), L["versions"][-1])
        if days < 5:
            print(f"{L['name']:<36} validated {start.date()}, only {days} new trading days of prices "
                  f"(data ends {px.index[-1].date()})")
            continue
        res = run_full_period(v["code"], px, CONFIG, macro)
        if not res.ok:
            print(f"{L['name']:<36} paper run failed: {res.error['message']}")
            continue
        out = bt.backtest(res.weights, px, store.trials_count(), start=start, cfg=CONFIG)
        st = out["stats"]
        status = "live-ready" if days >= MIN_DAYS and (st["sharpe"] or 0) > 0 else "paper"
        store.emit(lineage_root=L["id"], version=v["version"], agent=L["agent"], event_type="paper",
                   payload={"stats": st, "equity": out["equity"], "days": days, "since": str(start.date()),
                            "status": status})
        print(f"{L['name']:<36} {status:<10} {days:>4}d since {start.date()}  ret/yr {st['ann_ret']}  "
              f"Sharpe {st['sharpe']}  maxDD {st['maxdd']}")


if __name__ == "__main__":
    main()
