import os
from urllib.parse import quote

import httpx


def _configuration() -> tuple[str, str, str, str]:
    url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""
    bucket = os.getenv("SUPABASE_RESUME_BUCKET", "eInterview")
    prefix = (os.getenv("SUPABASE_RESUME_PREFIX", "resumes")).strip("/")
    if not url:
        raise RuntimeError("SUPABASE_URL is required")
    if not key:
        raise RuntimeError("SUPABASE_SERVICE_ROLE_KEY is required")
    if not bucket:
        raise RuntimeError("SUPABASE_RESUME_BUCKET is required")
    return url, key, bucket, prefix


def _headers(key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {key}",
        "apikey": key,
    }


def upload_resume(
    object_name: str,
    content: bytes,
    *,
    content_type: str,
) -> str:
    url, key, bucket, prefix = _configuration()
    full_object_name = f"{prefix}/{object_name}" if prefix else object_name
    encoded_name = quote(full_object_name, safe="/")
    response = httpx.post(
        f"{url}/storage/v1/object/{quote(bucket, safe='')}/{encoded_name}",
        headers={**_headers(key), "Content-Type": content_type, "x-upsert": "true"},
        content=content,
        timeout=60,
    )
    response.raise_for_status()
    return f"{bucket}/{full_object_name}"


def delete_resume(resume_path: str | None) -> None:
    if not resume_path:
        return
    url, key, bucket, prefix = _configuration()
    bucket_prefix = f"{bucket}/"
    if not resume_path.startswith(bucket_prefix):
        raise RuntimeError("Resume path does not belong to the configured bucket")
    object_name = resume_path[len(bucket_prefix) :]
    if prefix and not object_name.startswith(f"{prefix}/"):
        raise RuntimeError("Resume path does not belong to the configured folder")

    response = httpx.request(
        "DELETE",
        f"{url}/storage/v1/object/{quote(bucket, safe='')}",
        headers=_headers(key),
        json={"prefixes": [object_name]},
        timeout=60,
    )
    response.raise_for_status()


def create_resume_signed_url(
    resume_path: str,
    *,
    expires_in: int = 3600,
) -> str:
    url, key, bucket, _ = _configuration()
    parts = resume_path.split("/", 1)
    object_name = parts[1] if len(parts) == 2 and parts[0] == bucket else resume_path
    response = httpx.post(
        f"{url}/storage/v1/object/sign/{quote(bucket, safe='')}/{quote(object_name, safe='/')}",
        headers={**_headers(key), "Content-Type": "application/json"},
        json={"expiresIn": expires_in},
        timeout=60,
    )
    response.raise_for_status()
    signed_path = response.json().get("signedURL")
    if not signed_path:
        raise RuntimeError("Supabase Storage did not return a signed URL")
    if signed_path.startswith("http"):
        return signed_path
    return f"{url}/storage/v1{signed_path}"
