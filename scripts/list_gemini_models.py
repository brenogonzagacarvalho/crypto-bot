#!/usr/bin/env python3
"""
scripts/list_gemini_models.py

Lista ao vivo todos os modelos Google Gemini liberados na sua GEMINI_API_KEY
e permite selecionar um deles para ativar automaticamente em configs/bybit_crypto_config.json.
"""

import io
import json
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

os.environ.setdefault("PYTHONUTF8", "1")
if hasattr(sys.stdout, "encoding") and sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "configs" / "bybit_crypto_config.json"
GEMINI_OPENAI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai/"

load_dotenv(PROJECT_ROOT / ".env", override=True)


def fetch_available_gemini_models(api_key: str):
    url = "https://generativelanguage.googleapis.com/v1beta/models"
    resp = requests.get(url, headers={"x-goog-api-key": api_key}, params={"pageSize": 200}, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    models = []
    deprecated_prefixes = ("gemini-2.5-", "gemini-2.0-", "gemini-1.5-", "gemini-4-argon")
    for item in data.get("models", []):
        methods = item.get("supportedGenerationMethods", [])
        if "generateContent" not in methods:
            continue
        raw_name = item.get("name", "")
        model_id = raw_name.replace("models/", "")
        low = model_id.lower()
        if not low.startswith("gemini-"):
            continue
        if any(low.startswith(dep) for dep in deprecated_prefixes):
            continue
        if any(skip in low for skip in ("embedding", "imagen", "image", "tts", "aqa", "audio", "robotics", "computer-use", "transcribe", "live", "omni")):
            continue
        models.append({
            "id": model_id,
            "displayName": item.get("displayName", model_id),
            "inputTokenLimit": item.get("inputTokenLimit", 0),
        })
    # Ordena colocando Gemini 4 (Carbon > Neon > Helium > Hydrogen) e Gemini 3 no topo
    def sort_key(m):
        mid = m["id"].lower()
        gen = 4 if ("gemini-4" in mid or "helium" in mid) else (3 if "gemini-3" in mid else 1)
        if "carbon" in mid:
            tier = 5
        elif "neon" in mid:
            tier = 4
        elif "helium" in mid or "pro" in mid:
            tier = 3
        elif "hydrogen" in mid or ("flash" in mid and "lite" not in mid):
            tier = 2
        else:
            tier = 1
        return (-gen, -tier, mid)

    models.sort(key=sort_key)
    return models


def apply_model_to_config(model_id: str):
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    found = False
    for m in cfg.get("models", []):
        if m.get("basemodel") == model_id or m.get("name") == model_id:
            m["enabled"] = True
            m["openai_base_url"] = GEMINI_OPENAI_BASE
            found = True
        else:
            m["enabled"] = False

    if not found:
        cfg.setdefault("models", []).insert(0, {
            "name": model_id,
            "basemodel": model_id,
            "signature": f"{model_id}-bybit",
            "openai_base_url": GEMINI_OPENAI_BASE,
            "enabled": True,
        })

    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"\n✅ Modelo '{model_id}' ativado com sucesso em {CONFIG_PATH.relative_to(PROJECT_ROOT)}!")


def main():
    api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        print("❌ GEMINI_API_KEY não configurada no arquivo .env!")
        print("👉 1. Acesse https://aistudio.google.com/apikey")
        print("👉 2. Se você tem assinatura Google AI Pro, clique em 'Claim Google Cloud Credits' no AI Studio para resgatar seus $10/mês de crédito API.")
        print("👉 3. Cole sua chave em GEMINI_API_KEY=\"...\" no arquivo .env e rode este script novamente.")
        sys.exit(1)

    print("🔍 Consultando modelos Gemini disponíveis na sua chave API...")
    try:
        models = fetch_available_gemini_models(api_key)
    except Exception as e:
        print(f"❌ Erro ao consultar API do Gemini: {e}")
        sys.exit(1)

    if not models:
        print("⚠️ Nenhum modelo Gemini compatível retornado pela API.")
        sys.exit(1)

    print(f"\n📋 {len(models)} modelos disponíveis na sua conta (melhores no topo):\n")
    for idx, m in enumerate(models, 1):
        ctx = f"{m['inputTokenLimit'] // 1000}k ctx" if m["inputTokenLimit"] else ""
        print(f"  [{idx:2d}] {m['id']:<32} | {m['displayName']} ({ctx})")

    if "--list-only" in sys.argv:
        return

    choice = input("\nDigite o número do modelo que deseja ativar no bot (ou Enter para sair): ").strip()
    if not choice:
        return
    try:
        idx = int(choice)
        if 1 <= idx <= len(models):
            apply_model_to_config(models[idx - 1]["id"])
        else:
            print("⚠️ Número fora do intervalo.")
    except ValueError:
        print("⚠️ Entrada inválida.")


if __name__ == "__main__":
    main()
