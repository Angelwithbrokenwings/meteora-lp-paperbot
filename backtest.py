#!/usr/bin/env python3
"""Historical OHLCV Backtester for Meteora DLMM Memecoin LP Strategies.

Replays real Meteora DLMM historical candles across top active memecoin pools to benchmark
the 'sniper', 'swing', and 'scalper' presets with realistic DLMM discrete-bin IL, fees, and exit slippage.

Usage:
  python3 backtest.py --timeframe 1h --pools 12
  python3 backtest.py --strategy sniper --timeframe 30m --pools 15
"""

import argparse
from typing import Dict, List

from bot import evaluate_exit
from config import PRESETS, StrategyConfig
from dlmm_math import DLMMPosition
from meteora_api import MeteoraClient, is_memecoin_pool


def run_pool_backtest(
    pool: Dict,
    candles: List[Dict],
    cfg: StrategyConfig,
    deposit_sol: float = 5.0,
) -> List[Dict]:
    """Replay sequential Single-Sided SOL Bid-Ask positions across real OHLCV candles of a pool."""
    if len(candles) < 6:
        return []

    pc = pool.get("pool_config") or {}
    bin_step = int(pc.get("bin_step") or 100)
    base_fee = float(pc.get("base_fee_pct") or 2.0)
    proto_fee = float(pc.get("protocol_fee_pct") or 10.0)
    tvl = float(pool.get("tvl") or 25_000.0)
    sol_price = float((pool.get("token_y") or {}).get("price") or 60.0)
    pair = pool.get("name", "?")
    paddr = pool["address"]
    bmint = (pool.get("token_x") or {}).get("address", "")

    trades: List[Dict] = []
    pos: DLMMPosition = None
    cooldown_until = 0.0

    for idx, c in enumerate(candles):
        ts = float(c["timestamp"])
        o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
        vol = float(c.get("volume") or 0.0)
        if cl <= 0 or o <= 0:
            continue

        # Entry check when flat and not in cooldown
        if pos is None:
            if ts < cooldown_until:
                continue
            # Require active volume on the candle (mirrors whale active-pool filter)
            if vol < 1_000.0:
                continue
            pos = DLMMPosition.open_single_sided_sol(
                position_id=f"bt_{paddr[:6]}_{idx}",
                pool_address=paddr,
                pool_name=pair,
                base_mint=bmint,
                bin_step=bin_step,
                base_fee_pct=base_fee,
                protocol_fee_pct=proto_fee,
                shape=cfg.shape,
                bin_width=cfg.bin_width,
                entry_offset_bins=cfg.entry_offset_bins,
                entry_price=o,
                sol_price_usd=sol_price,
                deposit_sol=deposit_sol,
                entry_time=ts,
                tx_fee_sol=cfg.tx_fee_sol,
            )

        # Update position across this candle
        m = pos.update_candle(
            candle_open=o,
            candle_high=h,
            candle_low=l,
            candle_close=cl,
            candle_vol_usd=vol,
            pool_tvl_usd=tvl,
            sol_price_usd=sol_price,
            candle_ts=ts,
            concentration_factor=cfg.fee_concentration_factor,
        )

        # Approximate 30m fee/TVL from candle volume
        est_ftvl_30m = (vol * (base_fee / 100.0) / max(tvl, 1.0)) * 100.0
        reason = evaluate_exit(pos, m, est_ftvl_30m, ts, cfg)

        # Force mark-to-market close on final candle
        if reason is None and idx == len(candles) - 1:
            reason = f"END_OF_DATA ({m['pnl_sol_pct']:+.2f}% SOL)"

        if reason:
            net_sol, swap_cost = pos.close_proceeds_sol(cl, cfg.tx_fee_sol, cfg.exit_swap_slippage_pct)
            pnl_sol = net_sol - deposit_sol
            trades.append({
                "pool": pair,
                "bin_step": bin_step,
                "base_fee": base_fee,
                "hold_min": max(0.0, (ts - pos.entry_time) / 60.0),
                "pnl_sol": pnl_sol,
                "pnl_sol_pct": pnl_sol / deposit_sol * 100.0,
                "fees_sol": pos.accrued_fees_sol,
                "swap_cost_sol": swap_cost,
                "exit_sol_pct": m["sol_ratio_pct"],
                "reason": reason,
            })
            cooldown_until = ts + cfg.pool_cooldown_minutes * 60.0
            pos = None

    return trades


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest Meteora DLMM LP strategies on live historical OHLCV")
    parser.add_argument("--strategy", choices=list(PRESETS.keys()) + ["all"], default="all")
    parser.add_argument("--timeframe", choices=["5m", "30m", "1h", "2h", "4h"], default="1h")
    parser.add_argument("--pools", type=int, default=12, help="Number of top memecoin pools to replay")
    parser.add_argument("--deposit-sol", type=float, default=5.0, help="Simulated SOL per position")
    args = parser.parse_args()

    client = MeteoraClient()
    raw_pools = client.get_top_pools(sort_by="fee_24h:desc", page_size=120)

    # Select qualifying high-fee memecoin pools (bin_step in 80..160, base_fee >= 1%, TVL >= $15k)
    selected = []
    seen_mints = set()
    for p in raw_pools:
        if not is_memecoin_pool(p, require_sol_quote=True):
            continue
        pc = p.get("pool_config") or {}
        bs = int(pc.get("bin_step") or 0)
        bf = float(pc.get("base_fee_pct") or 0)
        tvl = float(p.get("tvl") or 0)
        bmint = (p.get("token_x") or {}).get("address", "")
        if bs in (80, 100, 125, 150, 160) and bf >= 1.0 and 15_000 <= tvl <= 600_000 and bmint not in seen_mints:
            candles = client.get_ohlcv(p["address"], timeframe=args.timeframe)
            if len(candles) >= 8:
                seen_mints.add(bmint)
                selected.append((p, candles))
        if len(selected) >= args.pools:
            break

    print(f"Loaded {len(selected)} active memecoin pools ({args.timeframe} OHLCV candles):")
    for p, c in selected:
        pc = p.get("pool_config") or {}
        print(f"  - {p['name']:15s} | bs={pc.get('bin_step'):3} bf={pc.get('base_fee_pct'):4.1f}% | TVL=${p['tvl']:9,.0f} | {len(c)} candles")

    strategies = list(PRESETS.keys()) if args.strategy == "all" else [args.strategy]

    for sname in strategies:
        cfg = PRESETS[sname]
        all_trades = []
        for p, candles in selected:
            all_trades.extend(run_pool_backtest(p, candles, cfg, deposit_sol=args.deposit_sol))

        if not all_trades:
            print(f"\n[{sname.upper()}] No trades generated.")
            continue

        wins = [t for t in all_trades if t["pnl_sol"] > 0]
        losses = [t for t in all_trades if t["pnl_sol"] <= 0]
        tot_pnl = sum(t["pnl_sol"] for t in all_trades)
        tot_fees = sum(t["fees_sol"] for t in all_trades)
        tot_swap = sum(t["swap_cost_sol"] for t in all_trades)
        wr = len(wins) / len(all_trades) * 100.0
        avg_win = sum(t["pnl_sol_pct"] for t in wins) / len(wins) if wins else 0.0
        avg_loss = sum(t["pnl_sol_pct"] for t in losses) / len(losses) if losses else 0.0
        worst = min(all_trades, key=lambda t: t["pnl_sol"])
        exit_100_sol = sum(1 for t in all_trades if t["exit_sol_pct"] >= 95.0) / len(all_trades) * 100.0

        print(f"\n================ BACKTEST: {sname.upper()} ({cfg.bin_width} bins, {cfg.shape}) ================")
        print(
            f"Trades: {len(all_trades)} | WinRate(SOL): {wr:.1f}% ({len(wins)}W/{len(losses)}L) | "
            f"Net PnL: {tot_pnl:+.4f} SOL | Fees: {tot_fees:.4f} SOL | SwapSlippage: -{tot_swap:.4f} SOL"
        )
        print(
            f"Avg Win: +{avg_win:.2f}% | Avg Loss: {avg_loss:.2f}% | "
            f"Worst Trade: {worst['pnl_sol']:+.4f} SOL ({worst['pool']}) | Exited 100% SOL: {exit_100_sol:.1f}%"
        )
        for t in all_trades[:8]:
            print(
                f"  {t['pool']:14s} | Hold={t['hold_min']:5.0f}m | PnL={t['pnl_sol']:+.4f} SOL ({t['pnl_sol_pct']:+5.2f}%) | "
                f"Fees={t['fees_sol']:.4f} | ExitSOL={t['exit_sol_pct']:5.1f}% | {t['reason']}"
            )


if __name__ == "__main__":
    main()
