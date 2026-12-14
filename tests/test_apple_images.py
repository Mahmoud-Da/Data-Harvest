import csv
import io
import json
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image

from data_harvest import apple_images
from data_harvest.remote_zip import RemoteZipReader


def test_apple_collection_review_and_zip(tmp_path, monkeypatch):
    color = Image.new("RGB", (120, 80), "green")
    aerial = io.BytesIO()
    color.save(aerial, format="JPEG")
    side = io.BytesIO()
    Image.new("RGB", (60, 100), "red").save(side, format="BMP")
    archives = {}
    for url, name, photo in (
        (
            apple_images.FLOWERING_URL,
            "source/01_UAV images/data2019/10m/frame.jpg",
            aerial,
        ),
        (
            f"{apple_images.HF_DATASET}/resolve/{apple_images.HF_REVISION}/MRQ_20210712.zip",
            "MRQ_20210712_001_BL01_L_RGB10.bmp",
            side,
        ),
    ):
        buffer = io.BytesIO()
        with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
            archive.writestr(name, photo.getvalue())
        archives[url] = buffer.getvalue()

    def serve_range(self, header):
        data = archives[self.url]
        first, last = header.removeprefix("bytes=").split("-")
        start = int(first) if first else max(0, len(data) - int(last))
        end = int(last) + 1 if first else len(data)
        return start, len(data), data[start:end]

    monkeypatch.setattr(RemoteZipReader, "fetch", serve_range)
    work = tmp_path / "review"
    output = tmp_path / "export"
    command = ["--work", str(work)]
    assert apple_images.main([*command, "collect", "--limit", "1"]) == 0
    assert apple_images.main([*command, "collect", "--limit", "1"]) == 0
    assert apple_images.main([*command, "review"]) == 0
    package = [*command, "publish", "--target", "1", "--output", str(output)]
    assert apple_images.main(package) == 1
    assert not output.exists()

    review_path = work / "review.csv"
    with review_path.open() as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 2
    for row in rows:
        row["decision"] = "accept"
    with review_path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=apple_images.REVIEW_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    assert apple_images.main([*command, "review"]) == 0
    assert apple_images.main(package) == 0
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["counts"] == {"aerial": 1, "side": 1}
    with ZipFile(output / "apple-tree-dataset.zip") as package_zip:
        for record in manifest["images"]:
            filename = record["file_path"]
            local = work / "candidates" / f"{record['image_id']}.jpg"
            assert package_zip.read(filename) == local.read_bytes()
            assert package_zip.getinfo(filename).compress_type == ZIP_STORED
            assert record["license"] == "CC BY 4.0"
            assert record["archive_member"]


def test_crop_filter_uses_apple_mask_class(tmp_path, monkeypatch):
    archives = {}
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for label in (2, 3):
            mask = Image.new("P", (110, 110), label)
            mask.putpalette([x for value in range(256) for x in (value, value, value)])
            raw = io.BytesIO()
            mask.save(raw, format="PNG")
            prefix = "source/Original Images/20m/"
            archive.writestr(
                f"{prefix}SegmentationClassPNG/{label}.png", raw.getvalue()
            )
            archive.writestr(f"{prefix}PNGImages/{label}.png", b"placeholder")
    archives[apple_images.CROPS_URL] = buffer.getvalue()

    def serve_range(self, header):
        data = archives[self.url]
        first, last = header.removeprefix("bytes=").split("-")
        start = int(first) if first else max(0, len(data) - int(last))
        end = int(last) + 1 if first else len(data)
        return start, len(data), data[start:end]

    monkeypatch.setattr(RemoteZipReader, "fetch", serve_range)
    with RemoteZipReader(apple_images.CROPS_URL) as reader, ZipFile(reader) as archive:
        [(entry, metadata)] = apple_images.crop_options(reader, archive, {}, workers=1)
    assert entry.filename.endswith("/3.png")
    assert metadata["source_mask_apple_pixels"] == 12_100
