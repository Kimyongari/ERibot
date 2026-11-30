from erbot.evaluation.rag_vs_graph import auto_metrics, bootstrap_ci, mcnemar_exact, paired_bootstrap_diff


def test_mcnemar_exact_matches_binomial():
    a = [True] * 8 + [False] * 2
    b = [False] * 8 + [True] * 2
    only_a, only_b, p = mcnemar_exact(a, b)
    assert (only_a, only_b) == (8, 2) and abs(p - 0.109375) < 1e-9      # 2 * P(X<=2 | n=10, 0.5)
    assert mcnemar_exact([True, False], [True, False])[2] == 1.0


def test_bootstrap_intervals_contain_mean():
    vals = [1.0] * 30 + [0.0] * 10
    lo, hi = bootstrap_ci(vals)
    assert lo < 0.75 < hi
    diff, lo, hi = paired_bootstrap_diff([1.0] * 20, [0.0] * 10 + [1.0] * 10)
    assert diff == 0.5 and lo <= 0.5 <= hi


def test_auto_metrics_recall():
    item = {"expect_items": ["로즈 스텝", "아이젠"]}
    assert auto_metrics("attribute_category", item, "로즈스텝과 아이언 메이든", [])["recall"] == 0.5
