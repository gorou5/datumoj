"""#132：目录里缺 @id 的记录只跳过自身。"""
import json

import pytest

from datumoj.rikolto.parsers.estat_api import EstatAPIParser
from datumoj.rikolto.testing.samples import make_snapshot

_ABSENT = object()


def table(sid):
    record = {"STAT_NAME": {"$": "調査", "@code": "00200524"}, "TITLE": {"$": "秘密の表題"},
              "GOV_ORG": {"$": "総務省"}, "OPEN_DATE": "2026-01-01"}
    if sid is not _ABSENT:
        record["@id"] = sid
    return record


def parse(*tables):
    obj = {"GET_STATS_LIST": {"RESULT": {"STATUS": 0}, "DATALIST_INF": {"TABLE_INF": list(tables)}}}
    data = json.dumps(obj, ensure_ascii=False).encode()
    return EstatAPIParser().parse(make_snapshot("jp-estat-api", "https://api.e-stat.go.jp/test", data), data)


@pytest.mark.parametrize("bad", [_ABSENT, None, "", " \t　", True, False, [], ["x"], {}, {"$": "x"}])
def test_invalid_id_skips_only_that_record(bad):
    result = parse(table("0001"), table(bad), table(2))
    assert [d.dataset_key for d in result.datasets] == ["jp-estat-api:0001", "jp-estat-api:2"]
    assert [d.locator for d in result.datasets] == [parse(table("a")).datasets[0].locator,
                                                    parse(table("a"), table("b"), table("c")).datasets[2].locator]
    assert result.warnings == ["TABLE_INF[2] missing or invalid @id, skipped"]


def test_duplicate_handling_unchanged():
    result = parse(table(_ABSENT), table("0001"), table("0001"))
    assert [d.dataset_key for d in result.datasets] == ["jp-estat-api:0001"]
    assert result.warnings == ["TABLE_INF[1] missing or invalid @id, skipped",
                               "TABLE_INF[3] duplicate @id 0001, skipped (kept first)"]
