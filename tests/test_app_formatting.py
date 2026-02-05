import pandas as pd
import pytest

from cpt_ops_log_dashboard.app import _fmt_num, _fmt_val_unit, _render_warnings


@pytest.mark.parametrize(
    "x, expected",
    [
        (None, "-"),
        (float("nan"), "-"),
        (0, "0"),
        (1.2345, "1.2345"),
        (1000.0, "1000"),
        ("abc", "abc"),
    ],
)
def test_fmt_num(x, expected):
    assert _fmt_num(x) == expected


@pytest.mark.parametrize(
    "v, unit, expected",
    [
        (None, "mm", "-"),
        (1.2, None, "1.2"),
        (1.2, "", "1.2"),
        (1.2, "-", "1.2"),
        (1.2, " mm ", "1.2mm"),
        ("x", "mm", "xmm"),
        (float("nan"), "mm", "-"),
    ],
)
def test_fmt_val_unit(v, unit, expected):
    assert _fmt_val_unit(v, unit) == expected


def test_render_warnings_empty_state():
    comp = _render_warnings(pd.DataFrame())
    # dash.html.Div is not easily comparable; check key attributes
    assert getattr(comp, "className", None) == "empty-state"
    assert "No warnings found" in "".join(map(str, getattr(comp, "children", "")))


def test_render_warnings_two_row_blocks():
    df = pd.DataFrame(
        [
            {
                "Date": "2026-01-01",
                "Patient": "P1",
                "Fraction": "1",
                "Treatment": "T",
                "Status": "NEW",
                "Parameter": "X",
                "Expected value": 1.0,
                "Measured value": 2.0,
                "Tolerance": 0.5,
                "Unit": "mm",
            },
            {
                "Date": "2026-01-02",
                "Patient": "P2",
                "Fraction": "2",
                "Treatment": "T2",
                "Status": "NEW",
                "Parameter": "Y",
                "Expected value": None,
                "Measured value": 3.0,
                "Tolerance": None,
                "Unit": "deg",
            },
        ]
    )
    comp = _render_warnings(df)
    assert getattr(comp, "className", None) == "warnings-list"
    children = getattr(comp, "children", [])
    # 2 tables + 1 separator hr between them => 3 elements
    assert len(children) == 3
    tbl1 = children[0]
    assert tbl1.__class__.__name__ == "Table"
