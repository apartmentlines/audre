"""Replace a quoted target name as one value when completing it to a canonical URL."""

from __future__ import annotations

from typing import override

from collections.abc import Iterable

from cmd2 import Cmd
from cmd2.pt_utils import Cmd2Completer, pt_filter_style
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document


class TargetCompleter(Completer):
    """Preserve cmd2 completion while allowing whole quoted target-value replacement."""

    def __init__(self, app: Cmd) -> None:
        self.app: Cmd = app
        self.fallback: Cmd2Completer = Cmd2Completer(app)

    @override
    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        """Replace the entire quoted search instead of only its final whitespace-delimited word."""
        line, end = document.text, document.cursor_position
        tokens, raw = self.app.tokens_for_completion(line, end, end)
        if (
            len(tokens) < 4
            or tokens[0] != "data"
            or tokens[1] not in {"show", "clear"}
            or tokens[-2] != "--target"
            or not raw[-1].startswith(("'", '"'))
            or (raw[-1].endswith(raw[-1][0]) and len(raw[-1]) > 1)
        ):
            yield from self.fallback.get_completions(document, complete_event)
            return
        search = tokens[-1]
        matches = self.app.complete(search, line, end - len(search), end)
        for item in matches:
            text = item.text
            if matches.allow_finalization:
                text += raw[-1][0]
                if end == len(line):
                    text += " "
            yield Completion(
                text,
                start_position=-len(search),
                display=pt_filter_style(item.display),
                display_meta=pt_filter_style(item.display_meta),
            )
