import httpx
import pytest

from storage import delete_resume


def test_delete_resume_uses_bucket_remove_endpoint(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://project.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role")
    monkeypatch.setenv("SUPABASE_RESUME_BUCKET", "eInterview")
    monkeypatch.setenv("SUPABASE_RESUME_PREFIX", "resumes")
    captured = {}

    def fake_delete(method, url, **kwargs):
        captured["method"] = method
        captured["url"] = url
        captured["kwargs"] = kwargs
        return httpx.Response(
            200,
            json=[],
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr("storage.httpx.request", fake_delete)

    delete_resume("eInterview/resumes/7/resume.pdf")

    assert captured["url"] == (
        "https://project.supabase.co/storage/v1/object/eInterview"
    )
    assert captured["method"] == "DELETE"
    assert captured["kwargs"]["json"] == {"prefixes": ["resumes/7/resume.pdf"]}


def test_delete_resume_rejects_paths_outside_configured_bucket(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://project.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role")
    monkeypatch.setenv("SUPABASE_RESUME_BUCKET", "eInterview")
    monkeypatch.setenv("SUPABASE_RESUME_PREFIX", "resumes")

    with pytest.raises(RuntimeError, match="configured bucket"):
        delete_resume("another-bucket/resumes/7/resume.pdf")
