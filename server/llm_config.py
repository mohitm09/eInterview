import os
from dataclasses import dataclass

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from models import Organization


SUPPORTED_GROQ_MODELS: tuple[dict[str, str], ...] = (
    {
        "id": "openai/gpt-oss-20b",
        "label": "OpenAI GPT-OSS 20B (openai/gpt-oss-20b)",
    },
    {
        "id": "openai/gpt-oss-120b",
        "label": "OpenAI GPT-OSS 120B (openai/gpt-oss-120b)",
    },
    {
        "id": "qwen/qwen3.8-27b",
        "label": "Qwen 3.8 27B (qwen/qwen3.8-27b)",
    },
    {
        "id": "meta-models/muse-spark-open",
        "label": "Meta Muse Spark Open (meta-models/muse-spark-open)",
    },
)


class LLMConfigurationError(RuntimeError):
    pass


class LLMCredentialValidationError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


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


def validate_llm_credentials(model: str, api_key: str) -> None:
    mode = os.getenv("LLM_MODE", "mock").lower()
    if mode == "mock":
        return
    if mode != "litellm":
        raise RuntimeError(f"Unsupported LLM_MODE: {mode}")

    endpoint = os.getenv("LITELLM_URL")
    if not endpoint:
        raise RuntimeError("LITELLM_URL is required when LLM_MODE is litellm")

    url = f"{endpoint.rstrip('/')}/models"
    try:
        response = httpx.get(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
    except httpx.HTTPError as exc:
        raise LLMCredentialValidationError(
            "Could not reach the LLM provider to verify the API key and model. "
            "Please try again.",
            status_code=502,
        ) from exc

    if response.status_code in (401, 403):
        raise LLMCredentialValidationError(
            "Invalid Groq API key. Please check your key and try again.",
            status_code=400,
        )
    if response.status_code >= 400:
        raise LLMCredentialValidationError(
            f"Could not verify API key with provider (HTTP {response.status_code}).",
            status_code=502,
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise LLMCredentialValidationError(
            "Unexpected response from the LLM provider while verifying models.",
            status_code=502,
        ) from exc

    models_data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(models_data, list):
        raise LLMCredentialValidationError(
            "Unexpected response from the LLM provider while verifying models.",
            status_code=502,
        )

    available_models = {
        item["id"]
        for item in models_data
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    if model not in available_models:
        raise LLMCredentialValidationError(
            f"Model '{model}' is not available for this Groq API key.",
            status_code=400,
        )
