#!/usr/bin/env python3
"""
scripts/run_daily_gemini_trader.py — Hybrid Daily Quant + Google Gemini Trading Bot (Bybit V5)

Architecture designed for HIGH WIN RATE (~65%+) & Capital Preservation:
1. Quantitative Engine (tools/daily_quant_signals.py):
   - Scans Bybit V5 1D + 4H closed candles + L2 OBI + Perpetual Funding Rate.
   - Enforces EMA200 Macro Trend Filter + Anti-Overextension + Candle Anatomy Veto.
   - Manages open positions with +0.75R Breakeven (+0.25R profit lock) & +1.25R Trailing Stop.
2. Gemini Investment Committee (Google Gemini Interactions API v1beta):
   - Receives structured daily market breadth, open positions, and A+ quant candidates.
   - Approves only highest-conviction trades or commands HOLD_CASH when conditions are choppy.
   - Automatic failover across Gemini models (configured model -> gemini-helium -> gemini-3.5-flash-lite).
3. Risk Officer Execution (agent_tools/tool_crypto_exchange.py):
   - Mode: --mode paper (Real-Time Bybit PaperBroker, default) or --mode live (Bybit V5 UTA).
   - Fixed 1.5% equity risk per Stop-Loss, max 5x swing leverage, max 2 open positions.
   - Mandatory atomic Stop-Loss & Take-Profit (>= 1.85R) + CCXT precision safety.

Usage:
  python scripts/run_daily_gemini_trader.py --once                # 1 ciclo diário em modo PAPER
  python scripts/run_daily_gemini_trader.py --loop --hours 4      # Loop contínuo (verifica a cada 4h)
  python scripts/run_daily_gemini_trader.py --mode live --once    # 1 ciclo diário na conta REAL Bybit
"""

import argparse
import csv
import io
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv

os.environ.setdefault("PYTHONUTF8", "1")
if hasattr(sys.stdout, "encoding") and sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "encoding") and sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env", override=True)

from agent_tools.tool_crypto_exchange import CryptoExchangeManager
from tools.daily_quant_signals import (
    DAILY_UNIVERSE,
    calculate_daily_position_size,
    manage_daily_open_positions,
    scan_daily_universe,
)

CONFIG_PATH = PROJECT_ROOT / "configs" / "bybit_crypto_config.json"
JOURNAL_FILE = PROJECT_ROOT / "logs" / "daily_gemini_journal.csv"
POS_META_FILE = PROJECT_ROOT / "data" / "daily_positions_meta.json"
INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
OPENAI_COMPAT_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"

MAX_CONCURRENT_POSITIONS = 2
RISK_PER_TRADE_PCT = 0.015  # 1.5% equity risk per Stop-Loss
DAILY_SWING_LEVERAGE = 5
DAILY_DRAWDOWN_LIMIT_PCT = 0.045  # -4.5% daily circuit breaker


def _load_active_gemini_model() -> str:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        for m in cfg.get("models", []):
            if m.get("enabled"):
                mdl = str(m.get("basemodel") or "gemini-helium").strip()
                return mdl.split("/", 1)[1] if mdl.startswith("google/") else mdl
    except Exception:
        pass
    return "gemini-helium"


def _load_pos_meta() -> Dict[str, Dict[str, Any]]:
    if not POS_META_FILE.exists():
        return {}
    try:
        with open(POS_META_FILE, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _save_pos_meta(meta: Dict[str, Dict[str, Any]]) -> None:
    try:
        POS_META_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(POS_META_FILE, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _append_journal(row: List[Any]) -> None:
    JOURNAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    new_file = not JOURNAL_FILE.exists()
    with open(JOURNAL_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow([
                "Timestamp_UTC", "Mode", "Model_Used", "Action", "Symbol", "Side",
                "Setup", "Confidence", "Entry", "StopLoss", "TakeProfit",
                "Qty", "Equity_USDT", "Thesis"
            ])
        w.writerow(row)


def _extract_json_block(text: str) -> Optional[Dict[str, Any]]:
    text = (text or "").strip()
    # Try direct parse
    try:
        return json.loads(text)
    except Exception:
        pass
    # Try ```json ... ``` fenced block
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except Exception:
            pass
    # Try outermost braces
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            pass
    return None


def _extract_interactions_text(resp_json: Dict[str, Any]) -> str:
    if isinstance(resp_json.get("output_text"), str):
        return resp_json["output_text"]
    outputs = resp_json.get("outputs") or []
    parts = []
    for item in outputs:
        if isinstance(item, dict):
            if item.get("type") == "text" and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item.get("content"), list):
                for c in item["content"]:
                    if isinstance(c, dict) and c.get("text"):
                        parts.append(str(c["text"]))
    return "\n".join(parts).strip()


def ask_gemini_committee(briefing: Dict[str, Any], primary_model: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Query Google Gemini as the Daily Investment Committee with automatic model failover.
    Uses Google's official Interactions API (/v1beta/interactions) with x-goog-api-key first,
    and falls back to OpenAI-compatible endpoint if needed.
    """
    api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY não configurada no arquivo .env.")

    fallback_chain = []
    for m in [primary_model, "gemini-helium", "gemini-3.5-flash-lite", "gemini-4-hydrogen"]:
        if m and m not in fallback_chain:
            fallback_chain.append(m)

    system_prompt = (
        "You are the Chief Investment Committee of an institutional Crypto Daily (1D/4H) Trading Desk.\n"
        "Objective: MAXIMIZE WIN RATE (>=65%) and PROTECT CAPITAL.\n"
        "Rules:\n"
        "1. HOLD_CASH is a winning decision whenever setups are weak, conflicting, or market breadth is mostly CHOP.\n"
        "2. You may ONLY approve symbols present in `actionable_candidates` (pre-filtered by EMA200 Macro Trend + ATR + Microstructure).\n"
        "3. Never open a second highly correlated altcoin in the same direction if we already hold max positions or breadth disagrees.\n"
        "4. You may also recommend closing an open position ONLY if its 1D macro regime has clearly reversed against it.\n"
        "5. Respond with STRICT VALID JSON ONLY (no markdown outside JSON) matching this schema:\n"
        '{\n'
        '  "market_view": "brief 1-sentence macro summary in Portuguese",\n'
        '  "decisions": [\n'
        '    {"action": "APPROVE" | "VETO" | "CLOSE" | "HOLD_CASH", "symbol": "BTC/USDT:USDT" | "NONE", "confidence": 0-100, "thesis": "short Portuguese reason"}\n'
        '  ]\n'
        '}'
    )

    user_payload = json.dumps(briefing, ensure_ascii=False)
    full_prompt = f"{system_prompt}\n\nLIVE DAILY BRIEFING:\n{user_payload}"

    last_err = ""
    for model_id in fallback_chain:
        # 1) Try native Google Interactions API (/v1beta/interactions)
        try:
            r = requests.post(
                INTERACTIONS_URL,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json={"model": model_id, "input": full_prompt},
                timeout=90,
            )
            if r.status_code == 200:
                txt = _extract_interactions_text(r.json())
                parsed = _extract_json_block(txt)
                if parsed and isinstance(parsed.get("decisions"), list):
                    return parsed, model_id
            else:
                last_err = f"{model_id} (interactions HTTP {r.status_code}): {r.text[:160]}"
        except Exception as e:
            last_err = f"{model_id} (interactions err): {e}"

        # 2) Fallback: OpenAI-compatible Gemini endpoint
        try:
            r2 = requests.post(
                OPENAI_COMPAT_URL,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                json={
                    "model": model_id,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": f"LIVE DAILY BRIEFING:\n{user_payload}"},
                    ],
                },
                timeout=90,
            )
            if r2.status_code == 200:
                choices = r2.json().get("choices") or []
                txt = choices[0]["message"]["content"] if choices else ""
                parsed = _extract_json_block(txt)
                if parsed and isinstance(parsed.get("decisions"), list):
                    return parsed, model_id
            else:
                last_err = f"{model_id} (openai-compat HTTP {r2.status_code}): {r2.text[:160]}"
        except Exception as e:
            last_err = f"{model_id} (openai-compat err): {e}"

        print(f"⚠️ Fallback Gemini: '{model_id}' indisponível no momento -> tentando próximo modelo...")

    print(f"❌ Todos os modelos Gemini falharam neste ciclo. Último erro: {last_err}")
    return None, "NONE"


def run_daily_cycle(
    manager: CryptoExchangeManager,
    mode: str,
    primary_model: str,
    initial_equity: float,
    min_confidence: int = 70,
    dry_run: bool = False,
) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n{'=' * 70}")
    print(f"🌅 CICLO DIÁRIO HÍBRIDO (QUANT 1D/4H + GEMINI) | {ts} UTC | MODO: {mode.upper()}")
    print(f"{'=' * 70}")

    # 1. Sync & actively defend open positions (+0.75R BE, +1.25R Trail)
    pos_meta = _load_pos_meta()
    defense_events = manage_daily_open_positions(manager, pos_meta)
    for ev in defense_events:
        print(f"  {ev}")
    _save_pos_meta(pos_meta)

    bal = manager.get_balance()
    equity = float(bal.get("USDT") or 0.0)
    open_positions = manager.get_positions()
    open_syms = {p["symbol"] for p in open_positions}

    print(f"💰 Equidade Atual: ${equity:.2f} USDT | Posições Abertas: {len(open_positions)}/{MAX_CONCURRENT_POSITIONS}")
    for p in open_positions:
        print(
            f"   • {p['symbol']} {str(p['side']).upper()} | Qty: {p['contracts']} | "
            f"Entry: ${p['entryPrice']} | Mark: ${p.get('markPrice')} | "
            f"SL: ${p.get('stopLoss')} | TP: ${p.get('takeProfit')} | PnL: ${float(p.get('unrealizedPnl') or 0):+.2f}"
        )

    # Daily drawdown circuit breaker
    if initial_equity > 0 and equity <= initial_equity * (1.0 - DAILY_DRAWDOWN_LIMIT_PCT):
        print(f"🛑 [RISK OFFICER] Circuit Breaker Diário (-{DAILY_DRAWDOWN_LIMIT_PCT*100:.1f}%) atingido. Nenhuma nova entrada permitida.")
        _append_journal([ts, mode.upper(), "RISK_OFFICER", "CIRCUIT_BREAKER", "NONE", "-", "-", 100, 0, 0, 0, 0, round(equity, 2), "Drawdown diário atingido"])
        return

    # 2. Scan 1D + 4H Bybit Universe
    print(f"🔍 Escaneando {len(DAILY_UNIVERSE)} pares perpétuos na Bybit V5 (1D + 4H + OBI + Funding)...")
    scan = scan_daily_universe(manager, DAILY_UNIVERSE)
    breadth = scan["market_breadth"]
    candidates = [c for c in scan["actionable_candidates"] if c["symbol"] not in open_syms]

    print(
        f"📊 Amplitude de Mercado (1D): Alta={breadth['uptrend']} | Baixa={breadth['downtrend']} | "
        f"Range/Squeeze={breadth['range_or_squeeze']} | Chop={breadth['chop']}"
    )
    for a in scan["all_assets"]:
        tag = f" ⭐ {a['setup']}" if a["setup"] != "NO_TRADE_HOLD_CASH" else ""
        print(
            f"   {a['symbol']:<15} ${a['live_price']:<10} | {a['regime']:<20} | Score:{a['confluence_score']:+5.0f} | "
            f"RSI:{a['rsi']:4.1f} | ADX:{a['adx']:4.1f} | 4H:{a['h4_trend']:<9} | OBI:{a['obi']:+.2f}{tag}"
        )

    if not candidates and not open_positions:
        print("🛡️ Nenhum setup A+ alinhado à EMA200 hoje -> HOLD CASH (100% USDT preservado).")
        _append_journal([ts, mode.upper(), "QUANT_FILTER", "HOLD_CASH", "NONE", "-", "NO_A_PLUS_SETUP", 100, 0, 0, 0, 0, round(equity, 2), "Nenhum setup A+ no fechamento 1D"])
        return

    # 3. Consult Gemini Investment Committee
    briefing = {
        "timestamp_utc": ts,
        "account_equity_usdt": round(equity, 2),
        "max_concurrent_positions": MAX_CONCURRENT_POSITIONS,
        "available_slots": max(0, MAX_CONCURRENT_POSITIONS - len(open_positions)),
        "open_positions": [
            {
                "symbol": p["symbol"],
                "side": p["side"],
                "entryPrice": p["entryPrice"],
                "markPrice": p.get("markPrice"),
                "unrealizedPnl": round(float(p.get("unrealizedPnl") or 0), 2),
            }
            for p in open_positions
        ],
        "market_breadth_1d": breadth,
        "actionable_candidates": candidates[:5],
    }

    print(f"🧠 Consultando Comitê Gemini (modelo primário: {primary_model})...")
    decision_obj, used_model = ask_gemini_committee(briefing, primary_model)
    if not decision_obj:
        print("🛡️ Sem resposta estruturada do Gemini — mantendo posições/caixa por segurança.")
        return

    print(f"🤖 [{used_model}] Visão Macro: {decision_obj.get('market_view', '-')}")

    cand_map = {c["symbol"]: c for c in candidates}
    slots_left = max(0, MAX_CONCURRENT_POSITIONS - len(open_positions))

    for dec in decision_obj.get("decisions", []):
        action = str(dec.get("action") or "HOLD_CASH").upper()
        sym = str(dec.get("symbol") or "NONE")
        conf = int(dec.get("confidence") or 0)
        thesis = str(dec.get("thesis") or "")

        print(f"   📌 Decisão Gemini: {action:<10} | {sym:<15} | Conf: {conf}% | {thesis}")

        if action == "CLOSE" and sym in open_syms:
            if not dry_run:
                manager.close_position(sym)
                open_syms.discard(sym)
                slots_left = max(0, MAX_CONCURRENT_POSITIONS - len(open_syms))
            _append_journal([ts, mode.upper(), used_model, "CLOSE", sym, "-", "GEMINI_MACRO_EXIT", conf, 0, 0, 0, 0, round(equity, 2), thesis])

        elif action == "APPROVE" and sym in cand_map:
            c = cand_map[sym]
            if slots_left <= 0:
                print(f"   🛡️ [Risk Officer Veto] {sym}: Limite de {MAX_CONCURRENT_POSITIONS} posições abertas atingido.")
                continue
            if conf < min_confidence:
                print(f"   🛡️ [Risk Officer Veto] {sym}: Confiança {conf}% abaixo do mínimo ({min_confidence}%).")
                _append_journal([ts, mode.upper(), used_model, "VETO_LOW_CONF", sym, c["side"], c["setup"], conf, c["live_price"], c["sl_price"], c["tp_price"], 0, round(equity, 2), thesis])
                continue

            sizing = calculate_daily_position_size(
                raw_exchange=manager.raw_exchange,
                symbol=sym,
                equity_usdt=equity,
                entry_price=c["live_price"],
                sl_price=c["sl_price"],
                risk_pct=RISK_PER_TRADE_PCT,
                max_leverage=DAILY_SWING_LEVERAGE,
            )
            if not sizing["valid"]:
                print(f"   🛡️ [Risk Officer Veto] {sym}: {sizing['reason']}")
                _append_journal([ts, mode.upper(), used_model, "VETO_SIZING", sym, c["side"], c["setup"], conf, c["live_price"], c["sl_price"], c["tp_price"], 0, round(equity, 2), sizing["reason"]])
                continue

            if dry_run:
                print(
                    f"   🧪 [DRY-RUN] Aprovado {c['side'].upper()} {sizing['amount']} {sym} @ ${sizing['entry_price']} | "
                    f"SL: ${c['sl_price']} | TP: ${c['tp_price']} | Risco: ${sizing['risk_usd']} ({sizing['risk_pct_real']}%)"
                )
                _append_journal([ts, "DRY_RUN", used_model, "APPROVE_DRY_RUN", sym, c["side"], c["setup"], conf, sizing["entry_price"], c["sl_price"], c["tp_price"], sizing["amount"], round(equity, 2), thesis])
            else:
                manager.setup_leverage(sym, DAILY_SWING_LEVERAGE, margin_mode="cross")
                order = manager.create_order(
                    symbol=sym,
                    side=c["side"],
                    amount=sizing["amount"],
                    order_type="market",
                    stop_loss=c["sl_price"],
                    take_profit=c["tp_price"],
                )
                if order:
                    slots_left -= 1
                    open_syms.add(sym)
                    pos_meta[sym] = {
                        "entry": float(order.get("price") or sizing["entry_price"]),
                        "sl_dist": abs(float(order.get("price") or sizing["entry_price"]) - float(order.get("stopLoss") or c["sl_price"])),
                        "be_locked": False,
                        "max_r": 0.0,
                    }
                    _save_pos_meta(pos_meta)
                    print(
                        f"   ✅ ORDEM DIÁRIA EXECUTADA: {c['side'].upper()} {sizing['amount']} {sym} @ ${order.get('price')} | "
                        f"SL: ${order.get('stopLoss')} | TP: ${order.get('takeProfit')} | Risco: ${sizing['risk_usd']} ({sizing['risk_pct_real']}%)"
                    )
                    _append_journal([ts, mode.upper(), used_model, "EXECUTED", sym, c["side"], c["setup"], conf, order.get("price"), order.get("stopLoss"), order.get("takeProfit"), sizing["amount"], round(equity, 2), thesis])
        else:
            _append_journal([ts, mode.upper(), used_model, action, sym, "-", "-", conf, 0, 0, 0, 0, round(equity, 2), thesis])


def main():
    parser = argparse.ArgumentParser(description="Hybrid Daily (1D/4H) Quant + Google Gemini Trader for Bybit V5")
    parser.add_argument("--mode", choices=["paper", "live"], default="paper", help="paper (default) ou live (Bybit Real)")
    parser.add_argument("--once", action="store_true", help="Executa 1 ciclo diário agora e encerra")
    parser.add_argument("--loop", action="store_true", help="Mantém rodando continuamente verificando a cada --hours horas")
    parser.add_argument("--hours", type=float, default=4.0, help="Intervalo em horas no modo --loop (padrão: 4h)")
    parser.add_argument("--balance", type=float, default=1000.0, help="Saldo inicial virtual no modo paper (padrão: $1000)")
    parser.add_argument("--min-confidence", type=int, default=70, help="Confiança mínima do Gemini (0-100) para executar")
    parser.add_argument("--dry-run", action="store_true", help="Consulta o Gemini mas não envia ordens")
    args = parser.parse_args()

    is_paper = args.mode == "paper"
    primary_model = _load_active_gemini_model()

    print(f"🚀 Iniciando Daily Gemini Hybrid Trader | Modo: {args.mode.upper()} | Modelo Primário: {primary_model}")
    manager = CryptoExchangeManager(
        exchange_name="bybit",
        testnet=is_paper,
        asset_type="derivatives",
        paper_balance=args.balance,
    )
    initial_equity = float(manager.get_balance().get("USDT") or args.balance)

    if args.loop and not args.once:
        interval_sec = max(300, int(args.hours * 3600))
        print(f"⏱️ Modo contínuo ativo — escaneando a cada {args.hours}h (Ctrl+C para encerrar).")
        while True:
            try:
                run_daily_cycle(manager, args.mode, primary_model, initial_equity, args.min_confidence, args.dry_run)
            except KeyboardInterrupt:
                print("\n🛑 Encerrado pelo usuário.")
                break
            except Exception as e:
                print(f"⚠️ Erro no ciclo diário: {e}")
            time.sleep(interval_sec)
    else:
        run_daily_cycle(manager, args.mode, primary_model, initial_equity, args.min_confidence, args.dry_run)


if __name__ == "__main__":
    main()
