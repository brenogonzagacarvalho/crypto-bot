"""
Multi-Exchange Cryptocurrency Integration (Refactored for Bybit V5 & AGENTS.md Guardrails)

Supports:
- ByBit V5 UTA (Primary, Derivatives & Spot — LIVE or Real-Time PAPER mode)
- Binance (Futures/Spot)
- Coinbase Pro
- Kraken Futures

Hard Guardrails Enforced:
- Zero Naked Leveraged Positions: every derivatives order includes atomic stopLoss & takeProfit.
- Precision Safety: all prices and quantities formatted via CCXT price_to_precision / amount_to_precision.
- Real-Time Paper Mode: uses live Bybit Mainnet data with local PaperBroker tracking balance/TP/SL/PnL.
"""

import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import ccxt
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env")

try:
    from agent_tools.paper_broker import PaperBroker
except ImportError:
    from paper_broker import PaperBroker


class CryptoExchangeManager:
    """Unified, guardrail-enforced interface for crypto exchanges (Bybit V5 primary)."""

    def __init__(
        self,
        exchange_name: str = "bybit",
        testnet: bool = True,
        asset_type: str = "derivatives",
        paper_balance: float = 1000.0,
    ):
        """
        Initialize exchange connection.

        Args:
            exchange_name: Exchange name (bybit, binance, coinbase, kraken)
            testnet: When True, runs Real-Time Paper Mode backed by live market data
                     (avoids Mainnet-vs-Testnet API key rejection while tracking real PnL).
            asset_type: 'derivatives' or 'spot'
            paper_balance: Initial virtual USDT equity for paper mode
        """
        self.exchange_name = exchange_name.lower()
        self.testnet = testnet
        self.asset_type = asset_type
        self.paper_balance = float(paper_balance)
        self.raw_exchange = None
        self.exchange = None

        self._init_exchange()

    def _has_valid_bybit_keys(self) -> bool:
        key = (os.getenv("BYBIT_API_KEY") or "").strip()
        secret = (os.getenv("BYBIT_API_SECRET") or "").strip()
        placeholders = {"", "sua_api_key_aqui", "seu_api_secret_aqui", "your_api_key", "your_api_secret"}
        return key not in placeholders and secret not in placeholders

    def _init_exchange(self) -> None:
        """Initialize CCXT exchange connection (and PaperBroker when testnet=True)."""
        try:
            if self.exchange_name == "bybit":
                cfg: Dict[str, Any] = {
                    "enableRateLimit": True,
                    "urls": {
                        "api": {
                            "public": "https://api.bytick.com",
                            "private": "https://api.bytick.com",
                        }
                    },
                    "options": {
                        "adjustForTimeDifference": True,
                        "recvWindow": 60000,
                        "defaultType": "linear" if self.asset_type == "derivatives" else "spot",
                    },
                }
                if not self.testnet and self._has_valid_bybit_keys():
                    cfg["apiKey"] = os.getenv("BYBIT_API_KEY", "").strip()
                    cfg["secret"] = os.getenv("BYBIT_API_SECRET", "").strip()

                self.raw_exchange = ccxt.bybit(cfg)
                self.raw_exchange.load_markets()

                if self.testnet:
                    self.exchange = PaperBroker(self.raw_exchange, initial_balance=self.paper_balance)
                    print(f"✅ ByBit initialized (REAL-TIME PAPER MODE | Balance: ${self.exchange.wallet_balance:.2f} USDT)")
                else:
                    self.exchange = self.raw_exchange
                    print("✅ ByBit initialized (LIVE V5 UTA)")

            elif self.exchange_name == "binance":
                self.raw_exchange = ccxt.binance({
                    "apiKey": os.getenv("BINANCE_API_KEY", ""),
                    "secret": os.getenv("BINANCE_API_SECRET", ""),
                    "enableRateLimit": True,
                    "options": {
                        "defaultType": "future" if self.asset_type == "derivatives" else "spot",
                    },
                })
                self.raw_exchange.load_markets()
                self.exchange = PaperBroker(self.raw_exchange, initial_balance=self.paper_balance) if self.testnet else self.raw_exchange
                print(f"✅ Binance initialized ({'PAPER' if self.testnet else 'LIVE'})")

            elif self.exchange_name == "coinbase":
                self.raw_exchange = ccxt.coinbase({
                    "apiKey": os.getenv("COINBASE_API_KEY", ""),
                    "secret": os.getenv("COINBASE_API_SECRET", ""),
                    "enableRateLimit": True,
                })
                self.raw_exchange.load_markets()
                self.exchange = PaperBroker(self.raw_exchange, initial_balance=self.paper_balance) if self.testnet else self.raw_exchange
                print("✅ Coinbase initialized")

            elif self.exchange_name == "kraken":
                self.raw_exchange = ccxt.kraken({
                    "apiKey": os.getenv("KRAKEN_API_KEY", ""),
                    "secret": os.getenv("KRAKEN_API_SECRET", ""),
                    "enableRateLimit": True,
                })
                self.raw_exchange.load_markets()
                self.exchange = PaperBroker(self.raw_exchange, initial_balance=self.paper_balance) if self.testnet else self.raw_exchange
                print("✅ Kraken initialized")

            else:
                raise ValueError(f"Unsupported exchange: {self.exchange_name}")

        except Exception as e:
            print(f"❌ Failed to initialize {self.exchange_name}: {e}")
            raise

    def get_top_derivatives(
        self,
        sort_by: str = "24h_change",
        order: str = "desc",
        limit: int = 50,
        min_volume: float = 1000000,
    ) -> List[str]:
        """Get top USDT perpetual derivatives sorted by 24h change or volume."""
        try:
            tickers = self.raw_exchange.fetch_tickers()
            derivatives = []
            for symbol, ticker in tickers.items():
                if "USDT" in symbol and ":USDT" in symbol:
                    try:
                        change_24h = ticker.get("percentage", 0) or 0
                        volume_24h = ticker.get("quoteVolume", 0) or 0
                        if volume_24h >= min_volume:
                            derivatives.append({
                                "symbol": symbol,
                                "change_24h": abs(change_24h),
                                "volume_24h": volume_24h,
                                "price": ticker.get("last", 0),
                            })
                    except Exception:
                        continue

            if sort_by == "24h_change":
                derivatives.sort(key=lambda x: x["change_24h"], reverse=(order == "desc"))
            elif sort_by == "volume":
                derivatives.sort(key=lambda x: x["volume_24h"], reverse=(order == "desc"))

            return [d["symbol"] for d in derivatives[:limit]]
        except Exception as e:
            print(f"⚠️ Failed to fetch derivatives: {e}")
            return [
                "BTC/USDT:USDT", "ETH/USDT:USDT", "BNB/USDT:USDT",
                "SOL/USDT:USDT", "XRP/USDT:USDT", "ADA/USDT:USDT",
                "DOGE/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT", "DOT/USDT:USDT",
            ]

    def get_price(self, symbol: str) -> Optional[float]:
        """Get live price for a symbol."""
        try:
            ticker = self.raw_exchange.fetch_ticker(symbol)
            return float(ticker.get("last")) if ticker.get("last") is not None else None
        except Exception as e:
            print(f"❌ Failed to get price for {symbol}: {e}")
            return None

    def get_ohlcv(self, symbol: str, timeframe: str = "5m", limit: int = 100) -> List[List]:
        """Get OHLCV candlestick data."""
        try:
            return self.raw_exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        except Exception as e:
            print(f"❌ Failed to get OHLCV for {symbol}: {e}")
            return []

    def get_orderbook_imbalance(self, symbol: str, limit: int = 20) -> Dict[str, Any]:
        """Compute L2 Order Book Imbalance (OBI) and spread percentage."""
        try:
            ob = self.raw_exchange.fetch_order_book(symbol, limit=limit)
            bids = ob.get("bids", [])[:limit]
            asks = ob.get("asks", [])[:limit]
            if not bids or not asks:
                return {"obi": 0.0, "spread_pct": 0.0, "bias": "NEUTRAL"}
            bid_vol = sum(float(b[1]) for b in bids)
            ask_vol = sum(float(a[1]) for a in asks)
            total = bid_vol + ask_vol
            obi = ((bid_vol - ask_vol) / total) if total > 0 else 0.0
            best_bid, best_ask = float(bids[0][0]), float(asks[0][0])
            mid = (best_bid + best_ask) / 2.0
            spread_pct = ((best_ask - best_bid) / mid * 100.0) if mid > 0 else 0.0
            bias = "BULLISH" if obi >= 0.14 else ("BEARISH" if obi <= -0.14 else "NEUTRAL")
            return {"obi": round(obi, 4), "spread_pct": round(spread_pct, 4), "bias": bias}
        except Exception as e:
            return {"obi": 0.0, "spread_pct": 0.0, "bias": "NEUTRAL", "error": str(e)}

    def get_funding_rate(self, symbol: str) -> Dict[str, Any]:
        """Fetch live perpetual funding rate and squeeze bias."""
        try:
            fr = self.raw_exchange.fetch_funding_rate(symbol)
            rate = float(fr.get("fundingRate") or 0.0)
            rate_pct = rate * 100.0
            bias = "NEUTRAL"
            if rate_pct <= -0.02:
                bias = "SHORT_SQUEEZE_BULLISH"
            elif rate_pct >= 0.03:
                bias = "LONG_FLUSH_BEARISH"
            return {"funding_rate": rate, "funding_rate_pct": round(rate_pct, 5), "squeeze_bias": bias}
        except Exception as e:
            return {"funding_rate": 0.0, "funding_rate_pct": 0.0, "squeeze_bias": "NEUTRAL", "error": str(e)}

    def setup_leverage(self, symbol: str, leverage: int = 10, margin_mode: str = "cross") -> bool:
        """Configure cross/isolated margin mode and leverage cleanly."""
        try:
            self.exchange.set_margin_mode(margin_mode, symbol)
        except Exception:
            pass
        try:
            self.exchange.set_leverage(leverage, symbol)
            return True
        except Exception:
            return False

    def create_order(
        self,
        symbol: str,
        side: str,
        amount: float,
        order_type: str = "market",
        price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        sl_pct: float = 0.015,
        tp_pct: float = 0.035,
        params: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Execute an order with strict precision formatting and mandatory atomic TP/SL
        on derivatives (Zero Naked Leveraged Positions guardrail).
        """
        try:
            order_params = dict(params or {})
            reduce_only = bool(order_params.get("reduceOnly", False))
            side_norm = "buy" if side.lower() in ("buy", "long") else "sell"

            # Precision safety via CCXT
            amount_fmt = float(self.raw_exchange.amount_to_precision(symbol, amount))
            ref_price = float(price) if price else (self.get_price(symbol) or 0.0)
            if ref_price <= 0:
                raise ValueError(f"Could not determine reference price for {symbol}")
            price_fmt = float(self.raw_exchange.price_to_precision(symbol, price)) if price else None

            # Mandatory atomic TP/SL on all opening derivative trades
            if self.asset_type == "derivatives" and not reduce_only:
                sl_raw = stop_loss or order_params.get("stopLoss")
                tp_raw = take_profit or order_params.get("takeProfit")
                if not sl_raw:
                    sl_raw = ref_price * (1.0 - sl_pct) if side_norm == "buy" else ref_price * (1.0 + sl_pct)
                if not tp_raw:
                    tp_raw = ref_price * (1.0 + tp_pct) if side_norm == "buy" else ref_price * (1.0 - tp_pct)

                order_params["stopLoss"] = str(self.raw_exchange.price_to_precision(symbol, float(sl_raw)))
                order_params["takeProfit"] = str(self.raw_exchange.price_to_precision(symbol, float(tp_raw)))
                order_params.setdefault("slTriggerBy", "MarkPrice")
                order_params.setdefault("tpTriggerBy", "MarkPrice")

            order = self.exchange.create_order(
                symbol=symbol,
                type=order_type,
                side=side_norm,
                amount=amount_fmt,
                price=price_fmt,
                params=order_params,
            )
            mode_tag = "PAPER" if self.testnet else "LIVE"
            print(f"✅ [{mode_tag}] Order executed: {order.get('id')} | {side_norm.upper()} {amount_fmt} {symbol}")
            return order
        except Exception as e:
            print(f"❌ Failed to create order on {symbol}: {e}")
            return None

    def update_stop_loss(self, symbol: str, new_sl_price: float, new_tp_price: Optional[float] = None) -> bool:
        """Sync server-side Stop-Loss / Take-Profit via Bybit V5 trading-stop endpoint."""
        try:
            market = self.raw_exchange.market(symbol)
            bybit_symbol = market["id"] if market else symbol.replace("/", "").split(":")[0]
            payload: Dict[str, Any] = {
                "category": "linear",
                "symbol": bybit_symbol,
                "stopLoss": str(self.raw_exchange.price_to_precision(symbol, new_sl_price)),
                "slTriggerBy": "MarkPrice",
                "positionIdx": 0,
            }
            if new_tp_price is not None and new_tp_price > 0:
                payload["takeProfit"] = str(self.raw_exchange.price_to_precision(symbol, new_tp_price))
            self.exchange.privatePostV5PositionTradingStop(payload)
            return True
        except Exception as e:
            print(f"❌ Failed to update stop loss for {symbol}: {e}")
            return False

    def get_balance(self) -> Dict[str, float]:
        """Get account balance."""
        try:
            balance = self.exchange.fetch_balance()
            return balance.get("total", {})
        except Exception as e:
            print(f"❌ Failed to get balance: {e}")
            return {}

    def get_positions(self) -> List[Dict[str, Any]]:
        """Get open derivative positions."""
        try:
            if self.asset_type != "derivatives":
                return []
            positions = self.exchange.fetch_positions()
            return [p for p in positions if float(p.get("contracts", 0) or 0) > 0]
        except Exception as e:
            print(f"❌ Failed to get positions: {e}")
            return []

    def close_position(self, symbol: str) -> bool:
        """Close an open derivative position using reduceOnly."""
        try:
            positions = self.get_positions()
            for pos in positions:
                if pos["symbol"] == symbol:
                    side = "sell" if str(pos["side"]).lower() == "long" else "buy"
                    amount = abs(float(pos["contracts"]))
                    res = self.create_order(
                        symbol=symbol,
                        side=side,
                        amount=amount,
                        params={"reduceOnly": True},
                    )
                    if res:
                        print(f"✅ Closed position: {symbol}")
                        return True
            print(f"⚠️ No open position found for {symbol}")
            return False
        except Exception as e:
            print(f"❌ Failed to close position: {e}")
            return False


# Convenience functions for MCP tool integration

def get_top_derivatives(
    exchange: str = "bybit",
    sort_by: str = "24h_change",
    order: str = "desc",
    limit: int = 50,
    asset_type: str = "derivatives",
    testnet: bool = True,
) -> List[str]:
    manager = CryptoExchangeManager(exchange_name=exchange, testnet=testnet, asset_type=asset_type)
    return manager.get_top_derivatives(sort_by, order, limit)


def get_crypto_price(symbol: str, exchange: str = "bybit", testnet: bool = True) -> Optional[float]:
    manager = CryptoExchangeManager(exchange_name=exchange, testnet=testnet)
    return manager.get_price(symbol)


def execute_crypto_trade(
    symbol: str,
    side: str,
    amount: float,
    exchange: str = "bybit",
    order_type: str = "market",
    testnet: bool = True,
    stop_loss: Optional[float] = None,
    take_profit: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    manager = CryptoExchangeManager(exchange_name=exchange, testnet=testnet)
    return manager.create_order(
        symbol=symbol,
        side=side,
        amount=amount,
        order_type=order_type,
        stop_loss=stop_loss,
        take_profit=take_profit,
    )
