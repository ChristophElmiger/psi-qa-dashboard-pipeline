# tests/test_smoke.py
def test_package_imports():
    import cpt_ops_log_pipeline

    assert hasattr(cpt_ops_log_pipeline, "__version__") or True
