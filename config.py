"""Strategy presets modeled directly on verified 0-red-month Solana memecoin LP wallets.

Presets:
- sniper:  Modeled on 6pjpQrfJ (9/9 mo green) & FYSnx38w (3/3 mo green, +$26k).
           Single-sided SOL Bid-Ask (~70 bins, ~-50% downside coverage), selective high-fee pools.
- swing:   Modeled on 6pmpBZfr (4/4 mo green) & LPTRpWGJ (6/6 mo green).
           Wider defensive single-sided SOL Bid-Ask (~130 bins, ~-73% downside coverage), longer holds.
- scalper: Modeled on AQgwjnhA (4/4 mo green) & 2BWiH5bX (6/6 mo green).
           Tighter dip-catcher (~50 bins, small offset), high-velocity pools, rapid rotation.
"""

from dataclasses import dataclass, field
from typing import Tuple


@dataclass(frozen=True)
class StrategyConfig:
    name: str
    description: str

    # --- Pool Selection Filters ---
    allowed_bin_steps: Tuple[int, ...] = (80, 100, 125, 150, 160)
    min_base_fee_pct: float = 1.0
    max_base_fee_pct: float = 10.0
    min_tvl_usd: float = 15_000.0
    max_tvl_usd: float = 600_000.0
    min_vol_30m_usd: float = 2_500.0
    min_vol_1h_usd: float = 8_000.0
    min_fee_tvl_30m_pct: float = 0.12
    min_fee_tvl_1h_pct: float = 0.25
    min_fee_tvl_24h_pct: float = 2.0
    min_holders: int = 250
    min_mcap_usd: float = 80_000.0
    require_sol_quote: bool = True

    # --- Entry / Bin Configuration ---
    shape: str = "bid_ask"  # "bid_ask" (weighted lower) or "spot" (uniform)
    bin_width: int = 70
    entry_offset_bins: int = 0  # 0 = start right at current price downward; >0 = wait for dip

    # --- Portfolio / Sizing ---
    max_open_positions: int = 4
    position_size_pct: float = 0.22  # % of total equity per position (capped by available SOL)
    min_position_sol: float = 0.5
    pool_cooldown_minutes: int = 30  # avoid re-entering same pool immediately after SL/exit

    # --- Exit Rules ---
    take_profit_sol_pct: float = 3.2          # close if net SOL PnL >= +3.2%
    oor_above_min_profit_pct: float = 0.8     # if price pumps above range with >= +0.8%, lock profit
    oor_above_idle_minutes: float = 20.0      # if OOR above range idle for N min, free SOL to redeploy
    stop_loss_sol_pct: float = -6.0           # hard stop-loss on net SOL PnL
    oor_below_cut_minutes: float = 15.0       # if price crashes below lower bin for N min, cut loss
    max_hold_hours: float = 12.0              # max position lifetime
    fee_decay_min_age_minutes: float = 45.0   # check fee decay only after N min
    fee_decay_min_30m_pct: float = 0.05       # exit at breakeven+ if 30m fee/TVL dries up

    # --- Realistic Execution Friction ---
    tx_fee_sol: float = 0.002                 # Solana tx + priority fee per open/close
    exit_swap_slippage_pct: float = 0.6       # slippage when swapping remaining memecoin -> SOL on exit
    # Conservative concentration multiplier for fee accrual when in-range.
    # Real concentrated DLMM earns more than uniform pool-wide fee/TVL while in-range,
    # capped conservatively at 1.25x so paper trade never inflates returns.
    fee_concentration_factor: float = 1.25


PRESETS = {
    "sniper": StrategyConfig(
        name="sniper",
        description="Selective Single-Sided SOL Bid-Ask (modeled on 6pjpQrfJ 9mo + FYSnx38w)",
        allowed_bin_steps=(80, 100, 125, 150, 160),
        min_base_fee_pct=1.0,
        min_tvl_usd=15_000.0,
        max_tvl_usd=600_000.0,
        min_vol_30m_usd=2_500.0,
        min_vol_1h_usd=8_000.0,
        min_fee_tvl_30m_pct=0.12,
        min_fee_tvl_1h_pct=0.25,
        min_fee_tvl_24h_pct=2.0,
        shape="bid_ask",
        bin_width=90,
        entry_offset_bins=0,
        max_open_positions=4,
        position_size_pct=0.22,
        take_profit_sol_pct=3.0,
        oor_above_min_profit_pct=0.8,
        oor_above_idle_minutes=20.0,
        stop_loss_sol_pct=-12.0,
        oor_below_cut_minutes=30.0,
        max_hold_hours=16.0,
    ),
    "swing": StrategyConfig(
        name="swing",
        description="Wide Defensive Single-Sided SOL Bid-Ask (modeled on 6pmpBZfr 4mo + LPTRpWGJ 6mo)",
        allowed_bin_steps=(50, 80, 100, 125, 160),
        min_base_fee_pct=0.8,
        min_tvl_usd=15_000.0,
        max_tvl_usd=800_000.0,
        min_vol_30m_usd=2_000.0,
        min_vol_1h_usd=6_000.0,
        min_fee_tvl_30m_pct=0.10,
        min_fee_tvl_1h_pct=0.20,
        min_fee_tvl_24h_pct=2.0,
        shape="bid_ask",
        bin_width=130,
        entry_offset_bins=0,
        max_open_positions=5,
        position_size_pct=0.18,
        take_profit_sol_pct=2.2,
        oor_above_min_profit_pct=0.6,
        oor_above_idle_minutes=30.0,
        stop_loss_sol_pct=-8.0,
        oor_below_cut_minutes=25.0,
        max_hold_hours=24.0,
    ),
    "scalper": StrategyConfig(
        name="scalper",
        description="Fast High-Fee Dip-Catcher (modeled on AQgwjnhA 4mo + 2BWiH5bX 6mo)",
        allowed_bin_steps=(80, 100, 125, 150),
        min_base_fee_pct=1.5,
        min_tvl_usd=10_000.0,
        max_tvl_usd=400_000.0,
        min_vol_30m_usd=4_000.0,
        min_vol_1h_usd=12_000.0,
        min_fee_tvl_30m_pct=0.20,
        min_fee_tvl_1h_pct=0.45,
        min_fee_tvl_24h_pct=4.0,
        shape="bid_ask",
        bin_width=50,
        entry_offset_bins=1,
        max_open_positions=4,
        position_size_pct=0.20,
        pool_cooldown_minutes=15,
        take_profit_sol_pct=1.4,
        oor_above_min_profit_pct=0.4,
        oor_above_idle_minutes=8.0,
        stop_loss_sol_pct=-3.5,
        oor_below_cut_minutes=8.0,
        max_hold_hours=2.0,
        fee_decay_min_age_minutes=20.0,
        fee_decay_min_30m_pct=0.08,
    ),
}


NON_MEME_SYMBOLS = {
    "SOL", "WSOL", "USDC", "USDT", "USD1", "USDG", "PYUSD", "USDS", "EURC", "CASH", "FDUSD",
    "CBBTC", "WBTC", "TBTC", "BTC", "WETH", "ETH", "JITOSOL", "MSOL", "BSOL", "JUPSOL",
    "INF", "BNSOL", "DSOL", "PSOL", "HSOL", "VSOL", "SSOL", "STSOL", "JLP", "JUP", "RAY",
    "MET", "ORCA", "KMNO", "ZEC", "SUI", "AVAX", "LINK", "AAPL", "NVDA", "TSLA", "SPY",
    "QQQ", "XAU", "PAXG", "XAUT", "HYPE", "STRK", "META", "OPENAI", "AAVE", "UNI", "RENDER",
    "HNT", "PYTH", "W", "TNSR", "DRIFT", "CLOUD", "MOBILE", "IOT",
}

TOKENIZED_EQUITY_BASES = {
    "NVDA", "TSLA", "AAPL", "GOOGL", "MSFT", "AMZN", "META", "COIN", "SPY", "QQQ",
    "MSTR", "CRCL", "HOOD", "PLTR",
}
