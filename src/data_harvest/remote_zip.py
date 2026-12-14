"""Read selected ZIP members from a server that supports HTTP byte ranges."""

import io
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile, ZipInfo

MIB = 1024 * 1024


class RemoteZipReader(io.RawIOBase):
    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.position = 0
        self.cache_start, self.size, self.cache = self.fetch("bytes=-65536")

    def fetch(self, header: str) -> tuple[int, int, bytes]:
        request = Request(
            self.url,
            headers={"Range": header, "User-Agent": "DataHarvest/0.1"},
        )
        for attempt in range(4):
            try:
                with urlopen(request, timeout=45) as response:
                    content_range = re.fullmatch(
                        r"bytes (\d+)-(\d+)/(\d+)",
                        response.headers.get("Content-Range", ""),
                    )
                    if response.status != 206 or content_range is None:
                        raise ValueError(
                            f"Server did not honor a byte range for {self.url}"
                        )
                    start, end, size = map(int, content_range.groups())
                    length = end - start + 1
                    if not (0 <= start <= end < size and length <= 64 * MIB):
                        raise ValueError(f"Invalid archive range for {self.url}")
                    data = response.read(length + 1)
                    if len(data) != length:
                        raise OSError(f"Incomplete byte range for {self.url}")
                    return start, size, data
            except OSError as error:
                if attempt == 3:
                    raise
                delay = 2**attempt
                if isinstance(error, HTTPError):
                    if error.code < 500 and error.code not in {408, 429}:
                        raise
                    retry_after = error.headers.get("Retry-After", "")
                    if retry_after.isdigit():
                        delay = max(delay, int(retry_after))
                time.sleep(delay)
        raise AssertionError("Unreachable")

    def _range(self, start: int, end: int) -> bytes:
        offset, size, data = self.fetch(f"bytes={start}-{end - 1}")
        if (offset, size, len(data)) != (start, self.size, end - start):
            raise ValueError(f"Unexpected byte range for {self.url}")
        return data

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence not in {io.SEEK_SET, io.SEEK_CUR, io.SEEK_END}:
            raise ValueError("Invalid seek origin")
        position = (0, self.position, self.size)[whence] + offset
        if position < 0:
            raise OSError("Cannot seek before the beginning of the archive")
        self.position = position
        return position

    def read(self, size: int = -1) -> bytes:
        start = self.position
        end = self.size if size < 0 else min(self.size, start + size)
        if start >= end:
            return b""
        if not (
            self.cache_start <= start and end <= self.cache_start + len(self.cache)
        ):
            self.cache = self._range(
                start, min(self.size, max(end, start + 512 * 1024))
            )
            self.cache_start = start
        self.position = end
        return self.cache[start - self.cache_start : end - self.cache_start]

    def members(self, archive: ZipFile, entries: list[ZipInfo], workers: int):
        """Prefetch neighboring files in bounded batches. ZipFile checks each member's CRC."""
        by_offset = sorted(archive.infolist(), key=lambda entry: entry.header_offset)
        offsets = [entry.header_offset for entry in by_offset]
        ends = dict(zip(offsets, offsets[1:] + [self.size]))
        groups: list[list[ZipInfo]] = []
        for entry in sorted(entries, key=lambda item: item.header_offset):
            if entry.file_size > 32 * MIB or entry.compress_size > 32 * MIB:
                raise ValueError(
                    f"Archive image exceeds the size limit: {entry.filename}"
                )
            end = min(
                ends[entry.header_offset],
                entry.header_offset + entry.compress_size + MIB,
            )
            ends[entry.header_offset] = end
            if not groups or (
                entry.header_offset - ends[groups[-1][-1].header_offset] > 12 * MIB
                or end - groups[-1][0].header_offset > 48 * MIB
            ):
                groups.append([])
            groups[-1].append(entry)

        with ThreadPoolExecutor(max_workers=workers) as executor:
            for index in range(0, len(groups), workers):
                window = groups[index : index + workers]
                futures = [
                    executor.submit(
                        self._range,
                        group[0].header_offset,
                        ends[group[-1].header_offset],
                    )
                    for group in window
                ]
                for group, future in zip(window, futures, strict=True):
                    self.cache = future.result()
                    self.cache_start = group[0].header_offset
                    for entry in group:
                        yield entry.filename, archive.read(entry)
