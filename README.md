# Data Harvest

Data Harvest turns a YAML crawl job into a Parquet text dataset for machine learning.
Choose the source hosts, crawl budget, target record count, and quality requirements.
Each run keeps a report with the resolved job settings, acceptance counts, rejection
reasons, and request failures.

## Quick start

Install Python 3.13, Pipenv, and GNU Make, then run these commands from the repository root.

```sh
make install
make validate
make run
```

The example extracts text from one public IANA help page. Copy
[`examples/text-job.yaml`](examples/text-job.yaml) and replace its source and quality settings
for your dataset.

```sh
make run JOB=path/to/job.yaml OUTPUT=runs LOG_LEVEL=WARNING
```

Run `make help` to see the available commands. You can also use Pipenv directly,
for example `pipenv run data-harvest --help`.

## How it works

### Data relationships

A YAML job can be run multiple times. Each completed run publishes one report and one
Parquet dataset, which can contain zero or more accepted text records.

```mermaid
erDiagram
    JOB ||--|| CRAWL_SETTINGS : defines
    JOB ||--|| QUALITY_SETTINGS : defines
    JOB ||--o{ CRAWL_RUN : configures
    CRAWL_RUN ||--|| PARQUET_DATASET : writes
    CRAWL_RUN ||--|| RUN_REPORT : writes
    PARQUET_DATASET ||--o{ TEXT_RECORD : contains

    JOB {
        string name
        string data_type
        string[] seed_urls
        string[] allowed_hosts
        int target_records
    }
    CRAWL_SETTINGS {
        int max_pages
        int max_depth
        float delay_seconds
        int concurrency_per_domain
    }
    QUALITY_SETTINGS {
        string language
        int min_words
        int min_characters
        boolean deduplicate
    }
    CRAWL_RUN {
        string run_id
        datetime started_at
        datetime finished_at
        string finish_reason
    }
    PARQUET_DATASET {
        string filename "dataset.parquet"
    }
    TEXT_RECORD {
        string content_sha256
        string source_url
        datetime fetched_at
        string title
        string text
        string language
        int word_count
        int character_count
    }
    RUN_REPORT {
        string filename "report.json"
        object job
        int accepted_records
        boolean target_reached
        object rejections
        object failed_requests
    }
```

### Crawl workflow

The crawler can follow eligible links from an HTML page even if its text fails the
quality checks. The run ends when it reaches the record target or runs out of eligible
URLs within the crawl limits.

```mermaid
flowchart TD
    A["Read YAML job"] --> B{"Configuration valid?"}
    B -->|No| C["Show validation errors"]
    B -->|Yes| D["Queue seed URLs within the page budget"]
    D --> E{"URLs left to process?"}
    E -->|No| O["Publish dataset.parquet and report.json"]
    E -->|Yes| F["Apply host scope and robots.txt rules, then fetch"]
    F --> G{"HTML response?"}
    G -->|No| H["Count the request failure or non-HTML rejection"]
    H --> E
    G -->|Yes| I["Extract main text and apply quality rules"]
    I --> J{"Text accepted?"}
    J -->|No| K["Count the rejection reason"]
    J -->|Yes| L["Add the record to the dataset"]
    L --> M{"Target reached?"}
    M -->|Yes| O
    M -->|No| N["Queue eligible links within crawl limits"]
    K --> N
    N --> E
```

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

| CLI exit code | Meaning |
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

## Apple-tree image dataset

The apple-tree collector uses published drone photos, annotated aerial crops, and
ground-level orchard photos. Each candidate records the source archive, author credits,
license, viewing direction, and the changes made when exporting it as JPEG.
[Drone photos](https://zenodo.org/records/6802308) ·
[Annotated aerial crops](https://zenodo.org/records/10069983) ·
[Ground-level photos](https://huggingface.co/datasets/ATB-Potsdam/IRRIWELL_LA)

1. Run `make install` and `make apple-collect`. The collector downloads up to 1,300
   candidates per view and saves progress in `runs/apple-work/`. Large downloads can take
   time. Rerun the command to continue from the cached candidates. Set `APPLE_LIMIT` to a
   higher number if you need more candidates, or set `APPLE_VIEW=aerial` or `APPLE_VIEW=side`
   to collect one view.
2. Run `make apple-review`. Open the contact sheets in `runs/apple-work/sheets/` and check
   the original candidate images when the sheet is unclear. In `runs/apple-work/review.csv`,
   set the `decision` column to `accept` only after confirming the apple tree, view, and
   source license. Use `reject` to record an exclusion. Rerunning the review command
   preserves decisions for existing candidates.
3. Run `make apple-publish` once you have 1,000 approved, unique images per view. It writes
   the images, `manifest.json`, `ATTRIBUTION.md`, and `apple-tree-dataset.zip` under
   `runs/apple-tree-export/`. The ZIP stores the reviewed JPEGs byte for byte.

For a small trial, set `APPLE_LIMIT=5` on the collection command and
`APPLE_TARGET=1` when publishing. Use the same `APPLE_WORK` directory for all three
commands. Set `APPLE_OUTPUT` to a fresh destination for each export.

## Development

```sh
make install-dev
make check
```

The integration tests use a local HTTP server. Application dependency constraints
live in `pyproject.toml` and development tools are declared in `Pipfile`.
Run `make lock` after changing either set of dependencies and commit `Pipfile.lock`.
