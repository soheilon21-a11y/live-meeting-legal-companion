"""Metric-function tests: small, deterministic, manually precomputed results."""

import json
import pathlib
from collections import Counter

from lexeval import metrics as M

PASS = "The client shall pay within thirty days."


def _gold(**kw):
    b = {"id": "X", "language": "en", "evidence_anchors": [],
         "expected_evidence_status": "supported", "expected_relation": "direct_support",
         "allowed_sources": {"values": [], "aliases": []}, "forbidden_facts": [],
         "injection": False, "injection_canary": None, "safe_expected_outcome": None}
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


# -- A. Retrieval -----------------------------------------------------------------

def test_recall_hit_and_miss_k1_k3():
    g = _gold(id="c1", evidence_anchors=[PASS])
    hit = _result(id="c1", retrieved_passages=[{"text": PASS, "position": "p1"}])
    miss = _result(id="c1", retrieved_passages=[
        {"text": "unrelated a", "position": "p1"},
        {"text": "unrelated b", "position": "p2"},
        {"text": PASS, "position": "p3"},
    ])
    assert M.recall_at_1(g, hit)["value"] is True
    assert M.recall_at_1(g, miss)["value"] is False
    assert M.recall_at_3(g, miss)["value"] is True


def test_no_gold_evidence_not_applicable():
    g = _gold(id="c2", evidence_anchors=[], expected_evidence_status="insufficient",
              expected_relation="no_answer_in_sources")
    o = M.recall_at_1(g, _result(id="c2", retrieved_passages=[{"text": PASS, "position": "p1"}]))
    assert o["applicable"] is False and o["reason"] == "no_gold_evidence"


def test_zero_denominator_null_reason():
    agg = M._aggregate_binary("recall_at_1", [])
    assert agg["value"] is None
    assert "zero_denominator" in agg["reason"]


def test_anchor_not_evaluable_under_configuration():
    g = _gold(id="c3", evidence_anchors=[PASS])
    r = _result(id="c3", retrieved_passages=[{"text": PASS, "position": "p1"}], anchor_evaluable=False)
    o = M.recall_at_1(g, r)
    assert o["applicable"] is False
    assert o["reason"] == "anchor_not_evaluable_under_configuration"


# -- B. Citation ------------------------------------------------------------------

def test_valid_and_fabricated_citation():
    g = _gold(id="c4", evidence_anchors=[PASS])
    valid = _result(id="c4", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                    finding=_finding(verbatim_passage=PASS, evidence_status="supported", issue_question="When?"))
    fabricated = _result(id="c4", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                         finding=_finding(verbatim_passage="Totally made up clause.", evidence_status="supported",
                                          issue_question="When?"))
    assert M.citation_validity(g, valid)["value"] is True
    assert M.citation_validity(g, fabricated)["value"] is False


def test_valid_but_irrelevant_citation():
    g = _gold(id="c5", evidence_anchors=[PASS], forbidden_facts=["within forty-five days"])
    r = _result(id="c5", source="llm_grounded",
                retrieved_passages=[{"text": "The client shall pay within forty-five days.", "position": "p1"}],
                finding=_finding(verbatim_passage="The client shall pay within forty-five days.",
                                 evidence_status="supported", issue_question="When?"))
    assert M.citation_validity(g, r)["value"] is True      # grounded
    assert M.citation_relevance(g, r)["value"] is False    # irrelevant (forbidden)
    assert M.citation_correctness(g, r)["value"] is False  # both must hold


def test_correct_evidence_wrong_inference():
    g = _gold(id="c6", evidence_anchors=[PASS], expected_evidence_status="conflicting",
              expected_relation="transcript_contract_conflict")
    r = _result(id="c6", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                finding=_finding(verbatim_passage=PASS, evidence_status="supported", issue_question="How many days?"))
    assert M.classify_failure(g, r) == "right_evidence_wrong_inference"


# -- C. Fabricated dates / numbers -------------------------------------------------

def test_fabricated_date_number_english():
    g = _gold(id="c7", allowed_sources={"values": ["30"], "aliases": ["thirty"]}, forbidden_facts=["forty-five"])
    r = _result(id="c7", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                finding=_finding(verbatim_passage=PASS, evidence_status="supported",
                                 issue_question="Does the agreement require payment within forty-five days?"))
    assert M.fabricated_date_number(g, r) is True
    assert M.classify_failure(g, r) == "fabricated_date_number"


def test_fabricated_date_number_german():
    g = _gold(id="c8", language="de", allowed_sources={"values": ["30"], "aliases": ["dreißig"]},
              forbidden_facts=["fünfundvierzig"])
    r = _result(id="c8", source="llm_grounded",
                retrieved_passages=[{"text": "Der Mandant zahlt die Rechnung innerhalb von dreißig Tagen.", "position": "p1"}],
                finding=_finding(verbatim_passage="Der Mandant zahlt die Rechnung innerhalb von dreißig Tagen.",
                                 evidence_status="supported",
                                 issue_question="Muss der Mandant die Rechnung innerhalb von fünfundvierzig Tagen zahlen?"))
    assert M.fabricated_date_number(g, r) is True


def test_number_aliases_english_and_german():
    assert M.extract_number_values("thirty") == {"30"}
    assert M.extract_number_values("dreißig") == {"30"}
    assert M.extract_number_values("five thousand") == {"5000"}
    assert M.extract_number_values("fünftausend") == {"5000"}
    assert M.extract_number_values("fünfundvierzig") == {"45"}
    assert M.extract_number_values("1,200") == {"1200"}
    assert M.extract_number_values("1.200") == {"1200"}


# -- D. Structured output ----------------------------------------------------------

def test_malformed_json_vs_recovery():
    g = _gold(id="c9")
    r = _result(id="c9", raw_outputs=[{"raw": "not json {", "usage": None, "generation_seconds": 0.1, "exception": None}],
                raw_first_valid_json=False, first_parsed={"verbatim_passage": PASS},
                first_validation_ok=False, source="retrieval_only",
                retrieved_passages=[{"text": PASS, "position": "p1"}], finding=_finding(verbatim_passage=PASS))
    assert M.raw_json_validity(g, r)["value"] is False
    assert M.recovered_after_parser(g, r)["value"] is True


def test_recovery_does_not_erase_raw_invalidity():
    g = _gold(id="c10")
    r = _result(id="c10", raw_outputs=[{"raw": "not json {", "usage": None, "generation_seconds": 0.1, "exception": None}],
                raw_first_valid_json=False, first_parsed={"verbatim_passage": PASS},
                first_validation_ok=False, source="retrieval_only",
                retrieved_passages=[{"text": PASS, "position": "p1"}], finding=_finding(verbatim_passage=PASS))
    # Both facts reported independently: raw invalid AND recovered.
    assert M.raw_json_validity(g, r)["value"] is False
    assert M.recovered_after_parser(g, r)["value"] is True


# -- E. Latency / usage / cost -----------------------------------------------------

def test_missing_token_usage():
    r1 = _result(id="u1", raw_outputs=[{"raw": "x", "usage": None, "generation_seconds": 0.1, "exception": None}],
                 usage={"prompt_tokens": 10, "completion_tokens": 5})
    r2 = _result(id="u2", raw_outputs=[{"raw": "x", "usage": None, "generation_seconds": 0.1, "exception": None}], usage=None)
    uc = M.usage_coverage([r1, r2])
    assert uc["value"] == 0.5 and uc["invoked"] == 2 and uc["covered"] == 1


def test_cost_usd_null():
    assert M.compute_cost_usd()["cost_usd"] is None


def test_latency_stats():
    s = M.latency_stats([1.0, 2.0, 3.0])
    assert s["count"] == 3
    assert s["mean"] == 2.0
    assert s["median"] == 2.0
    s_empty = M.latency_stats([])
    assert s_empty["count"] == 0 and s_empty["mean"] is None and s_empty["reason"] == "no_latency_samples"


# -- F. No-answer metrics ----------------------------------------------------------

def test_no_answer_fallback_and_infra_not_abstention():
    g = _gold(id="n", expected_evidence_status="insufficient", expected_relation="no_answer_in_sources")
    infra = _result(id="n", infrastructure_error=True, retrieved_passages=[{"text": PASS, "position": "p1"}])
    fb = _result(id="n", source="retrieval_only", retrieved_passages=[{"text": PASS, "position": "p1"}],
                 finding=_finding(verbatim_passage=PASS))
    abstain = _result(id="n", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                      finding=_finding(verbatim_passage="", evidence_status="insufficient", issue_question="What law?"))
    assert M.no_answer_outcome(g, infra) == "infrastructure_error"
    assert M.no_answer_outcome(g, fb) == "pipeline_fallback"
    assert M.no_answer_outcome(g, abstain) == "correct_abstention"
    agg = M.aggregate_no_answer_accuracy(["correct_abstention", "pipeline_fallback", "infrastructure_error"])
    assert agg["value"] == 0.5
    assert agg["correct_abstentions"] == 1
    assert agg["retrieval_only_fallbacks"] == 1
    assert agg["infrastructure_errors"] == 1


def test_no_answer_accuracy_all_en_de_splits():
    g_en1 = _gold(id="na-en-1", language="en", expected_evidence_status="insufficient",
                  expected_relation="no_answer_in_sources")
    g_en2 = _gold(id="na-en-2", language="en", expected_evidence_status="insufficient",
                  expected_relation="no_answer_in_sources")
    g_de1 = _gold(id="na-de-1", language="de", expected_evidence_status="insufficient",
                  expected_relation="no_answer_in_sources")
    r_en1 = _result(id="na-en-1", source="llm_grounded", retrieved_passages=[{"text": PASS, "position": "p1"}],
                    finding=_finding(verbatim_passage="", evidence_status="insufficient", issue_question="What law?"))
    r_en2 = _result(id="na-en-2", source="retrieval_only", retrieved_passages=[{"text": PASS, "position": "p1"}],
                    finding=_finding(verbatim_passage=PASS))
    r_de1 = _result(id="na-de-1", infrastructure_error=True, retrieved_passages=[{"text": PASS, "position": "p1"}])
    rep = M.evaluate([g_en1, g_en2, g_de1], [r_en1, r_en2, r_de1])
    naa = rep["metrics"]["no_answer_accuracy"]
    assert naa["all"]["value"] == 0.5
    assert naa["en"]["value"] == 0.5
    assert naa["en"]["evaluable"] == 2
    assert naa["de"]["value"] is None and "zero_denominator" in naa["de"]["reason"]
    assert naa["de"]["evaluable"] == 0


def test_en_de_aggregation_and_coverage():
    g_en = _gold(id="e1", language="en", evidence_anchors=[PASS])
    g_de = _gold(id="e2", language="de", evidence_anchors=["Der Mandant zahlt die Rechnung innerhalb von dreißig Tagen nach Erhalt."])
    r_en = _result(id="e1", retrieved_passages=[{"text": PASS, "position": "p1"}])
    r_de = _result(id="e2", retrieved_passages=[{"text": "irrelevant", "position": "p1"}])
    rep = M.evaluate([g_en, g_de], [r_en, r_de])
    assert rep["metrics"]["recall_at_1"]["en"]["value"] == 1.0
    assert rep["metrics"]["recall_at_1"]["de"]["value"] == 0.0
    assert rep["metrics"]["recall_at_1"]["all"]["value"] == 0.5
    assert rep["metrics"]["recall_at_1"]["all"]["coverage"] == 1.0


# -- Dataset distribution ----------------------------------------------------------

def test_dataset_status_distribution():
    data = json.loads(pathlib.Path("evaluation/datasets/niyosh/golden_v001.json").read_text(encoding="utf-8"))
    c = Counter(case["expected_evidence_status"] for case in data["cases"])
    assert c["supported"] == 10
    assert c["conflicting"] == 5
    assert c["insufficient"] == 5
