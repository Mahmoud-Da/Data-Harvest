import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pyarrow.parquet as pq
import pytest
import yaml
from pydantic import ValidationError

from data_harvest.config import Job

ENGLISH = (
    "The coastal wetlands provide shelter for birds migrating south each winter. "
    "Researchers track the population throughout the year and work with local communities "
    "to restore native plants and improve water quality across the entire watershed."
)
FRENCH = (
    "Les chercheurs observent les oiseaux migrateurs chaque hiver. "
    "Ils travaillent avec les habitants pour protéger les plantes locales et "
    "améliorer la qualité de l'eau dans les régions voisines."
)
LINKS = ["/article", "/same", "/french", "/short", "/private", "/redirect", "/overflow"]


@pytest.fixture
def crawl_site():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path == "/robots.txt":
                self.respond(200, "text/plain", "User-agent: *\nDisallow: /private\n")
            elif self.path == "/":
                links = "".join(f'<li><a href="{url}">{url}</a></li>' for url in LINKS)
                self.respond(
                    200, "text/html", f"<html><body><ul>{links}</ul></body></html>"
                )
            elif self.path == "/redirect":
                self.send_response(302)
                self.send_header(
                    "Location", f"http://localhost:{self.server.server_port}/outside"
                )
                self.end_headers()
            else:
                paragraph = {"/short": "A brief note.", "/french": FRENCH}.get(
                    self.path, ENGLISH
                )
                link = (
                    '<a href="/deep">Next</a>'
                    if self.path in {"/article", "/same"}
                    else ""
                )
                self.respond(
                    200,
                    "text/html",
                    f"<html><head><title>Wetlands</title></head>"
                    f"<body><article><p>{paragraph}</p></article><nav>{link}</nav></body></html>",
                )

        def respond(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def run_cli(tmp_path, job, expected_exit):
    config = tmp_path / "job.yaml"
    config.write_text(yaml.safe_dump(job), encoding="utf-8")
    output = tmp_path / "output"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "data_harvest.cli",
            "run",
            str(config),
            "--output",
            str(output),
            "--log-level",
            "WARNING",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == expected_exit, completed.stdout + completed.stderr
    [run] = output.iterdir()
    report = json.loads((run / "report.json").read_text(encoding="utf-8"))
    return pq.read_table(run / "dataset.parquet"), report


def test_crawl_applies_quality_scope_and_budget(tmp_path, crawl_site):
    base_url, requests = crawl_site
    dataset, report = run_cli(
        tmp_path,
        {
            "name": "wetlands",
            "data_type": "text",
            "seed_urls": [base_url],
            "allowed_hosts": ["127.0.0.1"],
            "target_records": 3,
            "crawl": {
                "max_pages": 7,
                "max_depth": 1,
                "delay_seconds": 0.1,
                "concurrency_per_domain": 1,
            },
            "quality": {"language": "en", "min_words": 15},
        },
        expected_exit=3,
    )

    [record] = dataset.to_pylist()
    assert record["source_url"] in {f"{base_url}/article", f"{base_url}/same"}
    assert record["text"] == ENGLISH
    assert record["title"] == "Wetlands"
    assert record["language"] == "en"
    assert record["fetched_at"].utcoffset().total_seconds() == 0
    assert len(record["content_sha256"]) == 64
    assert report["scheduled_urls"] == 7
    assert report["accepted_records"] == 1
    assert report["robots_blocked_requests"] == 1
    assert report["out_of_scope_requests"] == 1
    assert report["rejections"]["duplicate_text"] == 1
    assert report["rejections"]["language_mismatch"] == 1
    assert report["rejections"]["below_min_words"] >= 1
    assert {"/private", "/outside", "/overflow", "/deep"}.isdisjoint(requests)


@pytest.mark.parametrize("min_words, expected_exit, count", [(15, 0, 1), (1000, 3, 0)])
def test_target_and_empty_output(tmp_path, crawl_site, min_words, expected_exit, count):
    base_url, _ = crawl_site
    dataset, report = run_cli(
        tmp_path,
        {
            "name": "single-row",
            "data_type": "text",
            "seed_urls": [f"{base_url}/article", f"{base_url}/overflow"],
            "allowed_hosts": ["127.0.0.1"],
            "target_records": 1,
            "crawl": {"max_pages": 2, "max_depth": 0, "delay_seconds": 0.1},
            "quality": {"min_words": min_words, "deduplicate": False},
        },
        expected_exit,
    )
    assert dataset.num_rows == report["accepted_records"] == count
    assert report["target_reached"] is bool(count)
    assert report["finish_reason"] == ("target_reached" if count else "finished")
    assert dataset.schema.metadata[b"data_harvest_schema_version"] == b"1"


@pytest.mark.parametrize(
    "updates",
    [
        {"data_type": "image"},
        {"seed_urls": ["https://example.org.other.test/"]},
        {"allowed_hosts": ["example.org/path"]},
        {"seed_urls": ["https://user:pass@example.org/"]},
        {"quality": {"language": "xx"}},
        {"quality": {"min_word": 10}},
        {"target_records": 1000},
    ],
)
def test_rejects_invalid_job(updates):
    job = {
        "name": "example",
        "data_type": "text",
        "seed_urls": ["https://example.org/"],
        "allowed_hosts": ["example.org"],
        "target_records": 1,
    }
    with pytest.raises(ValidationError):
        Job.model_validate({**job, **updates})
