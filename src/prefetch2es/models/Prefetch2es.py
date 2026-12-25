# coding: utf-8
import sys
import os
import stat
from datetime import datetime
from pathlib import Path
from typing import List, Generator, Iterable, Union, Sequence
from functools import partial


import pyscca

from .ExtractionUtils import (
    PartialExtractionError,
    build_tags,
    display_filesystem_path,
    validate_chunk_size,
)
from .MultiprocessingUtils import SafeMultiprocessingMixin

FILETIME_ZERO = datetime(1601, 1, 1, 0, 0, 0)


def normalize_tags(tags: Union[str, Sequence[str], None]) -> List[str]:
    return build_tags(tags, "prefetch")


def _format_filetime(value: datetime, ticks: int) -> str:
    # pyscca validates the calendar date, but datetime drops the 100 ns digit.
    # Preserve the native representation of a zero volume creation time.
    if ticks == 0:
        return FILETIME_ZERO.isoformat() + "Z"
    return f"{value.isoformat(timespec='seconds')}.{ticks % 10_000_000:07d}Z"


def _last_run_slots(
    p: pyscca.file, diagnostics: List[dict] | None = None
) -> List[tuple[int, str]]:
    """Keep physical slot numbers even when earlier slots are empty or corrupt."""
    times = []
    for i in range(8):
        try:
            value = p.get_last_run_time(i)
        except OSError:
            break
        except (ValueError, OverflowError) as error:
            if diagnostics is None:
                raise
            diagnostic = {
                "stage": "last_run_time",
                "timestamp_index": i,
                "error": f"{type(error).__name__}: {error}",
            }
            try:
                diagnostic["raw"] = p.get_last_run_time_as_integer(i)
            except (AttributeError, OSError, ValueError, OverflowError):
                pass
            diagnostics.append(diagnostic)
            continue
        if value is None:
            continue
        ticks = p.get_last_run_time_as_integer(i)
        if ticks:
            times.append((i, _format_filetime(value, ticks)))
    return times


def safe_last_run_times(
    p: pyscca.file, diagnostics: List[dict] | None = None
) -> List[str]:
    """Read available last-run timestamps without trusting run_count."""
    return [timestamp for _, timestamp in _last_run_slots(p, diagnostics)]


def _normalize_unicode(value, diagnostics, source_file, field, index=None, key=None):
    """Escape invalid code units and retain their exact UTF-16 representation."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as error:
            if index is not None:
                field += f"[{index}]"
                if key:
                    field += f".{key}"
            diagnostics.append(
                {
                    "source_file": source_file,
                    "stage": "unicode",
                    "field": field,
                    "utf16le": value.encode("utf-16le", "surrogatepass").hex(),
                    "error": f"{type(error).__name__}: {error}",
                }
            )
            return value.encode("utf-8", "backslashreplace").decode("utf-8")
    return value


def _normalize_strings(items, diagnostics, source_file, field, key=None):
    """Check only source strings. Generated timestamps and hex values are ASCII."""
    for index, item in enumerate(items):
        text = item[key] if key else item
        if text is None or text.isascii():
            continue
        normalized = _normalize_unicode(
            text, diagnostics, source_file, field, index, key
        )
        if key:
            item[key] = normalized
        else:
            items[index] = normalized


def _unicode_originals(diagnostics):
    return [
        {"field": item["field"], "utf16le": item["utf16le"]}
        for item in diagnostics
        if item["stage"] == "unicode"
    ]


def _native_error(source_file, field, error, **location):
    return {
        "source_file": source_file,
        "stage": "native_metadata",
        "field": field,
        **location,
        "error": f"{type(error).__name__}: {error}",
    }


def _prepare_metrics(p, diagnostics, source_file):
    metrics = []
    for index, metric in enumerate(p.file_metrics_entries):
        try:
            filename = metric.filename
        except OSError as error:
            filename = None
            diagnostics.append(
                _native_error(
                    source_file, f"metrics[{index}].filename", error, metric_index=index
                )
            )
        # v17 (XP and Server 2003) has no file reference field.
        reference = metric.file_reference
        metrics.append(
            {
                "filename": filename,
                "file_reference": None if reference is None else hex(reference).upper(),
            }
        )
    return metrics


def _prepare_volumes(p, diagnostics, source_file):
    """Retain readable volume metadata when an individual getter fails."""
    volumes = []
    for index, volume in enumerate(p.volumes):
        try:
            creation_time = _format_filetime(
                volume.get_creation_time(), volume.get_creation_time_as_integer()
            )
        except (ValueError, OverflowError) as error:
            creation_time = None
            diagnostic = {
                "source_file": source_file,
                "stage": "volume_creation_time",
                "volume_index": index,
                "error": f"{type(error).__name__}: {error}",
            }
            try:
                diagnostic["raw"] = volume.get_creation_time_as_integer()
            except (AttributeError, OSError, ValueError, OverflowError):
                pass
            diagnostics.append(diagnostic)
        try:
            path = volume.device_path
        except OSError as error:
            path = None
            diagnostics.append(
                _native_error(
                    source_file, f"volumes[{index}].path", error, volume_index=index
                )
            )
        volumes.append(
            {
                "path": path,
                "creation_time": creation_time,
                "serial_number": format(volume.serial_number, "x").upper(),
            }
        )
    return volumes


def process_prefetch_file(filepath: Path, tags: Union[str, Sequence[str]] = "") -> dict:
    """Process a single prefetch file and return its data.

    Args:
        filepath (Path): Path to the prefetch file

    Returns:
        dict: Prefetch file data
    """
    p = pyscca.file()
    with filepath.open(mode="rb") as file_object:
        try:
            p.open_file_object(file_object)
            # Parse tags from comma-separated string
            base_tags = normalize_tags(tags)
            diagnostics = []
            last_exec_times = safe_last_run_times(p, diagnostics)
            for diagnostic in diagnostics:
                diagnostic["source_file"] = str(filepath)

            record = {
                "name": p.executable_filename,
                "filenames": [name for name in p.filenames],
                "exec_count": p.run_count,
                "last_exec_times": last_exec_times,
                "format_version": p.format_version,
                "prefetch_hash": format(p.prefetch_hash, "x").upper(),
                "number_of_volumes": p.number_of_volumes,
                "number_of_filenames": p.number_of_filenames,
                "number_of_file_metrics_entries": p.number_of_file_metrics_entries,
                "metrics": _prepare_metrics(p, diagnostics, str(filepath)),
                "volumes": _prepare_volumes(p, diagnostics, str(filepath)),
                "source_file": str(filepath),
                "tags": base_tags,
            }
            source_file, _ = display_filesystem_path(str(filepath))
            record["name"] = _normalize_unicode(
                record["name"], diagnostics, source_file, "name"
            )
            _normalize_strings(
                record["filenames"], diagnostics, source_file, "filenames"
            )
            _normalize_strings(
                record["metrics"], diagnostics, source_file, "metrics", "filename"
            )
            _normalize_strings(
                record["volumes"], diagnostics, source_file, "volumes", "path"
            )
            record["source_file"] = _normalize_unicode(
                record["source_file"], diagnostics, source_file, "source_file"
            )
            _normalize_strings(base_tags, diagnostics, source_file, "tags")
            originals = _unicode_originals(diagnostics)
            if originals:
                record["invalid_unicode"] = originals
            for diagnostic in diagnostics:
                diagnostic["source_file"] = source_file
            if diagnostics:
                raise PartialExtractionError(diagnostics, records=[record])
            return record
        finally:
            p.close()


def process_prefetch_file_timeline(
    filepath: Path, tags: Union[str, Sequence[str]]
) -> List[dict]:
    """Process a single prefetch file and return its timeline data.

    Args:
        filepath (Path): Path to the prefetch file
        tags (str): Additional tags for timeline records (comma-separated)

    Returns:
        List[dict]: Timeline-formatted prefetch file data.
    """
    p = pyscca.file()
    with filepath.open(mode="rb") as file_object:
        try:
            p.open_file_object(file_object)
            # Parse tags from comma-separated string
            base_tags = normalize_tags(tags)
            diagnostics = []
            slots = _last_run_slots(p, diagnostics)
            display_source, _ = display_filesystem_path(str(filepath))
            if not slots:
                if diagnostics:
                    for diagnostic in diagnostics:
                        diagnostic["source_file"] = display_source
                    raise PartialExtractionError(diagnostics, records=[])
                return []

            executable_name = p.executable_filename
            exec_count = p.run_count
            prefetch_hash = format(p.prefetch_hash, "x").upper()
            format_version = p.format_version
            volumes = _prepare_volumes(p, diagnostics, str(filepath))
            metrics = _prepare_metrics(p, diagnostics, str(filepath))
            executable_name = _normalize_unicode(
                executable_name, diagnostics, display_source, "process.name"
            )
            _normalize_strings(
                volumes, diagnostics, display_source, "windows.prefetch.volumes", "path"
            )
            _normalize_strings(
                metrics,
                diagnostics,
                display_source,
                "windows.prefetch.metrics",
                "filename",
            )
            _normalize_strings(base_tags, diagnostics, display_source, "tags")
            source_file = _normalize_unicode(
                str(filepath), diagnostics, display_source, "log.file.path"
            )
            originals = _unicode_originals(diagnostics)
            for diagnostic in diagnostics:
                diagnostic["source_file"] = display_source

            timeline_records = []
            for timestamp_index, exec_time in slots:
                timeline_records.append(
                    {
                        "@timestamp": exec_time,
                        "event": {
                            "action": "prefetch-executed",
                            "category": ["process"],
                            "type": ["start"],
                            "kind": "event",
                            "provider": "prefetch",
                            "module": "windows",
                            "dataset": "windows.prefetch",
                        },
                        "process": {
                            "name": executable_name,
                            "start": exec_time,
                        },
                        "windows": {
                            "prefetch": {
                                "exec_count": exec_count,
                                "timestamp_index": timestamp_index,
                                "hash": {"prefetch": prefetch_hash},
                                "format_version": format_version,
                                "volumes": [volume.copy() for volume in volumes],
                                "metrics": [metric.copy() for metric in metrics],
                            }
                        },
                        "log": {"file": {"path": source_file}},
                        "tags": base_tags,
                    }
                )

            if originals:
                for record in timeline_records:
                    record["windows"]["prefetch"]["invalid_unicode"] = [
                        item.copy() for item in originals
                    ]
            if diagnostics:
                raise PartialExtractionError(diagnostics, records=timeline_records)
            return timeline_records
        finally:
            p.close()


def get_prefetch_files(
    input_paths: Sequence[Union[str, Path]], diagnostics: List[dict] | None = None
) -> List[Path]:
    """Expand usable Prefetch inputs and record paths that cannot be processed."""
    files = []
    seen = set()

    def record_scan_error(error, directory=None):
        if diagnostics is not None:
            diagnostics.append(
                {
                    "source_file": str(directory or error.filename),
                    "error": f"Cannot enumerate input: {error}",
                }
            )

    for input_path in input_paths:
        path = Path(input_path)
        try:
            path = path.resolve()
            mode = path.stat().st_mode
            is_file = stat.S_ISREG(mode)
            is_directory = stat.S_ISDIR(mode)
        except OSError as error:
            record_scan_error(error, path)
            continue
        error_count = len(diagnostics) if diagnostics is not None else 0
        candidates: Iterable[Path]
        if is_file:
            candidates = [path]
        elif is_directory:
            candidates = (
                Path(directory) / name
                for directory, _, names in os.walk(path, onerror=record_scan_error)
                for name in names
                if Path(name).suffix.lower() == ".pf"
            )
        else:
            if diagnostics is not None:
                diagnostics.append(
                    {
                        "source_file": str(path),
                        "error": "Input path does not exist or is not a file/directory.",
                    }
                )
            continue
        found = False
        for candidate in candidates:
            try:
                if not stat.S_ISREG(candidate.stat().st_mode):
                    continue
            except OSError as error:
                record_scan_error(error, candidate.parent)
                continue
            found = True
            resolved = candidate.resolve()
            if resolved not in seen:
                files.append(resolved)
                seen.add(resolved)
        if (
            not found
            and is_directory
            and diagnostics is not None
            and len(diagnostics) == error_count
        ):
            diagnostics.append(
                {"source_file": str(path), "error": "No Prefetch files found."}
            )
    return files


def process_prefetch_task(filepath: Path, tags="", timeline_mode=False):
    """Return one file's records or its serializable processing exception."""
    try:
        records = (
            process_prefetch_file_timeline(filepath, tags)
            if timeline_mode
            else [process_prefetch_file(filepath, tags)]
        )
        return filepath, records, None
    except PartialExtractionError as error:
        return filepath, error.records, error
    except Exception as error:
        return filepath, [], error


class Prefetch2es(SafeMultiprocessingMixin):
    """Prefetch file processor with multiprocessing support"""

    def __init__(
        self,
        input_path: Union[str, Path, Sequence[Path]],
        input_diagnostics: Sequence[dict] = (),
    ) -> None:
        """Initialize Prefetch2es.

        Args:
            input_path: Prefetch file, directory, or already enumerated files.
        """
        self.path = (
            Path(input_path).resolve()
            if isinstance(input_path, (str, Path))
            else list(dict.fromkeys(Path(path).resolve() for path in input_path))
        )
        self.input_diagnostics = list(input_diagnostics)
        self.diagnostics: List[dict] = []
        self.successful_files = 0
        self.generated_records = 0

    def _get_prefetch_files(self) -> List[Path]:
        """Get list of prefetch files to process.

        Returns:
            List[Path]: List of prefetch file paths
        """
        if isinstance(self.path, Path):
            return get_prefetch_files([self.path], self.diagnostics)
        # Keep the discovery snapshot so vanished files fail inside their task.
        return list(self.path)

    def gen_records(
        self,
        multiprocess: bool = False,
        chunk_size: int = 1000,
        tags: Union[str, Sequence[str]] = "",
    ) -> Generator[List[dict], None, None]:
        """Generate prefetch records.

        Args:
            multiprocess (bool): Flag to run multiprocessing.
            chunk_size (int): Maximum documents per output chunk.

        Yields:
            Generator[List[dict], None, None]: Yields List[dict] of prefetch records.
        """
        yield from self._gen_records(
            multiprocess, chunk_size, tags, False
        )

    def gen_timeline_records(
        self,
        multiprocess: bool = False,
        chunk_size: int = 1000,
        tags: Union[str, Sequence[str]] = "",
    ) -> Generator[List[dict], None, None]:
        """Generate timeline-formatted prefetch records.

        Args:
            multiprocess (bool): Flag to run multiprocessing.
            chunk_size (int): Maximum documents per output chunk.
            tags (str): Additional tags for timeline records (comma-separated).

        Yields:
            Generator[List[dict], None, None]: Yields List[dict] of timeline-formatted prefetch records.
        """
        yield from self._gen_records(
            multiprocess, chunk_size, tags, True
        )

    def _gen_records(self, multiprocess, chunk_size, tags, timeline):
        validate_chunk_size(chunk_size)
        self.diagnostics = list(self.input_diagnostics)
        files = self._get_prefetch_files()
        self.successful_files = 0
        self.generated_records = 0
        process = partial(process_prefetch_task, tags=tags, timeline_mode=timeline)

        if multiprocess and len(files) > 1:
            with self.process_results(
                process, files, max_workers=len(files)
            ) as results:
                yield from self._batch_records(results, chunk_size)
        else:
            yield from self._batch_records(
                map(process, files), chunk_size
            )

    def _batch_records(self, results, chunk_size):
        buffer = []
        for diagnostic in self.diagnostics:
            print(
                f"Skipping input {diagnostic['source_file']}: {diagnostic['error']}",
                file=sys.stderr,
            )
        for filepath, records, error in results:
            if error is not None:
                error_text = f"{type(error).__name__}: {error}"
                if isinstance(error, PartialExtractionError):
                    self.diagnostics.extend(error.diagnostics)
                    error_text = "; ".join(
                        (
                            f"volume[{diagnostic['volume_index']}].creation_time"
                            if diagnostic["stage"] == "volume_creation_time"
                            else (
                                diagnostic["field"]
                                if diagnostic["stage"] in ("unicode", "native_metadata")
                                else f"timestamp[{diagnostic['timestamp_index']}]"
                            )
                        )
                        + f": {diagnostic['error']}"
                        for diagnostic in error.diagnostics
                    )
                else:
                    self.diagnostics.append(
                        {"source_file": str(filepath), "error": error_text}
                    )
                message = (
                    f"Error parsing {filepath}: {error_text} "
                    f"({self.successful_files} file(s) parsed successfully, "
                    f"{self.generated_records} record(s) generated)."
                )
                print(message, file=sys.stderr)
                if not isinstance(error, PartialExtractionError):
                    continue
            else:
                self.successful_files += 1
            self.generated_records += len(records)
            for record in records:
                buffer.append(record)
                if len(buffer) == chunk_size:
                    yield buffer
                    buffer = []
        if buffer:
            yield buffer
        if self.diagnostics:
            raise PartialExtractionError(self.diagnostics)
