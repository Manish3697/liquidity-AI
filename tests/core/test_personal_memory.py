"""Tests for persistent cross-chat memory extraction, recall, and deletion."""

from __future__ import annotations

from openjarvis.core.personal_memory import (
    DEFAULT_RECALL_MAX_CHARS,
    delete_memory,
    list_memories,
    recall_relevant_memories,
    record_exchange,
)


def test_cross_chat_pain_and_personal_recall(tmp_path):
    store = tmp_path / "long_term_memory.json"

    # Chat 1: User mentions back pain and personal laptop details
    res1 = record_exchange(
        "Hi, I have back pain since this morning and I am working on Liquidity AI on my RTX 4050 laptop.",
        "Take some rest and stretch gently. Wishing you quick relief!",
        chat_id="chat-1",
        mode="personal",
        store_path=store,
    )
    assert res1["facts_added"] >= 1
    assert res1["transcript_saved"] is True

    # Chat 2 (brand new session): recall by targeted pain question
    recalled_pain = recall_relevant_memories(
        "do you remember my pain I mentioned some days ago?",
        store_path=store,
    )
    assert "back pain" in recalled_pain.lower()
    assert len(recalled_pain) <= DEFAULT_RECALL_MAX_CHARS

    # Broad recall ("what do you know about me?") returns facts & recent summary within budget
    recalled_broad = recall_relevant_memories(
        "what do you know about me?",
        max_chars=1100,
        store_path=store,
    )
    assert "back pain" in recalled_broad.lower()
    assert len(recalled_broad) <= 1100

    listed = list_memories(store_path=store)
    assert listed["total_facts"] >= 1
    assert listed["total_transcripts"] == 1

    # Delete a specific fact by ID and verify removal
    fact_id = listed["facts"][0]["id"]
    assert delete_memory(fact_id, store_path=store) is True
    assert all(f["id"] != fact_id for f in list_memories(store_path=store)["facts"])
