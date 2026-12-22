"""Settings from config.yaml."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Detection:
    min_page_views: int = 15
    continuation_drop: float = 0.5
    js_error_factor: float = 8
    js_error_min_rate: float = 0.05
    server_error_factor: float = 8
    server_error_min_rate: float = 0.05
    confirm_minutes: int = 3
    merge_gap_minutes: int = 3
    change_window_minutes: int = 60


@dataclass
class Impact:
    page: str = "/recharge"
    checkout_rate: float = 0.12
    average_value: float = 35


@dataclass
class Config:
    site: str
    pages: dict[str, list[str]]
    beacon_path: str = "/collect/js-error"
    log_format: str = "combined_rt"
    timezone_offset: str = "+0400"
    detection: Detection = field(default_factory=Detection)
    impact: Impact = field(default_factory=Impact)

    @property
    def api_to_page(self) -> dict[str, str]:
        return {api: page for page, apis in self.pages.items() for api in apis}


def load_config(path: Path | str = "config.yaml") -> Config:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not raw.get("pages"):
        raise ValueError("config.yaml needs a 'pages' section")
    return Config(
        site=raw.get("site", ""),
        pages={str(p): [str(a) for a in (apis or [])] for p, apis in raw["pages"].items()},
        beacon_path=raw.get("beacon_path", "/collect/js-error"),
        log_format=raw.get("log_format", "combined_rt"),
        timezone_offset=str(raw.get("timezone_offset", "+0400")),
        detection=Detection(**(raw.get("detection") or {})),
        impact=Impact(**(raw.get("impact") or {})),
    )
