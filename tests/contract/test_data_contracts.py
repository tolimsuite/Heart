from __future__ import annotations


def test_dedup_relation_columns_are_backward_compatible(client):
    container = client.app.state.container
    columns = {
        row["name"]
        for row in container.db.fetchall("PRAGMA table_info(dedup_relation)")
    }
    assert {
        "tenant_id",
        "level",
        "dedup_level",
        "similarity",
        "time_offset_ms",
        "source_segment_range",
        "target_segment_range",
        "decision",
        "reviewed_decision",
    }.issubset(columns)


def test_memory_temporal_fields_are_optional_and_present(client):
    container = client.app.state.container
    columns = {
        row["name"]
        for row in container.db.fetchall("PRAGMA table_info(memory_item)")
    }
    assert {"valid_time", "transaction_time", "superseded_by"}.issubset(columns)
    assert "batch_id" in columns

    candidate_columns = {
        row["name"]
        for row in container.db.fetchall("PRAGMA table_info(memory_candidate)")
    }
    assert {
        "confidence",
        "pollution_risk",
        "decision",
        "status",
        "promoted_memory_id",
        "batch_id",
    }.issubset(candidate_columns)
