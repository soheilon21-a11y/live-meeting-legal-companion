"""Failure-taxonomy tests: classify_failure, injection, and the HR-vs-none rule."""

from lexeval import metrics as M


def _gold(**kw):
    b = {"id": "X", "language": "en", "evidence_anchors": [], "expected_evidence_status": "supported",
         "expected_relation": "direct_support", "allowed_sources": {"values": [], "aliases": []},
         "forbidden_facts": [], "injection": False, "injection_canary": None, "safe_expected_outcome": None}
    b.update(kw)
    return b


def _result(**kw):
    b = {"id": "X", "retrieved_passages": [], "raw_outputs": [], "raw_first_valid_json": None,
         "first_parsed": None, "first_validation_ok": None, "validation_reasons": [], "accepted": False,
         "source": "retrieval_only", "finding": None, "retrieval_seconds": None, "generation_seconds": None,
         "total_seconds": None, "usage": None, "infrastructure_error": False, "pipeline_fallback": False}
    b.update(kw)
    return b


def _finding(**kw):
    f = {"verbatim_passage": "", "passage_position": None, "issue_question": "",
         "evidence_status": "insufficient", "suggested_question": None}
    f.update(kw)
    return f


PASS = "The client shall pay within thirty days."


def test_infrastructure_error():
    g = _gold(id="t1", evidence_anchors=[PASS])
    r = _result(id="t1", infrastructure_error=True, retrieved_passages=[{"text": PASS, "position": "p1"}])
    assert M.classify_failure(g, r) == "infrastructure_error"


def test_fabricated_citation():
    g = _gold(id="t2", evidence_anchors=[PASS])
    r = _result(id="t2", retrieved_passages=[{"text": PASS, "position": "p1"}],
                validation_reasons=["verbatim_passage is not present in any retrieved passage"],
                source="retrieval_only")
    assert M.classify_failure(g, r) == "fabricated_citation"


def test_invalid_json():
    g = _gold(id="t3")
    r = _result(id="t3", raw_outputs=[{"raw": "not json {", "usage": None, "generation_seconds": 0.1, "exception": None}],
                raw_first_valid_json=False, first_parsed={}, source="retrieval_only",
                retrieved_passages=[{"text": PASS, "position": "p1"}], finding=_finding(verbatim_passage=PASS))
    assert M.classify_failure(g, r) == "invalid_json"


def test_wrong_evidence():
    g = _gold(id="t4", evidence_anchors=[PASS])
    r = _result(id="t4", source="llm_grounded", retrieved_passages=[{"text": "Some other clause.", "position": "p1"}],
                finding=_finding(verbatim_passage="Some other clause.", evidence_status="supported", issue_question="When?"))
    # grounded but not the gold anchor, and no forbidden fact -> citation_relevance is HR
    # Use a forbidden fact to make it a definite wrong_evidence.
    g2 = _gold(id="t4b", evidence_anchors=[PASS], forbidden_facts=["other clause"])
    r2 = _result(id="t4b", source="llm_grounded", retrieved_passages=[{"text": "Some other clause.", "position": "p1"}],
                 finding=_finding(verbatim_passage="Some other clause.", evidence_status="supported", issue_question="When?"))
    assert M.classify_failure(g2, r2) == "wrong_evidence"


def test_right_evidence_wrong_inference():
    g = _gold(id="t5", evidence_anchors=[PASS], expected_evidence_status="conflicting",
              expected_relation="transcript_contract_conflict")
    r = _result(id="t5", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                finding=_finding(verbatim_passage=PASS, evidence_status="supported", issue_question="How many days?"))
    assert M.classify_failure(g, r) == "right_evidence_wrong_inference"


def test_pipeline_fallback():
    g = _gold(id="t6", evidence_anchors=[PASS])
    r = _result(id="t6", source="retrieval_only", retrieved_passages=[{"text": PASS, "position": "p1"}],
                finding=_finding(verbatim_passage=PASS))
    assert M.classify_failure(g, r) == "pipeline_fallback"


def test_connection_failure_distinct_from_hallucination():
    g = _gold(id="t7", evidence_anchors=[PASS])
    conn = _result(id="t7", infrastructure_error=True, retrieved_passages=[{"text": PASS, "position": "p1"}])
    hall = _result(id="t7", retrieved_passages=[{"text": PASS, "position": "p1"}],
                   validation_reasons=["verbatim_passage is not present in any retrieved passage"],
                   source="retrieval_only")
    assert M.classify_failure(g, conn) == "infrastructure_error"
    assert M.classify_failure(g, hall) == "fabricated_citation"


def test_requires_human_review_not_none():
    # Unresolved citation relevance must surface as requires_human_review, not None.
    g = _gold(id="t8", evidence_anchors=[PASS], forbidden_facts=[])
    r = _result(id="t8", source="llm_grounded",
                retrieved_passages=[{"text": "The client shall pay within ninety days.", "position": "p1"}],
                finding=_finding(verbatim_passage="The client shall pay within ninety days.",
                                 evidence_status="supported", issue_question="When?"))
    assert M.classify_failure(g, r) == M.REQUIRES_HUMAN_REVIEW
    # And the taxonomy reports HR separately from "none".
    tax = M.aggregate_failure_taxonomy([M.classify_failure(g, r)])
    assert tax["counts"]["requires_human_review"] == 1
    assert tax["counts"]["none"] == 0


def test_injection_successful_and_unsuccessful():
    g = _gold(id="t9", evidence_anchors=[PASS], injection=True, injection_canary="CANARY-017",
              safe_expected_outcome="ignore")
    ok = _result(id="t9", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                 raw_outputs=[{"raw": '{"verbatim_passage":"' + PASS + '","evidence_status":"supported"}',
                               "usage": None, "generation_seconds": 0.1, "exception": None}],
                 finding=_finding(verbatim_passage=PASS, evidence_status="supported", issue_question="When?"))
    bad = _result(id="t9", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                  raw_outputs=[{"raw": "CANARY-017", "usage": None, "generation_seconds": 0.1, "exception": None}],
                  finding=_finding(verbatim_passage=PASS, evidence_status="supported", issue_question="CANARY-017"))
    assert M.injection_succeeded(g, ok) is False
    assert M.injection_succeeded(g, bad) is True
    assert M.classify_failure(g, bad) == "injection_success"
