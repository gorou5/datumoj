from datumoj.eltiro.areas import BY_SCHEME, ROWS, country, detect_scheme
from datumoj.eltiro.models import ISO_ALPHA3


def test_crosswalk_complete_bijective_and_leading_zeroes():
    assert len(ROWS) == 249
    assert {r[1] for r in ROWS} == ISO_ALPHA3
    for scheme, mapping in BY_SCHEME.items():
        # JP-estat-area holds the one nationwide code; every other scheme covers all of ISO 3166-1.
        assert len(mapping) == len(set(mapping.values())) == (1 if scheme == "JP-estat-area" else 249)
        for code, alpha3 in mapping.items():
            assert country(code, scheme) == alpha3
    assert country("004", "ISO3166-1-numeric") == "AFG"
    assert country("4", "ISO3166-1-numeric") is None
    assert country("jp", "ISO3166-1-alpha2") is None
    assert country("JP", None) is None


def test_scheme_detection_never_guesses_unknown_mixed_or_conflicting_codes():
    assert detect_scheme(["JP", "US"], []) == "ISO3166-1-alpha2"
    assert detect_scheme(["JPN", "USA"], []) == "ISO3166-1-alpha3"
    assert detect_scheme(["392", "840"], []) == "ISO3166-1-numeric"
    for areas in ([], ["ZZZ"], ["JP", "USA"], ["13000"]):
        assert detect_scheme(areas, []) is None
    assert detect_scheme(["JP"], ["custom"]) == "custom"
    assert detect_scheme(["JP"], ["custom", "ISO3166-1-alpha2"]) is None


def test_eurostat_geo_is_declared_only_and_maps_el_uk_but_not_gr_gb_or_aggregates():
    assert [country(c, "Eurostat-geo") for c in ("EL", "UK", "DE")] == ["GRC", "GBR", "DEU"]
    assert [country(c, "Eurostat-geo") for c in ("GR", "GB", "EU27_2020", "EA20")] == [None] * 4
    alpha2 = BY_SCHEME["ISO3166-1-alpha2"]
    changed = {c for c in alpha2.keys() ^ BY_SCHEME["Eurostat-geo"].keys()}
    assert changed == {"GR", "GB", "EL", "UK"}
    assert all(BY_SCHEME["Eurostat-geo"][c] == a3 for c, a3 in alpha2.items() if c not in {"GR", "GB"})
    # Never auto-detected: alpha-2 stays alpha-2, a set with EL stays unknown, a declaration wins.
    assert detect_scheme(["DE", "FR"], []) == "ISO3166-1-alpha2"
    assert detect_scheme(["EL", "DE"], []) is None
    assert detect_scheme(["EL"], ["Eurostat-geo"]) == "Eurostat-geo"


def test_un_comtrade_is_iso_numeric_with_its_own_codes_replacing_the_iso_ones():
    own = {"842": "USA", "251": "FRA", "757": "CHE", "699": "IND", "579": "NOR"}
    assert {c: country(c, "UN-Comtrade") for c in own} == own
    assert [country(c, "UN-Comtrade") for c in ("840", "250", "756", "356", "578")] == [None] * 5
    assert [country(c, "UN-Comtrade") for c in ("392", "410", "156", "276")] == ["JPN", "KOR", "CHN", "DEU"]
    # The parser writes str(int): no leading zeroes, and nothing is padded or stripped on lookup.
    assert country("36", "UN-Comtrade") == "AUS" and country("036", "UN-Comtrade") is None
    # World (0) and "Other Asia, nes" (490) are not countries; 490 is not guessed to be TWN.
    assert [country(c, "UN-Comtrade") for c in ("0", "490")] == [None] * 2
    iso = {str(int(code)): alpha3 for code, alpha3 in BY_SCHEME["ISO3166-1-numeric"].items()}
    assert {alpha3 for code, alpha3 in iso.items() if BY_SCHEME["UN-Comtrade"].get(code) != alpha3} == set(own.values())
    assert detect_scheme(["392", "842"], []) is None  # declared only
    assert detect_scheme(["392", "842"], ["UN-Comtrade"]) == "UN-Comtrade"


def test_jp_estat_area_maps_only_the_nationwide_code():
    assert country("00000", "JP-estat-area") == "JPN"
    assert [country(c, "JP-estat-area") for c in ("13000", "01000", "13101", "000001", "0", "JPN", "392")] == [None] * 7
    assert detect_scheme(["00000"], []) is None
    assert detect_scheme(["00000", "13000"], ["JP-estat-area"]) == "JP-estat-area"
