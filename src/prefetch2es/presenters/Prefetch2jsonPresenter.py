# coding: utf-8
from functools import partial
from itertools import chain
from pathlib import Path
from typing import Sequence, Union

from .JsonOutput import check_output_path, output_suffix
from .SingleFileOutput import export_records

from prefetch2es.models.Prefetch2es import (
    Prefetch2es,
    get_prefetch_files,
    validate_chunk_size,
)


class Prefetch2jsonPresenter(object):
    def __init__(
        self,
        input_path: str,
        output_path: str,
        is_quiet: bool = False,
        multiprocess: bool = False,
        chunk_size: int = 500,
        timeline_mode: bool = True,
        tags: Union[str, Sequence[str]] = "",
        output_format: str = "json",
        input_files: Sequence[Path] | None = None,
        input_diagnostics: Sequence[dict] = (),
        workers: int | None = None,
    ):
        validate_chunk_size(chunk_size)
        suffix = output_suffix(output_format)
        self.input_path = Path(input_path).resolve()
        self.output_format = output_format
        self.output_path = (
            Path(output_path) if output_path else self.input_path.with_suffix(suffix)
        )
        if (
            not output_path
            and self.output_path == self.input_path
            and self.input_path.is_dir()
        ):
            self.output_path = self.input_path.with_name(self.input_path.name + suffix)
        self.is_quiet = is_quiet
        self.workers = workers
        self.multiprocess = multiprocess if workers is None else workers > 1
        self.chunk_size = chunk_size
        self.timeline_mode = timeline_mode
        self.tags = tags
        self.input_files = input_files
        self.input_diagnostics = input_diagnostics

    def _check_output(self, input_files, input_diagnostics):
        if (
            input_diagnostics
            and self.input_path.is_dir()
            and self.output_path.resolve().is_relative_to(self.input_path)
        ):
            raise ValueError(
                "The output must not be inside an incompletely scanned input directory: "
                f"{self.input_path}"
            )
        sources = chain((self.input_path,), (path.resolve() for path in input_files))
        check_output_path(self.output_path, sources)

    def export_json(self) -> None:
        input_diagnostics = list(self.input_diagnostics)
        input_files = (
            get_prefetch_files([self.input_path], input_diagnostics)
            if self.input_files is None
            else list(self.input_files)
        )
        model = Prefetch2es(input_files, input_diagnostics)
        model.worker_cap = self.workers
        generate = (
            model.gen_timeline_records if self.timeline_mode else model.gen_records
        )
        records = generate(
            tags=self.tags,
            multiprocess=self.multiprocess,
            chunk_size=self.chunk_size,
        )
        export_records(
            self.output_path,
            self.output_format,
            records,
            partial(self._check_output, input_files, input_diagnostics),
            self.is_quiet,
        )
