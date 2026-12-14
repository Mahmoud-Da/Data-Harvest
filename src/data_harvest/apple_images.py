"""Collect, review, and package licensed apple-tree photos."""

import argparse
import csv
import hashlib
import io
import json
import re
import shutil
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from PIL import Image, ImageDraw, ImageOps

from data_harvest.remote_zip import RemoteZipReader

LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
HF_REVISION = "d8428b7ff2c46c8bd4de7acb1462a5c2082c4b1f"
HF_DATASET = "https://huggingface.co/datasets/ATB-Potsdam/IRRIWELL_LA"
FLOWERING_URL = (
    "https://zenodo.org/api/records/6802308/files/"
    "Data%20on%203-year%20flowering%20intensity%20monitoring.zip/content"
)
CROPS_URL = "https://zenodo.org/records/10069983/files/dataset_for_weed.zip?download=1"
SIDE_ARCHIVES = (
    "MRQ_20210712.zip",
    "MRQ_20210927.zip",
    "MRQ_20220629.zip",
    "MRQ_20230719.zip",
)
SIDE_NAME = re.compile(r"MRQ_(\d{8})_(\d{3})_(BL\d{2})_([LR])_RGB(\d{2})\.bmp")
FLIGHT_NAME = re.compile(
    r"/01_UAV images/data(\d{4})/(\d+)m/[^/]+\.jpg$", re.IGNORECASE
)
CROP_MASK = re.compile(r"/Original Images/(\d+)m/SegmentationClassPNG/[^/]+\.png$")
FLIGHT_ORDER = (("2019", "10"), ("2019", "20"), ("2018", "15"))
REVIEW_FIELDS = ("image_id", "view", "image_path", "decision")
ATTRIBUTION = {
    "flight": {
        "view": "aerial",
        "title": "Data on three-year flowering intensity monitoring in an apple orchard",
        "source_url": "https://zenodo.org/records/6802308",
        "authors": [
            "Chenglong Zhang",
            "João Valente",
            "Pieter van Dalfsen",
            "Lammert Kooistra",
        ],
    },
    "crop": {
        "view": "aerial",
        "title": "Invasive plant dataset",
        "source_url": "https://zenodo.org/records/10069983",
        "authors": ["Jun Chao", "Kaiwen Wang"],
    },
    "side": {
        "view": "side",
        "title": "IRRIWELL LA: Multimodal Apple Orchard Dataset for Leaf Area Estimation",
        "source_url": f"{HF_DATASET}/tree/{HF_REVISION}",
        "publisher": "Leibniz Institute for Agricultural Engineering and Bioeconomy (ATB)",
        "authors": [
            "Freddy Sikouonmeu",
            "Manuela Zude-Sasse",
            "Dominique Courault",
            "Nikolaos Tsoulias",
            "Marco Bignardi",
            "André Chanzy",
            "Marina M.-C. Höhne",
            "Martin Atzmueller",
        ],
    },
}


def asset_id(url: str, member: str) -> str:
    return hashlib.sha256(f"{url}\n{member}".encode()).hexdigest()[:24]


def read_records(work: Path) -> dict[str, dict]:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((work / "candidates").glob("*.json"))
    }


def flight_metadata(entry: ZipInfo) -> dict | None:
    match = FLIGHT_NAME.search(entry.filename)
    if match is None or entry.filename.startswith("__MACOSX/"):
        return None
    return {"capture_year": int(match[1]), "flight_altitude_m": int(match[2])}


def side_metadata(entry: ZipInfo) -> dict | None:
    match = SIDE_NAME.fullmatch(PurePosixPath(entry.filename).name)
    if match is None or match[5] not in {"04", "10", "16"}:
        return None
    date, tree, block, side, frame = match.groups()
    return {
        "capture_date": f"{date[:4]}-{date[4:6]}-{date[6:]}",
        "tree_id": tree,
        "block_id": block,
        "row_side": side,
        "frame": int(frame),
    }


def crop_options(
    reader: RemoteZipReader, archive: ZipFile, existing: dict, workers: int
) -> list[tuple[ZipInfo, dict]]:
    entries = {entry.filename: entry for entry in archive.infolist()}
    masks = [
        entry
        for entry in entries.values()
        if (match := CROP_MASK.search(entry.filename)) is not None
        and int(match[1]) >= 10
    ]
    options = []
    for mask_name, raw in reader.members(archive, masks, workers):
        image_name = mask_name.replace("/SegmentationClassPNG/", "/PNGImages/")
        if image_name not in entries or asset_id(reader.url, image_name) in existing:
            continue
        with Image.open(io.BytesIO(raw)) as mask:
            # Fig. 6 ground-truth examples match index 3 in the distributed masks.
            # The article displays that class in green using a different palette.
            if mask.mode != "P":
                raise ValueError(f"Expected an indexed segmentation mask: {mask_name}")
            apple_pixels = mask.histogram()[3]
        if apple_pixels >= 10_000:
            options.append(
                (
                    entries[image_name],
                    {
                        "flight_altitude_m": int(CROP_MASK.search(mask_name)[1]),
                        "source_image_type": "publisher's original crop from a UAV photo",
                        "source_mask_archive_member": mask_name,
                        "source_mask_apple_class_index": 3,
                        "source_mask_apple_pixels": apple_pixels,
                    },
                )
            )
    options.sort(key=lambda option: -option[1]["source_mask_apple_pixels"])
    return options


def save_candidate(
    work: Path, key: str, source: str, url: str, name: str, raw: bytes, metadata: dict
) -> dict | None:
    with Image.open(io.BytesIO(raw)) as original:
        width, height = original.size
        if source == "flight":
            xmp = original.info.get("xmp", b"")
            if isinstance(xmp, str):
                xmp = xmp.encode()
            pitch = re.search(rb'GimbalPitchDegree\s*=\s*"([+-]?[\d.]+)"', xmp)
            if pitch:
                tilt = float(pitch[1])
                if tilt > -50:
                    return None
                metadata["gimbal_pitch_degrees"] = tilt
        image = ImageOps.exif_transpose(original).convert("RGB")
        image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        rendered = io.BytesIO()
        image.save(rendered, format="JPEG", quality=90, optimize=True)

    data = rendered.getvalue()
    relative = f"candidates/{key}.jpg"
    record = {
        **ATTRIBUTION[source],
        **metadata,
        "source": source,
        "image_id": key,
        "image_path": relative,
        "species": "domesticated apple (Malus domestica)",
        "source_download_url": url,
        "archive_member": name,
        "credit_scope": "published source dataset",
        "license": "CC BY 4.0",
        "license_url": LICENSE_URL,
        "original_width": width,
        "original_height": height,
        "width": image.width,
        "height": image.height,
        "modifications": [
            "applied source orientation if present",
            "resized if larger than 1920 pixels on the long edge",
            "converted to RGB JPEG",
        ],
        "original_sha256": hashlib.sha256(raw).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "collected_at": datetime.now(UTC).isoformat(),
    }
    with TemporaryDirectory(dir=work / "candidates", prefix=".image-") as temp:
        staged = Path(temp)
        (staged / "image.jpg").write_bytes(data)
        (staged / "record.json").write_text(
            json.dumps(record, ensure_ascii=False), encoding="utf-8"
        )
        (staged / "image.jpg").replace(work / relative)
        (staged / "record.json").replace(work / "candidates" / f"{key}.json")
    return record


def collect_archive(
    work: Path, source: str, url: str, quota: int, records: dict, workers: int
) -> None:
    saved = sum(record["source_download_url"] == url for record in records.values())
    if saved >= quota:
        return
    print(
        f"{source}: {saved} cached, {quota - saved} requested from {url}",
        flush=True,
    )
    with RemoteZipReader(url) as reader, ZipFile(reader) as archive:
        if source == "crop":
            choices = crop_options(reader, archive, records, workers)
        else:
            identify = side_metadata if source == "side" else flight_metadata
            choices = [
                (entry, metadata)
                for entry in archive.infolist()
                if asset_id(url, entry.filename) not in records
                and (metadata := identify(entry)) is not None
            ]
            if source == "side":
                # Sample across orchard blocks instead of starting with the first tree.
                choices.sort(key=lambda choice: asset_id(url, choice[0].filename))
            else:
                rank = {key: i for i, key in enumerate(FLIGHT_ORDER)}
                choices.sort(
                    key=lambda choice: (
                        rank.get(
                            (
                                str(choice[1]["capture_year"]),
                                str(choice[1]["flight_altitude_m"]),
                            ),
                            len(rank),
                        ),
                        choice[0].header_offset,
                    )
                )

        # Reserve a small batch so an interrupted or short pilot avoids unnecessary transfers.
        while saved < quota and choices:
            count = min(quota - saved, 100)
            batch, choices = choices[:count], choices[count:]
            metadata_by_name = {entry.filename: metadata for entry, metadata in batch}
            for name, raw in reader.members(
                archive, [entry for entry, _ in batch], workers
            ):
                key = asset_id(url, name)
                record = save_candidate(
                    work, key, source, url, name, raw, metadata_by_name[name]
                )
                if record is not None:
                    records[key] = record
                    saved += 1
            print(f"{source}: {saved}/{quota} cached", flush=True)


def collect(work: Path, limit: int, view: str, workers: int) -> None:
    (work / "candidates").mkdir(parents=True, exist_ok=True)
    records = read_records(work)
    if view in {"both", "aerial"}:
        crop_target = limit * 2 // 5
        collect_archive(work, "crop", CROPS_URL, crop_target, records, workers)
        crop_count = sum(record["source"] == "crop" for record in records.values())
        collect_archive(
            work, "flight", FLOWERING_URL, limit - crop_count, records, workers
        )
    if view in {"both", "side"}:
        per_archive, remainder = divmod(limit, len(SIDE_ARCHIVES))
        for index, name in enumerate(SIDE_ARCHIVES):
            url = f"{HF_DATASET}/resolve/{HF_REVISION}/{name}"
            collect_archive(
                work, "side", url, per_archive + (index < remainder), records, workers
            )
    totals = Counter(record["view"] for record in records.values())
    print(f"Candidates: {totals['aerial']} aerial, {totals['side']} side")


def decisions(work: Path) -> dict[str, str]:
    review = work / "review.csv"
    if not review.exists():
        return {}
    rows = {}
    with review.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None or not {"image_id", "decision"}.issubset(
            reader.fieldnames
        ):
            raise ValueError("review.csv requires image_id and decision columns")
        for row in reader:
            key = row["image_id"]
            decision = (row["decision"] or "").strip().lower()
            if key in rows or decision not in {"", "accept", "reject"}:
                raise ValueError(
                    f"Duplicate ID or invalid decision in review.csv: {key}"
                )
            rows[key] = decision
    return rows


def review(work: Path) -> None:
    records = read_records(work)
    if not records:
        raise ValueError("Run collect before preparing the review.")
    prior = decisions(work)
    pending = []
    with TemporaryDirectory(dir=work, prefix=".review-") as temp:
        staged_csv = Path(temp) / "review.csv"
        with staged_csv.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=REVIEW_FIELDS)
            writer.writeheader()
            for key, record in records.items():
                decision = prior.get(key, "")
                writer.writerow(
                    {
                        "image_id": key,
                        "view": record["view"],
                        "image_path": record["image_path"],
                        "decision": decision,
                    }
                )
                if not decision:
                    pending.append(record)
        staged_csv.replace(work / "review.csv")

    sheets = work / "sheets"
    sheets.mkdir(exist_ok=True)
    for existing in sheets.glob("sheet-*.jpg"):
        existing.unlink()
    pending.sort(key=lambda record: (record["view"], record["archive_member"]))
    for offset in range(0, len(pending), 60):
        page = pending[offset : offset + 60]
        canvas = Image.new("RGB", (1200, ((len(page) + 5) // 6) * 99), "white")
        labels = ImageDraw.Draw(canvas)
        for index, record in enumerate(page):
            x, y = index % 6 * 200, index // 6 * 99
            with Image.open(work / record["image_path"]) as image:
                thumb = ImageOps.contain(image, (192, 78))
                canvas.paste(thumb, (x, y))
            labels.text((x + 2, y + 79), record["image_id"], fill="black")
        canvas.save(sheets / f"sheet-{offset // 60 + 1:03}.jpg", quality=90)
    print(f"Review {len(pending)} undecided candidates in {work / 'review.csv'}")


def publish(work: Path, output: Path, target: int) -> None:
    records = read_records(work)
    selected = []
    counts: Counter[str] = Counter()
    hashes = set()
    approved = decisions(work)
    if approved.keys() - records.keys():
        raise ValueError("review.csv refers to missing candidates")
    # Keep original UAV photographs ahead of the cropped aerial images.
    ordered = sorted(records.values(), key=lambda record: record["source"] == "crop")
    for record in ordered:
        key, view, digest = record["image_id"], record["view"], record["sha256"]
        if approved.get(key) != "accept" or counts[view] >= target or digest in hashes:
            continue
        counts[view] += 1
        hashes.add(digest)
        selected.append(record)
    if counts != {"aerial": target, "side": target}:
        raise ValueError(
            f"Need {target} approved unique images per view. Found {dict(counts)}."
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    with TemporaryDirectory(dir=output.parent, prefix=".apple-export-") as temp:
        stage = Path(temp) / "dataset"
        stage.mkdir()
        exported = []
        for record in selected:
            relative = Path("images") / record["view"] / f"{record['image_id']}.jpg"
            target_path = stage / relative
            target_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(work / record["image_path"], target_path)
            with target_path.open("rb") as image:
                if hashlib.file_digest(image, "sha256").hexdigest() != record["sha256"]:
                    raise ValueError(
                        f"Image changed after collection: {record['image_id']}"
                    )
            exported_record = {**record, "file_path": relative.as_posix()}
            del exported_record["image_path"]
            exported.append(exported_record)

        used = Counter(record["source"] for record in selected)
        manifest = {
            "schema_version": 1,
            "dataset": "apple-tree-viewpoints",
            "counts": dict(counts),
            "source_counts": dict(used),
            "images": exported,
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        credits = [
            "# Apple tree image credits",
            "",
            "Keep the source, author, license link, and modification notices when sharing.",
            "The manifest records the source archive member, license, and image modifications.",
            "",
        ]
        for source, count in used.items():
            details = ATTRIBUTION[source]
            authors = ", ".join(details["authors"])
            publisher = f" ({details['publisher']})" if "publisher" in details else ""
            credits.append(
                f"- [{details['title']}]({details['source_url']}). {authors}{publisher}. "
                f"{count} images. [CC BY 4.0]({LICENSE_URL})."
            )
        (stage / "ATTRIBUTION.md").write_text(
            "\n".join(credits) + "\n", encoding="utf-8"
        )
        files = sorted(path for path in stage.rglob("*") if path.is_file())
        archive_path = stage / "apple-tree-dataset.zip"
        with ZipFile(archive_path, "w", ZIP_STORED) as archive:
            for path in files:
                archive.write(path, path.relative_to(stage))
        with ZipFile(archive_path) as archive:
            if damaged := archive.testzip():
                raise ValueError(f"ZIP integrity check failed: {damaged}")
        stage.rename(output)
    print(f"Published {target} images per view to {output / archive_path.name}")


def positive_int(value: str) -> int:
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("Expected a positive integer")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="data-harvest-apples", description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("runs/apple-work"))
    commands = parser.add_subparsers(required=True, dest="command")
    download = commands.add_parser(
        "collect", help="Download candidate images and metadata"
    )
    download.add_argument(
        "--limit", type=positive_int, default=1300, help="Candidates per view"
    )
    download.add_argument("--view", choices=["both", "aerial", "side"], default="both")
    download.add_argument("--workers", type=int, choices=range(1, 11), default=4)
    commands.add_parser(
        "review", help="Prepare contact sheets and the manual review CSV"
    )
    package = commands.add_parser("publish", help="Export the reviewed dataset and ZIP")
    package.add_argument(
        "--target", type=positive_int, default=1000, help="Accepted images per view"
    )
    package.add_argument("--output", type=Path, default=Path("runs/apple-tree-export"))
    args = parser.parse_args(argv)
    try:
        if args.command == "collect":
            collect(args.work, args.limit, args.view, args.workers)
        elif args.command == "review":
            review(args.work)
        else:
            publish(args.work, args.output, args.target)
    except (OSError, ValueError, BadZipFile) as error:
        print(f"Apple image workflow failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
