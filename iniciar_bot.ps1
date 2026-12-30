# iniciar_bot.ps1 — Launcher Principal (HKUDS AI-Trader + Quant Backtest + Legacy)
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "   AI-TRADER CRYPTO BOT (HKUDS/AI-Trader + Bybit)    " -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "1. Iniciar Servicos MCP (Terminal 1 do AI-Trader)"
Write-Host "2. Executar Agente Cripto AI-Trader (Gemini Pro / Bybit)"
Write-Host "3. Listar e Escolher Melhor Modelo Gemini da sua API Key"
Write-Host "4. Abrir Dashboard Web Quant Backtest (Streamlit)"
Write-Host "5. Rodar Backtest Quantitativo Rapido (CLI)"
Write-Host "6. Iniciar Plataforma AI-Exchange (FastAPI)"
Write-Host "7. Iniciar Dashboard Legado Bybit (legacy/web_app.py)"
Write-Host ""

$choice = Read-Host "Escolha uma opcao (1-7)"

switch ($choice) {
    "1" { python "$PSScriptRoot\agent_tools\start_mcp_services.py" }
    "2" { python "$PSScriptRoot\main.py" "$PSScriptRoot\configs\bybit_crypto_config.json" }
    "3" { python "$PSScriptRoot\scripts\list_gemini_models.py" }
    "4" { python "$PSScriptRoot\quant_backtest\run_app.py" }
    "5" { python -m quant_backtest.cli --data-source sample }
    "6" { python "$PSScriptRoot\ai_exchange\service\server\main.py" }
    "7" { python "$PSScriptRoot\legacy\web_app.py" }
    default { Write-Host "Opcao invalida." -ForegroundColor Yellow }
}
