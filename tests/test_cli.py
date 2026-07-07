from opticompress.cli import main


def test_bench_rejects_unknown_cell(capsys):
    rc = main(["bench", "--text", "hello world foo bar", "--cells", "5x8,bogus"])
    assert rc == 2
    assert "unknown cell" in capsys.readouterr().err


def test_render_missing_file_errors_cleanly(capsys):
    rc = main(["render", "/nonexistent/definitely/missing.txt"])
    assert rc == 2
    assert "optc:" in capsys.readouterr().err


def test_render_text_smoke(capsys):
    rc = main(["render", "--text", "def f():\n    return 1", "--cell", "8x16"])
    assert rc == 0
    assert "image tokens" in capsys.readouterr().out


def test_bench_smoke(capsys):
    text = "\n".join(f"line {i} with some content" for i in range(300))
    rc = main(["bench", "--text", text, "--cells", "5x8,8x16"])
    assert rc == 0
    assert "ratio" in capsys.readouterr().out
