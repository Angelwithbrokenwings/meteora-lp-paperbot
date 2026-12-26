"""Rate-limited client for Meteora's public DLMM Data API (https://dlmm.datapi.meteora.ag)."""

import json
import time
import threading
import urllib.request
import urllib.error
from typing import Any, Dict, List, Optional

from config import NON_MEME_SYMBOLS, TOKENIZED_EQUITY_BASES, StrategyConfig

API_BASE = "https://dlmm.datapi.meteora.ag"
SOL_MINT = "So11111111111111111111111111111111111111112"


class MeteoraClient:
    def __init__(self, max_rps: float = 15.0):
        self._lock = threading.Lock()
        self._last_req = 0.0
        self._min_interval = 1.0 / max_rps

    def _get(self, path: str, retries: int = 3) -> Optional[Dict[str, Any]]:
        url = f"{API_BASE}{path}"
        for attempt in range(retries):
            with self._lock:
                now = time.monotonic()
                wait = self._last_req + self._min_interval - now
                if wait > 0:
                    time.sleep(wait)
                self._last_req = time.monotonic()
            try:
                req = urllib.request.Request(
                    url,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) MeteoraLPPaperBot/1.0",
                    },
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return json.loads(resp.read())
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if e.code in (400, 404):
                    return None
                time.sleep(0.5 * (attempt + 1))
            except Exception:
                time.sleep(0.5 * (attempt + 1))
        return None

    def get_top_pools(self, sort_by: str = "fee_1h:desc", page_size: int = 100) -> List[Dict[str, Any]]:
        data = self._get(f"/pools?page=1&page_size={page_size}&sort_by={sort_by}")
        if not data:
            return []
        return data.get("data") or []

    def get_pool(self, address: str) -> Optional[Dict[str, Any]]:
        return self._get(f"/pools/{address}")

    def get_ohlcv(self, address: str, timeframe: str = "5m") -> List[Dict[str, Any]]:
        data = self._get(f"/pools/{address}/ohlcv?timeframe={timeframe}")
        if not data:
            return []
        return data.get("data") or []

    def get_sol_price_usd(self) -> float:
        """Estimate live SOL USD price from top SOL-USDC pool or token_y.price."""
        pools = self.get_top_pools(sort_by="volume_24h:desc", page_size=15)
        for p in pools:
            tx = p.get("token_x") or {}
            ty = p.get("token_y") or {}
            if tx.get("address") == SOL_MINT and float(tx.get("price") or 0) > 1.0:
                return float(tx["price"])
            if ty.get("address") == SOL_MINT and float(ty.get("price") or 0) > 1.0:
                return float(ty["price"])
        return 60.0


def is_memecoin_pool(pool: Dict[str, Any], require_sol_quote: bool = True) -> bool:
    tx = pool.get("token_x") or {}
    ty = pool.get("token_y") or {}
    sym_x = (tx.get("symbol") or "").upper().strip()
    sym_y = (ty.get("symbol") or "").upper().strip()
    mint_x = tx.get("address") or ""
    mint_y = ty.get("address") or ""

    if not sym_x or not sym_y:
        return False
    if pool.get("is_blacklisted"):
        return False

    # Require SOL as tokenY (quote) so single-sided Y deposit = 100% SOL
    if require_sol_quote:
        if mint_y != SOL_MINT:
            return False
    else:
        if sym_y not in {"SOL", "WSOL", "USDC"}:
            return False

    # Exclude majors, stables, LSTs, and tokenized equities
    if sym_x in NON_MEME_SYMBOLS:
        return False
    if sym_x.endswith("X") and sym_x[:-1] in TOKENIZED_EQUITY_BASES:
        return False

    # Safety: require freeze authority disabled on memecoin
    if tx.get("freeze_authority_disabled") is False:
        return False

    # Positive confirmation if pump/bonk/bags/moon mint or non-major memecoin
    if mint_x.endswith(("pump", "bonk", "moon", "BAGS")):
        return True
    return True


def score_and_filter_pools(
    pools: List[Dict[str, Any]],
    cfg: StrategyConfig,
    exclude_pool_addrs: set,
    exclude_base_mints: set,
) -> List[Dict[str, Any]]:
    """Filter live Meteora pools using whale-derived criteria and score by risk-adjusted yield."""
    ranked = []
    for p in pools:
        addr = p.get("address")
        if not addr or addr in exclude_pool_addrs:
            continue
        if not is_memecoin_pool(p, require_sol_quote=cfg.require_sol_quote):
            continue

        tx = p.get("token_x") or {}
        base_mint = tx.get("address") or ""
        if base_mint in exclude_base_mints:
            continue

        pc = p.get("pool_config") or {}
        bin_step = int(pc.get("bin_step") or 0)
        base_fee = float(pc.get("base_fee_pct") or 0)
        tvl = float(p.get("tvl") or 0)
        price = float(p.get("current_price") or 0)

        vol = p.get("volume") or {}
        fees = p.get("fees") or {}
        ftvl = p.get("fee_tvl_ratio") or {}

        vol_30m = float(vol.get("30m") or 0)
        vol_1h = float(vol.get("1h") or 0)
        ftvl_30m = float(ftvl.get("30m") or 0)
        ftvl_1h = float(ftvl.get("1h") or 0)
        ftvl_24h = float(ftvl.get("24h") or 0)
        holders = int(tx.get("holders") or 0)
        mcap = float(tx.get("market_cap") or 0)

        if price <= 0:
            continue
        if bin_step not in cfg.allowed_bin_steps:
            continue
        if not (cfg.min_base_fee_pct <= base_fee <= cfg.max_base_fee_pct):
            continue
        if not (cfg.min_tvl_usd <= tvl <= cfg.max_tvl_usd):
            continue
        if vol_30m < cfg.min_vol_30m_usd or vol_1h < cfg.min_vol_1h_usd:
            continue
        if ftvl_30m < cfg.min_fee_tvl_30m_pct or ftvl_1h < cfg.min_fee_tvl_1h_pct or ftvl_24h < cfg.min_fee_tvl_24h_pct:
            continue
        if holders > 0 and holders < cfg.min_holders:
            continue
        if mcap > 0 and mcap < cfg.min_mcap_usd:
            continue

        # Momentum health check: 30m volume shouldn't be dead compared to 1h (avoid dying pools)
        # Healthy activity: 30m volume is at least 25% of 1h volume
        activity_ratio = (vol_30m / vol_1h) if vol_1h > 0 else 0.0
        if activity_ratio < 0.25:
            continue

        # Score: reward high 30m+1h fee/TVL, healthy volume continuity, and bin_step=100 sweet spot
        bs_bonus = 1.15 if bin_step == 100 else 1.0
        tvl_quality = min(tvl / 40_000.0, 1.5)  # slight preference for non-tiny TVL up to $60k
        score = (ftvl_30m * 2.0 + ftvl_1h) * (0.5 + min(activity_ratio, 1.0)) * bs_bonus * (0.7 + 0.3 * tvl_quality)

        ranked.append({
            "pool": p,
            "score": round(score, 4),
            "address": addr,
            "name": p.get("name", "?"),
            "base_mint": base_mint,
            "bin_step": bin_step,
            "base_fee_pct": base_fee,
            "tvl": tvl,
            "vol_30m": vol_30m,
            "vol_1h": vol_1h,
            "fees_30m": float(fees.get("30m") or 0),
            "fees_1h": float(fees.get("1h") or 0),
            "ftvl_30m": ftvl_30m,
            "ftvl_1h": ftvl_1h,
            "ftvl_24h": ftvl_24h,
            "holders": holders,
            "mcap": mcap,
            "current_price": price,
            "sol_price": float((p.get("token_y") or {}).get("price") or 60.0),
        })

    ranked.sort(key=lambda x: x["score"], reverse=True)
    return ranked
