"""CHRYSANTHEMUM checkpoint m1 (901), offline: the four pilot demands from injection to the license gate.

The demand files of eval/eltiro/demands, byte for byte, go through the real cloud script (scripts/eltiro_cloud.py, the
only producer of the public summary) with the real source registry and the real consumer file: intake, profiles,
deterministic matching, a confirmation list, a fixed-generation run, the package step behind the license gate, the gap
report and the summary check. Only the R2 restore is replaced: one retained generation built here from the real parsers.

SYNTHETIC, made in memory in this file (the recorded samples do not hold these):
- Japan -> USA exports and USA <- Japan imports in UN Comtrade (a recorded synthetic pair with partner and amounts
  rewritten);
- 毎月勤労統計 rows of 2017-12, 2018-01 and 2018-12 appended to the two recorded long CSVs (the header and the 1990 /
  latest rows are real);
- the confirmation entries of #003 and #004 (their gold is still pending_h2: this is not the person's list of H2b).

What this can NOT show: real values of #003 / #004, anything about R2 or the sources, models or vector recall. Tests
whose comment starts with ``Finding:`` assert today's behaviour that falls short of the demand; see
docs/acceptance/chrysanthemum-m1.md.
"""

from __future__ import annotations

import importlib
import json
import shutil
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pyarrow.parquet as pq
import pytest
import yaml

from datumoj.eltiro.executor import run_registered
from datumoj.eltiro.intake import load_consumers
from datumoj.eltiro.license_gate import LicenseGateError
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.notices import NOTICE_NAME
from datumoj.eltiro.package import package_run
from datumoj.eltiro.registry_store import SQLiteDemandRegistry
from datumoj.eltiro.units import canonical_unit
from datumoj.rikolto import wiring
from datumoj.rikolto.core.models import Outflow
from datumoj.rikolto.core.registry import load_registry
from datumoj.rikolto.parsers.estat_tables import EstatTableParser
from datumoj.rikolto.parsers.un_comtrade import UnComtradeParser, read_releases
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import make_snapshot
from tests.integration import test_wisteria_m1 as m1
from tests.integration import test_wisteria_m3 as m3
from tests.parsers.test_un_comtrade import release_bytes

ROOT, FIX, DEMANDS, IMF = m1.ROOT, m1.FIX, m1.DEMANDS, m1.IMF
GDP, V07, V13, MIRROR, PILOTS = m3.GDP, m3.V07, m3.V13, m3.MIRROR, m3.PILOTS
COMTRADE, WTO, ESTAT, OECD, WDI, EUROSTAT = m3.COMTRADE, m3.WTO, m3.ESTAT, m3.OECD, m3.WDI, m3.EUROSTAT
GENERATION = 7
GENKOU, JUURAI = "000032189776", "000031981250"
GENKOU_ID, JUURAI_ID = "maikin-genkou@2026-11-25", "maikin-juurai@2021-06-17"
MAIKIN_FILES = {GENKOU: "000032189776_maikin_genkou.csv", JUURAI: "000031981250_maikin_juurai.csv"}
# Synthetic yen per month: six digits, as the real series has.
WAGES = {GENKOU: {"2017-12": 561117, "2018-01": 272223, "2018-12": 567331},
         JUURAI: {"2017-12": 551441, "2018-01": 269551, "2018-12": 557663}}
# Synthetic dollars, every one unique: (flow, year) -> amount of the reporter-partner file.
AMOUNTS = {(392, 842): {("X", "2022"): 148111222333, ("X", "2023"): 151444555666,
                        ("M", "2022"): 80123456789, ("M", "2023"): 81987654321},
           (842, 392): {("M", "2022"): 150777888999, ("M", "2023"): 153222111444,
                        ("X", "2022"): 79333222111, ("X", "2023"): 82666777888}}


def _entry(demand, indicator, source, code, **dimensions):
    return {"demand": demand, "indicator": indicator, "source_id": source, "indicator_code": code,
            "dimensions": dimensions}


def _real_list():
    """The confirmation list of the real WISTERIA run for #002 and V07, minus OECD DEU/FRA/GBR (not recorded)."""
    entries = yaml.safe_load((ROOT / "eval/eltiro/bindings/wisteria-m3-g97.yaml").read_text(encoding="utf-8"))["bindings"]
    return [e for e in entries if e["dimensions"].get("REF_AREA") not in ("DEU", "FRA", "GBR")]


MIRROR_ENTRIES = [_entry(MIRROR, "exports_usd", COMTRADE, "X", reporter="392", partner="842"),
                  _entry(MIRROR, "imports_usd", COMTRADE, "M", reporter="842", partner="392")]


# ---------------------------------------------------------------- one generation


def _comtrade_japan_usa():
    out = []
    base = datetime.fromisoformat("2026-11-18T08:00:00+09:00")
    for index, ((reporter, partner), template) in enumerate(zip(AMOUNTS, ((392, 410), (842, 156)), strict=True)):
        doc = json.loads((FIX / "comtrade" / f"data_{template[0]}_{template[1]}_2022-2023.json").read_bytes())
        for row in doc["data"]:
            amount = float(AMOUNTS[reporter, partner][row["flowCode"], row["period"]])
            row["partnerCode"], row["primaryValue"] = partner, amount
            row["cifvalue"], row["fobvalue"] = (amount, None) if row["flowCode"] == "M" else (None, amount)
        body = json.dumps(doc).encode()
        releases = [r for year in (2022, 2023) for r in read_releases(release_bytes(reporter, year), reporter, year)]
        url = (f"https://comtradeapi.un.org/data/v1/get/C/A/HS?reporterCode={reporter}&partnerCode={partner}"
               "&period=2022,2023&flowCode=X,M&cmdCode=TOTAL&partner2Code=0&customsCode=C00&motCode=0")
        snapshot = make_snapshot(COMTRADE, url, body, fetched_at=base + timedelta(seconds=index))
        out.append((COMTRADE, snapshot, UnComtradeParser().parse(snapshot, body, {"releases": releases})))
    return out


def _maikin(spec):
    entries = {t["stat_inf_id"]: t for t in spec.scope["tables"] if t["layout"] == "long_maikin"}
    out = []
    for index, (stat_inf_id, name) in enumerate(MAIKIN_FILES.items()):
        entry = entries[stat_inf_id]
        added = "".join(",".join([entry["series_kind"], month[:4], month[5:], "TL  ", "T", "0", str(value), *["0"] * 13])
                        + "\r\n" for month, value in WAGES[stat_inf_id].items())
        body = (FIX / "estat_files" / name).read_bytes().rstrip(b"\r\n") + b"\r\n" + added.encode("cp932")
        url = f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={stat_inf_id}&fileKind=1"
        snapshot = make_snapshot(ESTAT, url, body,
                                 fetched_at=datetime.fromisoformat("2026-12-07T08:00:00+09:00") + timedelta(seconds=index))
        out.append((ESTAT, snapshot, EstatTableParser().parse(snapshot, body, entry)))
    return out


@pytest.fixture(scope="module")
def offline():
    def forbidden(*args, **kwargs):
        pytest.fail("checkpoint m1 must never access the network")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
        patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
        patch.setenv("DATUMOJ_RAW_BACKEND", "local")
        patch.setenv("DATUMOJ_VECTORS", "off")
        patch.syspath_prepend(str(ROOT / "scripts"))
        module = importlib.import_module("eltiro_cloud")
        patch.setattr(module, "restore_latest", lambda root: GENERATION)
        yield module


@pytest.fixture(scope="module")
def registry():
    return load_registry(ROOT / "sources")


@pytest.fixture(scope="module")
def base(offline, registry, tmp_path_factory):
    root = tmp_path_factory.mktemp("chrysanthemum-m1").resolve() / "data"
    root.mkdir()
    specs = {sid: registry.get(sid) for sid in m3.REGISTERED}
    parsed, _ = m1._parsed(specs, codelists=True)
    parsed += m3._comtrade_items() + _comtrade_japan_usa() + [m3._wto_item(specs[WTO])] + _maikin(specs[ESTAT])
    m1._write(root, parsed)
    deps = wiring.build(root, {"registry": FakeRegistry([specs[IMF]])})
    try:
        for name, release_id, released_at, *_ in m1.ARCHIVE_RELEASES:
            wiring.import_observation_release(deps, IMF, m1.ARCHIVE / name, release_id, date.fromisoformat(released_at))
    finally:
        for part in ("manifest", "chunks", "keyword", "catalog", "change_log"):
            getattr(deps, part).close()
    m1._retain(root, GENERATION)
    return root


@pytest.fixture(scope="module")
def cloud_run(offline, base, tmp_path_factory):
    """One run of the cloud script on a fresh copy of the generation: (result, summary, text of both files, data, out)."""

    def go(demand_id, entries=None, *, demand=None):
        work = tmp_path_factory.mktemp(demand_id).resolve()
        data, out = work / "data", work / "out"
        shutil.copytree(base, data, symlinks=True)
        dirs = {}
        if demand is not None:
            (work / "demands").mkdir()
            (work / "demands" / f"{demand_id}.yaml").write_text(
                yaml.safe_dump(demand, allow_unicode=True, sort_keys=False), encoding="utf-8")
            dirs["demands_dir"] = work / "demands"
        bindings = None
        if entries is not None:
            (work / "bindings").mkdir()
            bindings = work / "bindings" / "list.yaml"
            bindings.write_text(yaml.safe_dump({"bindings": entries}, allow_unicode=True), encoding="utf-8")
            dirs["bindings_dir"] = work / "bindings"
        result = offline.run(data, demand_id, None if bindings is None else str(bindings), out, **dirs)
        if result["exit_status"]:
            return result, None, "", data, out
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        text = (out / "summary.json").read_text(encoding="utf-8") + (out / "summary.md").read_text(encoding="utf-8")
        return result, summary, text, data, out

    return go


def _read_run(data, run_id):
    run = data / "eltiro/runs" / run_id
    return (pq.read_table(run / "data.parquet").to_pylist(), json.loads((run / "gaps.json").read_bytes()),
            json.loads((run / "citations.json").read_bytes()))


def _confirm_in_store(data, demand_id, wanted):
    """What `eltiro matches confirm/reject` records, for a candidate the cloud list cannot name."""
    with SQLiteDemandRegistry(data / "eltiro/demands.sqlite3") as demands, SQLiteMatchStore(data) as matches:
        demand = next(d for d in demands.list_active() if d.id == demand_id)
        records = matches.for_demand(demand.id, demand.version, GENERATION)
        for record in records:
            matches.set_confirmation(demand.id, demand.version, record.indicator_key, record.series, GENERATION,
                                     "confirmed" if wanted(record.series) else "rejected")


def _run_and_package(data, token, demand_id, registry):
    """Run, then package: ('refused', code, sources) or ('delivered', path); and the run id."""
    consumers = {c.id: c for c in load_consumers(data).consumers}
    with SQLiteDemandRegistry(data / "eltiro/demands.sqlite3") as demands:
        record = run_registered(demand_id, generation_token=token, data_root=data, registry=registry, demands=demands)
        try:
            delivery = package_run(record["run_id"], data_root=data, registry=registry, consumers=consumers,
                                   demands=demands)
        except LicenseGateError as error:
            return ("refused", error.code, list(error.sources)), record["run_id"]
    return ("delivered", delivery["path"]), record["run_id"]


def _v13_by_store(cloud_run, registry, demand_id=V13, demand=None):
    """#004 end to end: injected and matched by the cloud script, confirmed in the match store, run and packaged."""
    result, summary, text, data, _ = cloud_run(demand_id, demand=demand)
    assert result["exit_status"] == 0 and result["accepted"] == 1
    _confirm_in_store(data, demand_id, lambda series: series.source_id == ESTAT)
    gate, run_id = _run_and_package(data, summary["generation_token"], demand_id, registry)
    return {"summary": summary, "text": text, "data": data, "gate": gate, "run_id": run_id,
            "rows": _read_run(data, run_id)[0], "gaps": _read_run(data, run_id)[1]}


@pytest.fixture(scope="module")
def gdp(cloud_run):
    return cloud_run(GDP, [e for e in _real_list() if e["demand"] == GDP])


@pytest.fixture(scope="module")
def v07(cloud_run):
    return cloud_run(V07, [e for e in _real_list() if e["demand"] == V07])


@pytest.fixture(scope="module")
def mirror(cloud_run):
    return cloud_run(MIRROR, MIRROR_ENTRIES)


@pytest.fixture(scope="module")
def v13(cloud_run, registry):
    return _v13_by_store(cloud_run, registry)


# ---------------------------------------------------------------- requirement 1: a conclusion for each of the four


@pytest.mark.parametrize("fixture,demand_id,refused,lineage", [
    ("gdp", GDP, [EUROSTAT, OECD, WDI], {EUROSTAT: "no_outflow", OECD: "no_outflow", WDI: "no_outflow"}),
    ("v07", V07, [EUROSTAT], {EUROSTAT: "no_outflow", IMF: "raw_ok"}),
    ("mirror", MIRROR, [COMTRADE], {COMTRADE: "no_outflow"}),
])
def test_demand_as_written_is_refused_naming_every_no_outflow_source(request, fixture, demand_id, refused, lineage):
    result, summary, _, data, out = request.getfixturevalue(fixture)
    assert result["exit_status"] == 0 and (result["accepted"], result["refused"], result["packages"]) == (1, 1, 0)
    (item,) = summary["demands"]
    assert item["demand_id"] == demand_id and item["intake"] == {"conclusion": "accepted", "reason_code": "accepted"}
    assert item["license_gate"] == {"status": "refused", "code": "no_outflow", "sources": refused, "lineage": lineage}
    assert item["confirmed_run"]["row_count"] > 0  # refused for what it holds, not an empty run
    assert sorted(p.name for p in out.iterdir()) == ["summary.json", "summary.md"]
    assert not (data / "consumer/outbox" / demand_id).exists()


def test_japan_monthly_earnings_runs_empty_and_delivers_an_empty_package(v13):
    # Fixed by CHRYSANTHEMUM-303 (the name is the one the 901 record cites): 503's area_code "00000" had no declared
    # scheme, so the series was dropped (`unknown_area_scheme`) and an empty package delivered. jp-estat-files now
    # declares JP-estat-area: the months are read as JPN, and the license refuses the package.
    assert _by_release_month(v13["rows"], "cash_earnings_jpy") == {
        (release, month): Decimal(value) for key, release in ((GENKOU, GENKOU_ID), (JUURAI, JUURAI_ID))
        for month, value in WAGES[key].items()}
    assert {r["country"] for r in v13["rows"]} == {"JPN"}
    assert {(g["symbol"], g["reason"]) for g in v13["gaps"]} == {
        # OECD has no wage sample: the second source the demand asks for is a gap, not a substitute.
        ("cash_earnings_jpy", "insufficient_sources")}
    assert v13["gate"] == ("refused", "no_outflow", [ESTAT])


def test_japan_monthly_earnings_is_confirmed_through_the_cloud_list_by_a_null_code(cloud_run):
    # Fixed by CHRYSANTHEMUM-403: the 毎月勤労統計 series has no indicator code, and an entry says so with null.
    filters = {"産業分類": "TL", "規模": "T", "就業形態": "0"}
    result, summary, *_ = cloud_run(V13, [_entry(V13, "cash_earnings_jpy", ESTAT, None, **filters)])
    assert (result["exit_status"], result["error_code"]) == (0, None) and result["confirmed"] == 2
    (binding,) = summary["demands"][0]["bindings"]
    assert binding["indicator_code"] is None and binding["candidates_hit"] == 2
    # A name in place of the missing code still names nothing.
    result, *_, out = cloud_run(V13, [_entry(V13, "cash_earnings_jpy", ESTAT, "現金給与総額", **filters)])
    assert (result["exit_status"], result["error_code"]) == (1, "bindings_unmatched") and not out.exists()


def test_gap_reports_name_what_is_missing(mirror, v13):
    indicators = {i["key"]: i for i in mirror[1]["demands"][0]["indicators"]}
    for key in ("exports_usd", "imports_usd"):
        report = indicators[key]["gap_report"]
        assert report["bound_sources"] == [COMTRADE] and "below_min_sources" in report["gaps"]  # WTO has no pair
    (earnings,) = v13["summary"]["demands"][0]["indicators"]
    # The wage series of both files are the candidates (this generation holds no other e-Stat table).
    assert {(c["source_id"], c["table_key"]) for c in earnings["candidates"]} == {(ESTAT, GENKOU), (ESTAT, JUURAI)}


# ---------------------------------------------------------------- units (301), mirror difference, revision chains (302)


def test_gdp_units_spread_local_currency_and_dollars(gdp):
    _, summary, _, data, _ = gdp
    rows, gaps, _ = _read_run(data, summary["demands"][0]["confirmed_run"]["run_id"])
    assert not {g["symbol"] for g in gaps if g["reason"] == "unit_mismatch"}
    spread = {(r["country"], r["source"]) for r in rows if r["symbol"] == "spread_lcu" and r["value"] is not None}
    # WDI "current LCU" against OECD's currency code of the same country (read as XDC).
    assert spread == {("JPN", WDI), ("JPN", OECD), ("USA", WDI), ("USA", OECD)}
    units = {(r["country"], r["source"]): r["unit"] for r in rows if r["symbol"] == "gdp_lcu_units"}
    assert units["JPN", OECD].startswith("JPY") and units["USA", OECD].startswith("USD")
    assert units["JPN", WDI] == "current LCU（各国本币）"
    # Not shown: EUR end to end. The OECD sample has JPN and USA only, so DEU/FRA have Eurostat alone.
    assert {r["source"] for r in rows if r["country"] in ("DEU", "FRA")} == {EUROSTAT}
    # Finding (units table, from the table itself, not from a run): 301 reads OECD's "EUR" of Germany as XDC, but
    # Eurostat's unit stays "CP_MEUR". Where OECD and Eurostat are both bound (the real list of #002 binds both for
    # DEU and FRA), the local-currency spread would still be `unit_mismatch`.
    (eurostat,) = {r["unit"] for r in rows if r["symbol"] == "gdp_lcu_units" and r["source"] == EUROSTAT}
    assert eurostat == "CP_MEUR"
    assert canonical_unit(EUROSTAT, eurostat, scale_confirmed=True, country="DEU") == "CP_MEUR"
    assert canonical_unit(OECD, "EUR ×10^6", scale_confirmed=True, country="DEU") == "XDC"


def test_trade_mirror_loses_the_usa_import_side(mirror):
    # Fixed by CHRYSANTHEMUM-303 (the name is the one the 901 record cites): UN Comtrade writes the USA as 842, not ISO's
    # 840, and the source declared no area scheme, so the USA-reporter series was dropped (`unknown_area_scheme`). It
    # declares UN-Comtrade now and both sides are read. Fixed by CHRYSANTHEMUM-304: Japan's exports to the USA pair with
    # the USA's imports from Japan, and mirror_gap holds the difference under Japan.
    _, summary, _, data, _ = mirror
    rows, gaps, _ = _read_run(data, summary["demands"][0]["confirmed_run"]["run_id"])
    values = {(r["symbol"], r["country"], r["period"].year): r["value"] for r in rows if r["symbol"] != "mirror_gap"}
    assert values == {("exports_usd", "JPN", 2022): Decimal(148111222333),
                      ("exports_usd", "JPN", 2023): Decimal(151444555666),
                      ("imports_usd", "USA", 2022): Decimal(150777888999),
                      ("imports_usd", "USA", 2023): Decimal(153222111444)}
    assert {(r["country"], r["period"].year): r["value"] for r in rows if r["symbol"] == "mirror_gap"} == {
        ("JPN", 2022): Decimal(-2666666666), ("JPN", 2023): Decimal(-1777555778)}
    reasons = {(g["symbol"], g["reason"]) for g in gaps}
    assert not {reason for symbol, reason in reasons if symbol == "mirror_gap"}
    assert "unknown_area_scheme" not in {reason for _, reason in reasons}


def test_mirror_difference_does_not_align_two_reporters_even_when_both_are_read(cloud_run):
    # CONTROL (a test-only copy of #003 for Japan - Korea, both ISO codes, from the recorded pair files). Fixed by
    # CHRYSANTHEMUM-304 (the name is the one the 901 record cites): a two-input operation joined on the country of the
    # observation, so mirror_gap never found the other reporter's row. mirror_diff now swaps reporter and partner.
    demand = yaml.safe_load((DEMANDS / f"{MIRROR}.yaml").read_text(encoding="utf-8"))
    demand["entities"] = {"countries": ["JPN", "KOR"]}
    entries = [_entry(MIRROR, "exports_usd", COMTRADE, "X", reporter="392", partner="410"),
               _entry(MIRROR, "imports_usd", COMTRADE, "M", reporter="410", partner="392")]
    result, summary, _, data, _ = cloud_run(MIRROR, entries, demand=demand)
    assert result["exit_status"] == 0
    rows, gaps, _ = _read_run(data, summary["demands"][0]["confirmed_run"]["run_id"])
    assert {(r["symbol"], r["country"]) for r in rows if r["value"] is not None} == {
        ("exports_usd", "JPN"), ("imports_usd", "KOR"), ("mirror_gap", "JPN")}
    values = {(r["symbol"], r["period"].year): r["value"] for r in rows}
    gap_rows = [r for r in rows if r["symbol"] == "mirror_gap"]
    assert len(gap_rows) == 2 and {r["country"] for r in gap_rows} == {"JPN"}
    assert all(r["value"] == values["exports_usd", r["period"].year] - values["imports_usd", r["period"].year]
               for r in gap_rows)
    assert not [g for g in gaps if g["symbol"] == "mirror_gap"]


def _imf_deficit_2009(rows, symbol):
    return {r["release_id"]: r["value"] for r in rows
            if r["symbol"] == symbol and r["source"] == IMF and r["period"].year == 2009}


def test_v07_as_written_restarts_the_revision_at_the_code_change(v07):
    # Finding (demand file, 302 not used): V07 declares no revision_chains, so GGB_NGDP and GGXCNL_NGDP have one baseline
    # each.
    _, summary, _, data, _ = v07
    rows, _, _ = _read_run(data, summary["demands"][0]["confirmed_run"]["run_id"])
    delta = _imf_deficit_2009(rows, "revision_delta")
    assert delta["WEO-2009-APR"] == 0 and delta["WEO-2010-APR"] == 0


def _declared(demand_id, indicator, members):
    """A test-only copy of a demand that declares one revision chain (the repository file is unchanged)."""
    data = yaml.safe_load((DEMANDS / f"{demand_id}.yaml").read_text(encoding="utf-8"))
    next(i for i in data["indicators"] if i["key"] == indicator)["revision_chains"] = [members]
    return data


def test_v07_with_a_declared_chain_runs_from_april_2009_across_the_code_change(cloud_run):
    members = [{"source_id": IMF, "table_key": f"WEO:GRC.{code}.A", "indicator_code": code}
               for code in ("GGB_NGDP", "GGXCNL_NGDP")]
    result, summary, _, data, _ = cloud_run(V07, [e for e in _real_list() if e["demand"] == V07],
                                            demand=_declared(V07, "deficit_pct_gdp", members))
    assert result["exit_status"] == 0
    rows, _, _ = _read_run(data, summary["demands"][0]["confirmed_run"]["run_id"])
    value, delta = _imf_deficit_2009(rows, "deficit_pct_gdp"), _imf_deficit_2009(rows, "revision_delta")
    assert len(delta) == 7
    assert delta == {release: v - value["WEO-2009-APR"] for release, v in value.items()}
    assert delta["WEO-2010-APR"] == Decimal("-8.357")


AREA = {"scheme": "test-only-area", "code": "00000"}


def _area_declared(registry):
    """CONTROL ONLY: the real sources, with jp-estat-files declaring a test-only scheme instead of its own."""
    consumers = yaml.safe_load((ROOT / "eval/eltiro/consumers-cloud.yaml").read_text(encoding="utf-8"))["consumers"]
    specs = {sid: registry.get(sid) for sid in consumers[0]["allowed_sources"]}
    specs[ESTAT] = specs[ESTAT].model_copy(update={"scope": {**specs[ESTAT].scope, "area_code_scheme": AREA["scheme"]}})
    return FakeRegistry(list(specs.values()))


def _earnings_control(cloud_run, registry, chain):
    """#004 with the area asked for as a region (test-only scheme), with or without a declared chain."""
    demand = (_declared(V13, "cash_earnings_jpy", [{"source_id": ESTAT, "table_key": t} for t in (JUURAI, GENKOU)])
              if chain else yaml.safe_load((DEMANDS / f"{V13}.yaml").read_text(encoding="utf-8")))
    demand["entities"] = {"regions": [AREA]}
    return _v13_by_store(cloud_run, _area_declared(registry), demand=demand)


@pytest.fixture(scope="module")
def earnings(cloud_run, registry):
    return _earnings_control(cloud_run, registry, chain=True)


def _by_release_month(rows, symbol):
    return {(r["release_id"], f'{r["period"]:%Y-%m}'): r["value"] for r in rows if r["symbol"] == symbol}


def test_control_japan_monthly_earnings_with_the_area_readable(earnings, cloud_run, registry):
    # CONTROL: the revision chain on the synthetic months (the area finding in front of it was fixed by 303).
    expected = {(release, month): Decimal(value) for key, release in ((GENKOU, GENKOU_ID), (JUURAI, JUURAI_ID))
                for month, value in WAGES[key].items()}
    assert _by_release_month(earnings["rows"], "cash_earnings_jpy") == expected
    assert _by_release_month(earnings["rows"], "revision_delta") == {
        **{(JUURAI_ID, month): 0 for month in WAGES[JUURAI]},
        **{(GENKOU_ID, month): WAGES[GENKOU][month] - WAGES[JUURAI][month] for month in WAGES[GENKOU]}}
    assert earnings["gate"] == ("refused", "no_outflow", [ESTAT])
    # Finding (demand file): the two publications are two tables and #004 declares no revision_chains, so without the
    # declaration the "before and after recalculation" difference is zero everywhere.
    unchained = _earnings_control(cloud_run, registry, chain=False)
    delta = _by_release_month(unchained["rows"], "revision_delta")
    assert len(delta) == 6 and set(delta.values()) == {Decimal(0)}


# ---------------------------------------------------------------- package columns (201) and notice (202)
# All four demands are refused (#004 since 303 reads it). The controls below show the package's shape; none is a conclusion.


def _fields(demand_id):
    return yaml.safe_load((DEMANDS / f"{demand_id}.yaml").read_text(encoding="utf-8"))["output"]["fields"]


def _open_package(path):
    return pq.read_table(path / "data.parquet"), (path / NOTICE_NAME).read_text(encoding="utf-8")


def _as_if_raw_ok(registry, source):
    """CONTROL ONLY: the registered source with its outflow level faked; attribution and terms stay the real ones."""
    spec = registry.get(source)
    license = type(spec.license).model_validate({**spec.license.model_dump(), "outflow": Outflow.raw_ok,
                                                 "usage_scope": "redistributable", "redistribution": "allowed"})
    return FakeRegistry([spec.model_copy(update={"license": license})])


def _control_package(data, run_id, demand_id, registry):
    consumers = {c.id: c for c in load_consumers(data).consumers}
    with SQLiteDemandRegistry(data / "eltiro/demands.sqlite3") as demands:
        return package_run(run_id, data_root=data, registry=registry, consumers=consumers, demands=demands)["path"]


def test_control_trade_mirror_columns_and_notice(mirror, registry):
    _, summary, _, data, _ = mirror
    path = _control_package(data, summary["demands"][0]["confirmed_run"]["run_id"], MIRROR,
                            _as_if_raw_ok(registry, COMTRADE))
    table, notice = _open_package(path)
    assert table.column_names == _fields(MIRROR)
    assert {"reporter", "partner", "valuation"} <= set(table.column_names)
    rows = table.to_pylist()
    assert {(r["reporter"], r["partner"]) for r in rows if r["exports_usd"] is not None} == {("392", "842")}
    # Fixed by CHRYSANTHEMUM-303 (was: every imports_usd empty, the USA side dropped).
    assert {(r["reporter"], r["partner"]) for r in rows if r["imports_usd"] is not None} == {("842", "392")}
    # Finding: the Comtrade identity carries no valuation, so the column the demand wants for CIF/FOB is always empty.
    assert {r["valuation"] for r in rows} == {None}
    assert f"## {COMTRADE}" in notice and registry.get(COMTRADE).license.attribution in notice


def test_control_japan_monthly_earnings_columns_and_notice(earnings, registry):
    path = _control_package(earnings["data"], earnings["run_id"], V13, _as_if_raw_ok(registry, ESTAT))
    table, notice = _open_package(path)
    assert table.column_names == _fields(V13) and "month" in table.column_names
    assert {r["month"] for r in table.to_pylist()} == set(WAGES[GENKOU])
    assert f"## {ESTAT}" in notice and registry.get(ESTAT).license.attribution in notice


@pytest.mark.parametrize("demand_id,indicator,source,code,dimensions", [
    (V07, "deficit_pct_gdp", IMF, "GGXCNL_NGDP", {"COUNTRY": "GRC"}),
    # World totals: the demand's own counterexample, confirmed here only to get a WTO package under the real license.
    (MIRROR, "exports_usd", WTO, "ITS_MTV_AX", {}),
])
def test_control_raw_ok_sources_are_delivered_with_their_real_notice(cloud_run, registry, demand_id, indicator, source,
                                                                     code, dimensions):
    result, summary, _, _, out = cloud_run(demand_id, [_entry(demand_id, indicator, source, code, **dimensions)])
    assert result["exit_status"] == 0 and (result["packages"], result["refused"]) == (1, 0)
    gate = summary["demands"][0]["license_gate"]
    assert gate["status"] == "passed" and gate["uploaded"] is True and gate["lineage"] == {source: "raw_ok"}
    table, notice = _open_package(out / "packages" / demand_id)
    assert table.column_names == _fields(demand_id) and table.num_rows == gate["row_count"] > 0
    license = registry.get(source).license
    for text in (f"## {source}", license.attribution, license.name, license.url, license.notes):
        assert text and text in notice


# ---------------------------------------------------------------- requirement 2: no observation value in any summary


@pytest.mark.parametrize("fixture", ["gdp", "v07", "mirror", "v13"])
def test_every_summary_passes_the_value_check(request, offline, fixture):
    got = request.getfixturevalue(fixture)
    summary, text, data = (got["summary"], got["text"], got["data"]) if fixture == "v13" else got[1:4]
    demand = summary["demands"][0]
    with (SQLiteDemandRegistry(data / "eltiro/demands.sqlite3") as demands, SQLiteMatchStore(data) as matches,
          wiring.open_generation_views(data) as views):
        active = next(d for d in demands.list_active() if d.id == demand["demand_id"])
        records = matches.for_demand(active.id, active.version, GENERATION)
        needles = offline.summary_needles(views.observations, records)
    assert records and summary["no_observation_values"] is True
    offline.check_summary(text, needles)
    # Finding (101, by design): only numbers of 7 digits or more are searched. V07's percentages and the six-digit yen of
    # #004 cannot be seen by it; there the whitelist is the only guard. So #004 has no needle at all.
    assert bool(needles) is (fixture != "v13")
    # Independent of the check: no value of five digits or more of the demand's run (for #004, run outside the cloud
    # script, of the wages in the generation) is a number of the summary.
    if fixture == "v13":
        values = {str(v) for months in WAGES.values() for v in months.values()}
    else:
        run_rows = _read_run(data, demand["confirmed_run"]["run_id"])[0]
        values = {offline.plain_number(r["value"]) for r in run_rows if r["value"] is not None}
    long = {v for v in values if len(v.replace(".", "")) >= 5}
    assert long and not long & {offline.plain_number(t) for t in offline.NUMBER_TOKEN.findall(text)}


def test_trade_mirror_summary_holds_no_comtrade_amount(offline, mirror):
    _, summary, text, data, _ = mirror
    amounts = {str(v) for pair in AMOUNTS.values() for v in pair.values()}
    for reporter, partner in m3.COMTRADE_FILES:  # and the amounts of the six other candidate pairs, from their bytes
        doc = json.loads((FIX / "comtrade" / f"data_{reporter}_{partner}_2022-2023.json").read_bytes())
        amounts |= {offline.plain_number(str(row[name])) for row in doc["data"]
                    for name in ("primaryValue", "cifvalue", "fobvalue") if row[name] is not None}
    assert len(amounts) > 8 and not [a for a in amounts if a in text]
    candidates = [c for i in summary["demands"][0]["indicators"] for c in i["candidates"] if c["source_id"] == COMTRADE]
    assert {(c["fixed_dimensions"]["reporter"], c["fixed_dimensions"]["partner"]) for c in candidates} >= {
        (str(a), str(b)) for a, b in AMOUNTS}
    # The check is not vacuous: it knows the amounts of the candidates, also the rejected ones, and refuses each.
    with SQLiteMatchStore(data) as matches, wiring.open_generation_views(data) as views:
        needles = offline.summary_needles(views.observations, matches.for_demand(MIRROR, 1, GENERATION))
    primary = {str(v) for pair in AMOUNTS.values() for v in pair.values()}
    assert primary <= needles
    for amount in primary:
        with pytest.raises(offline.Failure, match="^summary_has_observation_value$"):
            offline.check_summary(text + f'"leak": {amount}.0', needles)
