from decimal import Decimal

import pytest

import settings
from level2.config import Level2Config, RecordConfig, load_level2_config

BASE = """\
timezone: America/Toronto
schedule:
  daily_brief: "16:10"
  intraday_minutes: 10
notify_method: console
report_language: en
"""


def write(tmp_path, text, name="config.yaml"):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


def test_missing_section_returns_disabled_defaults(tmp_path):
    cfg = load_level2_config(write(tmp_path, BASE))
    assert cfg == Level2Config()
    assert cfg.enabled is False
    assert cfg.record == RecordConfig(enabled=False, path="state/level2/recordings")
    assert cfg.price_tick == Decimal("0.0001")


def test_missing_file_returns_defaults(tmp_path):
    assert load_level2_config(str(tmp_path / "nope.yaml")) == Level2Config()


def test_valid_section_parsed(tmp_path):
    cfg = load_level2_config(write(tmp_path, BASE + """\
level2:
  enabled: true
  provider: mock
  depth: 5
  symbols: [msft, TSLA]
  stale_after_ms: 2000
  record:
    path: /tmp/rec
"""))
    assert cfg.enabled is True
    assert cfg.depth == 5
    assert cfg.symbols == ("MSFT", "TSLA")
    assert cfg.stale_after_ms == 2000
    assert cfg.record == RecordConfig(enabled=False, path="/tmp/rec")


@pytest.mark.parametrize("body, key", [
    ("  bogus: 1\n", "bogus"),
    ("  depth: 0\n", "depth"),
    ("  depth: 11\n", "depth"),
    ("  depth: true\n", "depth"),
    ("  enabled: 1\n", "enabled"),
    ("  provider: ibkr\n", "provider"),
    ("  symbols: [MSFT, msft]\n", "symbols"),
    ("  stale_after_ms: -5\n", "stale_after_ms"),
    ("  stale_after_ms: .nan\n", "stale_after_ms"),
    ("  price_tick: 0\n", "price_tick"),
    ("  record:\n    enabled: yes please\n", "record.enabled"),
    ("  record:\n    other: 1\n", "record.other"),
])
def test_rejects_invalid(tmp_path, body, key):
    with pytest.raises(ValueError, match=key.replace(".", r"\.")):
        load_level2_config(write(tmp_path, BASE + "level2:\n" + body))


def test_existing_settings_ignore_level2_section(tmp_path):
    plain = write(tmp_path, BASE, "plain.yaml")
    with_l2 = write(tmp_path, BASE + "level2:\n  enabled: true\n  symbols: [MSFT]\n", "l2.yaml")
    assert settings.load_settings(with_l2) == settings.load_settings(plain)
