from opticompress.cost import (
    HIGH_RES,
    STANDARD,
    image_cost_tokens,
    resize_to_caps,
    tier_for,
    visual_tokens,
)


def test_visual_tokens_patch_math():
    assert visual_tokens(28, 28) == 1
    assert visual_tokens(29, 28) == 2          # ceil on width
    assert visual_tokens(1568, 784) == 56 * 28
    assert visual_tokens(1, 1) == 1


def test_tier_for():
    assert tier_for("claude-fable-5") is HIGH_RES
    assert tier_for("claude-opus-4-8") is HIGH_RES
    assert tier_for("claude-sonnet-5") is HIGH_RES
    assert tier_for("claude-fable-5[1m]") is HIGH_RES  # version tag stripped
    assert tier_for("claude-3-5-haiku-latest") is STANDARD
    assert tier_for("") is STANDARD
    assert tier_for(None) is STANDARD


def test_resize_stays_within_both_caps():
    for w, h in [(1920, 1080), (4000, 4000), (8000, 1000), (2576, 2576), (100, 100)]:
        for tier in (STANDARD, HIGH_RES):
            rw, rh = resize_to_caps(w, h, tier)
            assert max(rw, rh) <= tier.max_edge
            assert visual_tokens(rw, rh) <= tier.max_tokens


def test_resize_idempotent_on_legal_dims():
    legal = (1568, 752)  # a page opticompress itself produces (standard tier)
    assert visual_tokens(*legal) <= STANDARD.max_tokens
    assert resize_to_caps(*legal, STANDARD) == legal
    assert resize_to_caps(*resize_to_caps(*legal, STANDARD), STANDARD) == legal


def test_tier_for_tolerates_non_string_model():
    # A malformed client could send a non-string model; must not crash.
    assert tier_for(123) is STANDARD
    assert tier_for({"x": 1}) is STANDARD
    assert tier_for([]) is STANDARD


def test_high_res_prices_at_least_as_much_as_standard():
    # A big image is downscaled harder on the standard tier, so it costs no more
    # on high-res than on standard for the same source dimensions.
    assert image_cost_tokens(3000, 3000, HIGH_RES) >= image_cost_tokens(3000, 3000, STANDARD)
    assert image_cost_tokens(3000, 3000, STANDARD) <= STANDARD.max_tokens
    assert image_cost_tokens(3000, 3000, HIGH_RES) <= HIGH_RES.max_tokens
