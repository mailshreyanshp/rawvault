"""Read bounded discovery documents supplied by a feed context."""

import dataclasses
import html.parser
from typing import cast


@dataclasses.dataclass(frozen=True, slots=True)
class Link:
    """Represent a link with its visible anchor text."""

    href: str
    text: str


class _LinkParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[Link] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.links.append(
                Link(
                    href=self._href, text=" ".join("".join(self._text).split())
                )
            )
            self._href = None


def links(document: str) -> tuple[Link, ...]:
    """Return href and anchor text pairs in source order."""
    parser = _LinkParser()
    parser.feed(document)
    parser.close()
    return tuple(parser.links)


def mapping(value: object) -> dict[str, object]:
    """Require a JSON object with string keys."""
    if not isinstance(value, dict) or any(
        not isinstance(k, str) for k in value
    ):
        raise ValueError("Expected a JSON object")
    return cast(dict[str, object], value)


def items(value: object) -> tuple[object, ...]:
    """Require a JSON array."""
    if not isinstance(value, list | tuple):
        raise ValueError("Expected a JSON array")
    return tuple(value)


def text(value: object) -> str:
    """Require a nonempty JSON string."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a nonempty JSON string")
    return value
