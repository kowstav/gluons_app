"""Server-controlled question chains for business discovery.

The chain decides which question comes next, never the assistant. Each chain is a YAML
file under `packages/question_chains/`, validated here and cross-checked against the
archetype catalog, setup areas and provider catalog before Gluons will serve it.
"""
from gluons.question_chains.chain import (
    ANSWER,
    ChainError,
    Choice,
    Question,
    QuestionChain,
    RiskCallout,
)
from gluons.question_chains.loader import CHAINS_DIR, DISCOVERY_CHAIN_ID, ChainCatalog, get_chains, load

__all__ = [
    "ANSWER",
    "CHAINS_DIR",
    "DISCOVERY_CHAIN_ID",
    "ChainCatalog",
    "ChainError",
    "Choice",
    "Question",
    "QuestionChain",
    "RiskCallout",
    "get_chains",
    "load",
]
