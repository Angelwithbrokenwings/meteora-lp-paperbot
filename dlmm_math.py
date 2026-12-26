"""Authentic discrete-bin Meteora DLMM position simulator.

Models exact constant-sum bin mechanics:
- Each bin i has a fixed discrete price P_i = P_upper * (1 + bin_step/10000)^(-(width - 1 - i))
- Single-sided SOL (Token Y) entry fills bins at/below current price using Bid-Ask or Spot weights.
- As market price crosses bin i downward (curr < P_i), SOL in bin i converts to memecoin X = Y / P_i.
- As market price crosses bin i upward (curr > P_i), memecoin X in bin i converts back to SOL Y = X * P_i.
- Accrued swap fees are credited in SOL-equivalent only while price trades inside [min_price, max_price].
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class BinState:
    index: int
    price: float     # SOL per memecoin
    token_x: float   # memecoin balance in this bin
    token_y: float   # SOL balance in this bin

    def to_dict(self) -> Dict:
        return {"index": self.index, "price": self.price, "x": self.token_x, "y": self.token_y}

    @classmethod
    def from_dict(cls, d: Dict) -> "BinState":
        return cls(index=int(d["index"]), price=float(d["price"]), token_x=float(d["x"]), token_y=float(d["y"]))


@dataclass
class DLMMPosition:
    position_id: str
    pool_address: str
    pool_name: str
    base_mint: str
    bin_step: int
    base_fee_pct: float
    protocol_fee_pct: float
    shape: str
    entry_time: float
    entry_price: float        # SOL per memecoin at entry
    entry_sol_price_usd: float
    deposit_sol: float
    deposit_usd: float
    min_price: float
    max_price: float
    bins: List[BinState] = field(default_factory=list)

    # Dynamic tracking state
    last_price: float = 0.0
    last_update_time: float = 0.0
    last_cum_fees_usd: Optional[float] = None
    accrued_fees_sol: float = 0.0
    accrued_fees_usd: float = 0.0
    oor_above_since: Optional[float] = None
    oor_below_since: Optional[float] = None
    tx_fees_paid_sol: float = 0.0

    @classmethod
    def open_single_sided_sol(
        cls,
        position_id: str,
        pool_address: str,
        pool_name: str,
        base_mint: str,
        bin_step: int,
        base_fee_pct: float,
        protocol_fee_pct: float,
        shape: str,
        bin_width: int,
        entry_offset_bins: int,
        entry_price: float,
        sol_price_usd: float,
        deposit_sol: float,
        entry_time: float,
        tx_fee_sol: float,
        cum_fees_usd: Optional[float] = None,
    ) -> "DLMMPosition":
        step = 1.0 + (bin_step / 10_000.0)
        # Upper bin is entry_offset_bins below current price (offset=0 -> starts at current price)
        p_upper = entry_price / (step ** max(0, entry_offset_bins))

        # Construct discrete bin prices from lowest (i=0) to highest (i=bin_width-1)
        prices = [p_upper / (step ** (bin_width - 1 - i)) for i in range(bin_width)]

        # Compute bin weights
        if shape == "bid_ask":
            # Linear Bid-Ask weighting: heavier SOL in lower bins (cheaper dip fills, lower IL)
            weights = [float(bin_width - i) for i in range(bin_width)]
        else:
            # Uniform Spot weighting
            weights = [1.0 for _ in range(bin_width)]

        w_sum = sum(weights)
        bins = [
            BinState(index=i, price=prices[i], token_x=0.0, token_y=deposit_sol * (weights[i] / w_sum))
            for i in range(bin_width)
        ]

        return cls(
            position_id=position_id,
            pool_address=pool_address,
            pool_name=pool_name,
            base_mint=base_mint,
            bin_step=bin_step,
            base_fee_pct=base_fee_pct,
            protocol_fee_pct=protocol_fee_pct,
            shape=shape,
            entry_time=entry_time,
            entry_price=entry_price,
            entry_sol_price_usd=sol_price_usd,
            deposit_sol=deposit_sol,
            deposit_usd=deposit_sol * sol_price_usd,
            min_price=prices[0],
            max_price=prices[-1],
            bins=bins,
            last_price=entry_price,
            last_update_time=entry_time,
            last_cum_fees_usd=cum_fees_usd,
            tx_fees_paid_sol=tx_fee_sol,
        )

    def _apply_price_move(self, new_price: float) -> None:
        """Convert discrete bin inventory cleanly based on current market price.

        In Meteora DLMM:
        - Any bin with price > new_price holds 100% Token X (memecoin), because buyers sold X into our SOL bid.
        - Any bin with price <= new_price holds 100% Token Y (SOL), because buyers bought X back from our ask.
        """
        for b in self.bins:
            if new_price < b.price:
                # Price is below this bin -> SOL in this bin has been converted to memecoin at bin price b.price
                if b.token_y > 0.0:
                    b.token_x += b.token_y / b.price
                    b.token_y = 0.0
            else:
                # Price is at or above this bin -> memecoin in this bin has been sold back into SOL at b.price
                if b.token_x > 0.0:
                    b.token_y += b.token_x * b.price
                    b.token_x = 0.0
        self.last_price = new_price

    def range_status(self, price: float) -> str:
        if price > self.max_price:
            return "OOR_ABOVE"
        if price < self.min_price:
            return "OOR_BELOW"
        return "IN_RANGE"

    def update_live(
        self,
        new_price: float,
        sol_price_usd: float,
        pool_tvl_usd: float,
        fees_30m_usd: float,
        now_ts: float,
        concentration_factor: float = 1.25,
        cum_fees_usd: Optional[float] = None,
    ) -> Dict:
        """Advance position state on a live market tick."""
        dt = max(0.0, now_ts - self.last_update_time)
        prev_price = self.last_price
        self._apply_price_move(new_price)

        # Determine if price interacted with our range during this tick
        seg_lo = min(prev_price, new_price)
        seg_hi = max(prev_price, new_price)
        in_range_now = self.min_price <= new_price <= self.max_price
        touched_range = not (seg_hi < self.min_price or seg_lo > self.max_price)

        # Estimate fee accrual for this tick conservatively
        if touched_range and dt > 0 and pool_tvl_usd > 0:
            # Prefer exact cumulative pool fee delta when available & positive; else fall back to 30m rate
            pool_fee_delta_usd = 0.0
            if cum_fees_usd is not None and self.last_cum_fees_usd is not None and cum_fees_usd >= self.last_cum_fees_usd:
                pool_fee_delta_usd = cum_fees_usd - self.last_cum_fees_usd
            else:
                pool_fee_delta_usd = (fees_30m_usd / 1800.0) * dt

            lp_share_cut = max(0.0, 1.0 - (self.protocol_fee_pct / 100.0))
            pos_val_usd = self.value_sol(new_price) * sol_price_usd
            tvl_share = min(0.25, pos_val_usd / max(pool_tvl_usd + pos_val_usd, 1.0))
            # If only partially overlapping, scale by 0.5
            overlap_mult = 1.0 if in_range_now else 0.5
            fee_usd = pool_fee_delta_usd * lp_share_cut * tvl_share * concentration_factor * overlap_mult
            if fee_usd > 0 and sol_price_usd > 0:
                self.accrued_fees_usd += fee_usd
                self.accrued_fees_sol += fee_usd / sol_price_usd

        if cum_fees_usd is not None:
            self.last_cum_fees_usd = cum_fees_usd

        # Track OOR timers
        status = self.range_status(new_price)
        if status == "OOR_ABOVE":
            if self.oor_above_since is None:
                self.oor_above_since = now_ts
            self.oor_below_since = None
        elif status == "OOR_BELOW":
            if self.oor_below_since is None:
                self.oor_below_since = now_ts
            self.oor_above_since = None
        else:
            self.oor_above_since = None
            self.oor_below_since = None

        self.last_update_time = now_ts
        return self.metrics(new_price, sol_price_usd)

    def update_candle(
        self,
        candle_open: float,
        candle_high: float,
        candle_low: float,
        candle_close: float,
        candle_vol_usd: float,
        pool_tvl_usd: float,
        sol_price_usd: float,
        candle_ts: float,
        concentration_factor: float = 1.25,
    ) -> Dict:
        """Advance position state across an OHLCV candle (simulating intrabar path open->low->high->close)."""
        # Simulate intrabar path conservatively (downward wick then upward rebound or vice versa)
        if candle_close >= candle_open:
            path = (candle_open, candle_low, candle_high, candle_close)
        else:
            path = (candle_open, candle_high, candle_low, candle_close)
        for p in path:
            if p > 0:
                self._apply_price_move(p)

        # Calculate fraction of candle price span inside our bin range
        c_lo = min(candle_low, candle_open, candle_close)
        c_hi = max(candle_high, candle_open, candle_close)
        ov_lo = max(c_lo, self.min_price)
        ov_hi = min(c_hi, self.max_price)

        if ov_hi >= ov_lo and candle_vol_usd > 0 and pool_tvl_usd > 0:
            if c_hi > c_lo:
                overlap_frac = (ov_hi - ov_lo) / (c_hi - c_lo)
            else:
                overlap_frac = 1.0 if (self.min_price <= candle_close <= self.max_price) else 0.0
            lp_share_cut = max(0.0, 1.0 - (self.protocol_fee_pct / 100.0))
            pool_fee_usd = candle_vol_usd * (self.base_fee_pct / 100.0) * lp_share_cut
            pos_val_usd = self.value_sol(candle_close) * sol_price_usd
            tvl_share = min(0.25, pos_val_usd / max(pool_tvl_usd + pos_val_usd, 1.0))
            fee_usd = pool_fee_usd * tvl_share * overlap_frac * concentration_factor
            if fee_usd > 0 and sol_price_usd > 0:
                self.accrued_fees_usd += fee_usd
                self.accrued_fees_sol += fee_usd / sol_price_usd

        status = self.range_status(candle_close)
        if status == "OOR_ABOVE":
            if self.oor_above_since is None:
                self.oor_above_since = candle_ts
            self.oor_below_since = None
        elif status == "OOR_BELOW":
            if self.oor_below_since is None:
                self.oor_below_since = candle_ts
            self.oor_above_since = None
        else:
            self.oor_above_since = None
            self.oor_below_since = None

        self.last_update_time = candle_ts
        return self.metrics(candle_close, sol_price_usd)

    def inventory(self) -> Tuple[float, float]:
        tot_x = sum(b.token_x for b in self.bins)
        tot_y = sum(b.token_y for b in self.bins)
        return tot_x, tot_y

    def value_sol(self, price: float) -> float:
        tot_x, tot_y = self.inventory()
        return tot_y + (tot_x * price)

    def close_proceeds_sol(self, price: float, tx_fee_sol: float, exit_swap_slippage_pct: float) -> Tuple[float, float]:
        """Compute exact net SOL received upon closing position & swapping any leftover memecoin back to SOL."""
        tot_x, tot_y = self.inventory()
        # Swap cost applies ONLY to leftover memecoin X (if exiting 100% SOL above range, swap cost = 0!)
        swap_cost_rate = (exit_swap_slippage_pct + self.base_fee_pct * 0.5) / 100.0
        x_to_sol_gross = tot_x * price
        swap_cost_sol = x_to_sol_gross * swap_cost_rate
        net_sol = tot_y + (x_to_sol_gross - swap_cost_sol) + self.accrued_fees_sol - tx_fee_sol
        return max(0.0, net_sol), swap_cost_sol

    def metrics(self, price: float, sol_price_usd: float) -> Dict:
        tot_x, tot_y = self.inventory()
        val_x_sol = tot_x * price
        inv_sol = tot_y + val_x_sol
        total_sol = inv_sol + self.accrued_fees_sol - self.tx_fees_paid_sol
        pnl_sol = total_sol - self.deposit_sol
        pnl_sol_pct = (pnl_sol / self.deposit_sol * 100.0) if self.deposit_sol > 0 else 0.0
        pnl_usd = (total_sol * sol_price_usd) - self.deposit_usd
        pnl_usd_pct = (pnl_usd / self.deposit_usd * 100.0) if self.deposit_usd > 0 else 0.0
        sol_ratio_pct = (tot_y / inv_sol * 100.0) if inv_sol > 0 else 100.0
        return {
            "price": price,
            "status": self.range_status(price),
            "token_x": tot_x,
            "token_y_sol": tot_y,
            "sol_ratio_pct": round(sol_ratio_pct, 1),
            "inventory_sol": inv_sol,
            "fees_sol": self.accrued_fees_sol,
            "fees_usd": self.accrued_fees_usd,
            "total_sol": total_sol,
            "pnl_sol": pnl_sol,
            "pnl_sol_pct": pnl_sol_pct,
            "pnl_usd": pnl_usd,
            "pnl_usd_pct": pnl_usd_pct,
            "age_minutes": (self.last_update_time - self.entry_time) / 60.0,
        }

    def to_json_dict(self) -> Dict:
        return {
            "position_id": self.position_id,
            "pool_address": self.pool_address,
            "pool_name": self.pool_name,
            "base_mint": self.base_mint,
            "bin_step": self.bin_step,
            "base_fee_pct": self.base_fee_pct,
            "protocol_fee_pct": self.protocol_fee_pct,
            "shape": self.shape,
            "entry_time": self.entry_time,
            "entry_price": self.entry_price,
            "entry_sol_price_usd": self.entry_sol_price_usd,
            "deposit_sol": self.deposit_sol,
            "deposit_usd": self.deposit_usd,
            "min_price": self.min_price,
            "max_price": self.max_price,
            "last_price": self.last_price,
            "last_update_time": self.last_update_time,
            "last_cum_fees_usd": self.last_cum_fees_usd,
            "accrued_fees_sol": self.accrued_fees_sol,
            "accrued_fees_usd": self.accrued_fees_usd,
            "oor_above_since": self.oor_above_since,
            "oor_below_since": self.oor_below_since,
            "tx_fees_paid_sol": self.tx_fees_paid_sol,
            "bins": [b.to_dict() for b in self.bins],
        }

    @classmethod
    def from_json_dict(cls, d: Dict) -> "DLMMPosition":
        return cls(
            position_id=d["position_id"],
            pool_address=d["pool_address"],
            pool_name=d["pool_name"],
            base_mint=d["base_mint"],
            bin_step=int(d["bin_step"]),
            base_fee_pct=float(d["base_fee_pct"]),
            protocol_fee_pct=float(d["protocol_fee_pct"]),
            shape=d["shape"],
            entry_time=float(d["entry_time"]),
            entry_price=float(d["entry_price"]),
            entry_sol_price_usd=float(d["entry_sol_price_usd"]),
            deposit_sol=float(d["deposit_sol"]),
            deposit_usd=float(d["deposit_usd"]),
            min_price=float(d["min_price"]),
            max_price=float(d["max_price"]),
            last_price=float(d["last_price"]),
            last_update_time=float(d["last_update_time"]),
            last_cum_fees_usd=d.get("last_cum_fees_usd"),
            accrued_fees_sol=float(d["accrued_fees_sol"]),
            accrued_fees_usd=float(d["accrued_fees_usd"]),
            oor_above_since=d.get("oor_above_since"),
            oor_below_since=d.get("oor_below_since"),
            tx_fees_paid_sol=float(d.get("tx_fees_paid_sol", 0.0)),
            bins=[BinState.from_dict(b) for b in d["bins"]],
        )
