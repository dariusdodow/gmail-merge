"""Campaign configuration (campaign.toml)."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from gmail_merge.templating import EmailTemplate, load_template

DEFAULT_CONFIG = "campaign.toml"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

# Consumer Gmail accounts may send ~500 messages per rolling 24h,
# Google Workspace accounts ~2000. Stay well below by default.
DEFAULT_DAILY_LIMIT = 400
DEFAULT_MIN_DELAY = 20.0
DEFAULT_MAX_DELAY = 60.0


class ConfigError(ValueError):
    """Raised for an invalid or missing campaign file."""


@dataclass(frozen=True)
class FollowUp:
    after_days: float
    template: Path | None
    html_template: Path | None = None

    def load(self) -> EmailTemplate:
        return load_template(self.template, self.html_template)


@dataclass(frozen=True)
class Campaign:
    name: str
    contacts: Path
    template: Path | None
    html_template: Path | None = None
    from_name: str | None = None
    reply_to: str | None = None
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    daily_limit: int = DEFAULT_DAILY_LIMIT
    min_delay: float = DEFAULT_MIN_DELAY
    max_delay: float = DEFAULT_MAX_DELAY
    followups: list[FollowUp] = field(default_factory=list)
    count_auto_replies: bool = False
    base_dir: Path = field(default_factory=Path.cwd)

    def load_template(self) -> EmailTemplate:
        template = load_template(self.template, self.html_template)
        if not template.subject:
            raise ConfigError(
                f"{self.template or self.html_template}: the first line must be "
                "'Subject: ...' followed by a blank line"
            )
        return template


def _as_list(value: Any, key: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return [v.strip() for v in value if v.strip()]
    raise ConfigError(f"'{key}' must be a string or a list of strings")


def _path(base: Path, value: Any, key: str, *, required: bool = True) -> Path | None:
    if value is None or value == "":
        if required:
            raise ConfigError(f"'{key}' is required")
        return None
    if not isinstance(value, str):
        raise ConfigError(f"'{key}' must be a file path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


def _number(data: dict, key: str, default: float, *, minimum: float = 0) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"'{key}' must be a number")
    if value < minimum:
        raise ConfigError(f"'{key}' must be >= {minimum}")
    return float(value)


def parse_campaign(data: dict[str, Any], base_dir: Path) -> Campaign:
    name = data.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ConfigError(
            "'name' is required and may only contain letters, digits, '.', '-' and '_'"
        )

    template = _path(base_dir, data.get("template"), "template", required=False)
    html_template = _path(base_dir, data.get("html_template"), "html_template", required=False)
    if template is None and html_template is None:
        raise ConfigError("set 'template' (plain text) and/or 'html_template'")

    limits = data.get("limits", {})
    if not isinstance(limits, dict):
        raise ConfigError("[limits] must be a table")
    daily_limit = int(_number(limits, "daily_limit", DEFAULT_DAILY_LIMIT, minimum=1))
    min_delay = _number(limits, "min_delay_seconds", DEFAULT_MIN_DELAY)
    max_delay = _number(limits, "max_delay_seconds", max(DEFAULT_MAX_DELAY, min_delay))
    if max_delay < min_delay:
        raise ConfigError("'max_delay_seconds' must be >= 'min_delay_seconds'")

    followups = []
    raw_followups = data.get("followups", [])
    if not isinstance(raw_followups, list):
        raise ConfigError("use [[followups]] tables to define follow-ups")
    for i, item in enumerate(raw_followups, start=1):
        if not isinstance(item, dict):
            raise ConfigError(f"follow-up #{i} must be a table")
        after_days = _number(item, "after_days", -1)
        if after_days <= 0:
            raise ConfigError(f"follow-up #{i}: 'after_days' must be > 0")
        fu_text = _path(base_dir, item.get("template"), f"followups[{i}].template", required=False)
        fu_html = _path(
            base_dir, item.get("html_template"), f"followups[{i}].html_template", required=False
        )
        if fu_text is None and fu_html is None:
            raise ConfigError(f"follow-up #{i}: set 'template' and/or 'html_template'")
        followups.append(FollowUp(after_days=after_days, template=fu_text, html_template=fu_html))

    count_auto = data.get("count_auto_replies", False)
    if not isinstance(count_auto, bool):
        raise ConfigError("'count_auto_replies' must be true or false")

    for key in ("from_name", "reply_to"):
        if data.get(key) is not None and not isinstance(data.get(key), str):
            raise ConfigError(f"'{key}' must be a string")

    return Campaign(
        name=name,
        contacts=_path(base_dir, data.get("contacts"), "contacts"),
        template=template,
        html_template=html_template,
        from_name=data.get("from_name") or None,
        reply_to=data.get("reply_to") or None,
        cc=_as_list(data.get("cc"), "cc"),
        bcc=_as_list(data.get("bcc"), "bcc"),
        daily_limit=daily_limit,
        min_delay=min_delay,
        max_delay=max_delay,
        followups=followups,
        count_auto_replies=count_auto,
        base_dir=base_dir,
    )


def load_campaign(path: str | Path = DEFAULT_CONFIG) -> Campaign:
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"campaign file not found: {path}. Run 'gmail-merge init' to create one.")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc
    return parse_campaign(data, path.resolve().parent)
