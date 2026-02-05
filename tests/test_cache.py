from cpt_ops_log_dashboard.services.cache import Cache, init_cache


def test_memory_cache_get_set_roundtrip():
    c = Cache(backend="memory", ttl=10, _mem={})
    assert c.get("k") is None
    c.set("k", {"x": 1})
    assert c.get("k") == {"x": 1}


def test_none_cache_is_noop():
    c = Cache(backend="none", ttl=10)
    c.set("k", "v")
    assert c.get("k") is None


def test_init_cache_memory():
    c = init_cache("memory", directory="ignored", ttl=123)
    assert c.backend == "memory"
    c.set("a", 1)
    assert c.get("a") == 1


def test_init_cache_unknown_backend_defaults_to_none():
    c = init_cache("weird", directory="ignored", ttl=123)
    assert c.backend == "none"
