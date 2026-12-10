"""Warehouse table definitions shared by the empty-warehouse builder and the merge step."""

from __future__ import annotations

SCHEMAS = ("omop", "genomics", "catalog", "imaging")

DDL: dict[str, str] = {
    "omop.person": """person_id BIGINT, person_source_value VARCHAR, study_id VARCHAR, gender_concept_id BIGINT,
        gender_source_value VARCHAR, year_of_birth INTEGER, birth_date DATE, age_years DOUBLE, age_basis VARCHAR,
        cohort_group VARCHAR""",
    "omop.condition_occurrence": """condition_occurrence_id BIGINT, person_id BIGINT, study_id VARCHAR,
        condition_concept_id BIGINT, condition_source_value VARCHAR, condition_start_date DATE,
        condition_status VARCHAR""",
    "omop.measurement": """measurement_id BIGINT, person_id BIGINT, study_id VARCHAR, measurement_concept_id BIGINT,
        measurement_source_value VARCHAR, measurement_date DATE, value_as_number DOUBLE, value_source_value VARCHAR,
        operator VARCHAR, range_flag VARCHAR, unit_source_value VARCHAR, value_type VARCHAR, modality VARCHAR,
        specimen_source_value VARCHAR, timepoint VARCHAR""",
    "omop.observation": """observation_id BIGINT, person_id BIGINT, study_id VARCHAR, observation_concept_id BIGINT,
        observation_source_value VARCHAR, value_as_string VARCHAR, value_source_value VARCHAR,
        observation_date DATE""",
    "omop.specimen": """specimen_id BIGINT, person_id BIGINT, study_id VARCHAR, specimen_source_value VARCHAR,
        specimen_type VARCHAR, timepoint VARCHAR, specimen_date DATE""",
    "genomics.ngs_variant": """person_id BIGINT, study_id VARCHAR, specimen_source_value VARCHAR,
        gene_symbol VARCHAR, variant_type VARCHAR, vaf_percent DOUBLE, cnv_status VARCHAR, fusion_gene VARCHAR,
        ngs_panel VARCHAR""",
    "imaging.radiology_series": """series_uid VARCHAR, study_uid VARCHAR, person_id BIGINT, study_id VARCHAR,
        patient_source_value VARCHAR, modality VARCHAR, body_part VARCHAR, image_count INTEGER,
        file_size_bytes BIGINT, manufacturer VARCHAR, manufacturer_model VARCHAR, series_description VARCHAR,
        protocol_name VARCHAR, study_date DATE""",
    "omop.concept": """concept_id BIGINT, concept_name VARCHAR, domain_id VARCHAR, vocabulary_id VARCHAR,
        concept_class_id VARCHAR, standard_concept VARCHAR, concept_code VARCHAR""",
    "omop.concept_synonym": "concept_id BIGINT, concept_synonym_name VARCHAR",
    "omop.concept_ancestor": "ancestor_concept_id BIGINT, descendant_concept_id BIGINT, min_levels_of_separation INTEGER",
    "omop.concept_relationship": "concept_id_1 BIGINT, concept_id_2 BIGINT, relationship_id VARCHAR",
    "omop.vocabulary": "vocabulary_id VARCHAR, vocabulary_name VARCHAR, vocabulary_version VARCHAR",
    "omop.source_to_concept_map": """source_code VARCHAR, source_vocabulary_id VARCHAR,
        source_code_description VARCHAR, target_concept_id BIGINT, target_vocabulary_id VARCHAR, study_id VARCHAR""",
    "catalog.studies": """study_id VARCHAR, study_name VARCHAR, target_condition VARCHAR, protocol_type VARCHAR,
        modalities VARCHAR, description VARCHAR, n_participants INTEGER, n_cases INTEGER, n_controls INTEGER,
        has_data BOOLEAN, folder VARCHAR""",
    "catalog.data_files": """study_id VARCHAR, file_name VARCHAR, parser VARCHAR, asset_type VARCHAR,
        size_bytes BIGINT, details VARCHAR, note VARCHAR, relative_path VARCHAR""",
    "catalog.ingest_log": "study_id VARCHAR, file_name VARCHAR, level VARCHAR, message VARCHAR",
    "catalog.concept_coverage": """concept_id BIGINT, concept_name VARCHAR, domain_id VARCHAR, study_id VARCHAR,
        source_table VARCHAR, modality VARCHAR, value_types VARCHAR, units VARCHAR, n_persons BIGINT,
        n_records BIGINT""",
}

# Sequential surrogate keys; an import continues after the current maximum.
SEQUENCES = {
    "omop.condition_occurrence": "condition_occurrence_id",
    "omop.measurement": "measurement_id",
    "omop.observation": "observation_id",
    "omop.specimen": "specimen_id",
}

LOCAL_CONCEPT_BASE = 2_000_000_000  # OMOP reserves ids above this for site-local concepts.

COVERAGE_SQL = """
INSERT INTO catalog.concept_coverage
WITH m AS (
    SELECT measurement_concept_id AS concept_id, study_id, 'measurement' AS source_table,
           string_agg(DISTINCT modality, ', ' ORDER BY modality) AS modality,
           string_agg(DISTINCT value_type, ', ' ORDER BY value_type) AS value_types,
           string_agg(DISTINCT unit_source_value, ', ' ORDER BY unit_source_value) AS units,
           count(DISTINCT person_id) AS n_persons, count(*) AS n_records
    FROM omop.measurement GROUP BY ALL
), o AS (
    SELECT observation_concept_id, study_id, 'observation', NULL, NULL, NULL, count(DISTINCT person_id), count(*)
    FROM omop.observation GROUP BY ALL
), c AS (
    SELECT condition_concept_id, study_id, 'condition_occurrence', NULL, NULL, NULL,
           count(DISTINCT person_id), count(*)
    FROM omop.condition_occurrence GROUP BY ALL
)
SELECT x.concept_id, k.concept_name, k.domain_id, x.study_id, x.source_table, x.modality,
       x.value_types, x.units, x.n_persons, x.n_records
FROM (SELECT * FROM m UNION ALL SELECT * FROM o UNION ALL SELECT * FROM c) x
JOIN omop.concept k USING (concept_id)
ORDER BY k.concept_name, x.study_id
"""


def columns(table: str) -> list[str]:
    return [part.strip().split()[0] for part in DDL[table].replace("\n", " ").split(",")]
