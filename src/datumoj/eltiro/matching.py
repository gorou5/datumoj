"""Deterministic matching and local vector recall against caller-frozen read views.

The host supplies registered demands, trusted consumer configuration and read views
already fixed to ``generation`` (as with generate_profiles). No state-store reads,
model discovery, cloud clients or Rikolto writes occur here.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from pathlib import Path

from pydantic import TypeAdapter

from datumoj.eltiro.areas import BY_SCHEME
from datumoj.eltiro.concept_notes import list_concept_notes
from datumoj.eltiro.contracts import BATCH_QUERY_TIMEOUT_S, ProfileStore
from datumoj.eltiro.match_store import MatchResult, SQLiteMatchStore, series_key
from datumoj.eltiro.model_match import _context, _model_config, _run_inputs, judge_candidates
from datumoj.eltiro.models import (
    Compatibility,
    ConsumerConfig,
    DemandSpec,
    Generation,
    MatchEvidence,
    MatchRecord,
    SeriesIdentity,
    SeriesProfile,
    content_hash,
    series_dimensions,
)
from datumoj.eltiro.units import UNIT_CODES, canonical_unit
from datumoj.rikolto.core.contracts import CatalogStore, ChunkStore, Embedder, ObservationStore
from datumoj.rikolto.core.models import GenerationToken

MAX_K = 50
# Version of the matching algorithm. It is part of the matching configuration (see _matching_config), so a stored
# result made by another version is never reused: raise it whenever scoring, keywords or candidate rules change.
# 1: implicit (keyword overlap without generic words or units); 2: generic-word list, unit ranking (WISTERIA-814);
# 3: keyword-only deterministic hits are ranked by confidence (then preferred source, then series identity) before any
# evidence is read and only the first MAX_K per indicator become records; the cut count goes into the reason (WISTERIA-907).
# 4: series whose dimensions conflict with the indicator's declared ones, and the consumer's match-excluded sources, are no
# longer candidates (CHRYSANTHEMUM-402).
# 5: unit ranking agrees on the unit as written or as the country's national currency (CHRYSANTHEMUM-404).
MATCH_ALGORITHM = 5
# Confidence added/removed when the demand unit and the profile unit are listed in units.py and agree/differ.
UNIT_BONUS = 0.05
# Codes are whole ASCII tokens containing digits or structured separators.
_CODE = re.compile(r"(?<![\w./:-])[A-Za-z0-9]+(?:[._:/-][A-Za-z0-9]+)*(?!\w|[._:/-][A-Za-z0-9])")


def _codes(text: str) -> set[str]:
    return {t for t in _CODE.findall(text)
            if any(c.isdigit() for c in t) or any(c in "._:/-" for c in t)}


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


# Fixed list of words that carry no concept on their own. It is part of the algorithm (MATCH_ALGORITHM), the same for every
# generation and every set of profiles: it is never derived from document frequencies. A generic word is neither a keyword
# hit nor part of the confidence numerator or denominator.
_FUNCTION_WORDS = frozenset({
    "a", "an", "and", "or", "of", "the", "in", "on", "at", "to", "for", "by", "with", "from", "per", "as", "is", "are",
    "be", "not", "than", "that", "this", "its", "it",
})
# Words that statistical series names use for many unrelated concepts: V07's "Government consolidated gross debt" and
# "Net lending (+)/net borrowing (-), general government" made IMF/OECD/WDI GDP series candidates of the Eurostat debt
# and deficit indicators (WISTERIA-903 findings); the qualifier is not the concept.
_STAT_GENERIC = frozenset({"total", "general", "government", "gross", "net", "rate", "rates", "data", "other", "all", "index"})
_GENERIC_WORDS = _FUNCTION_WORDS | _STAT_GENERIC
# Terms made of generic words that still name a concept: "general government" is the SNA sector, and IMF's pre-2010
# deficit series is called just "General government balance" (V07's GGB_NGDP shares no other word with V07's examples).
_GENERIC_TERMS = frozenset({"general government"})
# CJK bigrams of the same kind, listed only where a test shows the noise: the three bigrams of "\u4e00\u822c\u653f\u5e9c" (general
# government, in V07's concept texts).
_GENERIC_CJK = frozenset({"\u4e00\u822c", "\u822c\u653f", "\u653f\u5e9c"})


def _keywords(text: str) -> set[str]:
    # Latin words and CJK bigrams permit partial Japanese/Chinese phrase recall.
    normal = _normal(text)
    words = set(re.findall(r"[^\W_]+", normal))
    for run in re.findall(r"[\u3040-\u30ff\u3400-\u9fff]+", normal):
        words.update(run[i:i + 2] for i in range(len(run) - 1))
    # Generic words never match alone, but a listed term made of them is one keyword.
    flat = re.sub(r"\s+", " ", normal)
    terms = {t for t in _GENERIC_TERMS if re.search(rf"(?<!\w){t}(?!\w)", flat)}
    # Single ASCII letters are fragments ("U.S." -> u, s; "country's" -> s), not words.
    kept = {w for w in words - _GENERIC_WORDS - _GENERIC_CJK if not (len(w) == 1 and w.isascii() and w.isalpha())}
    return kept | terms


def _profile_text(profile: SeriesProfile) -> str:
    return "\n".join(text for values in (profile.names, profile.descriptions)
                     for _, text in sorted(values.items()))


def _profile_country(profile):
    """The profile's only country (ISO alpha-3) from source metadata, else None."""
    areas = profile.areas
    if len(areas) != 1 or "areas" in profile.model_generated_fields:
        return None
    return areas[0] if areas[0] in BY_SCHEME["ISO3166-1-alpha3"] else None


def _profile_unit(profile):
    """The profile's unit as a comparable code (units.py table; an unlisted unit stays its own text)."""
    return canonical_unit(profile.series.source_id, profile.unit, scale_confirmed=profile.scale.multiplier is not None,
                          country=_profile_country(profile))


_UNIT_CODES = frozenset(c.casefold() for c in UNIT_CODES.values())


def _listed_unit(profile):
    """True only when canonical_unit knows the profile's unit: listed in the table, or its country's national currency."""
    source, unit = profile.series.source_id, profile.unit
    if (source, unit) in UNIT_CODES:
        return True
    confirmed = profile.scale.multiplier is not None
    without_country = canonical_unit(source, unit, scale_confirmed=confirmed)
    if _profile_unit(profile) != without_country:  # read as XDC because of the country
        return True
    # With a confirmed scale canonical_unit drops the OECD "x10^n" suffix first; then the remaining text must be listed.
    return confirmed and without_country != unit and (source, unit.partition(" ×10^")[0]) in UNIT_CODES


def _unit_codes(profile):
    """The casefolded codes a demand unit may agree with: read by the country (XDC) and as written.

    A demand that names the currency itself ("JPY", "USD") still agrees with a series read as XDC.
    """
    as_written = canonical_unit(profile.series.source_id, profile.unit,
                                scale_confirmed=profile.scale.multiplier is not None)
    return {c.strip().casefold() for c in (_profile_unit(profile), as_written)}


def _unit_adjustment(indicator, profile):
    """(+/- confidence, reason) from the explicit unit table only; an unlisted unit is never inferred from its wording.

    Both sides must be known: the profile's unit is listed in UNIT_CODES for its source and the demand's unit is one
    of the table's codes (USD, XDC, PERCENT). Demand units written otherwise (EUR, percent_of_gdp) are left alone.
    """
    if indicator.unit is None or profile.unit is None:
        return 0.0, None
    wanted = indicator.unit.strip().casefold()
    if wanted not in _UNIT_CODES or not _listed_unit(profile):
        return 0.0, None
    if wanted in _unit_codes(profile):
        return UNIT_BONUS, f"unit same +{UNIT_BONUS}"
    return -UNIT_BONUS, f"unit different -{UNIT_BONUS}"


def _conflicts(indicator, profile):
    """True only when the series has a declared dimension with another value; a missing dimension is no conflict."""
    dimensions = profile.series.fixed_dimensions
    return any(key in dimensions and dimensions[key] != value for key, value in indicator.dimensions.items())


def _candidates(profiles, consumer):
    """The profiles this consumer may be matched with, in series identity order (shared with incremental re-matching)."""
    return sorted((p for p in profiles if p.series.source_id in consumer.allowed_sources
                   and p.series.source_id not in consumer.match_excluded_sources),
                  key=lambda p: series_key(p.series))


def _eligible(indicators, candidates):
    """Per indicator, the indices of the candidates its declared dimensions allow."""
    return [[n for n, p in enumerate(candidates) if not _conflicts(i, p)] for i in indicators]


def _recall(candidates, vectors, queries, eligible, k):
    """Per indicator, {candidate index: score} of the top k among its eligible candidates."""
    result = []
    for allowed, query in zip(eligible, queries, strict=True):
        recalled = _recall_scores([candidates[n] for n in allowed], [vectors[n] for n in allowed], query, k)
        result.append({allowed[n]: score for n, score in recalled.items()})
    return result


def _confidence(base, preferred, unit_delta):
    """Final confidence of a candidate from its base score; the cut ranks by this same number."""
    return round(max(0.0, min(1.0, base + (0.02 if preferred else 0.0) + unit_delta)), 6)


def _compatibility(indicator, profile, official):
    unit = "unknown"
    if indicator.unit is not None and profile.unit is not None:
        unit = "same" if indicator.unit.strip().casefold() in _unit_codes(profile) else "different"
    return Compatibility(unit=unit, methodology="same" if official else "unknown",
                         survey="same" if official else "unknown")


class _EvidenceReader:
    def __init__(self, generation, observations, catalog, chunks):
        self.generation, self.observations = generation, observations
        self.catalog, self.chunks = catalog, chunks
        self.tables = {}
        self.documents = None

    def for_profile(self, profile: SeriesProfile) -> list[MatchEvidence]:
        series = profile.series
        items = []
        if profile.availability == "observations":
            key = (series.source_id, series.table_key)
            if key not in self.tables:
                summary = next((t for t in self.observations.describe().tables
                                if (t.source_id, t.table_key) == key), None)
                if summary is None:
                    self.tables[key] = []
                else:
                    where = " AND ".join(f"{k} = '{v.replace(chr(39), chr(39) * 2)}'"
                                         for k, v in zip(("source_id", "table_key"), key))
                    result = self.observations.query_readonly(
                        f"SELECT * FROM observations WHERE {where}", max_rows=max(1, summary.rows),
                        timeout_s=BATCH_QUERY_TIMEOUT_S)
                    if (result.generation_token is not None
                            and GenerationToken.parse(result.generation_token).generation != self.generation):
                        raise ValueError("evidence generation mismatch")
                    self.tables[key] = result.provenance
            for row in self.tables[key]:
                identity = SeriesIdentity(source_id=row.source_id, table_key=row.table_key, indicator=row.indicator,
                                          indicator_code=row.indicator_code,
                                          fixed_dimensions=series_dimensions(row.dims, row.time_label))
                if (identity == series and (profile.survey is None or row.survey == profile.survey)
                        and (profile.unit is None or (row.unit is not None
                             and row.unit.strip().casefold() == profile.unit.strip().casefold()))):
                    items.append((row.source_id, row.snapshot_sha256, row.locator))
        elif profile.availability == "catalog_only":
            if series.table_key.startswith("catalog:"):
                dataset = self.catalog.get_dataset(series.table_key.removeprefix("catalog:"))
                if (dataset is not None and dataset.source_id == series.source_id
                        and dataset.snapshot_sha256 is not None and dataset.locator is not None):
                    items.append((dataset.source_id, dataset.snapshot_sha256, dataset.locator))
        else:
            if self.documents is None:
                self.documents = []
                for chunk in self.chunks.iter_chunks():
                    document = self.chunks.get_document(chunk.doc_key, chunk.snapshot_sha256)
                    if document is not None:
                        self.documents.append((document, chunk))
            for document, chunk in self.documents:
                if (document.source_id == series.source_id and chunk.source_id == series.source_id
                        and series.table_key == f"document:{document.kind or 'unknown'}"
                        and document.snapshot_sha256 == chunk.snapshot_sha256):
                    items.append((chunk.source_id, chunk.snapshot_sha256, chunk.locator))
        # One source-owned locator is sufficient; stable choice does not invent hashes.
        return [MatchEvidence(profile_field="series", source_id=s, snapshot_sha256=h, locator=l)
                for s, h, l in sorted(set(items))[:1]]


def _checked_vectors(vectors, count, dim):
    if len(vectors) != count:
        raise ValueError("embedding count mismatch")
    output = []
    for vector in vectors:
        if (len(vector) != dim or any(isinstance(v, bool) or not isinstance(v, (float, int))
                                     or not math.isfinite(v) for v in vector)):
            raise ValueError("invalid embedding vector")
        norm = math.hypot(*vector)
        if not math.isfinite(norm):
            raise ValueError("invalid embedding norm")
        output.append([v / norm if norm else 0.0 for v in vector])
    return output


def _vectors(data_root, generation, embedder, texts):
    identity = {"generation": generation, "model": embedder.model, "dim": embedder.dim}
    path = Path(data_root) / "eltiro" / "vectors" / f"generation-{generation}" / (content_hash(identity) + ".sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS model (identity TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS vectors (digest TEXT PRIMARY KEY, vector TEXT NOT NULL)")
            stored = db.execute("SELECT identity FROM model").fetchall()
            if stored and (len(stored) != 1 or json.loads(stored[0][0]) != identity):
                raise ValueError("embedding model mismatch")
            if not stored:
                db.execute("INSERT INTO model VALUES (?)", (json.dumps(identity),))
            found, missing = {}, {}
            for text in texts:
                digest = content_hash(text)
                row = db.execute("SELECT vector FROM vectors WHERE digest=?", (digest,)).fetchone()
                if row:
                    found[digest] = _checked_vectors([json.loads(row[0])], 1, embedder.dim)[0]
                else:
                    missing[digest] = text
            if missing:
                embedded = _checked_vectors(embedder.embed(list(missing.values())), len(missing), embedder.dim)
                for digest, vector in zip(missing, embedded, strict=True):
                    db.execute("INSERT INTO vectors VALUES (?,?)", (digest, json.dumps(vector)))
                    found[digest] = vector
            return [found[content_hash(text)] for text in texts]
    finally:
        db.close()


def _recall_scores(candidates, vectors, query, k):
    scores = [(sum(a * b for a, b in zip(query, v, strict=True)), n)
              for n, v in enumerate(vectors)]
    scores.sort(key=lambda item: (-item[0], series_key(candidates[item[1]].series)))
    return {n: max(0.0, min(1.0, score)) for score, n in scores[:k]}


def _matching_config(demand, consumer, deterministic, vector, embedder, k):
    """Shared validation/fingerprint for full matching and unchanged-result carry."""
    if not isinstance(deterministic, bool) or not isinstance(vector, bool) or not (deterministic or vector):
        raise ValueError("at least one matching tier must be enabled")
    if vector and embedder is None and not deterministic:
        raise ValueError("vector-only matching requires an Embedder")
    if type(k) is not int or not 1 <= k <= MAX_K:
        raise ValueError("invalid vector recall limit")
    if demand.consumer != consumer.id:
        raise ValueError("consumer mismatch")
    model = None
    if vector and embedder is not None:
        if (not isinstance(embedder.model, str) or not embedder.model.strip()
                or type(embedder.dim) is not int or embedder.dim < 1):
            raise ValueError("invalid embedding model identity")
        model = [embedder.model, embedder.dim]
    return content_hash({"demand": demand.model_dump(mode="json"), "consumer": consumer.model_dump(mode="json"),
                         "deterministic": deterministic, "vector": vector, "model": model, "k": k,
                         "algorithm": MATCH_ALGORITHM}), model


def match_demand(
    demand: DemandSpec, generation: int, *, profiles: ProfileStore, consumer: ConsumerConfig,
    observations: ObservationStore, catalog: CatalogStore, chunks: ChunkStore,
    store: SQLiteMatchStore, embedder: Embedder | None = None,
    deterministic: bool = True, vector: bool = True, k: int = 10,
    model: bool = False, router=None, cache=None, licenses=None, policy=None,
    generation_token=None, providers=None,
) -> MatchResult:
    """Persist one complete run; errors leave previous matches intact.

    ``embedder`` is a trusted host-injected LOCAL implementation of Embedder, never
    loaded from demand text. The host must freeze all three Rikolto views to the
    supplied generation; this function neither pins nor reads publication state.
    """
    demand = DemandSpec.model_validate(demand.model_dump())
    consumer = ConsumerConfig.model_validate(consumer.model_dump())
    TypeAdapter(Generation).validate_python(generation)
    config, vector_model = _matching_config(demand, consumer, deterministic, vector, embedder, k)
    config = _model_config(config, model, policy, generation_token)
    if model:
        _context(demand, consumer, generation, generation_token, router, cache, licenses, policy)
    cached = store.load_result(demand.id, demand.version, generation, config)
    if cached is not None:
        if model:
            _run_inputs("match_judge", demand, generation, data_root=store.path.parent.parent,
                        consumer=consumer, router=router, cache=cache, licenses=licenses, policy=policy,
                        generation_token=generation_token, providers=providers or {})
        return cached
    listed = []
    seen = set()
    for raw in profiles.list(generation):
        profile = SeriesProfile.model_validate(raw.model_dump())
        key = series_key(profile.series)
        if profile.generation != generation or key in seen:
            raise ValueError("invalid profile generation or duplicate identity")
        seen.add(key)
        listed.append(profile)
    candidates = _candidates(listed, consumer)
    history = {}
    # Deliberately do not carry decisions across demand versions: concepts may change.
    for record in sorted(store.for_demand(demand.id, demand.version), key=lambda r: r.generation):
        if record.generation < generation or (model and record.generation == generation):
            history[(record.indicator_key, series_key(record.series))] = record.confirmation
    reader = _EvidenceReader(generation, observations, catalog, chunks)
    texts = [_profile_text(p) for p in candidates]
    queries = ["\n".join([i.concept, *i.examples.positive]) for i in demand.indicators]
    vectors = None
    if vector_model is not None:
        vectors = _vectors(store.path.parent.parent, generation, embedder, texts + queries)
    records, missing, evidence_cache = [], {}, {}
    indicator_codes = [_codes(q) for q in queries]
    indicator_words = [_keywords(q) for q in queries]
    # Declared dimensions filter before any scoring, so a conflicting series takes no place in the recall or the cut.
    eligible = _eligible(demand.indicators, candidates)
    vector_scores = ([{} for _ in demand.indicators] if vectors is None
                     else _recall(candidates, vectors, vectors[len(candidates):], eligible, k))
    eligible = [set(allowed) for allowed in eligible]
    # Pass 1 reads no evidence: per indicator the profiles that could become a record, with what decides their rank.
    # Each profile's keywords are cut once here (not once per indicator).
    hits = [[] for _ in demand.indicators]
    for n, profile in enumerate(candidates):
        key = series_key(profile.series)
        profile_words = _keywords(texts[n])
        profile_codes = {c.code for c in profile.concept_ids}
        for index, indicator in enumerate(demand.indicators):
            if n not in eligible[index]:
                continue
            codes = indicator_codes[index]
            indicator_code = bool(profile.series.indicator_code and profile.series.indicator_code in codes)
            concept = bool(profile_codes & codes)
            if "concept_ids" in profile.model_generated_fields:
                concept = False
            official = indicator_code or concept
            overlap = len(indicator_words[index] & profile_words)
            prior = history.get((indicator.key, key), "pending")
            det_hit = deterministic and (official or concept or overlap > 0)
            if not det_hit and n not in vector_scores[index] and not (deterministic and prior != "pending"):
                continue
            hits[index].append((n, key, indicator_code, concept, official, overlap, prior, det_hit))
    for index, indicator in enumerate(demand.indicators):
        # Only a keyword-only deterministic hit with no human decision and no vector recall can be cut: official code
        # hits, concept code hits, decided series and vector candidates are always read and take no place of the cap.
        def cuttable(hit, scores=vector_scores[index]):
            return hit[7] and not hit[4] and hit[6] == "pending" and hit[0] not in scores

        def rank(hit, indicator=indicator, words=indicator_words[index]):
            profile = candidates[hit[0]]
            preferred = profile.series.source_id in indicator.preferred_sources
            score = _confidence(0.4 + 0.4 * hit[5] / len(words), preferred, _unit_adjustment(indicator, profile)[0])
            return -score, not preferred, hit[0]  # candidates are sorted by series_key: the index is the identity order

        ranked = sorted((h for h in hits[index] if cuttable(h)), key=rank)
        cut = {h[0] for h in ranked[MAX_K:]}
        note = (f"deterministic keyword hits cut to top {MAX_K} before reading evidence: {len(cut)} of {len(ranked)} not read"
                if cut else None)
        for n, key, indicator_code, concept, official, overlap, prior, det_hit in hits[index]:
            if n in cut:
                continue
            profile = candidates[n]
            if key not in evidence_cache:
                evidence_cache[key] = reader.for_profile(profile)
            evidence = evidence_cache[key]
            if not evidence:
                missing[key] = profile.series
                continue
            negative_text = _normal("\n".join([texts[n], profile.series.indicator_code or "",
                                               *(c.code for c in profile.concept_ids),
                                               profile.methodology or "", profile.survey or ""]))
            negatives = [i + 1 for i, example in enumerate(indicator.examples.negative)
                         if _normal(example) in negative_text
                         or bool(_codes(example) & {profile.series.indicator_code, *(c.code for c in profile.concept_ids)})]
            preferred = profile.series.source_id in indicator.preferred_sources
            compatibility = _compatibility(indicator, profile, official)
            reasons = []
            if det_hit:
                tier = "deterministic"
                confidence = (0.95 if indicator_code else 0.85 if concept
                              else 0.4 + 0.4 * overlap / len(indicator_words[index]))
                reasons.append("official code exact" if indicator_code else "concept code exact" if concept else "keyword overlap")
            else:
                tier = "vector" if n in vector_scores[index] else "deterministic"
                confidence = 0.8 * vector_scores[index][n] if n in vector_scores[index] else 0.0
                reasons.append("local vector recall" if n in vector_scores[index] else "carried human decision")
            # A carried decision (no recall score) keeps confidence 0; only real matches are ranked by unit.
            unit_delta, unit_reason = (_unit_adjustment(indicator, profile)
                                       if det_hit or n in vector_scores[index] else (0.0, None))
            confidence = _confidence(confidence, preferred, unit_delta)
            if official:
                reasons.append("official code defines methodology and survey")
            if negatives:
                reasons.append("counterexample #" + ",#".join(map(str, negatives)))
            if preferred:
                reasons.append("preferred source +0.02")
            if unit_reason:
                reasons.append(unit_reason)
            if prior != "pending":
                reasons.append("human decision carried within demand version")
            if note:
                reasons.append(note)
            auto_bind = bool(det_hit and official and not negatives and prior != "rejected"
                             and all(v == "same" for v in compatibility.model_dump().values()))
            records.append(MatchRecord(
                demand_id=demand.id, demand_version=demand.version, indicator_key=indicator.key,
                series=profile.series, tier=tier, confidence=confidence, reason="; ".join(reasons),
                evidence=evidence, generation=generation, confirmation=prior,
                compatibility=compatibility, auto_bind=auto_bind))
    if model:
        records = judge_candidates(demand, generation, records, profiles=candidates, consumer=consumer,
                                   data_root=store.path.parent.parent, router=router, cache=cache,
                                   licenses=licenses, policy=policy, generation_token=generation_token,
                                   providers=providers or {}, concept_notes=list_concept_notes(
                                       generation, data_root=store.path.parent.parent, consumer=consumer.id))
    records.sort(key=lambda r: ({"confirmed": 0, "pending": 1, "rejected": 2}[r.confirmation],
                                r.indicator_key, -r.confidence, series_key(r.series)))
    return store.save_result(demand.id, demand.version, generation, config, records,
                             [missing[key] for key in sorted(missing)], vector and embedder is None)
