import os
import sys
import io

# Garante que imports relativos ao legado (core.*, strategies.*) funcionem ao rodar da raiz
_LEGACY_DIR = os.path.dirname(os.path.abspath(__file__))
if _LEGACY_DIR not in sys.path:
    sys.path.insert(0, _LEGACY_DIR)

# Força UTF-8 globalmente (evita crash com emojis no Windows)
os.environ.setdefault('PYTHONUTF8', '1')
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
if sys.stderr.encoding and sys.stderr.encoding.lower() != 'utf-8':
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

import threading
from flask import Flask, render_template, jsonify, request
from core.connection import get_exchange, check_connection, has_valid_credentials, ENV_PATH
from core.shared_state import bot_state, add_log
from core.balance_utils import get_unified_balance
from strategies.live_predictor import run_live_predictor
from strategies.sniper_leverage import run_sniper_leverage
from strategies.reverse_martingale_pro import run_reverse_martingale_pro
from strategies.survival_scalper import run_survival_scalper
from strategies.chameleon_strategy import run_chameleon_strategy
from strategies.fibonacci_retracement import run_fibonacci_strategy
from strategies.claude_quant_alpha import run_claude_quant_alpha
from strategies.grok_whale_flow import run_grok_whale_flow
import time
import logging
from datetime import datetime
import uuid

# Desativa os logs de GET 200 OK do Flask/Werkzeug
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

app = Flask(__name__)

# Instância global da exchange
exchange = None

def bybit_transfer_direct(coin, amount, from_acc, to_acc):
    """
    Transferência interna direta via API V5 para evitar erros locais do CCXT (especialmente com BRL).
    """
    global exchange
    if not exchange:
        exchange = get_exchange()
    
    ac_map = {
        'unified': 'UNIFIED',
        'funding': 'FUND',
        'fund': 'FUND'
    }
    from_type = ac_map.get(from_acc.lower(), from_acc.upper())
    to_type = ac_map.get(to_acc.lower(), to_acc.upper())
    
    # BRL possui limite estrito de 4 casas decimais para transferências
    precision = 4 if coin.upper() == 'BRL' else 8
    amount_str = f"{amount:.{precision}f}".rstrip('0').rstrip('.')
    if not amount_str or amount_str == '0':
        amount_str = str(amount)
        
    transfer_id = str(uuid.uuid4())
    
    return exchange.privatePostV5AssetTransferInterTransfer({
        'transferId': transfer_id,
        'coin': coin.upper(),
        'amount': amount_str,
        'fromAccountType': from_type,
        'toAccountType': to_type
    })

def init_exchange():
    """Inicializa a exchange e lê o saldo inicial."""
    global exchange
    mode = bot_state.get("account_mode", "LIVE").upper()
    bot_state["api_configured"] = has_valid_credentials() or (mode == "PAPER")
    if not bot_state["api_configured"]:
        add_log("⚠️ Aguardando configuração da BYBIT_API_KEY e BYBIT_API_SECRET no arquivo .env ou pelo painel (ou mude para Conta de Teste).")
        return False

    exchange = get_exchange(mode=mode)
    if exchange and check_connection(exchange):
        # Lê o saldo real ou simulado logo que o servidor inicia
        try:
            resp = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
            account_data = resp.get('result', {}).get('list', [{}])[0]
            bot_state["usdt_balance"] = float(account_data.get('totalEquity', 0))
            
            coins = account_data.get('coin', [])
            for c in coins:
                if c.get('coin') == 'BTC':
                    bot_state["coin_balance"] = float(c.get('walletBalance') or 0)
                    bot_state["coin_name"] = "BTC"
            print(f"[OK] Saldo carregado ({mode}): Total Equidade USD = ${bot_state['usdt_balance']:.2f}")
            return True
        except Exception as e:
            print(f"[AVISO] Não foi possível carregar saldo inicial: {e}")
    return False


@app.route('/api/account_mode', methods=['POST'])
def switch_account_mode():
    """Alterna entre Conta Normal (LIVE) e Conta de Teste (PAPER) com cotações reais da Bybit."""
    global exchange, last_balance_update
    data = request.get_json() or {}
    current_mode = bot_state.get("account_mode", "LIVE").upper()
    requested_mode = (data.get('mode') or ('PAPER' if current_mode == 'LIVE' else 'LIVE')).upper()
    if requested_mode not in ('LIVE', 'PAPER'):
        return jsonify({"error": "Modo inválido. Use LIVE ou PAPER."}), 400

    # Se o robô estiver rodando, para com segurança antes de trocar a conta
    if bot_state.get("is_running"):
        bot_state["is_running"] = False
        add_log("⏹ Robô pausado automaticamente para troca de conta.")
        time.sleep(0.5)

    bot_state["account_mode"] = requested_mode
    exchange = get_exchange(mode=requested_mode)
    last_balance_update = 0

    if exchange:
        try:
            resp = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
            account_data = resp.get('result', {}).get('list', [{}])[0]
            bot_state["usdt_balance"] = float(account_data.get('totalEquity', 0))
            pos_resp = exchange.fetch_positions()
            bot_state["open_positions_count"] = sum(1 for p in pos_resp if float(p.get('contracts') or 0) > 0)
            bot_state["unrealized_pnl"] = sum(float(p.get('unrealizedPnl') or 0) for p in pos_resp if float(p.get('contracts') or 0) > 0)
        except Exception:
            pass

    label = "🧪 CONTA DE TESTE (Simulador Real-Time Bybit)" if requested_mode == "PAPER" else "🟢 CONTA REAL (Bybit UTA Live)"
    add_log(f"🔄 Modo alterado para: {label} | Saldo: ${bot_state.get('usdt_balance', 0):.2f} USDT")
    return jsonify({
        "status": "ok",
        "account_mode": requested_mode,
        "usdt_balance": bot_state.get("usdt_balance", 0.0),
        "message": f"Alternado para {label}"
    })


@app.route('/api/paper/reset', methods=['POST'])
def reset_paper_balance():
    """Permite definir ou resetar o saldo virtual da Conta de Teste."""
    global exchange, last_balance_update
    data = request.get_json() or {}
    new_balance = float(data.get('balance', 100.0))
    if new_balance < 1.0:
        return jsonify({"error": "O saldo de teste deve ser de pelo menos $1.00 USDT."}), 400

    paper_ex = get_exchange(mode="PAPER")
    if hasattr(paper_ex, 'reset_balance'):
        paper_ex.reset_balance(new_balance)

    if bot_state.get("account_mode", "LIVE").upper() == "PAPER":
        exchange = paper_ex
        bot_state["usdt_balance"] = new_balance
        bot_state["open_positions_count"] = 0
        bot_state["unrealized_pnl"] = 0.0
        last_balance_update = 0

    return jsonify({
        "status": "ok",
        "usdt_balance": new_balance,
        "message": f"Saldo da Conta de Teste redefinido para ${new_balance:.2f} USDT!"
    })


@app.route('/api/config/keys', methods=['POST'])
def save_api_keys():
    """Salva BYBIT_API_KEY e BYBIT_API_SECRET no arquivo .env e reconecta automaticamente."""
    global exchange
    data = request.get_json() or {}
    api_key = (data.get('api_key') or '').strip()
    api_secret = (data.get('api_secret') or '').strip()

    if not api_key or not api_secret:
        return jsonify({"error": "Informe a API Key e o API Secret da Bybit."}), 400

    with open(ENV_PATH, 'w', encoding='utf-8') as f:
        f.write(f"BYBIT_API_KEY={api_key}\nBYBIT_API_SECRET={api_secret}\n")

    exchange = None
    ok = init_exchange()
    if ok:
        add_log("✅ Chaves da API Bybit salvas e conectadas com sucesso!")
        return jsonify({"status": "ok", "message": "Conectado à Bybit com sucesso!"})
    else:
        add_log("❌ Chaves salvas no .env, mas a Bybit recusou a autenticação. Verifique se a chave é válida.")
        return jsonify({"error": "Chaves salvas, mas houve falha ao autenticar na Bybit. Verifique Key/Secret e permissões."}), 400

@app.route('/')
def index():
    return render_template('index.html')

last_balance_update = 0

@app.route('/api/status')
def status():
    global exchange, last_balance_update
    import time
    now = time.time()
    
    is_paper = (bot_state.get("account_mode", "LIVE").upper() == "PAPER")
    bot_state["api_configured"] = has_valid_credentials() or is_paper
    update_interval = 3 if is_paper else 10
    if now - last_balance_update > update_interval and bot_state["api_configured"]:
        last_balance_update = now
        if not exchange or getattr(exchange, 'is_paper', False) != is_paper:
            try:
                exchange = get_exchange(mode=bot_state.get("account_mode", "LIVE"))
            except:
                pass
        if exchange:
            try:
                # 1. Busca saldo UTA
                resp = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
                account_data = resp.get('result', {}).get('list', [{}])[0]
                bot_state["usdt_balance"] = float(account_data.get('totalEquity', 0))
                
                btc_found = False
                for c in account_data.get('coin', []):
                    if c.get('coin') == 'BTC':
                        bot_state["coin_balance"] = float(c.get('walletBalance') or 0)
                        bot_state["coin_name"] = "BTC"
                        btc_found = True
                if not btc_found:
                    bot_state["coin_balance"] = 0.0
                    bot_state["coin_name"] = "BTC"
                    
                # 2. Busca saldos de Funding para o dashboard
                funding_usdt = 0.0
                funding_btc = 0.0
                try:
                    raw_funding = exchange.fetch_balance({'type': 'funding'})
                    funding_usdt = float(raw_funding.get('total', {}).get('USDT', 0))
                    funding_btc = float(raw_funding.get('total', {}).get('BTC', 0))
                except:
                    try:
                        resp_fund = exchange.privateGetV5AssetTransferQueryAccountCoinsBalance({
                            'accountType': 'FUNDING',
                            'coin': 'USDT,BTC'
                        })
                        for c_data in resp_fund.get('result', {}).get('balance', []):
                            c_name = c_data.get('coin')
                            c_bal = float(c_data.get('walletBalance') or 0)
                            if c_name == 'USDT':
                                funding_usdt = c_bal
                            elif c_name == 'BTC':
                                funding_btc = c_bal
                    except:
                        pass
                
                bot_state["funding_usdt"] = funding_usdt
                bot_state["funding_btc"] = funding_btc
                
                # 3. Busca posições abertas reais para contar e somar PnL
                open_pos_count = 0
                total_unrealized_pnl = 0.0
                try:
                    pos_resp = exchange.fetch_positions()
                    for pos in pos_resp:
                        contracts = float(pos.get('contracts') or 0)
                        if contracts > 0:
                            open_pos_count += 1
                            total_unrealized_pnl += float(pos.get('unrealizedPnl') or 0)
                except Exception as pe:
                    pass
                
                bot_state["open_positions_count"] = open_pos_count
                bot_state["unrealized_pnl"] = total_unrealized_pnl
                
            except Exception as e:
                print(f"Erro ao atualizar saldos em background: {e}")
                
    return jsonify(bot_state)

@app.route('/api/balance')
def refresh_balance():
    """Rota para ler o saldo atual da Bybit (ou Conta de Teste) a qualquer momento."""
    global exchange
    is_paper = (bot_state.get("account_mode", "LIVE").upper() == "PAPER")
    if not exchange or getattr(exchange, 'is_paper', False) != is_paper:
        exchange = get_exchange(mode=bot_state.get("account_mode", "LIVE"))
    try:
        resp = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
        account_data = resp.get('result', {}).get('list', [{}])[0]
        
        total_equity = float(account_data.get('totalEquity', 0))
        bot_state["usdt_balance"] = total_equity
        
        coins = account_data.get('coin', [])
        result = {'USDT': total_equity} # Envia a equidade como USDT para a interface
        
        for c in coins:
            val = float(c.get('walletBalance') or 0)
            if val > 0:
                result[c['coin']] = val
                if c['coin'] == 'BTC':
                    bot_state["coin_balance"] = val
                    bot_state["coin_name"] = "BTC"
                    
        return jsonify({"balances": result, "status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/positions')
def get_positions():
    """Busca todas as posições abertas na Bybit (ou no Simulador Paper)."""
    global exchange
    is_paper = (bot_state.get("account_mode", "LIVE").upper() == "PAPER")
    if not is_paper and not has_valid_credentials():
        return jsonify({"positions": [], "status": "unconfigured"})
    if not exchange or getattr(exchange, 'is_paper', False) != is_paper:
        exchange = get_exchange(mode=bot_state.get("account_mode", "LIVE"))
    if not exchange:
        return jsonify({"positions": [], "status": "unconfigured"})
    try:
        # Busca posições linear (USDT Perpetuals)
        positions = exchange.fetch_positions(params={'category': 'linear', 'settleCoin': 'USDT'})
        open_positions = []
        for p in positions:
            if float(p.get('contracts', 0) or 0) > 0:
                info = p.get('info', {})
                liq_price = info.get('liqPrice') or p.get('liquidationPrice') or 0
                initial_margin = info.get('positionIM') or p.get('initialMargin') or 0
                unrealized_pnl = float(p.get('unrealizedPnl') or 0)
                mark_price = info.get('markPrice') or 0
                position_value = info.get('positionValue') or 0
                
                try:
                    margin_float = float(initial_margin)
                    roi = (unrealized_pnl / margin_float * 100) if margin_float > 0 else 0
                except:
                    roi = 0

                open_positions.append({
                    "symbol": p['symbol'],
                    "side": p['side'],
                    "contracts": p['contracts'],
                    "entryPrice": p['entryPrice'],
                    "unrealizedPnl": unrealized_pnl,
                    "leverage": p['leverage'],
                    "liquidationPrice": liq_price,
                    "percentage": roi,
                    "initialMargin": initial_margin,
                    "markPrice": mark_price,
                    "positionValue": position_value
                })
        return jsonify({"positions": open_positions, "status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/close_all', methods=['POST'])
def close_all():
    """Fecha todas as posições abertas e cancela ordens pendentes imediatamente."""
    global exchange
    is_paper = (bot_state.get("account_mode", "LIVE").upper() == "PAPER")
    if not exchange or getattr(exchange, 'is_paper', False) != is_paper:
        exchange = get_exchange(mode=bot_state.get("account_mode", "LIVE"))
    try:
        # 1. Cancela todas as ordens abertas
        try:
            exchange.cancel_all_orders(symbol=None, params={'category': 'linear', 'settleCoin': 'USDT'})
            add_log("MANUAL: Todas as ordens limite pendentes foram canceladas.")
        except Exception as ce:
            add_log(f"Aviso ao cancelar ordens: {ce}")
            
        # 2. Fecha todas as posições
        positions = exchange.fetch_positions(params={'category': 'linear', 'settleCoin': 'USDT'})
        closed = 0
        for p in positions:
            contracts = float(p.get('contracts', 0) or 0)
            if contracts > 0:
                close_side = 'sell' if p['side'].lower() == 'long' else 'buy'
                exchange.create_order(
                    symbol=p['symbol'],
                    type='market',
                    side=close_side,
                    amount=contracts,
                    params={'reduceOnly': True}
                )
                add_log(f"MANUAL: Posição {p['symbol']} fechada via Dashboard.")
                closed += 1
        return jsonify({"message": f"Ordens canceladas e {closed} posições fechadas com sucesso.", "status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/close_symbol', methods=['POST'])
def close_symbol():
    """Fecha uma posição específica a mercado."""
    global exchange
    is_paper = (bot_state.get("account_mode", "LIVE").upper() == "PAPER")
    if not exchange or getattr(exchange, 'is_paper', False) != is_paper:
        exchange = get_exchange(mode=bot_state.get("account_mode", "LIVE"))
    try:
        data = request.get_json() or {}
        symbol = data.get('symbol')
        if not symbol:
            return jsonify({"error": "Símbolo não fornecido"}), 400
            
        positions = exchange.fetch_positions(params={'category': 'linear', 'settleCoin': 'USDT'})
        for p in positions:
            if p['symbol'] == symbol:
                contracts = float(p.get('contracts', 0) or 0)
                if contracts > 0:
                    close_side = 'sell' if p['side'].lower() == 'long' else 'buy'
                    exchange.create_order(
                        symbol=p['symbol'],
                        type='market',
                        side=close_side,
                        amount=contracts,
                        params={'reduceOnly': True}
                    )
                    add_log(f"MANUAL: Posição {p['symbol']} fechada via Dashboard.")
                    return jsonify({"message": f"Posição de {symbol} fechada com sucesso.", "status": "ok"})
                    
        return jsonify({"message": f"Nenhuma posição ativa encontrada para {symbol}.", "status": "error"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/earn/balances')
def get_earn_balances():
    global exchange
    if not exchange:
        exchange = get_exchange()
    try:
        import json
        
        # 1. Busca saldo da conta Unificada (UTA)
        resp_unified = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
        account_unified = resp_unified.get('result', {}).get('list', [{}])[0]
        unified_total = float(account_unified.get('totalEquity', 0))
        
        unified_details = {'USDT': unified_total}
        for coin_info in account_unified.get('coin', []):
            coin_name = coin_info.get('coin')
            coin_bal = float(coin_info.get('walletBalance') or 0)
            if coin_bal > 0:
                unified_details[coin_name] = coin_bal
                
        # 2. Busca saldo da conta de Financiamento (Funding)
        funding_balance = {}
        try:
            raw_funding = exchange.fetch_balance({'type': 'funding'})
            for coin, balance_info in raw_funding.get('total', {}).items():
                if balance_info > 0:
                    funding_balance[coin] = balance_info
        except Exception as fe:
            print(f"Erro ao obter saldo funding via fetch_balance: {fe}")
            try:
                resp_fund = exchange.privateGetV5AssetTransferQueryAccountCoinsBalance({
                    'accountType': 'FUNDING',
                    'coin': 'USDT,BTC,ETH,SOL'
                })
                for c_data in resp_fund.get('result', {}).get('balance', []):
                    c_name = c_data.get('coin')
                    c_bal = float(c_data.get('walletBalance') or 0)
                    if c_bal > 0:
                        funding_balance[c_name] = c_bal
            except Exception as fe2:
                print(f"Erro ao obter saldo funding via implicit API: {fe2}")
                funding_balance = {'USDT': 0.0, 'BTC': 0.0, 'ETH': 0.0, 'SOL': 0.0}

        for c in ['USDT', 'BTC', 'ETH', 'SOL']:
            if c not in unified_details:
                unified_details[c] = 0.0
            if c not in funding_balance:
                funding_balance[c] = 0.0

        return jsonify({
            "unified": unified_details,
            "funding": funding_balance,
            "status": "ok"
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/earn/transfer', methods=['POST'])
def execute_earn_transfer():
    global exchange
    if not exchange:
        exchange = get_exchange()
    try:
        data = request.json or {}
        coin = data.get('coin', 'USDT').upper()
        amount = float(data.get('amount', 0))
        direction = data.get('direction')
        
        if amount <= 0:
            return jsonify({"error": "Quantidade inválida"}), 400
            
        if direction == 'UNIFIED_TO_FUNDING':
            from_acc = 'unified'
            to_acc = 'funding'
            dir_text = "UTA ➡️ Financiamento"
        elif direction == 'FUNDING_TO_UNIFIED':
            from_acc = 'funding'
            to_acc = 'unified'
            dir_text = "Financiamento ➡️ UTA"
        else:
            return jsonify({"error": "Direção de transferência inválida"}), 400
            
        add_log(f"Iniciando transferência de {amount} {coin} ({dir_text})...")
        
        transfer_res = bybit_transfer_direct(coin, amount, from_acc, to_acc)
        transfer_id = transfer_res.get('result', {}).get('transferId') or transfer_res.get('transferId') or transfer_res.get('id') or 'N/A'
        add_log(f"Sucesso! Transferidos {amount} {coin} ({dir_text}). ID: {transfer_id}")
        
        return jsonify({"message": f"Transferência de {amount} {coin} concluída!", "status": "ok", "result": transfer_res})
    except Exception as e:
        err_msg = str(e)
        add_log(f"[ERRO] Falha na transferência: {err_msg}")
        return jsonify({"error": err_msg}), 500

@app.route('/api/earn/opportunities')
def get_earn_opportunities():
    opportunities = [
        {"id": "flexible_usdt", "name": "Flexible Savings (Poupança Flexível)", "coin": "USDT", "apy": 11.5, "type": "Flexível", "min_invest": 0.1},
        {"id": "flexible_usdc", "name": "Flexible Savings (Poupança Flexível)", "coin": "USDC", "apy": 8.5, "type": "Flexível", "min_invest": 0.1},
        {"id": "flexible_btc", "name": "Flexible Savings (Poupança Flexível)", "coin": "BTC", "apy": 1.5, "type": "Flexível", "min_invest": 0.0001},
        {"id": "flexible_eth", "name": "Flexible Savings (Poupança Flexível)", "coin": "ETH", "apy": 2.2, "type": "Flexível", "min_invest": 0.001},
        {"id": "flexible_sol", "name": "Flexible Savings (Poupança Flexível)", "coin": "SOL", "apy": 4.5, "type": "Flexível", "min_invest": 0.01},
        {"id": "dual_btc_1d", "name": "Dual Asset BTC/USDT (1 Dia)", "coin": "BTC", "apy": 120.0, "type": "Dual Asset", "min_invest": 0.005},
        {"id": "dual_eth_1d", "name": "Dual Asset ETH/USDT (1 Dia)", "coin": "ETH", "apy": 135.0, "type": "Dual Asset", "min_invest": 0.05},
    ]
    return jsonify({"opportunities": opportunities, "status": "ok"})

@app.route('/api/earn/investments')
def get_earn_investments():
    try:
        import json
        file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config', 'earn_investments.json')
        if not os.path.exists(file_path):
            return jsonify({"investments": [], "status": "ok"})
        with open(file_path, 'r', encoding='utf-8') as f:
            investments = json.load(f)
        return jsonify({"investments": investments, "status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/earn/invest', methods=['POST'])
def invest_earn():
    global exchange
    if not exchange:
        exchange = get_exchange()
    try:
        import json
        import uuid
        data = request.json or {}
        product_id = data.get('product_id')
        product_name = data.get('product_name')
        coin = data.get('coin', 'USDT').upper()
        amount = float(data.get('amount', 0))
        apy = float(data.get('apy', 0))
        
        if amount <= 0:
            return jsonify({"error": "Quantidade inválida"}), 400
            
        add_log(f"Iniciando alocação em Earn: {amount} {coin} no {product_name}...")
        
        try:
            transfer_res = bybit_transfer_direct(coin, amount, 'unified', 'funding')
            add_log(f"Transferido {amount} {coin} para carteira de Financiamento (Earn).")
        except Exception as te:
            add_log(f"[ERRO] Falha ao transferir fundos para Earn: {te}")
            return jsonify({"error": f"Erro de transferência Bybit: {te}"}), 500
            
        file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config', 'earn_investments.json')
        investments = []
        if os.path.exists(file_path):
            with open(file_path, 'r', encoding='utf-8') as f:
                investments = json.load(f)
                
        new_inv = {
            "id": str(uuid.uuid4()),
            "product_id": product_id,
            "product_name": product_name,
            "coin": coin,
            "amount": amount,
            "apy": apy,
            "timestamp": int(time.time()),
            "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        investments.append(new_inv)
        
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(investments, f, indent=2, ensure_ascii=False)
            
        add_log(f"[SUCESSO] Investido {amount} {coin} em {product_name}!")
        
        return jsonify({"message": f"Investimento de {amount} {coin} realizado!", "status": "ok", "investment": new_inv})
    except Exception as e:
        err_msg = str(e)
        add_log(f"[ERRO FATAL] Falha ao investir: {err_msg}")
        return jsonify({"error": err_msg}), 500

@app.route('/api/earn/redeem', methods=['POST'])
def redeem_earn():
    global exchange
    if not exchange:
        exchange = get_exchange()
    try:
        import json
        data = request.json or {}
        investment_id = data.get('id')
        
        file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config', 'earn_investments.json')
        if not os.path.exists(file_path):
            return jsonify({"error": "Investimento não encontrado"}), 404
            
        with open(file_path, 'r', encoding='utf-8') as f:
            investments = json.load(f)
            
        target_inv = None
        for inv in investments:
            if inv['id'] == investment_id:
                target_inv = inv
                break
                
        if not target_inv:
            return jsonify({"error": "Investimento não localizado"}), 404
            
        coin = target_inv['coin']
        amount = target_inv['amount']
        product_name = target_inv['product_name']
        
        add_log(f"Iniciando resgate de {amount} {coin} de {product_name}...")
        
        try:
            transfer_res = bybit_transfer_direct(coin, amount, 'funding', 'unified')
            add_log(f"Transferido {amount} {coin} de volta para a carteira de Trade (UTA).")
        except Exception as te:
            add_log(f"[ERRO] Falha ao transferir fundos de volta: {te}")
            return jsonify({"error": f"Erro de transferência Bybit: {te}"}), 500
            
        investments = [inv for inv in investments if inv['id'] != investment_id]
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(investments, f, indent=2, ensure_ascii=False)
            
        add_log(f"[SUCESSO] Resgatado {amount} {coin} com sucesso!")
        
        return jsonify({"message": f"Resgate de {amount} {coin} concluído com sucesso!", "status": "ok"})
    except Exception as e:
        err_msg = str(e)
        add_log(f"[ERRO FATAL] Falha ao resgatar: {err_msg}")
        return jsonify({"error": err_msg}), 500

@app.route('/api/earn/auto-invest', methods=['POST'])
def auto_invest_earn():
    global exchange
    if not exchange:
        exchange = get_exchange()
    try:
        import json
        import uuid
        import time
        
        # 1. Tenta consolidar BRL se houver no Funding (move para UTA para trading)
        funding_brl = 0.0
        try:
            raw_funding = exchange.fetch_balance({'type': 'funding'})
            funding_brl = float(raw_funding.get('total', {}).get('BRL', 0))
        except:
            try:
                resp_fund = exchange.privateGetV5AssetTransferQueryAccountCoinsBalance({
                    'accountType': 'FUNDING',
                    'coin': 'BRL'
                })
                for c_data in resp_fund.get('result', {}).get('balance', []):
                    if c_data.get('coin') == 'BRL':
                        funding_brl = float(c_data.get('walletBalance') or 0)
            except:
                pass
                
        if funding_brl >= 5.0:
            add_log(f"[AUTO-INVEST] Identificado {funding_brl:.2f} BRL em Financiamento. Transferindo para Trade (UTA) para converter...")
            try:
                bybit_transfer_direct('BRL', funding_brl, 'funding', 'unified')
                time.sleep(1.5)
            except Exception as e:
                add_log(f"[AUTO-INVEST AVISO] Não foi possível transferir BRL para UTA: {e}")
                
        # 2. Busca saldos iniciais na UTA
        resp_unified = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
        account_unified = resp_unified.get('result', {}).get('list', [{}])[0]
        
        unified_balances = {}
        for coin_info in account_unified.get('coin', []):
            coin_name = coin_info.get('coin')
            coin_bal = float(coin_info.get('walletBalance') or 0)
            if coin_bal > 0:
                unified_balances[coin_name] = coin_bal
                
        # 3. Se houver BRL >= 5.0 na UTA, converte automaticamente para USDT
        unified_brl = unified_balances.get('BRL', 0.0)
        if unified_brl >= 5.0:
            try:
                add_log(f"[AUTO-INVEST] Conversão automática ativa: Convertendo {unified_brl:.2f} BRL para USDT...")
                ticker = exchange.fetch_ticker('USDT/BRL')
                price = float(ticker['last'])
                amount_usdt = (unified_brl / price) * 0.985 # 1.5% margem de segurança para variação do book e taxas
                amount_precision = float(exchange.amount_to_precision('USDT/BRL', amount_usdt))
                
                if amount_precision > 0:
                    add_log(f"[AUTO-INVEST] Enviando ordem de mercado de compra: {amount_precision:.2f} USDT/BRL (Preço: {price:.4f})...")
                    order = exchange.create_order('USDT/BRL', 'market', 'buy', amount_precision)
                    add_log(f"[AUTO-INVEST] Conversão concluída! Comprados {amount_precision:.2f} USDT.")
                    time.sleep(2.0) # Espera sincronizar saldos
                    
                    # Atualiza novamente os saldos da UTA pós-conversão
                    resp_unified = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
                    account_unified = resp_unified.get('result', {}).get('list', [{}])[0]
                    unified_balances = {}
                    for coin_info in account_unified.get('coin', []):
                        coin_name = coin_info.get('coin')
                        coin_bal = float(coin_info.get('walletBalance') or 0)
                        if coin_bal > 0:
                            unified_balances[coin_name] = coin_bal
            except Exception as e:
                add_log(f"[AUTO-INVEST ERRO] Falha ao converter BRL para USDT: {e}")

        # 4. Lista de oportunidades de Earn com limites
        opps = {
            "USDT": {"id": "flexible_usdt", "name": "Flexible Savings (Poupança Flexível)", "apy": 11.5, "min_invest": 0.1},
            "USDC": {"id": "flexible_usdc", "name": "Flexible Savings (Poupança Flexível)", "apy": 8.5, "min_invest": 0.1},
            "BTC": {"id": "flexible_btc", "name": "Flexible Savings (Poupança Flexível)", "apy": 1.5, "min_invest": 0.0001},
            "ETH": {"id": "flexible_eth", "name": "Flexible Savings (Poupança Flexível)", "apy": 2.2, "min_invest": 0.001},
            "SOL": {"id": "flexible_sol", "name": "Flexible Savings (Poupança Flexível)", "apy": 4.5, "min_invest": 0.01}
        }
        
        invested_list = []
        errors_list = []
        
        add_log("[AUTO-INVEST] Analisando saldos elegíveis para investimento automático...")
        
        file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config', 'earn_investments.json')
        investments = []
        if os.path.exists(file_path):
            with open(file_path, 'r', encoding='utf-8') as f:
                investments = json.load(f)
                
        # 5. Varre os saldos disponíveis e investe
        for coin, balance in unified_balances.items():
            if coin in opps:
                opp = opps[coin]
                if balance >= opp["min_invest"]:
                    add_log(f"[AUTO-INVEST] Identificado saldo de {balance:.8f} {coin} na UTA. Alocando automático...")
                    try:
                        transfer_res = bybit_transfer_direct(coin, balance, 'unified', 'funding')
                        add_log(f"[AUTO-INVEST] Sucesso! Transferidos {balance:.8f} {coin} para carteira de Financiamento.")
                        
                        new_inv = {
                            "id": str(uuid.uuid4()),
                            "product_id": opp["id"],
                            "product_name": opp["name"],
                            "coin": coin,
                            "amount": balance,
                            "apy": opp["apy"],
                            "timestamp": int(time.time()),
                            "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        }
                        investments.append(new_inv)
                        invested_list.append(f"{balance:.6f} {coin}")
                    except Exception as te:
                        err_msg = f"Falha na transferência de {coin}: {te}"
                        add_log(f"[AUTO-INVEST ERRO] {err_msg}")
                        errors_list.append(err_msg)
                else:
                    add_log(f"[AUTO-INVEST] Saldo de {balance:.8f} {coin} é inferior ao mínimo necessário ({opp['min_invest']} {coin}). Ignorado.")
                    
        if invested_list:
            with open(file_path, 'w', encoding='utf-8') as f:
                json.dump(investments, f, indent=2, ensure_ascii=False)
            msg = f"Investimento automático concluído para: {', '.join(invested_list)}."
        else:
            msg = "Nenhum saldo elegível de cripto/fiat encontrado para investimento automático."
            
        return jsonify({
            "status": "ok",
            "message": msg,
            "invested": invested_list,
            "errors": errors_list
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/pix/consolidate', methods=['POST'])
def consolidate_to_pix():
    global exchange
    if not exchange:
        exchange = get_exchange()
    try:
        import time
        import json
        
        add_log("🚀 [CONSOLIDAÇÃO PIX] Iniciando processo para liberar todo o saldo para PIX em BRL...")
        
        # 1. Parar o Robô e atualizar estado
        if bot_state.get("is_running"):
            bot_state["is_running"] = False
            add_log("PIX: Robô de trade desligado.")
            
        # 2. Cancelar ordens pendentes
        try:
            exchange.cancel_all_orders(symbol=None, params={'category': 'linear', 'settleCoin': 'USDT'})
            exchange.cancel_all_orders(symbol=None, params={'category': 'spot'})
            add_log("PIX: Todas as ordens pendentes (Futuros e Spot) foram canceladas.")
        except Exception as ce:
            add_log(f"PIX AVISO: Algumas ordens podem não ter sido canceladas: {ce}")
            
        # 3. Fechar posições abertas
        try:
            positions = exchange.fetch_positions(params={'category': 'linear', 'settleCoin': 'USDT'})
            closed_positions_count = 0
            for p in positions:
                contracts = float(p.get('contracts', 0) or 0)
                if contracts > 0:
                    close_side = 'sell' if p['side'].lower() == 'long' else 'buy'
                    exchange.create_order(
                        symbol=p['symbol'],
                        type='market',
                        side=close_side,
                        amount=contracts,
                        params={'reduceOnly': True}
                    )
                    add_log(f"PIX: Posição de {p['symbol']} fechada a mercado.")
                    closed_positions_count += 1
            if closed_positions_count > 0:
                add_log(f"PIX: Fechadas {closed_positions_count} posições abertas.")
            else:
                add_log("PIX: Nenhuma posição aberta para fechar.")
        except Exception as pe:
            add_log(f"PIX ERRO: Falha ao verificar/fechar posições: {pe}")
            
        # 4. Resgatar Poupança Flexível (Earn)
        earn_file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config', 'earn_investments.json')
        if os.path.exists(earn_file_path):
            try:
                with open(earn_file_path, 'r', encoding='utf-8') as f:
                    investments = json.load(f)
                
                if investments:
                    add_log(f"PIX: Identificados {len(investments)} investimentos ativos em Poupança. Iniciando resgates...")
                    for inv in investments:
                        coin = inv['coin']
                        amount = inv['amount']
                        try:
                            bybit_transfer_direct(coin, amount, 'funding', 'unified')
                            add_log(f"PIX: Resgatado {amount} {coin} do Bybit Earn para UTA.")
                        except Exception as te:
                            add_log(f"PIX AVISO: Não foi possível resgatar {coin} do Earn (pode já estar na carteira): {te}")
                    
                    with open(earn_file_path, 'w', encoding='utf-8') as f:
                        json.dump([], f, indent=2, ensure_ascii=False)
                    add_log("PIX: Registro de investimentos Earn zerado.")
                else:
                    add_log("PIX: Nenhum investimento ativo em Earn para resgatar.")
            except Exception as ee:
                add_log(f"PIX ERRO: Falha ao resgatar investimentos Earn: {ee}")
                
        # 5. Consolidar moedas residuais da conta Funding (Financiamento) para UTA (Negociação)
        try:
            funding_balances = {}
            try:
                raw_funding = exchange.fetch_balance({'type': 'funding'})
                for coin, balance_info in raw_funding.get('total', {}).items():
                    if balance_info > 0:
                        funding_balances[coin] = balance_info
            except:
                try:
                    resp_fund = exchange.privateGetV5AssetTransferQueryAccountCoinsBalance({
                        'accountType': 'FUNDING'
                    })
                    for c_data in resp_fund.get('result', {}).get('balance', []):
                        c_name = c_data.get('coin')
                        c_bal = float(c_data.get('walletBalance') or 0)
                        if c_bal > 0:
                            funding_balances[c_name] = c_bal
                except:
                    pass
            
            for coin, amount in funding_balances.items():
                if amount > 0:
                    add_log(f"PIX: Movendo {amount} {coin} de Financiamento para UTA...")
                    try:
                        bybit_transfer_direct(coin, amount, 'funding', 'unified')
                    except Exception as te:
                        add_log(f"PIX AVISO: Falha ao mover {coin} de Financiamento: {te}")
        except Exception as fe:
            add_log(f"PIX AVISO: Erro ao varrer saldos de Financiamento: {fe}")
            
        time.sleep(2.0)  # Aguarda sincronização das transferências
        
        # 6. Converter todas as criptomoedas em UTA para USDT (Spot)
        try:
            resp_unified = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
            account_unified = resp_unified.get('result', {}).get('list', [{}])[0]
            
            unified_coins = []
            for coin_info in account_unified.get('coin', []):
                coin_name = coin_info.get('coin')
                coin_bal = float(coin_info.get('walletBalance') or 0)
                # Pula USDT e BRL, pois convertemos tudo para USDT primeiro, depois USDT para BRL
                if coin_bal > 0 and coin_name not in ['USDT', 'BRL']:
                    unified_coins.append((coin_name, coin_bal))
            
            if unified_coins:
                exchange.load_markets()
                for coin_name, coin_bal in unified_coins:
                    symbol = f"{coin_name}/USDT"
                    try:
                        if symbol in exchange.markets:
                            market = exchange.market(symbol)
                            min_amount = market['limits']['amount']['min']
                            
                            if coin_bal < min_amount:
                                add_log(f"PIX AVISO: Saldo de {coin_name} ({coin_bal:.6f}) é inferior ao mínimo para venda ({min_amount:.6f}).")
                                continue
                                
                            amount_precision = float(exchange.amount_to_precision(symbol, coin_bal))
                            if amount_precision >= min_amount:
                                add_log(f"PIX: Vendendo {amount_precision} {coin_name} por USDT no mercado Spot...")
                                exchange.create_order(symbol, 'market', 'sell', amount_precision)
                                add_log(f"PIX SUCESSO: Venda de {coin_name} concluída.")
                            else:
                                add_log(f"PIX AVISO: Saldo formatado de {coin_name} ({amount_precision:.6f}) ficou abaixo do mínimo.")
                        else:
                            add_log(f"PIX AVISO: Par de negociação {symbol} não está disponível na Bybit Spot.")
                    except Exception as se:
                        add_log(f"PIX ERRO: Falha ao vender {coin_name} por USDT: {se}")
            else:
                add_log("PIX: Nenhuma outra criptomoeda para vender por USDT.")
        except Exception as ue:
            add_log(f"PIX ERRO: Falha ao consolidar criptoativos em USDT: {ue}")
            
        time.sleep(2.0)  # Aguarda processamento das ordens spot
        
        # 7. Vender todo o USDT para BRL (Spot)
        try:
            resp_unified = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
            account_unified = resp_unified.get('result', {}).get('list', [{}])[0]
            usdt_balance = 0.0
            for coin_info in account_unified.get('coin', []):
                if coin_info.get('coin') == 'USDT':
                    usdt_balance = float(coin_info.get('walletBalance') or 0)
                    break
            
            if usdt_balance > 0.1:
                symbol = 'USDT/BRL'
                exchange.load_markets()
                if symbol in exchange.markets:
                    market = exchange.market(symbol)
                    min_amount = market['limits']['amount']['min']
                    
                    amount_precision = float(exchange.amount_to_precision(symbol, usdt_balance))
                    if amount_precision >= min_amount:
                        add_log(f"PIX: Vendendo {amount_precision:.2f} USDT para BRL no Spot...")
                        exchange.create_order(symbol, 'market', 'sell', amount_precision)
                        add_log("PIX SUCESSO: Conversão de USDT para BRL realizada.")
                    else:
                        add_log(f"PIX AVISO: Saldo de USDT ({amount_precision:.2f}) é menor que o lote mínimo ({min_amount:.2f}).")
                else:
                    add_log("PIX ERRO: Mercado USDT/BRL não disponível para conversão.")
            else:
                add_log("PIX: Nenhum saldo significativo de USDT para converter.")
        except Exception as ube:
            add_log(f"PIX ERRO: Falha ao converter USDT para BRL: {ube}")
            
        time.sleep(2.0)  # Aguarda sincronização das contas
        
        # 8. Mover todo o BRL da UTA para a conta de Financiamento
        try:
            resp_unified = exchange.privateGetV5AccountWalletBalance({'accountType': 'UNIFIED'})
            account_unified = resp_unified.get('result', {}).get('list', [{}])[0]
            brl_balance = 0.0
            for coin_info in account_unified.get('coin', []):
                if coin_info.get('coin') == 'BRL':
                    brl_balance = float(coin_info.get('walletBalance') or 0)
                    break
            
            if brl_balance > 1.0:
                add_log(f"PIX: Enviando {brl_balance:.2f} BRL de UTA para a carteira de Financiamento...")
                bybit_transfer_direct('BRL', brl_balance, 'unified', 'funding')
                add_log(f"🎉 [SUCESSO] Consolidação concluída! R$ {brl_balance:.2f} BRL estão disponíveis na carteira de Financiamento prontos para transferência via PIX.")
            else:
                add_log("PIX: Saldo final de BRL em UTA é muito baixo para transferência (inferior a R$ 1.00).")
        except Exception as fte:
            add_log(f"PIX ERRO: Falha ao transferir BRL final para Financiamento: {fte}")
            
        return jsonify({"message": "Processo de consolidação concluído.", "status": "ok"})
    except Exception as e:
        err_msg = str(e)
        add_log(f"❌ [ERRO CRÍTICO PIX] Falha geral na consolidação: {err_msg}")
        return jsonify({"error": err_msg}), 500

@app.route('/api/history')
def get_history():
    global exchange
    is_paper = (bot_state.get("account_mode", "LIVE").upper() == "PAPER")
    if not exchange or getattr(exchange, 'is_paper', False) != is_paper:
        try:
            exchange = get_exchange(mode=bot_state.get("account_mode", "LIVE"))
        except Exception as e:
            return jsonify({"error": f"Erro de conexão: {e}", "history": []})
            
    try:
        # Pega as últimas 50 posições fechadas da Bybit
        resp = exchange.privateGetV5PositionClosedPnl({
            'category': 'linear',
            'limit': 50
        })
        closed_list = resp.get('result', {}).get('list', [])
        
        all_trades = []
        for item in closed_list:
            timestamp_ms = int(item.get('createdTime') or 0)
            data_hora = datetime.fromtimestamp(timestamp_ms / 1000.0).strftime('%Y-%m-%d %H:%M:%S') if timestamp_ms else '-'
            
            moeda = item.get('symbol', '-')
            qty = item.get('qty', '-')
            
            # Se a ordem de fechamento foi 'Sell', a posição original era 'LONG'
            side = item.get('side', '').upper()
            if side == 'SELL':
                direcao = 'Close Long'
            elif side == 'BUY':
                direcao = 'Close Short'
            else:
                direcao = side
                
            entry_price = item.get('avgEntryPrice', '-')
            exit_price = item.get('avgExitPrice', '-')
            
            pnl_val = item.get('closedPnl')
            pnl = float(pnl_val) if pnl_val else 0.0
            status = 'WIN' if pnl > 0 else 'LOSS'
            lucro = f"${pnl:+.4f}"
            
            all_trades.append({
                'data': data_hora,
                'moeda': moeda,
                'quantidade': qty,
                'direcao': direcao,
                'entry_price': entry_price,
                'exit_price': exit_price,
                'status': status,
                'lucro': lucro
            })
            
        return jsonify({"history": all_trades, "status": "ok"})
    except Exception as e:
        print(f"Erro ao buscar histórico da Bybit: {e}")
        return jsonify({"error": str(e), "history": []}), 500

@app.route('/api/start', methods=['POST'])
def start_bot():
    global exchange
    
    if bot_state["is_running"]:
        return jsonify({"message": "Bot já está rodando!"}), 400
        
    is_paper = (bot_state.get("account_mode", "LIVE").upper() == "PAPER")
    if not exchange or getattr(exchange, 'is_paper', False) != is_paper:
        exchange = get_exchange(mode=bot_state.get("account_mode", "LIVE"))
        if not check_connection(exchange):
            add_log("Falha ao conectar na Bybit. Verifique as credenciais.")
            return jsonify({"message": "Erro de conexão"}), 500
            
    bot_state["logs"] = [] # Limpa logs antigos
    
    data = request.get_json() or {}
    strategy = data.get('strategy', 'spot')
    symbol = data.get('symbol', 'BTC/USDT:USDT')
    
    estrategias_multi = [
        'claude_alpha', 'grok_flow', 'survival', 'reverse_martingale', 'sniper',
        'chameleon', 'fibonacci', 'daily_range', 'ema_rsi', 'vwap_deviation', 'candlestick_rsi'
    ]
    if symbol == 'MULTI' and strategy not in estrategias_multi:
        add_log(f"⚠️ A estratégia '{strategy}' não suporta MULTI. Usando BTC por padrão.")
        symbol = 'BTC/USDT:USDT'
    
    if strategy == 'claude_alpha':
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR CLAUDE QUANT ALPHA recebido para {symbol}...")
        thread = threading.Thread(target=run_claude_quant_alpha, args=(exchange, symbol))
    elif strategy == 'grok_flow':
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR GROK WHALE FLOW recebido para {symbol}...")
        thread = threading.Thread(target=run_grok_whale_flow, args=(exchange, symbol))
    elif strategy == 'candlestick_rsi':
        from strategies.candlestick_rsi_scalper import run_candlestick_rsi_strategy
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR CANDLESTICK + RSI SCALPER recebido para {symbol}...")
        thread = threading.Thread(target=run_candlestick_rsi_strategy, args=(exchange, symbol))
    elif strategy == 'sniper':
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR SNIPER recebido para {symbol}...")
        thread = threading.Thread(target=run_sniper_leverage, args=(exchange, symbol))
    elif strategy == 'reverse_martingale':
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR REVERSE MARTINGALE PRO recebido para {symbol}...")
        thread = threading.Thread(target=run_reverse_martingale_pro, args=(exchange, symbol))
    elif strategy == 'survival':
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR SURVIVAL SCALPER recebido para {symbol}...")
        thread = threading.Thread(target=run_survival_scalper, args=(exchange, symbol))
    elif strategy == 'longshort_lev':
        from strategies.hybrid_long_short_leverage import run_leveraged_long_short
        add_log(f"Comando de INICIAR LONG/SHORT ALAVANCADO recebido para {symbol}...")
        thread = threading.Thread(target=run_leveraged_long_short, args=(exchange, symbol))
    elif strategy == 'chameleon':
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR CAMALEÃO recebido para {symbol}...")
        thread = threading.Thread(target=run_chameleon_strategy, args=(exchange, symbol))
    elif strategy == 'fibonacci':
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR FIBONACCI recebido para {symbol}...")
        thread = threading.Thread(target=run_fibonacci_strategy, args=(exchange, symbol))
    elif strategy == 'daily_range':
        from strategies.daily_range_scalper import run_daily_range_strategy
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR MÍNIMA/MÁXIMA DIÁRIA recebido para {symbol}...")
        thread = threading.Thread(target=run_daily_range_strategy, args=(exchange, symbol))
    elif strategy == 'ema_rsi':
        from strategies.ema_rsi_scalper import run_ema_rsi_strategy
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR EMA CROSS + RSI SCALPER recebido para {symbol}...")
        thread = threading.Thread(target=run_ema_rsi_strategy, args=(exchange, symbol))
    elif strategy == 'vwap_deviation':
        from strategies.vwap_deviation_scalper import run_vwap_deviation_strategy
        if symbol != 'MULTI' and ':' not in symbol:
            symbol = symbol.split('/')[0] + '/USDT:USDT'
        add_log(f"Comando de INICIAR VWAP DEVIATION SCALPER recebido para {symbol}...")
        thread = threading.Thread(target=run_vwap_deviation_strategy, args=(exchange, symbol))
    else:
        add_log(f"Comando de INICIAR SPOT recebido para {symbol}...")
        thread = threading.Thread(target=run_live_predictor, args=(exchange, symbol))
        
    thread.daemon = True
    thread.start()
    
    return jsonify({"message": "Bot iniciado com sucesso"})

@app.route('/api/stop', methods=['POST'])
def stop_bot():
    if not bot_state["is_running"]:
        return jsonify({"message": "Bot já está parado."}), 400
        
    add_log("Comando de PARAR recebido. Cancelando ordens e desligando...")
    bot_state["is_running"] = False
    
    # Cancela ordens ativas para liberar margem
    global exchange
    if not exchange:
        exchange = get_exchange()
    try:
        exchange.cancel_all_orders(symbol=None, params={'category': 'linear', 'settleCoin': 'USDT'})
        add_log("Todas as ordens limite pendentes foram canceladas automaticamente ao parar o bot.")
    except Exception as e:
        add_log(f"Aviso ao cancelar ordens pendentes: {e}")
        
    return jsonify({"message": "Bot está sendo desligado e ordens pendentes foram canceladas."})

if __name__ == '__main__':
    print("Iniciando Servidor Web do Bot...")
    print("Conectando na Bybit e carregando saldo...")
    init_exchange()
    print("Acesse http://127.0.0.1:5000 no seu navegador!")
    app.run(host='127.0.0.1', port=5000, debug=False)
