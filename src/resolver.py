"""Question resolver — the single lookup point for answering application questions.

Matching pipeline (evaluated in order, first hit wins):
  1. Exact normalized match  against config known_answers + DB answered questions
  2. Substring containment   in either direction
  3. String similarity       difflib.SequenceMatcher ≥ SIMILARITY_THRESHOLD
  4. Not found               → store question as unanswered in DB, return None

Every resolved question is recorded in the custom_questions table so the
system learns over time without needing embeddings.
"""
from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher

from src.db.repositories import CustomQuestionRepository

logger = logging.getLogger(__name__)

SIMILARITY_THRESHOLD = 0.80


def normalize(text: str) -> str:
    """Reduce a question string to a canonical form for comparison."""
    t = text.lower().strip()
    t = re.sub(r"[?:*•–—]+$", "", t).strip()
    t = re.sub(r"\s+", " ", t)
    # Strip common filler prefixes that don't change meaning
    t = re.sub(
        r"^(please\s+)?(provide|enter|select|specify|indicate|choose|input)\s+(your\s+)?",
        "",
        t,
    )
    return t


class QuestionResolver:
    """Looks up answers from config + DB, stores new questions for future use."""

    def __init__(
        self,
        known_answers: dict[str, str],
        question_repo: CustomQuestionRepository,
        user_id: int,
    ):
        self.config_answers = known_answers
        self.repo = question_repo
        self.user_id = user_id

        # Pre-load answered DB questions into memory so we only query once
        self._db_answers: dict[str, str] = {}
        for q in self.repo.find_answered(self.user_id):
            self._db_answers[q.question_text] = q.answer

    def resolve(self, question_text: str) -> str | None:
        """Return an answer string, or None if the question is unrecognized.

        Side-effects:
        - Answered questions get recorded / bumped in the DB.
        - Unrecognized questions get stored as unanswered (answer=None).
        """
        norm_q = normalize(question_text)
        pool = self._answer_pool()

        # 1 — exact normalized match
        for known, answer in pool.items():
            if normalize(known) == norm_q:
                logger.info("Exact match: '%s'", known)
                self._record(question_text, answer)
                return answer

        # 2 — substring containment (either direction)
        for known, answer in pool.items():
            nk = normalize(known)
            if nk in norm_q or norm_q in nk:
                logger.info("Substring match: '%s' ~ '%s'", question_text, known)
                self._record(question_text, answer)
                return answer

        # 3 — similarity
        best_score, best_answer, best_known = 0.0, None, ""
        for known, answer in pool.items():
            score = SequenceMatcher(None, norm_q, normalize(known)).ratio()
            if score > best_score:
                best_score, best_answer, best_known = score, answer, known

        if best_score >= SIMILARITY_THRESHOLD and best_answer is not None:
            logger.info(
                "Similarity match (%.0f%%): '%s' ~ '%s'",
                best_score * 100,
                question_text,
                best_known,
            )
            self._record(question_text, best_answer)
            return best_answer

        # 4 — not found: persist as unanswered
        logger.info("No match for: '%s'", question_text)
        self.repo.get_or_create(self.user_id, question_text, answer=None)
        return None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _answer_pool(self) -> dict[str, str]:
        """Merge config answers + DB answers (config wins on collision)."""
        merged: dict[str, str] = {}
        merged.update(self._db_answers)
        merged.update(self.config_answers)
        return merged

    def _record(self, question_text: str, answer: str) -> None:
        """Persist or bump a successfully-resolved question in the DB."""
        self.repo.get_or_create(self.user_id, question_text, answer=answer)
        # Keep in-memory cache consistent
        self._db_answers[question_text] = answer
