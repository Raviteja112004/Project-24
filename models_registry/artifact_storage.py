import logging
import tarfile
import tempfile
import zlib
from pathlib import PurePosixPath

from django.conf import settings
from django.core.files import File
from rest_framework.exceptions import ValidationError

logger = logging.getLogger(__name__)


def _archive_path(member_name):
    if (
        not member_name
        or member_name.startswith("/")
        or "\\" in member_name
        or any(ord(character) < 32 for character in member_name)
    ):
        raise ValidationError("Archive contains an unsafe file path.")

    parts = [part for part in member_name.split("/") if part not in {"", "."}]
    if not parts or ".." in parts:
        raise ValidationError("Archive contains an unsafe file path.")
    return PurePosixPath(*parts)


def _cleanup_uploaded_objects(storage, names):
    for name in names:
        try:
            storage.delete(name)
        except Exception:
            logger.exception("Failed to clean up partially uploaded artifact %s", name)


def store_artifact(storage, uploaded_file, storage_prefix, filename):
    uploaded_names = []
    max_expanded_size = getattr(
        settings,
        "MODEL_ARTIFACT_MAX_EXTRACTED_SIZE",
        2 * 1024 * 1024 * 1024,
    )
    max_archive_files = getattr(settings, "MODEL_ARTIFACT_MAX_ARCHIVE_FILES", 10000)
    max_archive_entries = getattr(
        settings,
        "MODEL_ARTIFACT_MAX_ARCHIVE_ENTRIES",
        20000,
    )

    try:
        if filename.lower().endswith(".tar.gz"):
            uploaded_file.seek(0)
            archive = tarfile.open(fileobj=uploaded_file, mode="r|gz")
            total_size = 0
            file_count = 0
            entry_count = 0
            seen_paths = set()
            directory_paths = set()

            with archive:
                for member in archive:
                    entry_count += 1
                    if entry_count > max_archive_entries:
                        raise ValidationError(
                            "Archive contains too many entries."
                        )
                    if member.isdir() and member.name in {".", "./"}:
                        continue
                    path = _archive_path(member.name)
                    if member.isdir():
                        if path in seen_paths:
                            raise ValidationError(
                                "Archive contains conflicting file paths."
                            )
                        directory_paths.add(path)
                        continue
                    if not member.isfile():
                        raise ValidationError(
                            "Archives may contain only regular files and directories."
                        )
                    if path in seen_paths or path in directory_paths:
                        raise ValidationError(
                            "Archive contains duplicate or conflicting file paths."
                        )
                    if any(parent in seen_paths for parent in path.parents):
                        raise ValidationError(
                            "Archive contains conflicting file paths."
                        )

                    file_count += 1
                    total_size += member.size
                    if file_count > max_archive_files:
                        raise ValidationError(
                            "Archive contains too many files."
                        )
                    if member.size <= 0 or total_size > max_expanded_size:
                        raise ValidationError(
                            "Archive is empty or exceeds the extracted size limit."
                        )

                    source = archive.extractfile(member)
                    if source is None:
                        raise ValidationError("Archive contains an unreadable file.")

                    with tempfile.SpooledTemporaryFile(
                        max_size=8 * 1024 * 1024,
                        mode="w+b",
                    ) as extracted_file:
                        copied_size = 0
                        while chunk := source.read(1024 * 1024):
                            extracted_file.write(chunk)
                            copied_size += len(chunk)
                        if copied_size != member.size:
                            raise ValidationError(
                                "Archive contains a truncated file."
                            )
                        extracted_file.seek(0)
                        storage_name = storage.save(
                            f"{storage_prefix}/{path.as_posix()}",
                            File(extracted_file, name=path.name),
                        )
                    uploaded_names.append(storage_name)
                    seen_paths.add(path)
                    directory_paths.update(path.parents)

            if not uploaded_names:
                raise ValidationError("Archive contains no model files.")
        else:
            uploaded_file.seek(0)
            uploaded_names.append(
                storage.save(
                    f"{storage_prefix}/model.onnx",
                    uploaded_file,
                )
            )
    except ValidationError:
        _cleanup_uploaded_objects(storage, uploaded_names)
        raise
    except (tarfile.TarError, EOFError, zlib.error) as error:
        _cleanup_uploaded_objects(storage, uploaded_names)
        raise ValidationError("The .tar.gz archive is invalid or corrupted.") from error
    except Exception:
        _cleanup_uploaded_objects(storage, uploaded_names)
        raise

    bucket = settings.MODEL_ARTIFACT_BUCKET_NAME
    return f"s3://{bucket}/{storage_prefix}/", uploaded_names


def delete_artifact_prefix(storage, storage_uri):
    bucket, separator, prefix = storage_uri[5:].partition("/")
    if (
        not storage_uri.startswith("s3://")
        or not separator
        or bucket != storage.bucket_name
        or not prefix
    ):
        raise ValueError("Artifact URI does not point to the configured bucket.")

    def delete_directory(directory):
        subdirectories, filenames = storage.listdir(directory)
        for filename in filenames:
            storage.delete(f"{directory}/{filename}")
        for subdirectory in subdirectories:
            delete_directory(f"{directory}/{subdirectory}")

    delete_directory(prefix.rstrip("/"))
