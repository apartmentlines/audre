"""Serve a deterministic local showcase for browser tests and visual review."""

from __future__ import annotations

from werkzeug.serving import BaseWSGIServer

from typing import override

from datetime import timedelta
from importlib.resources import files
from threading import Thread
import tomllib
from typing import cast

from flask import Flask
from werkzeug.serving import WSGIRequestHandler, make_server

from audre.config.entities import IdentityResolver
from audre.domain.contracts import (
    CollectedRecord,
    Entity,
    IdentityDefinition,
    JsonObject,
    PresentationBinding,
)
from audre.presentation.registry import PresentationRegistry
from audre.storage.database import Database
from audre.web.address import WebAddress
from audre.web.app import WebApplication, create_app
from .browse_support import BrowseFixture
from .test_presentation import SampleAdapter, SampleProvider


class QuietRequestHandler(WSGIRequestHandler):
    """Keep synthetic request logs out of browser-test output."""

    @override
    def log(self, type: str, message: str, *args: object) -> None:
        """Suppress test-only access logging, including query strings."""


class ReaderServer:
    """Own a live local HTTP server on an OS-selected port with deterministic cleanup."""

    def __init__(self, app: Flask) -> None:
        self.server: BaseWSGIServer = make_server(
            "127.0.0.1", 0, app, threaded=True, request_handler=QuietRequestHandler
        )
        application = cast(WebApplication, app.extensions["audre"])
        application.address = WebAddress("127.0.0.1", self.server.server_port)
        self.origin: str = application.address.origin
        self.thread: Thread = Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        """Start handling requests after the listener has already bound successfully."""
        self.thread.start()

    def close(self) -> None:
        """Stop only the server owned by this fixture and release its listener."""
        self.server.shutdown()
        self.thread.join(timeout=10)
        self.server.server_close()


class WebShowcase:
    """Include source, extension, generic, empty and stored-only browsing states."""

    def __init__(self, database: Database) -> None:
        self.data: BrowseFixture = BrowseFixture(database)
        self.data.entity.display_name = "Neighborhood conversations"
        root = self.data.record(
            "community",
            posted=self.data.now - timedelta(days=1),
            content=(
                "What makes a neighborhood feel like home?\n\n"
                + "We’re collecting ideas for a shared courtyard: comfortable seating, native plants, "
                + "and a place to meet your neighbors. What would you add?"
            ),
        )
        root.payload["author"] = {"name": "Maya Chen", "url": "https://example.test/maya"}
        records = [root]
        for index in range(60):
            child = self.data.record(
                str(index),
                kind="comment",
                parent=root.source_identity,
                posted=self.data.now + timedelta(minutes=index),
                content=[
                    "A little shade makes such a difference on summer afternoons.",
                    "A shared herb garden would be lovely. Happy to help with planting!",
                    "Could we add a bench near the entrance? A quiet place to pause.",
                ][index % 3],
            )
            child.payload["author"] = {"name": ["Jordan", "Sam Rivera", "Alex Morgan"][index % 3]}
            records.append(child)
        deep = self.data.record(
            "deep",
            posted=self.data.now + timedelta(hours=2),
            content="A longer conversation about accessible paths and lighting.",
        )
        records.append(deep)
        parent = deep.source_identity
        for index in range(12):
            child = self.data.record(
                f"deep-{index}",
                kind="reply",
                parent=parent,
                posted=self.data.now + timedelta(hours=2, minutes=index + 1),
                content="Let’s keep the path welcoming for everyone. "
                + ("https://example.test/" + "long-path-" * 120 if index == 11 else ""),
            )
            records.append(child)
            parent = child.source_identity
        self.deep_id: int = len(records)
        self.data.publish(records, empty_target="A target with verified empty feed evidence")
        self.entities: dict[str, Entity] = dict(self.data.entities)
        reddit = BrowseFixture(database)
        reddit.entity = Entity.model_validate(
            tomllib.loads(
                files("audre.config")
                .joinpath("templates/entities/reddit_subreddits.toml")
                .read_text()
            )
        )
        reddit.entities = {reddit.entity.name: reddit.entity}
        reddit.publish(
            [
                reddit.record(
                    "reddit",
                    posted=reddit.now,
                    content="Weekend project ideas\nWhat is everyone building this weekend?",
                )
            ]
        )
        self.entities.update(reddit.entities)
        examples: list[tuple[str, str, JsonObject, PresentationBinding | None]] = [
            (
                "linkedin_updates",
                "Professional updates",
                {
                    "id": "one",
                    "message": "A new chapter: sharing what we learn, one project at a time.",
                    "category": "article",
                },
                PresentationBinding(site="linkedin"),
            ),
            (
                "measurements",
                "Measurements",
                {
                    "id": "one",
                    "reading": 0,
                    "optional": None,
                    "observations": ["north", {"humidity": 42}],
                },
                None,
            ),
            ("field_notes", "Field notes", {"id": "one", "note": "A stored-only namespace"}, None),
        ]
        for name, title, payload, binding in examples:
            entity = Entity(
                name=name,
                display_name=title,
                identity=IdentityDefinition(fields=["id"]),
                payload_schema={
                    "type": "object",
                    "properties": {"id": {"type": "string"}, "message": {"type": "string"}},
                },
                presentation=binding,
            )
            self.data.entities[name] = entity
            record = CollectedRecord(
                entity=name,
                source_identity=IdentityResolver().resolve(entity, payload, "one"),
                target="one",
                retrieved_at=self.data.now,
                payload=payload,
            )
            self.data.publish([record])
            if name != "field_notes":
                self.entities[name] = entity
        self.entities["empty"] = self.data.entity.model_copy(
            update={"name": "empty", "display_name": "Empty collection"}
        )
        registry = PresentationRegistry.builtins()
        registry.adapters.register("sample", SampleAdapter())
        registry.analytics.register("sample_metrics", SampleProvider())
        registry.register_site("linkedin", "sample", "sample_metrics")
        self.app: Flask = create_app(database, self.entities, registry=registry)
