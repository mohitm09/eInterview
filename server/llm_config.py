import os
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from models import Organization


class LLMConfigurationError(RuntimeError):
    pass


@dataclass(frozen=True)
class LLMSettings:
    mode: str
    endpoint: str | None
    model: str | None
    api_key: str | None


def _fernet() -> Fernet:
    key = os.getenv("LLM_CREDENTIAL_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("LLM_CREDENTIAL_ENCRYPTION_KEY is required")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError(
            "LLM_CREDENTIAL_ENCRYPTION_KEY must be a valid Fernet key"
        ) from exc


def encrypt_api_key(api_key: str) -> str:
    return _fernet().encrypt(api_key.encode("utf-8")).decode("ascii")


def decrypt_api_key(encrypted_api_key: str) -> str:
    try:
        return _fernet().decrypt(encrypted_api_key.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as exc:
        raise RuntimeError(
            "The organization API key could not be decrypted; verify the encryption key"
        ) from exc


def settings_from_environment() -> LLMSettings:
    return LLMSettings(
        mode=os.getenv("LLM_MODE", "mock").lower(),
        endpoint=os.getenv("LITELLM_URL"),
        model=os.getenv("LLM_MODEL", "openai/gpt-4o-mini"),
        api_key=os.getenv("LLM_API_KEY"),
    )


def settings_for_organization(db: Session, org_id: int) -> LLMSettings:
    organization = db.get(Organization, org_id)
    if organization is None:
        raise LLMConfigurationError("Organization settings are unavailable")

    mode = os.getenv("LLM_MODE", "mock").lower()
    endpoint = os.getenv("LITELLM_URL")
    if mode == "mock":
        return LLMSettings(
            mode=mode,
            endpoint=endpoint,
            model=organization.llm_model,
            api_key=None,
        )
    if mode != "litellm":
        raise RuntimeError(f"Unsupported LLM_MODE: {mode}")
    if not endpoint:
        raise RuntimeError("LITELLM_URL is required when LLM_MODE is litellm")
    if not organization.llm_model or not organization.llm_api_key_encrypted:
        raise LLMConfigurationError(
            "Ask your admin to configure an LLM model and API key before using AI features"
        )

    return LLMSettings(
        mode=mode,
        endpoint=endpoint,
        model=organization.llm_model,
        api_key=decrypt_api_key(organization.llm_api_key_encrypted),
    )
