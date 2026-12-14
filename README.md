# Data Harvest

Data Harvest turns a YAML crawl job into a Parquet text dataset for machine learning.
Choose the source hosts, crawl budget, target record count, and quality requirements.
Each run keeps a report with the resolved job settings, acceptance counts, rejection
reasons, and request failures.

## Quick start

Install Python 3.13 and Pipenv, then run these commands from the repository root.

```sh
pipenv sync
pipenv run data-harvest validate examples/text-job.yaml
pipenv run data-harvest run examples/text-job.yaml
```

The example extracts text from one public IANA help page. Copy
[`examples/text-job.yaml`](examples/text-job.yaml) and replace its source and quality settings
for your dataset. Use `--output PATH` to choose where runs are written.

## Job settings

| Setting | Behavior |
| --- | --- |
| `name` | Label used in the output directory name. Use lowercase letters, digits, underscores, and hyphens. |
| `data_type` | Use `text` for this release. |
| `seed_urls` and `allowed_hosts` | Start from the supplied HTTP(S) URLs and follow links and redirects only to exact hosts in the allowlist. List subdomains separately. |
| `target_records` | Stop once this many records pass the quality checks. |
| `crawl.max_pages` | Limit the number of distinct seed and discovered URLs scheduled. Robots checks, redirects, and retries can generate additional HTTP requests. Defaults to 200. |
| `crawl.max_depth` | Number of link hops from a seed. Use `0` for seed pages only. Defaults to 2. |
| `crawl.delay_seconds` and `crawl.concurrency_per_domain` | Space out requests and limit simultaneous downloads per domain. Defaults to 1 second and 2 downloads. |
| `quality.language` | Require a supported two-letter language code such as `en`. If omitted, accept any language and store the detected code when available. |
| `quality.min_words` and `quality.min_characters` | Require minimum text length after extraction. Words are whitespace-delimited tokens containing a letter or digit. For scripts commonly written without spaces, set `min_words: 0` and use a character threshold. |
| `quality.deduplicate` | Keep the first qualifying page for each distinct body text after normalizing Unicode and whitespace. Defaults to `true`. |

The crawler applies `robots.txt` rules and extracts the main content of static HTML pages.
Use sources you have permission to collect and use for your intended dataset.

## Run output

Each completed run writes two files under `runs/<job-name>-<run-id>/`.

- `dataset.parquet` contains the article text, page title, source URL after redirects, UTC
  collection timestamp, detected language, text length, and SHA-256 content fingerprint.
- `report.json` contains the crawl limits and quality rules, accepted count, reasons pages were
  rejected, and download failures. Robots and host blocks are reported separately and can
  also appear in the request failure counts.

A run that finishes below its target still writes both files, including a valid empty
Parquet dataset when no pages qualify.

| Exit code | Meaning |
| --- | --- |
| `0` | Job validated or crawl reached its target. |
| `1` | Run failed. |
| `2` | Invalid command or job configuration. |
| `3` | Crawl finished below its target and saved the available records. |

Load an exported dataset with PyArrow.

```python
import pyarrow.parquet as pq

table = pq.read_table("runs/<job-name>-<run-id>/dataset.parquet")
print(table.num_rows)
```

## Development

```sh
pipenv sync --dev
pipenv verify
pipenv run pytest
pipenv run ruff check .
pipenv run ruff format --check .
```

The integration tests use a local HTTP server. Application dependency constraints
live in `pyproject.toml` and development tools are declared in `Pipfile`.
Run `pipenv lock` after changing either set of dependencies and commit `Pipfile.lock`.
