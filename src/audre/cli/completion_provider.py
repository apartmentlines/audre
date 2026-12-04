"""Define the shell capabilities used by argument completion callbacks."""

from __future__ import annotations

from typing import Protocol

from cmd2 import Choices


class CompletionProvider(Protocol):
    """Supply completion values independently of command parser construction."""

    def completion_names(
        self, category: str, tokens: dict[str, list[str]], *, historical: bool = False
    ) -> Choices:
        """Return configured or retained values for the selected category."""
        ...

    def edit_choices(self, tokens: dict[str, list[str]]) -> Choices:
        """Return editable configuration files for the selected installation."""
        ...
