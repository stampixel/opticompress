from opticompress.factsheet import factsheet_text, select


SAMPLE = (
    "commit a1b2c3d4e5f6 fixed CVE-2024-30078 in /etc/app/config.yaml "
    "see https://example.com/docs/guide?x=1 using flag --enable-fast "
    "id 550e8400-e29b-41d4-a716-446655440000 with MAX_RETRY_COUNT set, "
    "ticket PROJ-1421 shipped in v2.3.1 affecting 1234567 rows"
)


def test_extracts_each_category():
    fs = factsheet_text(SAMPLE)
    for needle in [
        "550e8400-e29b-41d4-a716-446655440000",
        "CVE-2024-30078",
        "/etc/app/config.yaml",
        "https://example.com/docs/guide?x=1",
        "--enable-fast",
        "MAX_RETRY_COUNT",
        "PROJ-1421",
        "a1b2c3d4e5f6",
    ]:
        assert needle in fs, needle


def test_empty_when_no_identifiers():
    assert factsheet_text("just some ordinary prose with no special identifiers at all") == ""


def test_deterministic():
    t = "path /a/b/c.py sha a1b2c3d url https://x.io/y flag --foo id ABC-9"
    assert factsheet_text(t) == factsheet_text(t)


def test_budget_protects_tier0_over_urls():
    urls = " ".join(f"https://example.com/very/long/path/segment/{i}" for i in range(40))
    text = f"{urls} 550e8400-e29b-41d4-a716-446655440000"
    fs = factsheet_text(text, budget_tokens=20)
    assert "550e8400-e29b-41d4-a716-446655440000" in fs  # tier-0 survives a tight budget


def test_no_kept_value_is_substring_of_another():
    text = "file /a/b/c.py under dir /a/b and url https://ex.com/a/b/c.py?z=1"
    values = [v for _, v, _ in select(text, 64)]
    for v in values:
        assert not any(v != k and v in k for k in values)


def test_occurrence_counts_when_repeated():
    text = "MAX_RETRY MAX_RETRY MAX_RETRY other"
    fs = factsheet_text(text)
    assert "MAX_RETRY×3" in fs
