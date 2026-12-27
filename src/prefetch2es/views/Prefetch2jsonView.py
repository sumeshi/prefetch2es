# coding: utf-8
import sys

from prefetch2es.models.MultiprocessingUtils import cli_workers, multiprocessing_message
from prefetch2es.views.BaseView import BaseView
from prefetch2es.models.Prefetch2es import get_prefetch_files
from prefetch2es.presenters.Prefetch2jsonPresenter import Prefetch2jsonPresenter


class Prefetch2jsonView(BaseView):

    def __init__(self):
        super().__init__()
        self.define_options()
        self.args = self._parse_worker_args()

    def define_options(self):
        self.parser.description = (
            "Automatically use up to 4 workers for at least 256 Prefetch files. "
            "Use -j 1 for serial output."
        )
        self._define_json_options()
        self.parser.add_argument(
            "prefetch_file",
            type=str,
            help="Input Windows Prefetch file (.pf) or directory.",
        )

    def run(self):
        view = self
        input_diagnostics = []
        input_files = get_prefetch_files(
            [self.args.prefetch_file], input_diagnostics
        )
        view.log(f"Converting {self.args.prefetch_file}.", self.args.quiet)

        workers = cli_workers(
            self.args.workers, self.args.multiprocess, auto=len(input_files) >= 256
        )
        if workers > 1:
            limit = min(workers, len(input_files))
            self.log(multiprocessing_message(limit), self.args.quiet)

        if self.args.timeline:
            view.log("Timeline analysis mode enabled", self.args.quiet)

        Prefetch2jsonPresenter(
            input_path=self.args.prefetch_file,
            output_path=self.args.output_file,
            is_quiet=self.args.quiet,
            workers=workers,
            chunk_size=self.args.size,
            timeline_mode=self.args.timeline,
            tags=self.args.tags,
            output_format=self.args.format,
            input_files=input_files,
            input_diagnostics=input_diagnostics,
        ).export_json()

        view.log("Conversion completed successfully.", self.args.quiet)


def entry_point():
    try:
        BaseView.run_entry_point(Prefetch2jsonView)
    except Exception as error:
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    entry_point()
