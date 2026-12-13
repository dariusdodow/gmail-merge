"""Reading contacts from CSV files."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from gmail_merge.templating import normalize_key

EMAIL_COLUMNS = ("email", "email_address", "e_mail", "mail", "e_mail_address")
EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


class CsvError(ValueError):
    """Raised when a contacts file cannot be used at all."""


@dataclass(frozen=True)
class Contact:
    email: str
    fields: dict[str, str]


@dataclass
class ContactList:
    contacts: list[Contact] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.contacts)

    def __iter__(self):
        return iter(self.contacts)


def is_valid_email(address: str) -> bool:
    return bool(EMAIL_RE.match(address))


def _sniff_dialect(sample: str) -> type[csv.Dialect] | csv.Dialect:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        return csv.excel


def parse_contacts(text: str, *, source: str = "<csv>") -> ContactList:
    """Parse CSV text into contacts.

    * headers are normalized (``"First Name"`` -> ``first_name``)
    * comma, semicolon, tab and pipe separated files are detected automatically
    * a column named ``email`` (or ``email_address``, ``e-mail``, ``mail``) is required
    * rows with a missing/invalid email or a duplicate email are skipped with a warning
    * if there is a ``name`` column but no ``first_name`` column, ``first_name`` is
      derived from the first word of ``name``
    """
    text = text.lstrip("﻿")
    if not text.strip():
        raise CsvError(f"{source}: file is empty")

    reader = csv.reader(io.StringIO(text, newline=""), _sniff_dialect(text[:4096]))
    try:
        raw_headers = next(reader)
    except StopIteration as exc:  # pragma: no cover - guarded by the empty check
        raise CsvError(f"{source}: file is empty") from exc

    headers = [normalize_key(h) for h in raw_headers]
    if any(not h for h in headers):
        raise CsvError(f"{source}: every column needs a header name")
    duplicates = sorted({h for h in headers if headers.count(h) > 1})
    if duplicates:
        raise CsvError(f"{source}: duplicate column(s): {', '.join(duplicates)}")

    email_col = next((c for c in EMAIL_COLUMNS if c in headers), None)
    if email_col is None:
        raise CsvError(
            f"{source}: no email column found. Add a column named 'email'. "
            f"Columns found: {', '.join(headers)}"
        )

    derive_first_name = "first_name" not in headers and "name" in headers
    result = ContactList(columns=list(headers))
    if derive_first_name:
        result.columns.append("first_name")
    seen: set[str] = set()

    for line_no, row in enumerate(reader, start=2):
        if not any(cell.strip() for cell in row):
            continue  # blank line
        if len(row) > len(headers):
            result.warnings.append(
                f"line {line_no}: {len(row)} values but {len(headers)} columns; "
                "extra values ignored"
            )
        values = {h: (row[i].strip() if i < len(row) else "") for i, h in enumerate(headers)}
        email = values[email_col].strip()
        if not email:
            result.warnings.append(f"line {line_no}: no email address, skipped")
            continue
        if not is_valid_email(email):
            result.warnings.append(f"line {line_no}: invalid email address {email!r}, skipped")
            continue
        key = email.lower()
        if key in seen:
            result.warnings.append(f"line {line_no}: duplicate email {email}, skipped")
            continue
        seen.add(key)
        values["email"] = email
        if derive_first_name:
            name_parts = values.get("name", "").split()
            values["first_name"] = name_parts[0] if name_parts else ""
        result.contacts.append(Contact(email=email, fields=values))

    return result


def load_contacts(path: str | Path) -> ContactList:
    """Load contacts from a CSV file (UTF-8, with or without BOM)."""
    path = Path(path)
    if not path.is_file():
        raise CsvError(f"contacts file not found: {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        # Excel on Windows sometimes saves CSVs as cp1252.
        text = path.read_text(encoding="cp1252")
    return parse_contacts(text, source=str(path))
