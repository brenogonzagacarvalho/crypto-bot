"""
agent_tools/paper_broker.py — Real-Time Paper Trading Broker for AI-Trader (Bybit V5 Live Data)

Wraps a real CCXT exchange instance (Bybit Mainnet market data) so AI-Trader agents
can simulate realistic derivatives/spot trading with 100% real-time quotes, order books,
precision rules, Bybit Maker/Taker fees, and atomic TP/SL auto-triggering without
risking real funds or requiring separate Testnet API keys.
"""

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_FILE = PROJECT_ROOT / "data" / "paper_account.json"

MAKER_FEE_RATE = 0.0002   # 0.02% Bybit Maker
TAKER_FEE_RATE = 0.00055  # 0.055% Bybit Taker


class PaperBroker:
    """Thread-safe real-time paper broker backed by live CCXT market data."""

    def __init__(
        self,
        real_exchange: Any,
        initial_balance: float = 1000.0,
        state_file: Optional[Path] = None,
    ):
        self._real = real_exchange
        self._lock = threading.RLock()
        self.is_paper = True
        self.state_file = Path(state_file) if state_file else DEFAULT_STATE_FILE
        self.wallet_balance = float(initial_balance)
        self.initial_balance = float(initial_balance)
        self.positions: Dict[str, Dict[str, Any]] = {}
        self.closed_pnl: List[Dict[str, Any]] = []
        self._leverages: Dict[str, float] = {}
        self._price_cache: Dict[str, Dict[str, float]] = {}
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_file.exists():
            self._save_state()
            return
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.wallet_balance = float(data.get("wallet_balance", self.initial_balance))
            self.initial_balance = float(data.get("initial_balance", self.initial_balance))
            self.positions = data.get("positions", {}) or {}
            self.closed_pnl = data.get("closed_pnl", []) or []
        except Exception:
            self._save_state()

    def _save_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "wallet_balance": round(self.wallet_balance, 6),
                "initial_balance": round(self.initial_balance, 6),
                "positions": self.positions,
                "closed_pnl": self.closed_pnl[:200],
            }
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def reset_balance(self, new_balance: float = 1000.0) -> None:
        with self._lock:
            self.wallet_balance = float(new_balance)
            self.initial_balance = float(new_balance)
            self.positions = {}
            self.closed_pnl = []
            self._save_state()

    # --- Market Data Passthrough (100% Real-Time) ---

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def _get_live_price(self, symbol: str):
        now = time.time()
        cached = self._price_cache.get(symbol)
        if cached and (now - cached["ts"]) < 1.5:
            return cached["price"], cached["high"], cached["low"]
        try:
            ticker = self._real.fetch_ticker(symbol)
            last_p = float(ticker.get("last") or 0)
            bid_p = float(ticker.get("bid") or last_p)
            ask_p = float(ticker.get("ask") or last_p)
            high_p = max(last_p, bid_p)
            low_p = min(last_p, ask_p) if ask_p > 0 else last_p
            if last_p > 0:
                self._price_cache[symbol] = {"price": last_p, "high": high_p, "low": low_p, "ts": now}
                return last_p, high_p, low_p
        except Exception:
            pass
        if cached:
            return cached["price"], cached["high"], cached["low"]
        return 0.0, 0.0, 0.0

    def _close_position_locked(
        self, symbol: str, exit_price: float, reason: str = "MARKET", fee_rate: float = TAKER_FEE_RATE
    ) -> Optional[Dict[str, Any]]:
        pos = self.positions.get(symbol)
        if not pos:
            return None

        contracts = float(pos["contracts"])
        entry_price = float(pos["entryPrice"])
        is_long = str(pos["side"]).lower() in ("long", "buy")

        gross_pnl = (exit_price - entry_price) * contracts if is_long else (entry_price - exit_price) * contracts
        exit_fee = (contracts * exit_price) * fee_rate
        entry_fee = float(pos.get("entryFee", contracts * entry_price * TAKER_FEE_RATE))
        net_pnl = gross_pnl - exit_fee - entry_fee

        self.wallet_balance = max(0.0, self.wallet_balance + gross_pnl - exit_fee)
        record = {
            "symbol": symbol.replace("/", "").split(":")[0],
            "ccxt_symbol": symbol,
            "qty": str(contracts),
            "avgEntryPrice": str(entry_price),
            "avgExitPrice": str(exit_price),
            "closedPnl": f"{net_pnl:.6f}",
            "side": "Sell" if is_long else "Buy",
            "createdTime": str(int(time.time() * 1000)),
            "reason": reason,
        }
        self.closed_pnl.insert(0, record)
        del self.positions[symbol]
        self._save_state()
        return record

    def sync_positions(self, symbols: Optional[List[str]] = None) -> None:
        with self._lock:
            target_syms = list(self.positions.keys())
            if symbols:
                target_syms = [s for s in target_syms if s in symbols]

        for sym in target_syms:
            last_p, high_p, low_p = self._get_live_price(sym)
            if last_p <= 0:
                continue
            with self._lock:
                pos = self.positions.get(sym)
                if not pos:
                    continue
                is_long = str(pos["side"]).lower() in ("long", "buy")
                entry_p = float(pos["entryPrice"])
                contracts = float(pos["contracts"])
                lev = float(pos.get("leverage") or 10.0)
                tp = float(pos.get("takeProfit") or 0.0)
                sl = float(pos.get("stopLoss") or 0.0)
                liq = float(pos.get("liquidationPrice") or 0.0)

                if is_long:
                    if tp > 0 and high_p >= tp:
                        self._close_position_locked(sym, tp, "TAKE_PROFIT", MAKER_FEE_RATE)
                        continue
                    if sl > 0 and low_p <= sl:
                        self._close_position_locked(sym, sl, "STOP_LOSS", TAKER_FEE_RATE)
                        continue
                    if liq > 0 and low_p <= liq:
                        self._close_position_locked(sym, liq, "LIQUIDATION", TAKER_FEE_RATE)
                        continue
                    unpnl = (last_p - entry_p) * contracts
                else:
                    if tp > 0 and low_p <= tp:
                        self._close_position_locked(sym, tp, "TAKE_PROFIT", MAKER_FEE_RATE)
                        continue
                    if sl > 0 and high_p >= sl:
                        self._close_position_locked(sym, sl, "STOP_LOSS", TAKER_FEE_RATE)
                        continue
                    if liq > 0 and high_p >= liq:
                        self._close_position_locked(sym, liq, "LIQUIDATION", TAKER_FEE_RATE)
                        continue
                    unpnl = (entry_p - last_p) * contracts

                pos_val = contracts * last_p
                init_margin = (contracts * entry_p) / lev if lev > 0 else pos_val
                pos["markPrice"] = last_p
                pos["positionValue"] = pos_val
                pos["initialMargin"] = init_margin
                pos["unrealizedPnl"] = unpnl
                pos["percentage"] = (unpnl / init_margin * 100.0) if init_margin > 0 else 0.0

    # --- Simulated Derivatives Execution ---

    def set_leverage(self, leverage: float, symbol: str, params: Optional[Dict] = None) -> Dict[str, Any]:
        with self._lock:
            self._leverages[symbol] = float(leverage)
        return {"retCode": 0, "paper": True, "leverage": float(leverage)}

    def set_margin_mode(self, margin_mode: str, symbol: Optional[str] = None, params: Optional[Dict] = None) -> Dict[str, Any]:
        return {"retCode": 0, "paper": True, "marginMode": margin_mode}

    def fetch_balance(self, params: Optional[Dict] = None) -> Dict[str, Any]:
        self.sync_positions()
        with self._lock:
            unpnl = sum(float(p.get("unrealizedPnl", 0.0)) for p in self.positions.values())
            used_margin = sum(float(p.get("initialMargin", 0.0)) for p in self.positions.values())
            equity = max(0.0, self.wallet_balance + unpnl)
            free = max(0.0, equity - used_margin)
            return {
                "USDT": {"free": free, "used": used_margin, "total": equity},
                "free": {"USDT": free},
                "used": {"USDT": used_margin},
                "total": {"USDT": equity},
            }

    def fetch_positions(self, symbols: Optional[List[str]] = None, params: Optional[Dict] = None) -> List[Dict[str, Any]]:
        self.sync_positions(symbols)
        with self._lock:
            out = []
            for sym, pos in self.positions.items():
                if symbols and sym not in symbols:
                    continue
                if float(pos.get("contracts", 0)) > 0:
                    out.append(dict(pos))
            return out

    def create_order(
        self,
        symbol: str,
        type: str,
        side: str,
        amount: float,
        price: Optional[float] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        params = params or {}
        amount = float(amount)
        side_l = side.lower()
        order_type_l = type.lower()
        reduce_only = bool(params.get("reduceOnly", False))

        last_p, _, _ = self._get_live_price(symbol)
        exec_price = float(price) if (price and order_type_l == "limit") else last_p
        if exec_price <= 0:
            raise RuntimeError(f"PaperBroker: Unable to resolve live market price for {symbol}")

        is_maker = order_type_l == "limit" and str(params.get("timeInForce", "")).lower() == "postonly"
        fee_rate = MAKER_FEE_RATE if is_maker else TAKER_FEE_RATE
        order_id = f"paper-{uuid.uuid4().hex[:10]}"

        with self._lock:
            existing = self.positions.get(symbol)
            if reduce_only:
                if not existing:
                    return {"id": order_id, "symbol": symbol, "status": "canceled", "filled": 0.0}
                self._close_position_locked(symbol, exec_price, "REDUCE_ONLY_CLOSE", fee_rate)
                return {
                    "id": order_id,
                    "symbol": symbol,
                    "type": type,
                    "side": side_l,
                    "amount": amount,
                    "filled": amount,
                    "price": exec_price,
                    "average": exec_price,
                    "status": "closed",
                    "paper": True,
                }

            pos_side = "long" if side_l == "buy" else "short"
            if existing and existing["side"] != pos_side:
                self._close_position_locked(symbol, exec_price, "REVERSE_CLOSE", fee_rate)

            lev = float(self._leverages.get(symbol, params.get("leverage", 10.0)))
            notional = amount * exec_price
            init_margin = notional / lev if lev > 0 else notional
            entry_fee = notional * fee_rate

            used_margin = sum(float(p.get("initialMargin", 0.0)) for p in self.positions.values())
            free_margin = max(0.0, self.wallet_balance - used_margin)
            if init_margin + entry_fee > free_margin:
                raise RuntimeError(
                    f"PaperBroker: Insufficient margin (need ${init_margin + entry_fee:.2f}, free ${free_margin:.2f})"
                )

            self.wallet_balance = max(0.0, self.wallet_balance - entry_fee)
            tp = float(params.get("takeProfit") or 0.0)
            sl = float(params.get("stopLoss") or 0.0)
            liq_dist = 0.90 / lev if lev > 0 else 0.90
            liq = exec_price * (1.0 - liq_dist) if pos_side == "long" else exec_price * (1.0 + liq_dist)

            self.positions[symbol] = {
                "symbol": symbol,
                "side": pos_side,
                "contracts": amount,
                "entryPrice": exec_price,
                "markPrice": exec_price,
                "leverage": lev,
                "initialMargin": init_margin,
                "positionValue": notional,
                "unrealizedPnl": 0.0,
                "percentage": 0.0,
                "takeProfit": tp,
                "stopLoss": sl,
                "liquidationPrice": liq,
                "entryFee": entry_fee,
                "timestamp": int(time.time() * 1000),
            }
            self._save_state()

        return {
            "id": order_id,
            "symbol": symbol,
            "type": type,
            "side": side_l,
            "amount": amount,
            "filled": amount,
            "price": exec_price,
            "average": exec_price,
            "status": "closed",
            "stopLoss": sl,
            "takeProfit": tp,
            "paper": True,
        }

    def privatePostV5PositionTradingStop(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        params = params or {}
        raw_sym = str(params.get("symbol") or "")
        with self._lock:
            target = None
            for sym in self.positions:
                if sym == raw_sym or sym.replace("/", "").split(":")[0].upper() == raw_sym.upper():
                    target = sym
                    break
            if target:
                if params.get("stopLoss"):
                    self.positions[target]["stopLoss"] = float(params["stopLoss"])
                if params.get("takeProfit"):
                    self.positions[target]["takeProfit"] = float(params["takeProfit"])
                self._save_state()
        return {"retCode": 0, "retMsg": "OK (PaperBroker)"}
