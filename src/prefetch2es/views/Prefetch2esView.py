# coding: utf-8
import sys
from typing import List
from pathlib import Path

from prefetch2es.models.MultiprocessingUtils import cli_workers, multiprocessing_message
from prefetch2es.views.BaseView import BaseView
from prefetch2es.models.Prefetch2es import get_prefetch_files
from prefetch2es.presenters.Prefetch2esPresenter import Prefetch2esPresenter


class Prefetch2esView(BaseView):

    def __init__(self):
        super().__init__()
        self.define_options()
        self.args = self._parse_worker_args()

    def define_options(self):
        self.parser.description = (
            "Parse serially by default. Use -m or -j N to parallelize parsing, "
            "keeping Elasticsearch requests in order."
        )
        self._define_elasticsearch_options("prefetch2es")
        self.parser.add_argument(
            "prefetch_files",
            nargs="+",
            type=str,
            help="Input Prefetch files (.pf) or directories containing them.",
        )

    def __list_prefetch_files(self, prefetch_files: List[str]) -> List[Path]:
        self.input_diagnostics = []
        return get_prefetch_files(prefetch_files, self.input_diagnostics)

    def run(self):
        view = self
        prefetch_files = self.__list_prefetch_files(self.args.prefetch_files)

        workers = cli_workers(self.args.workers, self.args.multiprocess)
        if workers > 1:
            limit = min(workers, len(prefetch_files))
            self.log(multiprocessing_message(limit), self.args.quiet)

        if self.args.timeline:
            view.log("Timeline analysis mode enabled", self.args.quiet)

        for prefetch_file in prefetch_files:
            view.log(f"Importing {prefetch_file}...", self.args.quiet)

        Prefetch2esPresenter(
            input_path=prefetch_files,
            **self._elasticsearch_options(),
            is_quiet=self.args.quiet,
            workers=workers,
            chunk_size=int(self.args.size),
            logger=self.log,
            timeline_mode=self.args.timeline,
            tags=self.args.tags,
            input_diagnostics=self.input_diagnostics,
        ).bulk_import()

        view.log("Import completed successfully.", self.args.quiet)


def entry_point():
    try:
        BaseView.run_entry_point(Prefetch2esView)
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    entry_point()
