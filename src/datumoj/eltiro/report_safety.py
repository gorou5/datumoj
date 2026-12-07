"""What may be written into reports that leave the machine; shared by the cloud summary and the scorer."""

# The only dimension keys whose values the summary shows (compared in lower case): identifiers of an entity, flow,
# classification, period or unit. Every other key is only counted, because a parser may put an amount or a dataset
# checksum into ``dims`` (Comtrade: fobvalue, cifvalue, datasetChecksum). Extend this set deliberately, never by pattern.
SUMMARY_DIMENSIONS = frozenset({
    "reporter", "partner", "partner2", "flow", "cmd", "classification", "customs", "mot", "year", "freq", "unit",
    "unit_measure", "ref_area", "country", "geo", "sector", "indicator", "table_identifier", "price_base",
    "transformation", "valuation", "frequency", "currency", "na_item", "activity", "counterpart_sector", "expenditure",
    "instr_asset", "transaction"})
