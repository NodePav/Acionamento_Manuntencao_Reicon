from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets


PBKDF2_ITERATIONS = 310_000
PIN_PATTERN = re.compile(r"^[0-9]{6,12}$")
PERMISSIONS = {
    "view_queue": "Ver fila de OS",
    "view_history": "Ver histórico completo",
    "view_indicators": "Ver indicadores",
    "view_management": "Ver Gestão",
    "view_backups": "Ver backups",
    "open_os": "Abrir OS",
    "assume_os": "Assumir OS",
    "handoff_os": "Passar OS para outro turno",
    "close_os": "Dar baixa em OS",
    "schedule_preventives": "Programar preventivas",
    "register_people": "Cadastrar manutentores",
    "manage_profiles": "Alterar níveis e acessos",
    "delete_profiles": "Excluir perfis cadastrados",
}

ROLE_PERMISSIONS = {
    "gestor": list(PERMISSIONS),
    "supervisor": [
        "view_queue", "view_history", "view_indicators", "view_management", "view_backups",
        "open_os", "close_os", "register_people",
    ],
    "manutentor": ["view_queue", "assume_os", "handoff_os", "close_os"],
}


def validate_pin(pin: str) -> str:
    normalized = str(pin or "")
    if not PIN_PATTERN.fullmatch(normalized):
        raise ValueError("O PIN deve conter de 6 a 12 dígitos.")
    return normalized


def validate_worker_code(code: str) -> str:
    normalized = str(code or "")
    if not re.fullmatch(r"[0-9]{3,12}", normalized):
        raise ValueError("O código de liberação deve conter de 3 a 12 dígitos.")
    return normalized


def hash_pin(pin: str) -> dict:
    normalized = validate_worker_code(pin)
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", normalized.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return {
        "algorithm": "pbkdf2_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "digest": base64.b64encode(digest).decode("ascii"),
    }


def verify_pin(pin: str, stored_hash: dict) -> bool:
    try:
        normalized = validate_worker_code(pin)
        if stored_hash.get("algorithm") != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(stored_hash["salt"], validate=True)
        expected = base64.b64decode(stored_hash["digest"], validate=True)
        iterations = int(stored_hash["iterations"])
        if iterations < 100_000 or iterations > 2_000_000:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", normalized.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (KeyError, TypeError, ValueError):
        return False


def normalize_profile_name(name: str) -> str:
    return " ".join(str(name or "").strip().upper().split())


def normalize_role(role: str) -> str:
    normalized = str(role or "").strip().casefold()
    if normalized not in ROLE_PERMISSIONS:
        raise ValueError("Nível de acesso inválido.")
    return normalized


def permissions_for(role: str, custom_permissions: list[str] | None = None) -> list[str]:
    normalized_role = normalize_role(role)
    if custom_permissions is None:
        return ROLE_PERMISSIONS[normalized_role].copy()
    selected = list(dict.fromkeys(str(permission) for permission in custom_permissions))
    unknown = [permission for permission in selected if permission not in PERMISSIONS]
    if unknown:
        raise ValueError("A lista contém permissões desconhecidas.")
    if normalized_role == "manutentor":
        selected = [permission for permission in selected if permission != "open_os"]
    if {"register_people", "manage_profiles", "delete_profiles"}.intersection(selected):
        if "view_management" not in selected:
            selected.append("view_management")
    if {"assume_os", "handoff_os", "close_os"}.intersection(selected):
        if "view_queue" not in selected:
            selected.append("view_queue")
    return selected


def has_permission(profile: dict, permission: str) -> bool:
    if profile.get("principal") and profile.get("nivel") == "gestor":
        return True
    return permission in profile.get("permissoes", ROLE_PERMISSIONS.get(profile.get("nivel"), []))
