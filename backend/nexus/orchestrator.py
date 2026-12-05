"""The NEXUS loop.

Per lineage, per version v:
  generated(v1) | patch(v>1)
  -> sandbox (static, runtime, contract, causal audit)
       fail -> sandbox_reject(v)
       pass -> rebacktest(v) -> SLP gates
                 fail -> sandbox_reject(v, with stats)
                 pass -> sealed holdout (run once) -> verdict VALIDATED | DEAD
  after sandbox_reject(v):
       v < max_attempts -> verdict RETRY(v) -> diagnosis(v) -> patch(v+1) -> loop
       else             -> verdict DEAD(v)
"""
from __future__ import annotations

import random
import re
import threading
import time
from collections import Counter
import traceback as tb_mod
from datetime import datetime, timezone

import pandas as pd

from . import backtest as bt
from .agents.personas import AGENTS
from .config import CONFIG
from .book import book_improvement, book_members, max_correlation
from .data import load_macro, load_prices
from .events import EventStore
from .llm import get_llm
from .repair import repair, unified_diff
from .sandbox import run_full_period, run_sandbox


class Stopped(Exception):
    pass


class Orchestrator:
    def __init__(self, cfg=CONFIG, store: EventStore | None = None, llm=None):
        self.cfg = cfg
        cfg.ensure_dirs()
        self.store = store or EventStore(cfg.events_file)
        self.llm = llm or get_llm(cfg)
        self._prices: dict[str, tuple[float, pd.DataFrame]] = {}
        self._run = threading.Event()      # set = running
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._agent_turn = 0
        self._rng = random.Random()
        self.state = {
            "status": "stopped", "current": None, "cycles": 0, "last_error": None,
            "max_attempts": cfg.max_attempts, "agents_enabled": list(cfg.agents_enabled),
            "started_at": None,
        }

    # ---------------------------------------------------------------- control
    def start(self):
        self._stop.clear()
        self._run.set()
        self.state["status"] = "running"
        if not self._thread or not self._thread.is_alive():
            self.state["started_at"] = _now()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="nexus-loop")
            self._thread.start()

    def pause(self):
        self._run.clear()
        self.state["status"] = "paused"

    def stop(self):
        self._stop.set()
        self._run.set()
        self.state["status"] = "stopping"

    def configure(self, max_attempts: int | None = None, agents_enabled: list[str] | None = None):
        if max_attempts is not None:
            self.cfg.max_attempts = max(1, min(int(max_attempts), 10))
            self.state["max_attempts"] = self.cfg.max_attempts
        if agents_enabled is not None:
            valid = [a for a in agents_enabled if a in AGENTS]
            self.state["agents_enabled"] = valid

    def _checkpoint(self, **current):
        if current:
            self.state["current"] = {**(self.state["current"] or {}), **current}
        while not self._run.is_set():
            time.sleep(0.2)
        if self._stop.is_set():
            raise Stopped()

    # ------------------------------------------------------------------ loop
    def _loop(self):
        try:
            while not self._stop.is_set():
                self._checkpoint()
                try:
                    self.run_cycle()
                    self.state["last_error"] = None
                except Stopped:
                    break
                except Exception as e:  # noqa: BLE001  (infra failure: log, back off, keep going)
                    self.state["last_error"] = {"at": _now(), "message": f"{type(e).__name__}: {e}",
                                                "traceback": tb_mod.format_exc()[-2000:]}
                    time.sleep(10)
                self.state["cycles"] += 1
                self.state["current"] = None
                time.sleep(self.cfg.cycle_sleep_s)
        finally:
            self.state["status"] = "stopped"
            self.state["current"] = None

    def run_cycle(self):
        """Pending seeded (legacy) lineages first, otherwise the next enabled agent generates."""
        pending = [p for p in self.store.pending_lineages() if p["agent"] in self.state["agents_enabled"]]
        if pending:
            e = pending[0]
            return self.process_lineage(AGENTS[e["agent"]], e["lineage_root"], e["payload"]["thesis"],
                                        e["payload"]["code"], universe=e["payload"].get("universe"))
        enabled = self.state["agents_enabled"]
        if not enabled:
            time.sleep(2)
            return None
        agent = AGENTS[enabled[self._agent_turn % len(enabled)]]
        self._agent_turn += 1
        return self.generate_and_process(agent)

    # ------------------------------------------------------------- evolution
    def _generated_index(self) -> dict[str, dict]:
        return {e["lineage_root"]: e["payload"] for e in self.store.all()
                if e["event_type"] == "generated" and e["version"] == 1}

    def _universe_of(self, lineage_agent: str, payload: dict) -> str:
        return payload.get("universe") or (AGENTS[lineage_agent].universe if lineage_agent in AGENTS else "CSI")

    def near_misses(self, universe: str, k: int = 5) -> list[dict]:
        """Strategies that ran and produced a Sharpe >= near_miss_sharpe but did not make the book."""
        gen = self._generated_index()
        children = Counter(p.get("parent") for p in gen.values() if p.get("parent"))
        out = []
        for L in self.store.lineages().values():
            if L["agent"] == "REF" or L["status"] == "VALIDATED" or L["id"] not in gen:
                continue
            if self._universe_of(L["agent"], gen[L["id"]]) != universe:
                continue
            if children[L["id"]] >= self.cfg.max_children_per_parent:
                continue
            scored = [v for v in L["versions"] if v.get("stats") and v.get("code")]
            if not scored:
                continue
            v = max(scored, key=lambda v: v["stats"].get("sharpe") or -9)
            sh = v["stats"].get("sharpe") or -9
            if sh >= self.cfg.near_miss_sharpe:
                out.append({"id": L["id"], "name": L["name"], "thesis": L["thesis"], "code": v["code"],
                            "stats": v["stats"], "error": (v.get("error") or {}).get("message"),
                            "holdout": (v.get("holdout") or {}).get("stats")})
        return sorted(out, key=lambda x: -(x["stats"].get("sharpe") or 0))[:k]

    def references(self) -> list[dict]:
        return [{"id": L["id"], "name": L["name"], "thesis": L["thesis"], "code": L["versions"][0]["code"],
                 "stats": L["versions"][0].get("stats")}
                for L in self.store.lineages().values() if L["agent"] == "REF" and L["versions"][0].get("code")]

    def failure_digest(self, agent_code: str, n: int = 30) -> str:
        rej = [e for e in self.store.all() if e["agent"] == agent_code and e["event_type"] == "sandbox_reject"][-n:]
        if not rej:
            return ""
        norm = Counter(re.sub(r"[0-9.]+", "#", (e["payload"].get("error") or {}).get("message", ""))[:110]
                       for e in rej)
        lines = "\n".join(f"- {c}x  {m}" for m, c in norm.most_common(5))
        return (f"Your last {len(rej)} rejections were mostly these. AVOID repeating them "
                f"(use the qlib helpers; they prevent shape/index/NaN errors):\n{lines}\n")

    def _plan(self, agent) -> dict:
        """Decide what this generation is: M12 catalogue entry, mutation, combination, or a fresh idea."""
        if agent.code == "M12":
            from .agents.catalog import load_catalog
            done = {p.get("catalog_id") for p in self._generated_index().values()}
            todo = [c for c in load_catalog() if c["id"] not in done]
            if todo:
                c = todo[0]
                task = (f"Implement this published model.\n"
                        f"CATALOGUE ID: {c['id']}\nMODEL: {c['name']}\nCITATION: {c.get('citation', '')}\n"
                        f"RULE: {c['rule']}\n"
                        f"{'Use the macro panel (2nd argument).' if c.get('uses_macro') else 'Closes only.'}\n"
                        f"Use <name>{c['id']}</name>.")
                return {"mode": "replicate", "universe": c["universe"], "task": task, "catalog_id": c["id"],
                        "citation": c.get("citation")}
        universe = agent.universe
        r = self._rng.random()
        if r < self.cfg.evo_mutate:
            nm = self.near_misses(universe)
            if nm:
                p = nm[0] if self._rng.random() < 0.6 else self._rng.choice(nm)
                st = p["stats"]
                task = (f"EVOLVE a near-miss instead of starting from scratch.\n"
                        f"PARENT: {p['name']} (research Sharpe {st.get('sharpe')}, DSR {st.get('dsr')}, max DD "
                        f"{st.get('maxdd')}, turnover {st.get('turnover_ann')}x/yr)\n"
                        f"PARENT THESIS: {p['thesis']}\nWHY IT DID NOT MAKE THE BOOK: {p['error'] or 'see stats'}\n"
                        f"PARENT CODE:\n```python\n{p['code']}```\n"
                        f"Make ONE structural change that addresses the weakness (signal definition, risk scaling, "
                        f"rebalance frequency, a regime or macro filter, an exit rule). Do NOT tune numbers to the "
                        f"backtest; every child counts as a trial in the Deflated Sharpe. Give it a new <name>.")
                return {"mode": "mutate", "universe": universe, "task": task, "parent": p["id"],
                        "parent_sharpe": st.get("sharpe")}
        if r < self.cfg.evo_mutate + self.cfg.evo_combine:
            refs = [x for x in self.references() if x["code"]]
            if refs and universe == "CSI" or refs and self._rng.random() < 0.5:
                ref = self._rng.choice(refs)
                task = (f"COMBINE your method family with this validated reference strategy.\n"
                        f"REFERENCE: {ref['name']} (research Sharpe {(ref['stats'] or {}).get('sharpe')})\n"
                        f"REFERENCE THESIS: {ref['thesis'][:600]}\n"
                        f"REFERENCE CODE (written for a cross-asset ETF universe; adapt the idea, not the tickers):\n"
                        f"```python\n{ref['code']}```\n"
                        f"Build a strategy in YOUR method family that uses the reference idea as a filter, overlay "
                        f"or sizing rule, so that the result is NOT just a copy of it (it must be < 0.7 correlated "
                        f"with the reference to be admitted).")
                return {"mode": "combine", "universe": universe, "task": task, "parent": ref["id"]}
        return {"mode": "new", "universe": universe, "task": ""}

    def generate_and_process(self, agent):
        plan = self._plan(agent)
        self._checkpoint(agent=agent.code, stage=f"generating ({plan['mode']})", lineage=None, version=1)
        tickers = list(self.prices(plan["universe"]).columns)
        text = self.llm.chat(agent.system_prompt(),
                             agent.user_prompt(tickers, self.store.recent_theses(agent.code),
                                               extra=self.failure_digest(agent.code), task=plan["task"]),
                             self.cfg.llm_temperature)
        s = agent.parse(text)
        meta = {k: plan[k] for k in ("mode", "universe", "parent", "parent_sharpe", "catalog_id", "citation")
                if plan.get(k) is not None}
        self.store.emit(lineage_root=s["lineage_root"], version=1, agent=agent.code, event_type="generated",
                        payload={"name": s["name"], "thesis": s["thesis"], "code": s["code"], "source": "agent",
                                 **meta})
        return self.process_lineage(agent, s["lineage_root"], s["thesis"], s["code"], universe=plan["universe"])

    # -------------------------------------------------------- lineage engine
    def _book_gate(self, stats: dict, equity: dict, error: dict | None):
        """Fix 5. Returns (error, note): correlation gate on passes, diversifier rule on near-misses."""
        members = book_members(self.store.lineages())
        if not members:
            return error, None
        rho, who = max_correlation(equity, members)
        too_close = rho is not None and rho > self.cfg.max_book_corr
        if error is None:
            if too_close:
                return {"type": "risk_limit", "line": None,
                        "message": f"RiskLimit: weekly returns {rho:.2f} correlated with book member {who} "
                                   f"(> {self.cfg.max_book_corr}); adds no diversification"}, None
            return None, {"admitted_as": "standalone", "book_corr": None if rho is None else round(rho, 3)}
        if (error["type"] == "perf_bar" and not too_close
                and (stats.get("sharpe") or 0) >= self.cfg.diversifier_min_sharpe and (stats.get("alpha_ann") or 0) > 0):
            imp = book_improvement(equity, members)
            if imp and imp[1] - imp[0] >= self.cfg.min_book_improvement:
                return None, {"admitted_as": "diversifier", "book_sharpe_before": round(imp[0], 3),
                              "book_sharpe_after": round(imp[1], 3),
                              "book_corr": None if rho is None else round(rho, 3),
                              "standalone_failure": error["message"]}
        return error, None

    def process_lineage(self, agent, lineage: str, thesis: str, code: str, universe: str | None = None) -> str:
        px_full = self.prices(universe or agent.universe)
        macro = self.macro()
        research = px_full.loc[: self.cfg.research_end]
        version = 1
        emit = lambda et, p, v=None: self.store.emit(  # noqa: E731
            lineage_root=lineage, version=v or version, agent=agent.code, event_type=et, payload=p)

        while True:
            self._checkpoint(agent=agent.code, lineage=lineage, version=version, stage="sandbox")
            res = run_sandbox(code, research, self.cfg, macro)
            code = res.extra.get("code", code)          # source auto-fixes are part of this version
            autofix = res.extra.get("autofix") or []
            stats = equity = None
            error, trace = res.error, res.traceback

            if res.ok:
                self._checkpoint(stage="backtest")
                n_trials = self.store.trials_count()
                out = bt.backtest(res.weights, research, n_trials, cfg=self.cfg)
                stats, equity = out["stats"], out["equity"]
                emit("rebacktest", {"stats": stats, "equity": equity, "window": "research",
                                    **({"autofix": autofix} if autofix else {})})
                error = bt.gate(stats, self.cfg)
                error, note = self._book_gate(stats, equity, error)
                if error is None:
                    return self._holdout(agent, lineage, version, code, px_full, n_trials, emit, macro, note)

            reject = {"code": code, "error": error}
            if autofix:
                reject["autofix"] = autofix
            if trace:
                reject["traceback"] = trace
            if stats:
                reject["stats"], reject["equity"] = stats, equity
            emit("sandbox_reject", reject)

            if version >= self.cfg.max_attempts:
                emit("verdict", {"verdict": "DEAD", "cause_of_death": error["message"],
                                 "error": error, "attempts": version, "stats": stats})
                return "DEAD"

            emit("verdict", {"verdict": "RETRY", "error": error, "attempts": version})
            self._checkpoint(stage="diagnosing")
            try:
                fix = repair(self.llm, self.cfg, thesis, code, error, trace, stats, attempt=version)
            except Exception as e:  # noqa: BLE001
                emit("verdict", {"verdict": "DEAD", "attempts": version,
                                 "cause_of_death": f"Repair agent failed: {type(e).__name__}: {e}"})
                return "DEAD"
            emit("diagnosis", {"diagnosis": fix["diagnosis"], "error": error, "thesis": thesis})
            self._checkpoint(stage="patching")
            new_v = version + 1
            emit("patch", {"code": fix["code"], "diff": unified_diff(code, fix["code"], version, new_v),
                           "diagnosis": fix["diagnosis"], "parent_version": version}, v=new_v)
            code, version = fix["code"], new_v

    def _holdout(self, agent, lineage, version, code, px_full, n_trials, emit, macro=None, note=None) -> str:
        note = note or {}
        self._checkpoint(stage="holdout")
        start = pd.Timestamp(self.cfg.research_end) + pd.Timedelta(days=1)
        if px_full.index[-1] <= start + pd.Timedelta(days=90):
            emit("verdict", {"verdict": "VALIDATED", "attempts": version, "holdout": None,
                             "note": "no holdout data available", **note})
            return "VALIDATED"
        res = run_full_period(code, px_full, self.cfg, macro)
        if not res.ok:
            emit("verdict", {"verdict": "DEAD", "attempts": version, "error": res.error,
                             "cause_of_death": f"Holdout run failed: {res.error['message']}"})
            return "DEAD"
        out = bt.backtest(res.weights, px_full, n_trials, start=start, cfg=self.cfg)
        hs = out["stats"]
        holdout = {"stats": hs, "equity": out["equity"], "window": "holdout"}
        if (hs["sharpe"] or 0) <= self.cfg.min_holdout_sharpe:
            # a holdout failure is final: repairing against the holdout would contaminate it
            emit("verdict", {"verdict": "DEAD", "attempts": version, "holdout": holdout,
                             "error": {"type": "perf_bar", "line": None,
                                       "message": f"PerfBar: sealed holdout Sharpe {hs['sharpe']} "
                                                  f"<= {self.cfg.min_holdout_sharpe}"},
                             "cause_of_death": f"Passed research gates, failed sealed holdout "
                                               f"(Sharpe {hs['sharpe']}). Overfit to research window."})
            return "DEAD"
        emit("verdict", {"verdict": "VALIDATED", "attempts": version, "holdout": holdout, **note})
        return "VALIDATED"

    # ------------------------------------------------------------------ data
    def macro(self):
        cached = self._prices.get("__macro__")
        if cached and time.time() - cached[0] < 86400:
            return cached[1]
        try:
            mac = load_macro(self.cfg)
        except Exception:  # noqa: BLE001  (macro is optional; strategies get macro=None)
            mac = None
        self._prices["__macro__"] = (time.time(), mac)
        return mac

    def prices(self, universe: str) -> pd.DataFrame:
        cached = self._prices.get(universe)
        if cached and time.time() - cached[0] < 86400:
            return cached[1]
        px = load_prices(universe, self.cfg)
        self._prices[universe] = (time.time(), px)
        return px


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
