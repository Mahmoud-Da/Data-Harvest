from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from lingua import Language
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

LANGUAGE_CODES = {language.iso_code_639_1.name.lower() for language in Language.all()}


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CrawlSettings(ConfigModel):
    max_pages: int = Field(default=200, ge=1, le=100_000)
    max_depth: int = Field(default=2, ge=0, le=20)
    delay_seconds: float = Field(default=1.0, ge=0.1, le=60)
    concurrency_per_domain: int = Field(default=2, ge=1, le=4)


class QualitySettings(ConfigModel):
    language: str | None = None
    min_words: int = Field(default=100, ge=0)
    min_characters: int = Field(default=1, ge=1)
    deduplicate: bool = True

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value.lower() not in LANGUAGE_CODES:
            raise ValueError("use a two-letter language code supported by Lingua")
        return value.lower()


class Job(ConfigModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    data_type: Literal["text"]
    seed_urls: list[HttpUrl] = Field(min_length=1)
    allowed_hosts: list[str] = Field(min_length=1)
    target_records: int = Field(ge=1)
    crawl: CrawlSettings = Field(default_factory=CrawlSettings)
    quality: QualitySettings = Field(default_factory=QualitySettings)

    @field_validator("allowed_hosts")
    @classmethod
    def normalize_hosts(cls, hosts: list[str]) -> list[str]:
        normalized = []
        for host in hosts:
            parsed = HttpUrl(f"https://{host}/")
            hostname = urlsplit(str(parsed)).hostname
            if hostname is None or parsed.host != host.encode("idna").decode().lower():
                raise ValueError(f"expected a hostname, got {host!r}")
            normalized.append(hostname)
        return list(dict.fromkeys(normalized))

    @model_validator(mode="after")
    def validate_scope(self) -> "Job":
        for index, seed in enumerate(self.seed_urls):
            if not url_in_scope(str(seed), self.allowed_hosts):
                raise ValueError(
                    f"seed_urls[{index}] must use an allowed host without credentials"
                )
        if self.target_records > self.crawl.max_pages:
            raise ValueError("target_records must be at most crawl.max_pages")
        return self


def url_in_scope(url: str, hosts: list[str]) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in hosts
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


def load_job(path: Path) -> Job:
    return Job.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
