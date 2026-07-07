from opticompress.telemetry import actual_effective, baseline_effective, savings_tokens


def test_cold_image_beats_cold_text():
    # First turn, nothing warm: imaged prefix costs 1500 (created) vs 7000 text.
    a = actual_effective(input_tokens=0, cache_create=1500, cache_read=0)
    b = baseline_effective(baseline=7000, cacheable=7000, warm=False)
    assert b - a > 0


def test_savings_can_be_negative_and_is_not_floored():
    # A tiny block imaged into 1500 tokens vs only 500 text tokens: a real loss.
    s = savings_tokens(
        input_tokens=0, cache_create=1500, cache_read=0,
        baseline=500, baseline_cacheable=500,
    )
    assert s is not None and s < 0


def test_warm_reuse_is_cheaper_than_cold_text():
    # Later turn: imaged prefix fully cache-read; text would also be warm.
    a = actual_effective(input_tokens=0, cache_create=0, cache_read=1500)
    b = baseline_effective(baseline=7000, cacheable=7000, warm=True, prev_cacheable=7000)
    assert b - a > 0


def test_no_baseline_probe_contributes_nothing():
    assert savings_tokens(
        input_tokens=100, cache_create=0, cache_read=0,
        baseline=None, baseline_cacheable=None,
    ) is None
