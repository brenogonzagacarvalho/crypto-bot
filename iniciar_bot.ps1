# iniciar_bot.ps1 — Launcher Principal (HKUDS AI-Trader + Quant Backtest + Legacy)
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "   AI-TRADER CRYPTO BOT (HKUDS/AI-Trader + Bybit)    " -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "1. [RECOMENDADO] Rodar Bot Diario Hibrido (Quant 1D/4H + Gemini) - 1 Ciclo Paper" -ForegroundColor Green
Write-Host "2. [CONTINUO]    Rodar Bot Diario Hibrido em Loop (a cada 4h - Paper)" -ForegroundColor Green
Write-Host "3. [CONTA REAL]  Rodar Bot Diario Hibrido (1 Ciclo Bybit Real - Cuidado!)" -ForegroundColor Yellow
Write-Host "4. Listar e Escolher Melhor Modelo Gemini da sua API Key"
Write-Host "5. Iniciar Servicos MCP do AI-Trader (Terminal 1)"
Write-Host "6. Executar Agente Historico AI-Trader (configs/bybit_crypto_config.json)"
Write-Host "7. Abrir Dashboard Web Quant Backtest (Streamlit)"
Write-Host "8. Iniciar Plataforma AI-Exchange (FastAPI)"
Write-Host "9. Iniciar Dashboard Legado Bybit (legacy/web_app.py)"
Write-Host ""

$choice = Read-Host "Escolha uma opcao (1-9)"

switch ($choice) {
    "1" { python "$PSScriptRoot\scripts\run_daily_gemini_trader.py" --mode paper --once }
    "2" { python "$PSScriptRoot\scripts\run_daily_gemini_trader.py" --mode paper --loop --hours 4 }
    "3" { python "$PSScriptRoot\scripts\run_daily_gemini_trader.py" --mode live --once }
    "4" { python "$PSScriptRoot\scripts\list_gemini_models.py" }
    "5" { python "$PSScriptRoot\agent_tools\start_mcp_services.py" }
    "6" { python "$PSScriptRoot\main.py" "$PSScriptRoot\configs\bybit_crypto_config.json" }
    "7" { python "$PSScriptRoot\quant_backtest\run_app.py" }
    "8" { python "$PSScriptRoot\ai_exchange\service\server\main.py" }
    "9" { python "$PSScriptRoot\legacy\web_app.py" }
    default { Write-Host "Opcao invalida." -ForegroundColor Yellow }
}
