import os
import requests
from datetime import datetime, timedelta

PLUGGY_CLIENT_ID = os.environ["PLUGGY_CLIENT_ID"]
PLUGGY_CLIENT_SECRET = os.environ["PLUGGY_CLIENT_SECRET"]
PLUGGY_ITEM_IDS = [i.strip() for i in os.environ["PLUGGY_ITEM_IDS"].split(",") if i.strip()]
SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SUPABASE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]

SB_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "resolution=merge-duplicates",
}

def get_pluggy_api_key():
    resp = requests.post(
        "https://api.pluggy.ai/auth",
        json={"clientId": PLUGGY_CLIENT_ID, "clientSecret": PLUGGY_CLIENT_SECRET},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["apiKey"]

def get_rules():
    resp = requests.get(f"{SUPABASE_URL}/rest/v1/regras_categorizacao?select=termo_busca,categoria_id", headers=SB_HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()

def upsert_account(account):
    tipo_pluggy = account.get("type", "").upper()
    tipo = "cartao" if "CREDIT" in tipo_pluggy else "corrente"
    payload = {
        "nome": account.get("name") or "Conta Open Finance",
        "tipo": tipo,
        "saldo_atual": float(account.get("balance") or 0),
        "origem_api": "open_finance",
        "external_id": account["id"],
        "ativo": True,
    }
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/contas?on_conflict=external_id",
        headers={**SB_HEADERS, "Prefer": "resolution=merge-duplicates,return=representation"},
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()[0]["id"]

def match_category(description, rules):
    desc_lower = (description or "").lower()
    for r in rules:
        if r["termo_busca"].lower() in desc_lower:
            return r["categoria_id"]
    return None

def sync():
    api_key = get_pluggy_api_key()
    p_headers = {"X-API-KEY": api_key}
    rules = get_rules()
    date_from = (datetime.utcnow() - timedelta(days=30)).strftime("%Y-%m-%d")

    for item_id in PLUGGY_ITEM_IDS:
        acc_resp = requests.get(
            f"https://api.pluggy.ai/accounts?itemId={item_id}",
            headers=p_headers,
            timeout=30,
        )
        acc_resp.raise_for_status()
        accounts = acc_resp.json().get("results", [])

        for acc in accounts:
            conta_uuid = upsert_account(acc)

            tx_url = f"https://api.pluggy.ai/transactions?accountId={acc['id']}&from={date_from}&pageSize=100"
            tx_resp = requests.get(tx_url, headers=p_headers, timeout=30)

            if tx_resp.status_code == 410:
                print(f"Endpoint /transactions retornou 410 ({tx_resp.text}). Tentando /v2/transactions...")
                tx_url = f"https://api.pluggy.ai/v2/transactions?accountId={acc['id']}&from={date_from}&pageSize=100"
                tx_resp = requests.get(tx_url, headers=p_headers, timeout=30)

            if not tx_resp.ok:
                print(f"ERRO Pluggy ({tx_resp.status_code}): {tx_resp.text}")
                tx_resp.raise_for_status()

            transactions = tx_resp.json().get("results", [])

            batch = []
            for tx in transactions:
                desc = tx.get("description") or "Transação"
                amount = float(tx.get("amount") or 0)
                # Na Pluggy, despesas costumam vir negativas (ou positivas em alguns cartões).
                # Se for DEBIT e vier positivo, inverte o sinal.
                if tx.get("type") == "DEBIT" and amount > 0:
                    amount = -amount

                cat_id = match_category(desc, rules)
                batch.append({
                    "data": (tx.get("date") or "")[:10],
                    "descricao": desc,
                    "valor": amount,
                    "conta_id": conta_uuid,
                    "categoria_id": cat_id,
                    "status": "realizado",
                    "revisar": cat_id is None,
                    "neutra": False,
                    "origem": "open_finance",
                    "external_id": tx["id"],
                })

            if batch:
                # ignore-duplicates garante que não sobrescreve o que você já categorizou manualmente
                r = requests.post(
                    f"{SUPABASE_URL}/rest/v1/transacoes?on_conflict=external_id",
                    headers={**SB_HEADERS, "Prefer": "resolution=ignore-duplicates"},
                    json=batch,
                    timeout=30,
                )
                r.raise_for_status()

            print(f"Sincronizado: {acc.get('name')} ({len(batch)} transações)")

if __name__ == "__main__":
    sync()
