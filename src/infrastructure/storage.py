from minio import Minio
from src.domain.ports import IStorageService
import io
import os
import zipfile

# OOXML (.xlsx) is a zip archive. A small, highly-compressible file (e.g. a repeated
# shared-strings table) can pass a compressed-upload-size cap yet expand far past
# available memory once parsed — the classic zip-bomb shape (security review
# 2026-07-12 §3.5). zipfile reads each entry's uncompressed size from the archive's
# central directory without inflating it, so this check is cheap regardless of how
# large the bomb actually is.
MAX_DECOMPRESSED_BYTES = int(os.environ.get("EXCEL_MAX_DECOMPRESSED_BYTES", 200 * 1024 * 1024))
MAX_DOWNLOAD_BYTES = int(os.environ.get("EXCEL_MAX_FILE_SIZE", 20 * 1024 * 1024))
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
if MAX_DOWNLOAD_BYTES <= 0:
    raise ValueError("EXCEL_MAX_FILE_SIZE must be positive")


class DownloadSizeExceeded(Exception):
    pass


class DecompressedSizeExceeded(Exception):
    pass


def guard_decompressed_size(content: bytes, limit: int = MAX_DECOMPRESSED_BYTES) -> None:
    if not zipfile.is_zipfile(io.BytesIO(content)):
        return

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        total = sum(entry.file_size for entry in archive.infolist())

    if total > limit:
        raise DecompressedSizeExceeded(
            f"archive would decompress to {total} bytes, exceeding the {limit}-byte limit"
        )


class MinioStorage(IStorageService):
    def __init__(self, client: Minio, bucket: str):
        self.client = client
        self.bucket = bucket

    def download_file(self, storage_id: str) -> bytes:
        response = None
        try:
            response = self.client.get_object(self.bucket, storage_id)
            chunks = []
            total = 0
            while True:
                chunk = response.read(min(DOWNLOAD_CHUNK_BYTES, MAX_DOWNLOAD_BYTES + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise DownloadSizeExceeded("stored file exceeds the upload size limit")
                chunks.append(chunk)
            content = b"".join(chunks)
        finally:
            if response is not None:
                response.close()
                response.release_conn()

        guard_decompressed_size(content)
        return content