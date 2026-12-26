#!/usr/bin/env python3
"""Live Meteora DLMM Memecoin LP Paper Trading Bot.

Replicates the exact single-sided SOL Bid-Ask playbook reverse-engineered from
verified 0-red-month Solana memecoin LP wallets (6pjpQrfJ, FYSnx38w, 6pmpBZfr, AQgwjnhA, 2BWiH5bX).

Usage:
  python3 bot.py --strategy sniper --capital-sol 20 --interval 30
  python3 bot.py --strategy swing --capital-sol 20 --cycles 5 --interval 15
  python3 bot.py --status
  python3 bot.py --reset --strategy sniper --capital-sol 20
"""

import argparse
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from config import PRESETS, StrategyConfig
from discord_notifier import DiscordNotifier
from dlmm_math import DLMMPosition
from meteora_api import MeteoraClient, score_and_filter_pools
from storage import PaperStore


def evaluate_exit(
    pos: DLMMPosition,
    m: Dict,
    ftvl_30m: float,
    now_ts: float,
    cfg: StrategyConfig,
) -> Optional[str]:
    """Apply whale-derived exit rules and return an exit reason string or None."""
    pnl_pct = m["pnl_sol_pct"]
    status = m["status"]
    age_min = m["age_minutes"]

    # 1. Take-profit target hit
    if pnl_pct >= cfg.take_profit_sol_pct:
        return f"TP_TARGET (+{pnl_pct:.2f}% SOL)"

    # 2. Hard stop-loss hit
    if pnl_pct <= cfg.stop_loss_sol_pct:
        return f"STOP_LOSS ({pnl_pct:.2f}% SOL)"

    # 3. Price pumped ABOVE range (100% back in SOL -> lock profit or free capital!)
    if status == "OOR_ABOVE":
        if pnl_pct >= cfg.oor_above_min_profit_pct:
            return f"OOR_ABOVE_PROFIT (+{pnl_pct:.2f}% SOL, 100% SOL)"
        if pos.oor_above_since is not None:
            idle_min = (now_ts - pos.oor_above_since) / 60.0
            if idle_min >= cfg.oor_above_idle_minutes:
                return f"OOR_ABOVE_REDEPLOY (idle {idle_min:.0f}m, {pnl_pct:+.2f}% SOL)"

    # 4. Price dumped BELOW lower bin (100% memecoin -> cut before rug deepens!)
    if status == "OOR_BELOW" and pos.oor_below_since is not None:
        below_min = (now_ts - pos.oor_below_since) / 60.0
        if below_min >= cfg.oor_below_cut_minutes:
            return f"OOR_BELOW_CUT (below {below_min:.0f}m, {pnl_pct:+.2f}% SOL)"

    # 5. Fee decay exit (if volume dries up after initial hold and we're at/near breakeven+)
    if age_min >= cfg.fee_decay_min_age_minutes and ftvl_30m < cfg.fee_decay_min_30m_pct and pnl_pct >= -0.2:
        return f"FEE_DECAY (30m_ftvl={ftvl_30m:.3f}%, {pnl_pct:+.2f}% SOL)"

    # 6. Max hold duration reached
    if age_min >= cfg.max_hold_hours * 60.0:
        return f"MAX_HOLD ({age_min/60.0:.1f}h, {pnl_pct:+.2f}% SOL)"

    return None


def extract_cum_fees(pool_data: Dict) -> Optional[float]:
    cm = pool_data.get("cumulative_metrics") or {}
    val = cm.get("fees")
    try:
        return float(val) if val is not None else None
    except (TypeError, ValueError):
        return None


class PaperBot:
    def __init__(
        self,
        cfg: StrategyConfig,
        store: PaperStore,
        client: MeteoraClient,
        notifier: Optional[DiscordNotifier] = None,
        summary_every_min: int = 60,
    ):
        self.cfg = cfg
        self.store = store
        self.client = client
        self.notifier = notifier or DiscordNotifier(None)
        self.summary_every_min = summary_every_min
        self._last_summary_ts = time.time()

    def run_cycle(self, portfolio: Dict) -> Dict:
        now_ts = time.time()
        ts_str = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        cash_sol = float(portfolio["cash_sol"])
        open_positions = self.store.load_open_positions()

        # 1. Fetch live pool scan (top by 1h fees + top by 24h fees merged)
        pools_1h = self.client.get_top_pools(sort_by="fee_1h:desc", page_size=80)
        pools_24h = self.client.get_top_pools(sort_by="fee_24h:desc", page_size=60)
        pool_map: Dict[str, Dict] = {}
        for p in pools_1h + pools_24h:
            if p.get("address"):
                pool_map[p["address"]] = p

        sol_price = self.client.get_sol_price_usd()

        # 2. Update all currently open positions & evaluate exit rules
        surviving_positions: List[Tuple[DLMMPosition, Dict]] = []
        closed_events: List[Dict] = []

        for pos in open_positions:
            pdata = pool_map.get(pos.pool_address) or self.client.get_pool(pos.pool_address)
            if not pdata:
                m = pos.metrics(pos.last_price, sol_price)
                surviving_positions.append((pos, m))
                continue

            price = float(pdata.get("current_price") or pos.last_price)
            p_sol_price = float((pdata.get("token_y") or {}).get("price") or sol_price)
            if p_sol_price > 1.0:
                sol_price = p_sol_price
            tvl = float(pdata.get("tvl") or 0)
            fees_30m = float((pdata.get("fees") or {}).get("30m") or 0)
            ftvl_30m = float((pdata.get("fee_tvl_ratio") or {}).get("30m") or 0)
            cum_fees = extract_cum_fees(pdata)

            m = pos.update_live(
                new_price=price,
                sol_price_usd=sol_price,
                pool_tvl_usd=tvl,
                fees_30m_usd=fees_30m,
                now_ts=now_ts,
                concentration_factor=self.cfg.fee_concentration_factor,
                cum_fees_usd=cum_fees,
            )

            exit_reason = evaluate_exit(pos, m, ftvl_30m, now_ts, self.cfg)
            if exit_reason:
                net_sol, swap_cost = pos.close_proceeds_sol(
                    price=price,
                    tx_fee_sol=self.cfg.tx_fee_sol,
                    exit_swap_slippage_pct=self.cfg.exit_swap_slippage_pct,
                )
                cash_sol += net_sol
                ev = self.store.record_closed_trade(
                    strategy=self.cfg.name,
                    pos=pos,
                    exit_time=now_ts,
                    exit_price=price,
                    exit_sol_price_usd=sol_price,
                    net_sol_received=net_sol,
                    swap_cost_sol=swap_cost,
                    exit_sol_ratio_pct=m["sol_ratio_pct"],
                    exit_reason=exit_reason,
                )
                self.store.set_cooldown(pos.pool_address, now_ts + self.cfg.pool_cooldown_minutes * 60.0)
                closed_events.append(ev)
            else:
                self.store.save_open_position(pos)
                surviving_positions.append((pos, m))

        # 3. Screen candidates & enter new positions if slots & SOL cash available
        open_pool_addrs = {pos.pool_address for pos, _ in surviving_positions}
        open_base_mints = {pos.base_mint for pos, _ in surviving_positions}
        cooldown_addrs = self.store.get_active_cooldowns(now_ts)

        candidates = score_and_filter_pools(
            pools=list(pool_map.values()),
            cfg=self.cfg,
            exclude_pool_addrs=open_pool_addrs | cooldown_addrs,
            exclude_base_mints=open_base_mints,
        )

        open_val_sol = sum(m["total_sol"] for _, m in surviving_positions)
        total_equity_sol = cash_sol + open_val_sol

        opened_events: List[Dict] = []
        slots_free = self.cfg.max_open_positions - len(surviving_positions)

        for cand in candidates:
            if slots_free <= 0:
                break
            if cand["base_mint"] in open_base_mints:
                continue

            target_sol = total_equity_sol * self.cfg.position_size_pct
            alloc_sol = min(target_sol, cash_sol - self.cfg.tx_fee_sol - 0.05)  # keep tiny gas reserve
            if alloc_sol < self.cfg.min_position_sol:
                break

            pdata = cand["pool"]
            pc = pdata.get("pool_config") or {}
            p_sol_price = cand["sol_price"] if cand["sol_price"] > 1.0 else sol_price
            pos = DLMMPosition.open_single_sided_sol(
                position_id=f"paper_{uuid.uuid4().hex[:10]}",
                pool_address=cand["address"],
                pool_name=cand["name"],
                base_mint=cand["base_mint"],
                bin_step=cand["bin_step"],
                base_fee_pct=cand["base_fee_pct"],
                protocol_fee_pct=float(pc.get("protocol_fee_pct") or 10.0),
                shape=self.cfg.shape,
                bin_width=self.cfg.bin_width,
                entry_offset_bins=self.cfg.entry_offset_bins,
                entry_price=cand["current_price"],
                sol_price_usd=p_sol_price,
                deposit_sol=alloc_sol,
                entry_time=now_ts,
                tx_fee_sol=self.cfg.tx_fee_sol,
                cum_fees_usd=extract_cum_fees(pdata),
            )
            cash_sol -= (alloc_sol + self.cfg.tx_fee_sol)
            self.store.save_open_position(pos)
            m = pos.metrics(cand["current_price"], p_sol_price)
            surviving_positions.append((pos, m))
            open_base_mints.add(cand["base_mint"])
            slots_free -= 1
            opened_events.append({
                "pool_address": cand["address"],
                "pool_name": cand["name"],
                "deposit_sol": alloc_sol,
                "bin_step": cand["bin_step"],
                "base_fee_pct": cand["base_fee_pct"],
                "bin_width": self.cfg.bin_width,
                "ftvl_1h": cand["ftvl_1h"],
                "tvl": cand["tvl"],
                "min_price": pos.min_price,
                "max_price": pos.max_price,
                "score": cand["score"],
            })

        # Persist updated cash & equity snapshot
        self.store.update_cash(cash_sol)
        open_val_sol = sum(m["total_sol"] for _, m in surviving_positions)
        self.store.log_equity(now_ts, sol_price, cash_sol, open_val_sol, len(surviving_positions))
        portfolio["cash_sol"] = cash_sol

        # 4. Send Discord webhook alerts (open, close, periodic summary)
        if self.notifier.enabled:
            closed_sum = self.store.get_closed_summary()
            eq_sol = cash_sol + open_val_sol
            init_sol = float(portfolio["initial_sol"])
            for ev in opened_events:
                ok, info = self.notifier.notify_open(ev, sol_price)
                if not ok:
                    print(f"  [WARN] Discord open alert failed: {info}")
            for ev in closed_events:
                ok, info = self.notifier.notify_close(ev, eq_sol, init_sol, sol_price, closed_sum)
                if not ok:
                    print(f"  [WARN] Discord close alert failed: {info}")
            if self.summary_every_min > 0 and (now_ts - self._last_summary_ts) >= self.summary_every_min * 60.0:
                ok, info = self.notifier.notify_summary(
                    strategy=self.cfg.name,
                    initial_sol=init_sol,
                    cash_sol=cash_sol,
                    sol_price=sol_price,
                    open_items=surviving_positions,
                    closed_sum=closed_sum,
                )
                if ok:
                    self._last_summary_ts = now_ts
                else:
                    print(f"  [WARN] Discord summary alert failed: {info}")

        # 5. Print clean status dashboard
        self._print_dashboard(
            ts_str=ts_str,
            portfolio=portfolio,
            sol_price=sol_price,
            open_items=surviving_positions,
            opened_events=opened_events,
            closed_events=closed_events,
            top_candidates=candidates[:5],
        )
        return {
            "opened": len(opened_events),
            "closed": len(closed_events),
            "open_count": len(surviving_positions),
            "equity_sol": cash_sol + open_val_sol,
        }

    def _print_dashboard(
        self,
        ts_str: str,
        portfolio: Dict,
        sol_price: float,
        open_items: List[Tuple[DLMMPosition, Dict]],
        opened_events: List[Dict],
        closed_events: List[Dict],
        top_candidates: List[Dict],
    ) -> None:
        init_sol = float(portfolio["initial_sol"])
        cash_sol = float(portfolio["cash_sol"])
        open_val_sol = sum(m["total_sol"] for _, m in open_items)
        eq_sol = cash_sol + open_val_sol
        eq_pnl_sol = eq_sol - init_sol
        eq_pnl_pct = (eq_pnl_sol / init_sol * 100.0) if init_sol > 0 else 0.0
        closed_sum = self.store.get_closed_summary()

        print("=" * 98)
        print(
            f"[{ts_str}] Strategy: {self.cfg.name.upper()} ({self.cfg.shape}, {self.cfg.bin_width} bins) | "
            f"SOL=${sol_price:.2f}"
        )
        print(
            f"Equity: {eq_sol:.4f} SOL (${eq_sol*sol_price:,.2f}) | "
            f"Cash: {cash_sol:.4f} SOL | Open: {open_val_sol:.4f} SOL ({len(open_items)}/{self.cfg.max_open_positions}) | "
            f"Total PnL: {eq_pnl_sol:+.4f} SOL ({eq_pnl_pct:+.2f}%)"
        )
        print(
            f"Closed Trades: {closed_sum['count']} | WinRate(SOL): {closed_sum['wr_sol']:.1f}% | "
            f"Realized PnL: {closed_sum['pnl_sol']:+.4f} SOL (${closed_sum['pnl_usd']:+.2f}) | "
            f"Realized Fees: {closed_sum['fees_sol']:.4f} SOL"
        )

        for ev in opened_events:
            down_pct = ((ev["min_price"] / ev["max_price"]) - 1.0) * 100.0
            print(
                f"  [+] OPEN  {ev['pool_name']:14s} | {ev['deposit_sol']:.2f} SOL | "
                f"bs={ev['bin_step']} bf={ev['base_fee_pct']}% | Range: {down_pct:.1f}%..0% | "
                f"TVL=${ev['tvl']:,.0f} Fee/TVL(1h)={ev['ftvl_1h']:.2f}% Score={ev['score']:.2f}"
            )

        for ev in closed_events:
            print(
                f"  [-] CLOSE {ev['pool_name']:14s} | Hold={ev['hold_min']:.1f}m | "
                f"PnL={ev['pnl_sol']:+.4f} SOL ({ev['pnl_sol_pct']:+.2f}%) | "
                f"Fees={ev['fees_sol']:.4f} SOL | ExitSOL={ev['exit_sol_ratio_pct']:.0f}% | {ev['exit_reason']}"
            )

        if open_items:
            print("  Open Positions:")
            for pos, m in open_items:
                p_chg = ((m["price"] / pos.entry_price) - 1.0) * 100.0
                print(
                    f"    • {pos.pool_name:14s} [{m['status']:9s}] | Dep:{pos.deposit_sol:.2f} SOL | "
                    f"Price:{p_chg:+6.2f}% | Inv:{m['sol_ratio_pct']:5.1f}% SOL | "
                    f"Fees:{m['fees_sol']:.4f} SOL | PnL:{m['pnl_sol']:+.4f} SOL ({m['pnl_sol_pct']:+.2f}%) | "
                    f"Age:{m['age_minutes']:.1f}m"
                )

        if top_candidates:
            print("  Top Screened Memecoin Pools (next in queue):")
            for c in top_candidates[:3]:
                print(
                    f"    - {c['name']:14s} | bs={c['bin_step']:3d} bf={c['base_fee_pct']:4.1f}% | "
                    f"TVL=${c['tvl']:8,.0f} | Vol30m=${c['vol_30m']:7,.0f} | "
                    f"Fee/TVL 30m={c['ftvl_30m']:.2f}% 1h={c['ftvl_1h']:.2f}% | Score={c['score']:.2f}"
                )
        sys.stdout.flush()


def print_status(store: PaperStore, client: MeteoraClient) -> None:
    row = store.conn.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
    if not row:
        print("No paper portfolio initialized yet. Run: python3 bot.py --strategy sniper --capital-sol 20")
        return
    p = dict(row)
    sol_price = client.get_sol_price_usd()
    open_pos = store.load_open_positions()
    closed_sum = store.get_closed_summary()
    open_val = sum(pos.metrics(pos.last_price, sol_price)["total_sol"] for pos in open_pos)
    eq = p["cash_sol"] + open_val
    pnl = eq - p["initial_sol"]
    print(f"Strategy: {p['strategy']} | Initial: {p['initial_sol']:.2f} SOL | Equity: {eq:.4f} SOL (${eq*sol_price:,.2f}) | PnL: {pnl:+.4f} SOL ({pnl/p['initial_sol']*100:+.2f}%)")
    print(f"Open Positions: {len(open_pos)} | Closed Trades: {closed_sum['count']} | WinRate(SOL): {closed_sum['wr_sol']:.1f}% | Realized PnL: {closed_sum['pnl_sol']:+.4f} SOL")
    for pos in open_pos:
        m = pos.metrics(pos.last_price, sol_price)
        print(f"  OPEN  {pos.pool_name:14s} | {m['status']:9s} | Dep:{pos.deposit_sol:.2f} SOL | Inv:{m['sol_ratio_pct']:.0f}% SOL | Fees:{m['fees_sol']:.4f} | PnL:{m['pnl_sol']:+.4f} SOL ({m['pnl_sol_pct']:+.2f}%)")
    for t in closed_sum["recent"][:10]:
        print(f"  CLOSE {t['pool_name']:14s} | Hold:{t['hold_minutes']:5.1f}m | PnL:{t['pnl_sol']:+.4f} SOL ({t['pnl_sol_pct']:+.2f}%) | Fees:{t['fees_sol']:.4f} | {t['exit_reason']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Meteora DLMM Memecoin LP Paper Trading Bot")
    parser.add_argument("--strategy", choices=list(PRESETS.keys()), default="swing", help="Strategy preset (default: swing)")
    parser.add_argument("--capital-sol", type=float, default=20.0, help="Starting paper capital in SOL")
    parser.add_argument("--interval", type=int, default=60, help="Polling interval in seconds")
    parser.add_argument("--cycles", type=int, default=0, help="Number of cycles to run (0 = infinite)")
    parser.add_argument("--db", type=str, default=os.path.join(os.path.dirname(__file__), "paper_trades.db"), help="SQLite DB path")
    parser.add_argument("--discord-webhook", type=str, default=os.environ.get("DISCORD_WEBHOOK_URL", ""), help="Discord webhook URL (or DISCORD_WEBHOOK_URL env)")
    parser.add_argument("--summary-every-min", type=int, default=60, help="Send periodic Discord portfolio summary every N minutes (0 = off)")
    parser.add_argument("--test-webhook", action="store_true", help="Send a test embed to the Discord webhook and exit")
    parser.add_argument("--reset", action="store_true", help="Reset paper portfolio before starting")
    parser.add_argument("--status", action="store_true", help="Print current portfolio status and exit")
    args = parser.parse_args()

    client = MeteoraClient()
    notifier = DiscordNotifier(args.discord_webhook)

    if args.test_webhook:
        if not notifier.enabled:
            print("ERROR: Provide --discord-webhook or set DISCORD_WEBHOOK_URL.")
            sys.exit(1)
        sol_price = client.get_sol_price_usd()
        cfg = PRESETS[args.strategy]
        ok, info = notifier.notify_startup(cfg.name, f"[TEST] {cfg.description}", args.capital_sol, sol_price, args.interval)
        print(f"Webhook test result: ok={ok} ({info})")
        sys.exit(0 if ok else 1)

    store = PaperStore(args.db)
    try:
        if args.status:
            print_status(store, client)
            return

        cfg = PRESETS[args.strategy]
        portfolio = store.init_or_load_portfolio(cfg.name, args.capital_sol, reset=args.reset)
        if portfolio["strategy"] != cfg.name and not args.reset:
            print(f"Loaded existing DB with strategy '{portfolio['strategy']}' (use --reset to switch to '{cfg.name}').")
            cfg = PRESETS.get(portfolio["strategy"], cfg)

        bot = PaperBot(cfg, store, client, notifier=notifier, summary_every_min=args.summary_every_min)
        print(f"Starting Meteora DLMM Paper Bot | {cfg.description} | Discord={'ON' if notifier.enabled else 'OFF'}")
        if notifier.enabled:
            sol_price = client.get_sol_price_usd()
            ok, info = notifier.notify_startup(cfg.name, cfg.description, float(portfolio["initial_sol"]), sol_price, args.interval)
            print(f"Discord startup alert: ok={ok} ({info})")

        cycle = 0
        while True:
            cycle += 1
            try:
                bot.run_cycle(portfolio)
            except Exception as exc:
                print(f"[ERROR] Cycle {cycle} failed: {exc}", flush=True)
            if args.cycles > 0 and cycle >= args.cycles:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped by user. All open positions & trade history saved to SQLite.")
    finally:
        store.close()


if __name__ == "__main__":
    main()
