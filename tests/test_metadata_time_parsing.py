import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import cpt_ops_log_dashboard.services.metadata as md


def test_scan_id_to_dt_parses_path_safe_time():
    dt = md._scan_id_to_dt("2026-01-22T08-03-19Z")
    assert dt is not None
    assert dt.tzinfo is not None
    assert dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") == "2026-01-22 08:03:19"


def test_scan_id_to_dt_parses_offset():
    dt = md._scan_id_to_dt("2026-01-22T08:03:19+01:00")
    assert dt is not None
    assert dt.tzinfo is not None
    # 08:03:19+01:00 == 07:03:19Z
    assert dt.astimezone(timezone.utc).strftime("%H:%M:%S") == "07:03:19"


def test_get_last_pipeline_run_local_prefers_last_scan_id(tmp_path, monkeypatch):
    p = tmp_path / "file_index.jsonl"
    p.write_text(
        "\n".join(
            [
                json.dumps({"junk": 1}),
                json.dumps({"last_scan_id": "2026-01-22T08-03-19Z"}),
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(md, "FILE_INDEX_PATH", Path(p))
    s = md.get_last_pipeline_run_local("Europe/Zurich")
    assert s is not None
    assert s.startswith("2026-01-22 ")  # local date string


def test_get_last_pipeline_run_local_falls_back_to_epoch(tmp_path, monkeypatch):
    p = tmp_path / "file_index.jsonl"
    p.write_text(json.dumps({"last_seen_ts": 0}), encoding="utf-8")
    monkeypatch.setattr(md, "FILE_INDEX_PATH", Path(p))
    s = md.get_last_pipeline_run_local("UTC")
    assert s == "1970-01-01 00:00:00"
