"""SQLite persistence layer for the Meteora DLMM Paper Trading Bot."""

import json
import sqlite3
import time
from typing import Dict, List, Optional, Tuple

from dlmm_math import DLMMPosition


class PaperStore:
    def __init__(self, db_path: str = "paper_trades.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS portfolio (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                strategy TEXT NOT NULL,
                initial_sol REAL NOT NULL,
                cash_sol REAL NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS open_positions (
                position_id TEXT PRIMARY KEY,
                pool_address TEXT NOT NULL,
                base_mint TEXT NOT NULL,
                pool_name TEXT NOT NULL,
                state_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS closed_trades (
                position_id TEXT PRIMARY KEY,
                strategy TEXT NOT NULL,
                pool_address TEXT NOT NULL,
                pool_name TEXT NOT NULL,
                bin_step INTEGER NOT NULL,
                base_fee_pct REAL NOT NULL,
                shape TEXT NOT NULL,
                entry_time REAL NOT NULL,
                exit_time REAL NOT NULL,
                hold_minutes REAL NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL NOT NULL,
                deposit_sol REAL NOT NULL,
                deposit_usd REAL NOT NULL,
                exit_sol REAL NOT NULL,
                exit_usd REAL NOT NULL,
                fees_sol REAL NOT NULL,
                fees_usd REAL NOT NULL,
                swap_cost_sol REAL NOT NULL,
                pnl_sol REAL NOT NULL,
                pnl_sol_pct REAL NOT NULL,
                pnl_usd REAL NOT NULL,
                pnl_usd_pct REAL NOT NULL,
                exit_sol_ratio_pct REAL NOT NULL,
                exit_reason TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS cooldowns (
                pool_address TEXT PRIMARY KEY,
                until_ts REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS equity_log (
                ts REAL NOT NULL,
                sol_price_usd REAL NOT NULL,
                cash_sol REAL NOT NULL,
                open_value_sol REAL NOT NULL,
                total_equity_sol REAL NOT NULL,
                total_equity_usd REAL NOT NULL,
                open_count INTEGER NOT NULL
            );
            """
        )
        self.conn.commit()

    def init_or_load_portfolio(self, strategy: str, initial_sol: float, reset: bool = False) -> Dict:
        cur = self.conn.cursor()
        if reset:
            cur.executescript(
                """
                DELETE FROM portfolio;
                DELETE FROM open_positions;
                DELETE FROM closed_trades;
                DELETE FROM cooldowns;
                DELETE FROM equity_log;
                """
            )
            self.conn.commit()

        row = cur.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        if row is None:
            now = time.time()
            cur.execute(
                "INSERT INTO portfolio (id, strategy, initial_sol, cash_sol, created_at, updated_at) VALUES (1, ?, ?, ?, ?, ?)",
                (strategy, initial_sol, initial_sol, now, now),
            )
            self.conn.commit()
            row = cur.execute("SELECT * FROM portfolio WHERE id = 1").fetchone()
        return dict(row)

    def update_cash(self, cash_sol: float) -> None:
        self.conn.execute(
            "UPDATE portfolio SET cash_sol = ?, updated_at = ? WHERE id = 1",
            (cash_sol, time.time()),
        )
        self.conn.commit()

    def save_open_position(self, pos: DLMMPosition) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO open_positions (position_id, pool_address, base_mint, pool_name, state_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (pos.position_id, pos.pool_address, pos.base_mint, pos.pool_name, json.dumps(pos.to_json_dict()), time.time()),
        )
        self.conn.commit()

    def load_open_positions(self) -> List[DLMMPosition]:
        rows = self.conn.execute("SELECT state_json FROM open_positions ORDER BY updated_at ASC").fetchall()
        return [DLMMPosition.from_json_dict(json.loads(r["state_json"])) for r in rows]

    def record_closed_trade(
        self,
        strategy: str,
        pos: DLMMPosition,
        exit_time: float,
        exit_price: float,
        exit_sol_price_usd: float,
        net_sol_received: float,
        swap_cost_sol: float,
        exit_sol_ratio_pct: float,
        exit_reason: str,
    ) -> Dict:
        exit_usd = net_sol_received * exit_sol_price_usd
        pnl_sol = net_sol_received - pos.deposit_sol
        pnl_sol_pct = (pnl_sol / pos.deposit_sol * 100.0) if pos.deposit_sol > 0 else 0.0
        pnl_usd = exit_usd - pos.deposit_usd
        pnl_usd_pct = (pnl_usd / pos.deposit_usd * 100.0) if pos.deposit_usd > 0 else 0.0
        hold_min = max(0.0, (exit_time - pos.entry_time) / 60.0)

        self.conn.execute("DELETE FROM open_positions WHERE position_id = ?", (pos.position_id,))
        self.conn.execute(
            """
            INSERT OR REPLACE INTO closed_trades (
                position_id, strategy, pool_address, pool_name, bin_step, base_fee_pct, shape,
                entry_time, exit_time, hold_minutes, entry_price, exit_price,
                deposit_sol, deposit_usd, exit_sol, exit_usd, fees_sol, fees_usd,
                swap_cost_sol, pnl_sol, pnl_sol_pct, pnl_usd, pnl_usd_pct,
                exit_sol_ratio_pct, exit_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pos.position_id, strategy, pos.pool_address, pos.pool_name, pos.bin_step, pos.base_fee_pct, pos.shape,
                pos.entry_time, exit_time, hold_min, pos.entry_price, exit_price,
                pos.deposit_sol, pos.deposit_usd, net_sol_received, exit_usd, pos.accrued_fees_sol, pos.accrued_fees_usd,
                swap_cost_sol, pnl_sol, pnl_sol_pct, pnl_usd, pnl_usd_pct,
                exit_sol_ratio_pct, exit_reason,
            ),
        )
        self.conn.commit()
        return {
            "pool_name": pos.pool_name,
            "hold_min": hold_min,
            "pnl_sol": pnl_sol,
            "pnl_sol_pct": pnl_sol_pct,
            "pnl_usd": pnl_usd,
            "fees_sol": pos.accrued_fees_sol,
            "exit_sol_ratio_pct": exit_sol_ratio_pct,
            "exit_reason": exit_reason,
        }

    def set_cooldown(self, pool_address: str, until_ts: float) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO cooldowns (pool_address, until_ts) VALUES (?, ?)",
            (pool_address, until_ts),
        )
        self.conn.commit()

    def get_active_cooldowns(self, now_ts: float) -> set:
        rows = self.conn.execute("SELECT pool_address FROM cooldowns WHERE until_ts > ?", (now_ts,)).fetchall()
        return {r["pool_address"] for r in rows}

    def log_equity(
        self,
        ts: float,
        sol_price_usd: float,
        cash_sol: float,
        open_value_sol: float,
        open_count: int,
    ) -> None:
        tot_sol = cash_sol + open_value_sol
        self.conn.execute(
            """
            INSERT INTO equity_log (ts, sol_price_usd, cash_sol, open_value_sol, total_equity_sol, total_equity_usd, open_count)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, sol_price_usd, cash_sol, open_value_sol, tot_sol, tot_sol * sol_price_usd, open_count),
        )
        self.conn.commit()

    def get_closed_summary(self) -> Dict:
        rows = self.conn.execute("SELECT * FROM closed_trades ORDER BY exit_time DESC").fetchall()
        trades = [dict(r) for r in rows]
        if not trades:
            return {"count": 0, "wins_sol": 0, "wr_sol": 0.0, "pnl_sol": 0.0, "pnl_usd": 0.0, "fees_sol": 0.0, "recent": []}
        wins_sol = sum(1 for t in trades if t["pnl_sol"] > 0)
        return {
            "count": len(trades),
            "wins_sol": wins_sol,
            "wr_sol": round(wins_sol / len(trades) * 100.0, 1),
            "pnl_sol": sum(t["pnl_sol"] for t in trades),
            "pnl_usd": sum(t["pnl_usd"] for t in trades),
            "fees_sol": sum(t["fees_sol"] for t in trades),
            "recent": trades[:10],
        }

    def close(self) -> None:
        self.conn.close()
