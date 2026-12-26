"""Discord Webhook notifier with rich embeds for Meteora DLMM Paper Trading Bot."""

import json
import urllib.request
import urllib.error
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from dlmm_math import DLMMPosition


class DiscordNotifier:
    def __init__(self, webhook_url: Optional[str]):
        self.webhook_url = (webhook_url or "").strip()
        self.enabled = bool(self.webhook_url)

    def send_embed(self, embed: Dict, content: str = "") -> Tuple[bool, str]:
        if not self.enabled:
            return False, "disabled"
        payload: Dict = {"username": "Meteora DLMM PaperBot", "embeds": [embed]}
        if content:
            payload["content"] = content
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.webhook_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "MeteoraLPPaperBot/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                return True, f"HTTP {resp.status}"
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="ignore")[:200]
            except Exception:
                pass
            return False, f"HTTP {e.code}: {err_body}"
        except Exception as e:
            return False, str(e)

    def notify_startup(self, strategy: str, description: str, capital_sol: float, sol_price: float, interval_sec: int) -> Tuple[bool, str]:
        embed = {
            "title": f"🤖 Meteora DLMM PaperBot Online — {strategy.upper()}",
            "description": description,
            "color": 0x3498DB,
            "fields": [
                {"name": "Modal Simulasi", "value": f"`{capital_sol:.2f} SOL` (~${capital_sol * sol_price:,.2f})", "inline": True},
                {"name": "Harga SOL", "value": f"`${sol_price:.2f}`", "inline": True},
                {"name": "Polling Interval", "value": f"`{interval_sec}s`", "inline": True},
            ],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": "Meteora DLMM Paper Trading Bot"},
        }
        return self.send_embed(embed)

    def notify_open(self, ev: Dict, sol_price: float) -> Tuple[bool, str]:
        down_pct = ((ev["min_price"] / ev["max_price"]) - 1.0) * 100.0
        pool_url = f"https://app.meteora.ag/dlmm/{ev['pool_address']}"
        dep_usd = ev["deposit_sol"] * sol_price
        embed = {
            "title": f"🟢 OPEN LP — {ev['pool_name']}",
            "url": pool_url,
            "color": 0x2ECC71,
            "fields": [
                {"name": "Deposit (100% SOL Bid-Ask)", "value": f"`{ev['deposit_sol']:.3f} SOL` (${dep_usd:,.2f})", "inline": True},
                {"name": "Pool Config", "value": f"`bs={ev['bin_step']}` | `fee={ev['base_fee_pct']}%`", "inline": True},
                {"name": "Downside Range", "value": f"`{down_pct:.1f}% .. 0%` ({ev['bin_width']} bins)", "inline": True},
                {"name": "Pool TVL", "value": f"`${ev['tvl']:,.0f}`", "inline": True},
                {"name": "Fee/TVL (1h)", "value": f"`{ev['ftvl_1h']:.2f}%`", "inline": True},
                {"name": "Score", "value": f"`{ev['score']:.2f}`", "inline": True},
            ],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": f"Pool: {ev['pool_address']}"},
        }
        return self.send_embed(embed)

    def notify_close(self, ev: Dict, equity_sol: float, initial_sol: float, sol_price: float, closed_sum: Dict) -> Tuple[bool, str]:
        is_win = ev["pnl_sol"] >= 0
        color = 0x2ECC71 if is_win else 0xE74C3C
        icon = "✅" if is_win else "🔴"
        tot_pnl_sol = equity_sol - initial_sol
        tot_pnl_pct = (tot_pnl_sol / initial_sol * 100.0) if initial_sol > 0 else 0.0
        embed = {
            "title": f"{icon} CLOSE LP — {ev['pool_name']} ({ev['pnl_sol_pct']:+.2f}% SOL)",
            "color": color,
            "fields": [
                {"name": "PnL Trade", "value": f"`{ev['pnl_sol']:+.4f} SOL` (`${ev['pnl_usd']:+.2f}`)", "inline": True},
                {"name": "Fee Didapat", "value": f"`{ev['fees_sol']:.4f} SOL`", "inline": True},
                {"name": "Hold / Exit SOL", "value": f"`{ev['hold_min']:.1f}m` | `{ev['exit_sol_ratio_pct']:.0f}% SOL`", "inline": True},
                {"name": "Alasan Exit", "value": f"`{ev['exit_reason']}`", "inline": False},
                {
                    "name": "Portfolio Update",
                    "value": (
                        f"Equity: `{equity_sol:.4f} SOL` (${equity_sol * sol_price:,.2f}) | "
                        f"Total PnL: `{tot_pnl_sol:+.4f} SOL` ({tot_pnl_pct:+.2f}%)\n"
                        f"Closed: `{closed_sum['count']}` | WinRate(SOL): `{closed_sum['wr_sol']:.1f}%`"
                    ),
                    "inline": False,
                },
            ],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": "Meteora DLMM Paper Trading Bot"},
        }
        return self.send_embed(embed)

    def notify_summary(
        self,
        strategy: str,
        initial_sol: float,
        cash_sol: float,
        sol_price: float,
        open_items: List[Tuple[DLMMPosition, Dict]],
        closed_sum: Dict,
    ) -> Tuple[bool, str]:
        open_val = sum(m["total_sol"] for _, m in open_items)
        eq_sol = cash_sol + open_val
        pnl_sol = eq_sol - initial_sol
        pnl_pct = (pnl_sol / initial_sol * 100.0) if initial_sol > 0 else 0.0
        color = 0x2ECC71 if pnl_sol >= 0 else 0xF39C12

        pos_lines = []
        for pos, m in open_items:
            p_chg = ((m["price"] / pos.entry_price) - 1.0) * 100.0
            pos_lines.append(
                f"• **{pos.pool_name}** `[{m['status']}]` | `{pos.deposit_sol:.2f} SOL` | "
                f"P:`{p_chg:+.1f}%` | SOL:`{m['sol_ratio_pct']:.0f}%` | "
                f"Fee:`{m['fees_sol']:.4f}` | PnL:`{m['pnl_sol']:+.4f} SOL` (`{m['pnl_sol_pct']:+.2f}%`)"
            )

        embed = {
            "title": f"📊 Hourly Summary — {strategy.upper()}",
            "color": color,
            "fields": [
                {"name": "Total Equity", "value": f"`{eq_sol:.4f} SOL` (${eq_sol * sol_price:,.2f})", "inline": True},
                {"name": "Total PnL", "value": f"`{pnl_sol:+.4f} SOL` ({pnl_pct:+.2f}%)", "inline": True},
                {"name": "WinRate (SOL)", "value": f"`{closed_sum['wr_sol']:.1f}%` ({closed_sum['count']} trades)", "inline": True},
                {
                    "name": f"Open Positions ({len(open_items)})",
                    "value": "\n".join(pos_lines) if pos_lines else "_Tidak ada posisi terbuka_",
                    "inline": False,
                },
            ],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": f"Cash: {cash_sol:.4f} SOL | SOL=${sol_price:.2f}"},
        }
        return self.send_embed(embed)
