"""Resolve explicitly supported mounted secret files before settings load."""

import os
import stat


SECRET_KEYS = (
    "DATABASE_URL",
    "REDIS_PASSWORD",
    "MINIO_ACCESS_KEY",
    "MINIO_SECRET_KEY",
)


def load_secret_environment() -> None:
    for key in SECRET_KEYS:
        file_key = f"{key}_FILE"
        path_value = os.environ.get(file_key)
        if path_value is None:
            continue
        if not os.path.isabs(path_value):
            raise ValueError(f"{file_key} must be an absolute path")

        descriptor = os.open(path_value, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as secret_file:
            metadata = os.fstat(secret_file.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError(f"{file_key} must refer to a regular non-symlink file")
            if metadata.st_mode & 0o022:
                raise ValueError(f"{file_key} permissions allow writes by group or others")
            if metadata.st_size > 65_536:
                raise ValueError(f"{file_key} is too large")
            raw_value = secret_file.read(65_537)
        if len(raw_value) > 65_536:
            raise ValueError(f"{file_key} is too large")
        try:
            value = raw_value.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{file_key} must contain UTF-8 text") from None
        if not value or "\0" in value:
            raise ValueError(f"{file_key} is empty or contains a NUL byte")

        os.environ[key] = value
        os.environ.pop(file_key, None)
