"""Placeholder substitution for subjects and bodies.

Syntax::

    {{first_name}}              -> value of the "first_name" column
    {{ company | your team }}   -> value of "company", or "your team" if it is empty
    {{company|"ACME, Inc."}}    -> defaults may be quoted

Field names are matched the same way CSV headers are normalized, so
``{{First Name}}``, ``{{first-name}}`` and ``{{first_name}}`` are all the same field.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}|]+?)\s*(?:\|\s*([^{}]*?)\s*)?\}\}")


def normalize_key(key: str) -> str:
    """Normalize a field name: ``" First Name "`` -> ``"first_name"``."""
    return re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


class MissingFieldsError(ValueError):
    """Raised when a template needs a field that the contact does not have."""

    def __init__(self, fields: set[str]):
        self.fields = set(fields)
        super().__init__("missing value for: " + ", ".join(sorted(self.fields)))


@dataclass(frozen=True)
class Placeholder:
    key: str
    default: str | None


def find_placeholders(template: str) -> list[Placeholder]:
    """Return every placeholder in ``template`` in order of appearance."""
    found = []
    for match in PLACEHOLDER_RE.finditer(template):
        default = match.group(2)
        found.append(
            Placeholder(
                key=normalize_key(match.group(1)),
                default=None if default is None else _strip_quotes(default),
            )
        )
    return found


def missing_fields(template: str, data: Mapping[str, str]) -> set[str]:
    """Fields used without a default whose value is absent or blank in ``data``."""
    missing = set()
    for ph in find_placeholders(template):
        value = data.get(ph.key)
        if (value is None or str(value).strip() == "") and ph.default is None:
            missing.add(ph.key)
    return missing


def render(
    template: str,
    data: Mapping[str, str],
    *,
    strict: bool = True,
    escape: Callable[[str], str] | None = None,
) -> str:
    """Fill placeholders in ``template`` with values from ``data``.

    ``data`` keys must already be normalized (see :func:`normalize_key`).
    With ``strict=True`` a missing value without a default raises
    :class:`MissingFieldsError`; otherwise it renders as an empty string.
    ``escape`` is applied to substituted values (use ``html.escape`` for HTML).
    """
    if strict:
        missing = missing_fields(template, data)
        if missing:
            raise MissingFieldsError(missing)

    def substitute(match: re.Match[str]) -> str:
        key = normalize_key(match.group(1))
        default = match.group(2)
        value = data.get(key)
        if value is None or str(value).strip() == "":
            value = "" if default is None else _strip_quotes(default)
        value = str(value)
        return escape(value) if escape else value

    return PLACEHOLDER_RE.sub(substitute, template)


def render_html(template: str, data: Mapping[str, str], *, strict: bool = True) -> str:
    """Like :func:`render`, but HTML-escapes every substituted value."""
    return render(template, data, strict=strict, escape=lambda v: html.escape(v, quote=True))


_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_END_RE = re.compile(r"(?i)<\s*(br\s*/?|/p|/div|/li|/h[1-6]|/tr)\s*>")


def html_to_text(markup: str) -> str:
    """Very small HTML -> plain text converter for the text/plain fallback part."""
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", markup)
    text = re.sub(r'(?is)<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', r"\2 (\1)", text)
    text = _BLOCK_END_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [line.strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"


@dataclass(frozen=True)
class EmailTemplate:
    """A subject plus a plain text body and an optional HTML body."""

    subject: str | None
    text: str
    html: str | None = None

    @property
    def sources(self) -> list[str]:
        return [part for part in (self.subject, self.text, self.html) if part]

    def missing(self, data: Mapping[str, str]) -> set[str]:
        missing: set[str] = set()
        for part in self.sources:
            missing |= missing_fields(part, data)
        return missing

    def render(self, data: Mapping[str, str], *, strict: bool = True) -> RenderedEmail:
        subject = render(self.subject, data, strict=strict) if self.subject else None
        if subject is not None:
            subject = " ".join(subject.split())  # no newlines in headers
        text = render(self.text, data, strict=strict) if self.text else ""
        html_body = render_html(self.html, data, strict=strict) if self.html else None
        if not text.strip() and html_body:
            text = html_to_text(html_body)
        return RenderedEmail(subject=subject, text=text, html=html_body)


@dataclass(frozen=True)
class RenderedEmail:
    subject: str | None
    text: str
    html: str | None = None


def parse_template_text(raw: str) -> tuple[str | None, str]:
    """Split a template file into (subject, body).

    A template file may start with a ``Subject:`` line followed by a blank line::

        Subject: Quick question, {{first_name}}

        Hi {{first_name}}, ...
    """
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    if lines and lines[0].lower().startswith("subject:"):
        subject = lines[0].split(":", 1)[1].strip()
        body_lines = lines[1:]
        if body_lines and body_lines[0].strip() == "":
            body_lines = body_lines[1:]
        return subject or None, "\n".join(body_lines)
    return None, raw


def load_template(text_path: Path | None, html_path: Path | None = None) -> EmailTemplate:
    """Load an :class:`EmailTemplate` from a text file and/or an HTML file."""
    subject: str | None = None
    text = ""
    html_body: str | None = None
    if text_path is not None:
        subject, text = parse_template_text(text_path.read_text(encoding="utf-8-sig"))
    if html_path is not None:
        html_subject, html_body = parse_template_text(html_path.read_text(encoding="utf-8-sig"))
        subject = subject or html_subject
    if not text.strip() and not (html_body and html_body.strip()):
        raise ValueError(f"template is empty: {text_path or html_path}")
    return EmailTemplate(subject=subject, text=text, html=html_body)
