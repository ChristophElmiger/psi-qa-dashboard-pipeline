from pathlib import Path

import duckdb
import pytest

import cpt_ops_log_dashboard.services.metadata as md


def _write_user_stats_parquet(path: Path):
    con = duckdb.connect(database=":memory:")
    try:
        con.execute(
            """
            CREATE TABLE t AS
            SELECT
              'P999'::VARCHAR AS patient_id,
              '2026-01-31'::VARCHAR AS day,
              12::INT AS fraction,
              'F1'::VARCHAR AS field,
              270::INT AS gantry_angle
            """
        )
        con.execute(f"COPY t TO '{path.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()


def test_get_last_patient_scan_field_mapping(tmp_path, monkeypatch):
    parquet = tmp_path / "user_stats.parquet"
    _write_user_stats_parquet(parquet)

    monkeypatch.setattr(md, "USER_STATS_PATH", parquet)

    rec = md.get_last_patient_scan()
    assert rec is not None

    # Expected from the parquet row we wrote
    assert rec.patient_id == "P999"
    assert rec.day == "2026-01-31"
    assert rec.fraction == 12
    assert rec.field == "F1"
    assert rec.gantry_angle == 270
