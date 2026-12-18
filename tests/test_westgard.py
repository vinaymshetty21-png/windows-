from qcint.westgard import DEFAULT_RULES, Point, evaluate, overall_status


def P(z, level=1):
    return Point(z, level)


def run(new, level_hist=(), cross_hist=(), others=(), rules=None):
    return evaluate(new, list(level_hist), list(cross_hist), list(others), rules)


def test_in_control():
    assert run(P(0.5), [P(0.1), P(-0.3)]) == {}


def test_1_2s_is_warning_only():
    v = run(P(2.4))
    assert v == {"1_2s": "warning"} and overall_status(v) == "warning"


def test_1_3s_rejects():
    v = run(P(-3.2))
    assert v["1_3s"] == "reject" and overall_status(v) == "rejected"


def test_boundary_values_not_flagged():
    assert run(P(2.0)) == {}
    assert "1_3s" not in run(P(3.0))


def test_2_2s_same_level():
    assert "2_2s" in run(P(2.3), [P(0.2), P(2.1)])
    assert "2_2s" not in run(P(2.3), [P(-2.1)])


def test_2_2s_across_levels_in_run():
    assert "2_2s" in run(P(2.2, 1), others=[P(2.5, 2)])


def test_r_4s_across_levels():
    v = run(P(2.2, 1), others=[P(-2.3, 2)])
    assert "R_4s" in v and "2_2s" not in v
    assert "R_4s" not in run(P(2.2, 1), others=[P(-1.5, 2)])


def test_4_1s_same_level_and_broken_streak():
    hist = [P(1.2), P(1.5), P(1.1)]
    assert "4_1s" in run(P(1.3), hist)
    assert "4_1s" not in run(P(1.3), [P(1.2), P(0.5), P(1.1)])
    assert "4_1s" not in run(P(-1.3), hist)


def test_10_x():
    hist = [P(0.3)] * 9
    assert "10_x" in run(P(0.1), hist)
    assert "10_x" not in run(P(-0.1), hist)
    assert "10_x" not in run(P(0.1), [P(0.3)] * 8)


def test_rule_configuration_changes_severity_and_can_disable():
    rules = dict(DEFAULT_RULES, **{"1_2s": "reject"})
    assert overall_status(run(P(2.5), rules=rules)) == "rejected"
    rules = {k: v for k, v in DEFAULT_RULES.items() if k != "1_3s"}
    assert "1_3s" not in run(P(3.5), rules=rules)
