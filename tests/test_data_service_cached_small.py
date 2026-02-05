from cpt_ops_log_dashboard.services.cache import Cache
from cpt_ops_log_dashboard.services.data_access import DataService


def test_cached_small_caches_result():
    cache = Cache(backend="memory", ttl=0, _mem={})
    svc = DataService(cache=cache, tz="Europe/Zurich", max_points=100)

    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return {"v": 1}

    v1 = svc._cached_small("ns", compute, a=1, b="x")
    v2 = svc._cached_small("ns", compute, a=1, b="x")
    assert v1 == v2 == {"v": 1}
    assert calls["n"] == 1  # second call should hit cache


def test_cached_small_different_kwargs_different_cache_entry():
    cache = Cache(backend="memory", ttl=0, _mem={})
    svc = DataService(cache=cache, tz="Europe/Zurich", max_points=100)

    calls = {"n": 0}

    def compute():
        calls["n"] += 1
        return calls["n"]

    a = svc._cached_small("ns", compute, p=1)
    b = svc._cached_small("ns", compute, p=2)
    assert a == 1
    assert b == 2
