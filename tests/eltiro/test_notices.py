from datumoj.eltiro.notices import build_notice
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import make_spec

FULL = {"name": "ODbL 1.0", "url": "https://example.test/odbl", "attribution": "Source: Example Org",
        "notes": "须带署名", "usage_scope": "redistributable", "redistribution": "allowed", "outflow": "raw_ok"}


def test_sorted_deduplicated_and_complete():
    registry = FakeRegistry([make_spec("jp-bbb", license=FULL), make_spec("jp-aaa", license=FULL)])
    text = build_notice(registry, ["jp-bbb", "jp-aaa", "jp-bbb"]).decode()
    assert text.index("## jp-aaa") < text.index("## jp-bbb") and text.count("## jp-bbb") == 1
    for line in ("- 署名：Source: Example Org", "- 许可：ODbL 1.0", "- 链接：https://example.test/odbl", "- 条款：须带署名"):
        assert line in text


def test_missing_fields_are_reported_not_invented():
    registry = FakeRegistry([make_spec("jp-aaa", license={"name": "X"})])
    text = build_notice(registry, ["jp-aaa", "jp-unknown"]).decode()
    assert "- 署名：未登记" in text and "- 链接：未登记" in text and "- 许可：X" in text
    assert "## jp-unknown\n\n- 署名：未登记\n- 许可：未登记\n- 链接：未登记" in text
    assert "- 条款：" not in text
