from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from unicodedata import normalize

import pyarrow as pa
import pyarrow.parquet as pq
from lingua import LanguageDetectorBuilder
from scrapy.http import HtmlResponse
from trafilatura import extract

from data_harvest.config import QualitySettings

SCHEMA = pa.schema(
    [
        pa.field("content_sha256", pa.string(), nullable=False),
        pa.field("source_url", pa.string(), nullable=False),
        pa.field("fetched_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("title", pa.string()),
        pa.field("text", pa.string(), nullable=False),
        pa.field("language", pa.string()),
        pa.field("word_count", pa.int64(), nullable=False),
        pa.field("character_count", pa.int64(), nullable=False),
    ],
    metadata={b"data_harvest_schema_version": b"1"},
)


@dataclass(frozen=True, slots=True)
class TextRecord:
    content_sha256: str
    source_url: str
    fetched_at: datetime
    title: str | None
    text: str
    language: str | None
    word_count: int
    character_count: int


class TextQuality:
    def __init__(self, settings: QualitySettings):
        self.settings = settings
        self.rejections: Counter[str] = Counter()
        self.seen_hashes: set[str] = set()
        self.detector = (
            LanguageDetectorBuilder.from_all_languages()
            .with_low_accuracy_mode()
            .with_minimum_relative_distance(0.1)
            .build()
        )

    def evaluate(self, response: HtmlResponse) -> TextRecord | None:
        fetched_at = datetime.now(UTC)
        extracted = extract(
            response.text,
            url=response.url,
            include_comments=False,
            include_tables=False,
        )
        text = normalize("NFC", extracted or "").strip()
        if not text:
            self.rejections["empty_text"] += 1
            return None

        words = text.split()
        word_count = sum(
            any(character.isalnum() for character in word) for word in words
        )
        if word_count < self.settings.min_words:
            self.rejections["below_min_words"] += 1
            return None
        if len(text) < self.settings.min_characters:
            self.rejections["below_min_characters"] += 1
            return None

        digest = sha256(" ".join(words).encode("utf-8")).hexdigest()
        if self.settings.deduplicate and digest in self.seen_hashes:
            self.rejections["duplicate_text"] += 1
            return None

        detected = self.detector.detect_language_of(text)
        language = detected.iso_code_639_1.name.lower() if detected else None
        if self.settings.language and language != self.settings.language:
            reason = "language_mismatch" if language else "language_undetermined"
            self.rejections[reason] += 1
            return None

        if self.settings.deduplicate:
            self.seen_hashes.add(digest)
        title = " ".join((response.css("title::text").get() or "").split())
        return TextRecord(
            content_sha256=digest,
            source_url=response.url,
            fetched_at=fetched_at,
            title=title or None,
            text=text,
            language=language,
            word_count=word_count,
            character_count=len(text),
        )


class DatasetWriter:
    def __init__(self, path: Path):
        self.writer = pq.ParquetWriter(path, SCHEMA, compression="zstd")
        self.pending: list[dict] = []
        self.count = 0

    def __enter__(self) -> "DatasetWriter":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        try:
            if exc_type is None:
                self.flush()
        finally:
            self.writer.close()

    def append(self, record: TextRecord) -> None:
        self.pending.append(asdict(record))
        if len(self.pending) >= 128:
            self.flush()
        self.count += 1

    def flush(self) -> None:
        if self.pending:
            self.writer.write_table(pa.Table.from_pylist(self.pending, schema=SCHEMA))
            self.pending.clear()
