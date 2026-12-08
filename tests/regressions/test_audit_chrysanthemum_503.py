"""CHRYSANTHEMUM-503：毎月勤労統計累积长表 CSV（``long_maikin``）。

样本是 e-Stat 全文按行裁剪的原文字节（cp932、CRLF），来源见 ``tests/fixtures/estat_files/README.md`` 末节。
样本只含 1990 年和末尾几个月，所以 2012-01 至 2019-05 的真实数值这里核对不到。
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

import pytest

from datumoj.rikolto import tabular, wiring
from datumoj.rikolto.core.contracts import ParseError
from datumoj.rikolto.core.http import PoliteHttpFetcher, Recorded, ReplayTransport
from datumoj.rikolto.core.models import TimeGranularity
from datumoj.rikolto.core.registry import load_registry
from datumoj.rikolto.core.runner import CrawlDeps
from datumoj.rikolto.parsers import estat_tables
from datumoj.rikolto.parsers.estat_tables import EstatTableParser
from datumoj.rikolto.testing.samples import T0, make_snapshot

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "estat_files"
GENKOU, JUURAI = "000032189776", "000031981250"
FILES = {GENKOU: "000032189776_maikin_genkou.csv", JUURAI: "000031981250_maikin_juurai.csv"}
SPEC = load_registry(ROOT / "sources").get("jp-estat-files")
ENTRIES = {t["stat_inf_id"]: t for t in SPEC.scope["tables"] if t["layout"] == "long_maikin"}


def _url(stat_inf_id: str) -> str:
    return "https://www.e-stat.go.jp/stat-search/file-download?" + urlencode(
        {"statInfId": stat_inf_id, "fileKind": 1})


def _bytes(stat_inf_id: str) -> bytes:
    return (FIXTURES / FILES[stat_inf_id]).read_bytes()


def _parse(stat_inf_id: str, data: bytes | None = None, **changes):
    data = _bytes(stat_inf_id) if data is None else data
    snapshot = make_snapshot("jp-estat-files", _url(stat_inf_id), data)
    return EstatTableParser().parse(snapshot, data, {**ENTRIES[stat_inf_id], **changes})


def _series(obs):
    return obs.indicator, obs.indicator_code, tuple(sorted(obs.dims.items())), obs.area_code, obs.unit


def test_registered_releases():
    assert {key: (e["release_id"], e["released_at"]) for key, e in ENTRIES.items()} == {
        GENKOU: ("maikin-genkou@2026-11-25", "2026-11-25"),
        JUURAI: ("maikin-juurai@2021-06-17", "2021-06-17"),
    }


def test_same_series_two_releases_and_noise_rows_dropped():
    genkou, juurai = (_parse(key).observations for key in (GENKOU, JUURAI))
    assert {_series(o) for o in genkou} == {_series(o) for o in juurai} == {
        ("現金給与総額", None, (("就業形態", "0"), ("産業分類", "TL"), ("規模", "T")), "00000", "JPY")}
    assert {o.release_id for o in genkou}.isdisjoint(o.release_id for o in juurai)
    assert max(o.released_at for o in juurai) < min(o.released_at for o in genkou)
    # 每个年月恰好一行：規模=5、就業形態=1、産業分類=C、CY 年值行都没有进来
    y1990 = [f"1990-{m:02d}" for m in range(1, 13)]
    assert [o.time_start.isoformat()[:7] for o in genkou] == [*y1990, "2026-07", "2026-08", "2026-09"]
    assert [o.time_start.isoformat()[:7] for o in juurai] == [*y1990, "2020-11", "2020-12"]
    assert all(o.granularity is TimeGranularity.month and o.value is not None for o in genkou + juurai)


@pytest.mark.parametrize("stat_inf_id,row", [(GENKOU, 6), (JUURAI, 6)])
def test_cp932_original_bytes_and_locator(stat_inf_id, row):
    data = _bytes(stat_inf_id)
    with pytest.raises(UnicodeDecodeError):
        data.decode("utf-8")  # 样本就是 cp932 原文
    first = _parse(stat_inf_id).observations[0]
    assert (first.value, first.locator, first.time_label) == (Decimal(266896), f"cell=G{row};row={row}", "1990年01月")
    assert data.split(b"\r\n")[row - 1].decode("cp932").split(",")[1:7] == ["1990", "01", "TL  ", "T", "0", "266896"]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_utf8_input_reads_the_same(encoding):
    converted = _bytes(GENKOU).decode("cp932").encode(encoding)  # 只在内存里转码，覆盖 H1 记录的 UTF-8 情形
    assert [(o.time_label, o.value) for o in _parse(GENKOU, converted).observations] == [
        (o.time_label, o.value) for o in _parse(GENKOU).observations]


def _synthetic_long(rows: list[str]) -> bytes:
    """内存里的合成长表（表头取真实样本），只用于单元格上限和行数上限。"""
    header = _bytes(GENKOU).split(b"\r\n")[0].decode("cp932")
    return "".join(f"{line}\r\n" for line in [header, *rows]).encode("cp932")


def _row(year: int, month: int, size: str = "T", value: str = "1") -> str:
    return ",".join(["実数", str(year), f"{month:02d}", "TL  ", size, "0", value, *["0"] * 13])


def test_table_over_the_cell_limit_is_streamed():
    wanted = [_row(y, m) for y in range(2012, 2020) for m in range(1, 13) if (y, m) <= (2019, 5)]
    noise = [_row(2012, 1, size="5")] * (tabular.MAX_CELLS // 20)
    data = _synthetic_long(noise + wanted)
    with pytest.raises(ValueError, match="cell count"):
        tabular.read_csv(data)
    genkou = _parse(GENKOU, data).observations
    assert len(genkou) == len(wanted) == 89
    # 2012-01 至 2019-05 两个发布都有值（样本不含这一段，用内存合成行）
    kind = ENTRIES[JUURAI]["series_kind"]
    juurai = _parse(JUURAI, _synthetic_long([line.replace("実数", kind, 1) for line in wanted])).observations
    assert [o.time_start for o in juurai] == [o.time_start for o in genkou]
    assert (genkou[0].time_start.isoformat(), genkou[-1].time_start.isoformat()) == ("2012-01-01", "2019-05-01")
    assert all(o.value is not None for o in genkou + juurai)
    assert {o.release_id for o in genkou}.isdisjoint(o.release_id for o in juurai)


def test_missing_value_keeps_the_note():
    (obs,) = _parse(GENKOU, _synthetic_long([_row(2012, 1, value="-")])).observations
    assert (obs.value, obs.note) == (None, "-")


def test_fixed_error_codes(monkeypatch):
    for code, data in (
        ("long_maikin_decode", b"\x81\x20\xff\xfe\xfd"),
        ("long_maikin_header", b"<html><body>error</body></html>"),
        ("long_maikin_row", _synthetic_long(["実数,2012,01"])),
        ("long_maikin_duplicate", _synthetic_long([_row(2012, 1), _row(2012, 1)])),
        ("long_maikin_kind", _bytes(JUURAI)),  # 従来文件套现行的清单项
    ):
        with pytest.raises(ParseError, match=code):
            _parse(GENKOU, data)
    monkeypatch.setattr(estat_tables, "MAX_LONG_ROWS", 14)
    with pytest.raises(ParseError, match="long_maikin_too_many_rows"):
        _parse(GENKOU)  # 样本有 15 个月次行


@pytest.mark.parametrize("change", [
    {"release_id": None}, {"released_at": None}, {"filters": {"産業分類": "TL"}},
    {"expected_area_level": "prefecture"}, {"measure": "総実労働時間"},
])
def test_incomplete_or_unapproved_manifest_is_rejected(change):
    with pytest.raises(ParseError):
        _parse(GENKOU, **change)


def test_catalog_sql_and_citation_chain(tmp_path):
    """真实采集、解析、索引之后：目录能找到表，SQL 查得到 1990-01，出处还原到样本的那一行。"""
    spec = SPEC.model_copy(update={"scope": {**SPEC.scope, "tables": list(ENTRIES.values())}})
    registry = load_registry(ROOT / "sources")
    deps = wiring.build(tmp_path, {"registry": registry, "vectors": None})
    routes = {_url(key): Recorded(FIXTURES / name, headers={"content-type": "text/csv;charset=UTF-8"})
              for key, name in FILES.items()}
    routes["https://www.e-stat.go.jp/robots.txt"] = Recorded(status=404)
    try:
        with PoliteHttpFetcher.from_spec(spec, transport=ReplayTransport(routes), now=lambda: T0,
                                         clock=lambda: 0.0, sleep=lambda _: None) as fetcher:
            report = deps.run_crawl(spec, deps.crawler_classes[spec.kind](), CrawlDeps(
                raw=deps.raw, manifest=deps.manifest, fetcher=fetcher, now=lambda: T0,
                clock=lambda: 0.0, sleep=lambda _: None))
        assert report.new == 2 and not report.failures, report
        parsed = deps.parse_pending(deps.pipeline_deps)
        assert not parsed.failed and not parsed.no_parser, parsed
        deps.reindex(deps.pipeline_deps)
        for key, entry in ENTRIES.items():
            found = deps.tools.search_catalog(entry["title"], sources="jp-estat-files")["data"]["datasets"]
            item = next(i for i in found if i["dataset_key"] == f"jp-estat-files:{key}")
            assert item["state"] == "observations_loaded"
            result = deps.tools.query_sql(
                f"SELECT obs_id, value, release_id FROM observations WHERE table_key = '{key}' "
                "AND time_start = DATE '1990-01-01'")["data"]
            assert len(result["rows"]) == len(result["provenance"]) == 1
            assert Decimal(result["rows"][0][1]) == Decimal(266896)
            citation = result["provenance"][0]["citation"]
            restored = deps.tools.cite(citation["snapshot_sha256"], citation["locator"])["data"]
            assert restored["status"] == "ok" and citation["locator"] == "cell=G6;row=6"
            (passage,) = restored["passages"]
            assert passage["kind"] == "observation" and Decimal(passage["value"]) == Decimal(266896)
            line = deps.raw.get(citation["snapshot_sha256"]).split(b"\r\n")[5].decode("cp932")
            assert line.split(",")[1:7] == ["1990", "01", "TL  ", "T", "0", "266896"]
    finally:
        for name in ("manifest", "chunks", "keyword", "catalog", "change_log"):
            getattr(deps, name).close()
