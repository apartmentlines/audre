"""Recognize the published discussion schema shared by built-in source readers."""

from __future__ import annotations

from audre.domain.contracts import JsonObject


class DiscussionSchema:
    """Verify field meaning before either display or classification uses a payload."""

    @staticmethod
    def supports(schema: JsonObject, *, misplaced_namespace: bool = False) -> bool:
        """Require the declared starter field structure, including nullable text."""
        properties = schema.get("properties")
        required = schema.get("required")
        if schema.get("type") != "object" or not isinstance(properties, dict):
            return False
        if not isinstance(required, list) or not all(
            name in required for name in ("id", "node_type", "kind", "content")
        ):
            return False
        for name, expected in (
            ("id", {"type": "string"}),
            ("node_type", {"enum": ["post", "comment"]}),
            ("kind", {"enum": ["post", "comment", "reply"]}),
            ("content", {"type": ["string", "null"]}),
        ):
            definition = properties.get(name)
            if name == "node_type" and definition is None and misplaced_namespace:
                definition = schema.get(name)
            if not isinstance(definition, dict) or any(
                definition.get(key) != value for key, value in expected.items()
            ):
                return False
        author = properties.get("author")
        if author is None:
            return True
        if not isinstance(author, dict) or author.get("type") != "object":
            return False
        author_properties = author.get("properties")
        if not isinstance(author_properties, dict):
            return False
        return all(
            field not in author_properties
            or author_properties[field] == {"type": ["string", "null"]}
            for field in ("name", "url")
        )
