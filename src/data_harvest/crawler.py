import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from scrapy import Request, Spider
from scrapy.crawler import CrawlerProcess
from scrapy.exceptions import CloseSpider, IgnoreRequest
from scrapy.http import HtmlResponse, Response
from scrapy.linkextractors import LinkExtractor
from scrapy.utils.request import fingerprint
from twisted.python.failure import Failure

from data_harvest.config import Job, url_in_scope
from data_harvest.dataset import DatasetWriter, TextQuality


class HostScopeMiddleware:
    """Enforce host scope for downloader requests, including redirects."""

    def __init__(self, crawler):
        self.crawler = crawler

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    def process_request(self, request: Request) -> None:
        if not url_in_scope(request.url, self.crawler.spider.job.allowed_hosts):
            self.crawler.stats.inc_value("harvest/out_of_scope")
            raise IgnoreRequest("Request is outside the job's allowed hosts")


class TextSpider(Spider):
    name = "text_harvest"

    def __init__(self, job: Job, writer: DatasetWriter):
        super().__init__()
        self.job = job
        self.writer = writer
        self.quality = TextQuality(job.quality)
        self.links = LinkExtractor()
        self.scheduled: set[bytes] = set()
        self.failed_requests: Counter[str] = Counter()
        self.responses_considered = 0

    async def start(self):
        seeds = []
        for url in self.job.seed_urls:
            if len(self.scheduled) >= self.job.crawl.max_pages:
                break
            if request := self.reserve_url(str(url), depth=0):
                seeds.append(request)
        for request in seeds:
            yield request

    def reserve_url(self, url: str, depth: int) -> Request | None:
        if not url_in_scope(url, self.job.allowed_hosts):
            return None
        request = Request(
            url, errback=self.request_failed, meta={"harvest_depth": depth}
        )
        key = fingerprint(request)
        if key in self.scheduled:
            return None
        self.scheduled.add(key)
        return request

    def parse(self, response: Response):
        if self.writer.count >= self.job.target_records:
            return
        self.responses_considered += 1
        if not isinstance(response, HtmlResponse):
            self.quality.rejections["non_html"] += 1
            return

        if record := self.quality.evaluate(response):
            self.writer.append(record)
            if self.writer.count == self.job.target_records:
                raise CloseSpider("target_reached")

        depth = response.meta["harvest_depth"]
        if (
            depth < self.job.crawl.max_depth
            and len(self.scheduled) < self.job.crawl.max_pages
        ):
            for link in self.links.extract_links(response):
                if request := self.reserve_url(link.url, depth + 1):
                    yield request
                    if len(self.scheduled) >= self.job.crawl.max_pages:
                        break

    def request_failed(self, failure: Failure) -> None:
        self.failed_requests[failure.type.__name__] += 1


def run_job(job: Job, output_root: Path, log_level: str) -> tuple[Path, dict]:
    """Run a single crawl in this process and publish its dataset and report together."""
    run_id = f"{job.name}-{uuid4().hex}"
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / run_id
    started_at = datetime.now(UTC)

    with TemporaryDirectory(prefix=".harvest-", dir=output_root) as temp:
        staging = Path(temp)
        with DatasetWriter(staging / "dataset.parquet") as writer:
            process = CrawlerProcess(
                settings={
                    "BOT_NAME": "data_harvest",
                    "COOKIES_ENABLED": False,
                    "CONCURRENT_REQUESTS_PER_DOMAIN": job.crawl.concurrency_per_domain,
                    "DEPTH_PRIORITY": 1,
                    "DOWNLOAD_DELAY": job.crawl.delay_seconds,
                    "DOWNLOAD_DELAY_JITTER": 0,
                    "DOWNLOAD_MAXSIZE": 2 * 1024 * 1024,
                    "DOWNLOAD_WARNSIZE": 0,
                    "DOWNLOAD_TIMEOUT": 20,
                    "DOWNLOAD_VERIFY_CERTIFICATES": True,
                    "DOWNLOADER_MIDDLEWARES": {HostScopeMiddleware: 40},
                    "HTTPPROXY_ENABLED": False,
                    "LOG_LEVEL": log_level,
                    "REDIRECT_MAX_TIMES": 5,
                    "RETRY_TIMES": 1,
                    "ROBOTSTXT_OBEY": True,
                    "SCHEDULER_MEMORY_QUEUE": "scrapy.squeues.FifoMemoryQueue",
                    "TELNETCONSOLE_ENABLED": False,
                    "USER_AGENT": "DataHarvest/0.1",
                }
            )
            crawler = process.create_crawler(TextSpider)
            errors: list[Failure] = []
            process.crawl(crawler, job=job, writer=writer).addErrback(errors.append)
            process.start()
            if errors:
                raise RuntimeError(f"crawl failed: {errors[0].getErrorMessage()}")
            stats = crawler.stats.get_stats()
            finish_reason = stats.get("finish_reason")
            if finish_reason not in {"finished", "target_reached"}:
                raise RuntimeError(f"crawl stopped before completion ({finish_reason})")
            if stats.get("spider_exceptions/count"):
                raise RuntimeError("crawl encountered an internal error")

            spider = crawler.spider
            report = {
                "schema_version": 1,
                "run_id": run_id,
                "started_at": started_at.isoformat(),
                "job": job.model_dump(mode="json"),
                "accepted_records": writer.count,
                "target_reached": writer.count == job.target_records,
                "finish_reason": finish_reason,
                "scheduled_urls": len(spider.scheduled),
                "responses_considered": spider.responses_considered,
                "rejections": dict(spider.quality.rejections),
                "failed_requests": dict(spider.failed_requests),
                "robots_blocked_requests": stats.get("robotstxt/forbidden", 0),
                "out_of_scope_requests": stats.get("harvest/out_of_scope", 0),
            }
        report["finished_at"] = datetime.now(UTC).isoformat()
        (staging / "report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        staging.rename(destination)
    return destination, report
