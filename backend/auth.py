# Objetivo: Autenticação híbrida: Bearer JWT (AD/LDAP) ou X-Service-Token para automações.
# Author: Lucio A C Santos — GitHub: https://github.com/lucioacsantos

from fastapi import Security, HTTPException, Depends, status, Request, Header
from fastapi.security.api_key import APIKeyHeader
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from database import get_db
from typing import cast, Optional, Union
from urllib import error, request
from ldap_backend import get_current_user
import json
import models, datetime
import os
import time
from pathlib import Path
from dotenv import load_dotenv

import crypto_guard

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/ad/login", auto_error=False)

load_dotenv()

# Define o nome do Header que a automação deve enviar
API_KEY_NAME = "X-Service-Token"
api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=False)

# Cache da verificação bcrypt dos tokens de serviço (token -> (account_id, expira_em))
# TTL curto: alterações/revogações de service account passam a valer em segundos.
SERVICE_TOKEN_CACHE_TTL = 60
_service_token_cache: dict[str, tuple[int, float]] = {}


def is_manual_user(account: "models.ServiceAccount") -> bool:
    """True se o ator autenticado é um usuário AD (alteração manual via front),
    False se for service account de automação. AD users guardam JSON em token_hash."""
    try:
        data = json.loads(account.token_hash)
        return isinstance(data, dict) and data.get("ad_user") is True
    except Exception:
        return False

# Trava secundária: autenticação só funciona com o crypto_lock desbloqueado
def _require_unlocked() -> None:
    if not crypto_guard.is_unlocked():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sistema bloqueado: crypto_lock não verificado.",
        )

def get_current_actor(
    db: Session = Depends(get_db),
    bearer_token: Optional[str] = Depends(oauth2_scheme),
    x_service_token: Optional[str] = Header(None, alias="x-service-token")
) -> models.ServiceAccount:
    _require_unlocked()
    # 1. Se veio Bearer Token (Frontend / Usuário AD)
    if bearer_token:
        try:
            return get_current_user(bearer_token, db)
        except Exception:
            pass # Falha na validação do JWT continua para checar service token ou dispara 401

    # 2. Se veio Service Token (Automações de Backend / Scripts legados)
    if x_service_token:
        service = get_service_account(x_service_token, db)
        if service:
            return service

    if not bearer_token and not x_service_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Autenticação necessária via Bearer Token (AD) ou X-Service-Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Token inválido ou expirado",
        headers={"WWW-Authenticate": "Bearer"},
    )

def get_service_account(
    api_key: str = Depends(api_key_header),
    db: Session = Depends(get_db)
):
    _require_unlocked()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token de serviço ausente."
        )

    # Cache de verificação na memória do processo: bcrypt é lento (~50-100ms por
    # hash) e automações paginam centenas de requests — sem cache, cada request
    # re-verifica o token contra TODAS as service accounts (ver auth.py:90).
    now = time.monotonic()
    cached = _service_token_cache.get(api_key)
    if cached and cached[1] > now:
        account_id, _ = cached
        account = db.query(models.ServiceAccount).filter(
            models.ServiceAccount.id == account_id,
            models.ServiceAccount.is_active == True
        ).first()
        if account:
            _validar_expiracao(account)
            return account
        else:
            _service_token_cache.pop(api_key, None)

    # Busca todas as contas ativas para verificar o hash
    accounts = db.query(models.ServiceAccount).filter(
        models.ServiceAccount.is_active == True
    ).all()

    # Verifica o hash do token
    account = None
    for acc in accounts:
        if acc.verify_token(api_key):
            account = acc
            break

    # Validações: Existência, Expiração e gravação do cache
    if not account:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido ou conta inativa."
        )

    _validar_expiracao(account)
    _service_token_cache[api_key] = (account.id, time.monotonic() + SERVICE_TOKEN_CACHE_TTL)

    return account

def _validar_expiracao(account: "models.ServiceAccount") -> None:
    """Valida expires_at da service account (timezone-aware ou naive)."""
    expires_at = cast(datetime.datetime, account.expires_at)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    if expires_at.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=None)

    if expires_at < now_utc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de serviço expirado."
        )

def ask_llm(question: str, model: str | None = None) -> str:
    llm_url = os.getenv("LLM_API_URL", os.getenv("OLLAMA_API_URL", "http://localhost:11434/api/generate"))
    llm_model = model or os.getenv("LLM_MODEL", os.getenv("OLLAMA_MODEL", "llama3"))
    payload = {
        "model": llm_model,
        "prompt": question,
        "stream": False
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = request.Request(
            llm_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST"
        )

        with request.urlopen(req, timeout=120) as response:
            response_data = json.loads(response.read().decode("utf-8"))
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8") or "Erro ao consultar a API do LLM."
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Servidor LLM rejeitou a chamada (HTTP {exc.code}): {detail}",
        ) from exc
    except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Falha ao consultar a API do LLM: {exc}"
        )

    answer = response_data.get("response")
    if answer is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Resposta inválida recebida da API do LLM."
        )

    return answer
