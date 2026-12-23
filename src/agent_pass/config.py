"""Limits from settings.yaml. Secrets come from the environment, and each program gets only its own."""

import os
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Limits:
    max_payment_paise: int
    first_day_paise: int
    max_month_paise: int
    max_approval_above_paise: int
    max_pass_days: int
    unusual_times: int
    waiting_most: int
    waiting_hours: int
    declined_hours: int
    approval_minutes: int
    permit_seconds: int
    permit_grace_seconds: int
    permit_tries: int
    pause_after_refusals: int
    pause_window_minutes: int
    request_max_age_seconds: int
    requests_per_minute: int
    bank_check_max_age_seconds: int
    session_minutes: int
    login_tries: int
    login_wait_minutes: int


def load_limits(path: Path | None = None) -> Limits:
    """SETTINGS_FILE, if set, replaces the settings that come with the program."""
    file = path or Path(os.environ.get("SETTINGS_FILE") or Path(__file__).with_name("settings.yaml"))
    return Limits(**yaml.safe_load(file.read_text("utf-8")))
