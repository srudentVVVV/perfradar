from perfradar.exp.mongodb import match_lenient
from perfradar.ingest.mongodb import _to_index, series_key


def test_lenient_ignores_alarms_near_untriaged_points():
    # truth at 50; untriaged E-Divisive point at 100; false_positive-only region at 150
    lenient, strict = match_lenient([52, 101, 150], truth=[50], ignore=[100], n=200)
    assert (strict.tp, strict.fp, strict.fn) == (1, 2, 0)
    assert (lenient.tp, lenient.fp, lenient.fn) == (1, 1, 0)


def test_change_point_order_maps_to_first_point_at_or_after():
    orders = [10, 20, 35, 40]
    assert _to_index(orders, [20, 30, 99]) == [1, 2]


def test_series_key_is_independent_of_args_order():
    a = {
        "project": "p",
        "variant": "v",
        "task": "t",
        "test": "x",
        "measurement": "m",
        "args": {"b": 1, "a": 2},
    }
    b = dict(a, args={"a": 2, "b": 1})
    assert series_key(a) == series_key(b)
