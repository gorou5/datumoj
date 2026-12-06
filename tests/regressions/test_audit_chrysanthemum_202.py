"""202: every bundle carries NOTICE.md built from the registry's license blocks."""

from hashlib import sha256

from datumoj.eltiro import package
from datumoj.eltiro.testing.fakes import FakeDemandRegistry
from datumoj.eltiro.testing.samples import make_demand
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import make_spec
from tests.eltiro.test_executor import consumer
from tests.eltiro.test_package import write_run

WTO = {"name": "ODbL 1.0 + WTO 网站版权页", "url": "https://www.wto.org/english/info_e/copyrights_permissions_e.htm",
       "attribution": "Source: World Trade Organization, WTO Stats, made available under the ODbL 1.0.",
       "notes": "输出须带署名和 ODbL 通知", "usage_scope": "redistributable", "redistribution": "allowed",
       "outflow": "raw_ok"}
IMF = {"name": "IMF Copyright and Usage", "url": "https://www.imf.org/en/About/copyright-and-terms",
       "attribution": "International Monetary Fund. World Economic Outlook (WEO).",
       "notes": "输出包须附 IMF 使用条件", "usage_scope": "redistributable", "redistribution": "allowed",
       "outflow": "raw_ok"}


def observation(source, n):
    return {"source_id": source, "table_key": "t", "obs_id": f"obs-{n}", "snapshot_sha256": "ab" * 32, "release_id": "R1"}


def deliver(root, imf=IMF):
    root.mkdir(parents=True, exist_ok=True)
    demand = make_demand(output={"fields": ["country", "year", "source", "gdp", "citation_id"], "format": ["csv"]},
                         accept_outflow=["raw_ok"])
    config = consumer(("intl-wto", "intl-imf-weo"), accept_outflow=["raw_ok"])
    demands = FakeDemandRegistry()
    demands.register(demand)
    registry = FakeRegistry([make_spec("intl-wto", license=WTO), make_spec("intl-imf-weo", license=imf)])
    record = write_run(root, ("1", "2"), demand=demand,
                       inputs=[observation("intl-wto", 0), observation("intl-imf-weo", 1), observation("intl-wto", 2)])
    return package.package_run(record["run_id"], data_root=root, registry=registry,
                               consumers={config.id: config}, demands=demands)["path"]


def test_wto_and_imf_notice_content_and_listing(tmp_path):
    path = deliver(tmp_path)
    text = (path / "NOTICE.md").read_text()
    assert text.index("## intl-imf-weo") < text.index("## intl-wto") and text.count("## intl-wto") == 1
    for value in (*WTO.values(), *IMF.values()):
        if isinstance(value, str) and value not in ("redistributable", "allowed", "raw_ok"):
            assert value in text
    import json
    delivery = json.loads((path / "delivery.json").read_bytes())
    assert delivery["files"] == [{"name": "NOTICE.md", "sha256": sha256((path / "NOTICE.md").read_bytes()).hexdigest()}]
    assert delivery["counts"]["file_count"] == len(list(path.iterdir()))


def test_missing_attribution_and_url_are_stated_unregistered(tmp_path):
    path = deliver(tmp_path, imf={**IMF, "attribution": None, "url": None})
    section = (path / "NOTICE.md").read_text().split("## intl-wto")[0]
    assert "- 署名：未登记" in section and "- 链接：未登记" in section


def test_package_bytes_reproducible(tmp_path):
    first, second = deliver(tmp_path / "a"), deliver(tmp_path / "b")
    names = sorted(p.name for p in first.iterdir())
    assert names == sorted(p.name for p in second.iterdir()) and "NOTICE.md" in names
    assert (first / "NOTICE.md").read_bytes() == (second / "NOTICE.md").read_bytes()
    for name in names:
        if name != "delivery.json":  # carries the random run id
            assert (first / name).read_bytes() == (second / name).read_bytes() or name == "manifest.json"
