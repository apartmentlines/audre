"""Share packaged project artwork across HTTP interfaces and MCP clients."""

from __future__ import annotations

from base64 import b64encode
from pathlib import Path

from flask import Blueprint


class Branding:
    """Locate the canonical logo assets independently of the working directory."""

    directory: Path = Path(__file__).parent / "assets" / "brand"

    @classmethod
    def blueprint(cls) -> Blueprint:
        """Serve only the artwork directory from either Flask application."""
        return Blueprint(
            "branding", __name__, static_folder=str(cls.directory), static_url_path="/assets/brand"
        )

    @classmethod
    def icon_uri(cls) -> str:
        """Embed the PNG mark for MCP clients without an additional HTTP request."""
        encoded = b64encode((cls.directory / "logo.png").read_bytes()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
