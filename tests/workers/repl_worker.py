"""Expose a deterministic exclusive-input command for real cmd2 prompt integration tests."""

from __future__ import annotations

from cmd2 import Statement

from audre.cli.shell import AudreShell


class PromptShell(AudreShell):
    """Keep fixture prompts on cmd2's supported public input API."""

    def do_question(self, statement: Statement) -> None:
        """Ask one exclusive question while background event display is suspended."""
        del statement
        answer = self.read_input("EXCLUSIVE-QUESTION: ")
        self.poutput(f"ANSWER:{answer}")


if __name__ == "__main__":
    PromptShell().cmdloop()
