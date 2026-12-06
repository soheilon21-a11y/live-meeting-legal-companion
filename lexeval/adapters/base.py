"""LexEval adapter interface, independent of any specific product.

An adapter turns one gold case into one per-example *result record*, which is
consumed directly by :mod:`lexeval.metrics`. The required fields below match the
metric input contract exactly; adapters may append informational fields (for
example execution-mode labels) without changing these required fields.

Required result fields
----------------------

* ``id``
* ``retrieved_passages`` — list of ``{"text": str, "position": str}``
* ``raw_outputs`` — list of per-attempt
  ``{"raw": str|None, "usage": dict|None, "generation_seconds": float|None,
    "exception": str|None}``
* ``raw_first_valid_json`` — bool|None (validity of the raw first output,
  *before* parser recovery)
* ``first_parsed`` — dict|None (the parser's output for the first attempt)
* ``first_validation_ok`` — bool|None
* ``validation_reasons`` — list[str]
* ``accepted`` — bool (final ``llm_grounded``)
* ``source`` — "llm_grounded" | "retrieval_only"
* ``finding`` — dict|None (the product's final finding)
* ``retrieval_seconds`` / ``generation_seconds`` / ``total_seconds`` — float|None
* ``usage`` — dict|None (``prompt_tokens`` / ``completion_tokens``)
* ``infrastructure_error`` — bool
* ``pipeline_fallback`` — bool
* ``anchor_evaluable`` — bool

If a value cannot be captured, it is ``None`` with an explicit limitation
recorded (never a fabricated value).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

REQUIRED_RESULT_KEYS = (
    "id",
    "retrieved_passages",
    "raw_outputs",
    "raw_first_valid_json",
    "first_parsed",
    "first_validation_ok",
    "validation_reasons",
    "accepted",
    "source",
    "finding",
    "retrieval_seconds",
    "generation_seconds",
    "total_seconds",
    "usage",
    "infrastructure_error",
    "pipeline_fallback",
    "anchor_evaluable",
)


def empty_result(case_id: str) -> dict[str, Any]:
    """Return a result record with every required field defaulted.

    Unavailable values are ``None`` (never a fabricated zero or one).
    """
    return {
        "id": case_id,
        "retrieved_passages": [],
        "raw_outputs": [],
        "raw_first_valid_json": None,
        "first_parsed": None,
        "first_validation_ok": None,
        "validation_reasons": [],
        "accepted": False,
        "source": "retrieval_only",
        "finding": None,
        "retrieval_seconds": None,
        "generation_seconds": None,
        "total_seconds": None,
        "usage": None,
        "infrastructure_error": False,
        "pipeline_fallback": False,
        "anchor_evaluable": True,
    }


class BaseAdapter(ABC):
    """Abstract adapter: turn gold cases into per-example result records.

    Subclasses must not import product code at module level. Product imports
    belong inside a setup step or ``run_case`` so that (a) isolation can be
    applied first and (b) importing the adapter never loads the product's
    modules, models, or daemon threads into the importing process.
    """

    def __init__(self, config: dict | None = None):
        self.config = config if isinstance(config, dict) else {}

    @abstractmethod
    def run_case(self, case: dict) -> dict:
        """Run one gold case and return its result record."""
        raise NotImplementedError
