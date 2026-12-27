import json
import os
import re
from io import BytesIO
from typing import Iterable

import httpx
from docx import Document
from pydantic import BaseModel, Field
from pypdf import PdfReader

from llm_config import LLMSettings, settings_from_environment


class ExtractedSkills(BaseModel):
    skills: list[str] = Field(default_factory=list)


SKILL_CATALOG = (
    "Python",
    "JavaScript",
    "TypeScript",
    "React",
    "FastAPI",
    "SQL",
    "PostgreSQL",
    "Docker",
    "Kubernetes",
    "AWS",
    "Git",
    "Machine Learning",
    "PyTorch",
    "TensorFlow",
)


def extract_resume_text(filename: str, content: bytes) -> str:
    suffix = os.path.splitext(filename)[1].lower()
    if suffix == ".pdf":
        reader = PdfReader(BytesIO(content))
        pages: Iterable[str] = (page.extract_text() or "" for page in reader.pages)
        text = "\n".join(pages)
    elif suffix == ".docx":
        document = Document(BytesIO(content))
        text = "\n".join(
            paragraph.text
            for paragraph in document.paragraphs
            if paragraph.text.strip()
        )
    else:
        raise ValueError("Only PDF and DOCX resumes are supported")

    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        raise ValueError("The resume contains no extractable text")
    return text


def mock_extract_skills(text: str) -> ExtractedSkills:
    lowered = text.lower()
    skills = [
        skill
        for skill in SKILL_CATALOG
        if re.search(rf"(?<![a-z0-9]){re.escape(skill.lower())}(?![a-z0-9])", lowered)
    ]
    return ExtractedSkills(skills=skills)


def extract_skills(
    text: str,
    llm_settings: LLMSettings | None = None,
) -> ExtractedSkills:
    settings = llm_settings or settings_from_environment()
    mode = settings.mode
    if mode == "mock":
        return mock_extract_skills(text)

    endpoint = settings.endpoint
    if not endpoint:
        raise RuntimeError("LITELLM_URL is required when LLM_MODE is not mock")
    model = settings.model
    if not model:
        raise RuntimeError("An LLM model must be configured")
    api_key = settings.api_key

    prompt = (
        "Identify technical and professional skills explicitly supported by this resume. "
        "Include concise skill names only. Do not infer skills without evidence.\n\n"
        f"Resume text:\n{text[:12000]}"
    )
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    response = httpx.post(
        f"{endpoint.rstrip('/')}/chat/completions",
        headers=headers,
        json={
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": "Extract resume skills and return them using the required response schema.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": 0,
            "reasoning_effort": "low",
            "max_completion_tokens": 2048,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "extracted_skills",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {
                            "skills": {
                                "type": "array",
                                "items": {"type": "string"},
                            }
                        },
                        "required": ["skills"],
                        "additionalProperties": False,
                    },
                },
            },
        },
        timeout=60,
    )
    response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    data = json.loads(content)
    return ExtractedSkills.model_validate(data)
