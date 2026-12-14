"""Declare the Coach members that store mixins use, for static type checks only."""

import sqlite3


class CoachHost:
    """Describe the shared service surface that each persisting mixin expects.

    Mixins import this class only under TYPE_CHECKING. The runtime base is object.
    """

    def _db(self) -> sqlite3.Connection:
        """Inputs: none. Outputs: the open store connection.

        Logic: declare the Coach connection accessor for type checks.
        Dependencies: Coach._db.
        """
        raise NotImplementedError

    def get_config(self) -> dict:
        """Inputs: none. Outputs: the current training configuration.

        Logic: declare the Coach configuration reader for type checks.
        Dependencies: Coach.get_config.
        """
        raise NotImplementedError

    def _date(self, value: str | None) -> str:
        """Inputs: an optional ISO date. Outputs: a validated training date.

        Logic: declare the Coach date validator for type checks.
        Dependencies: Coach._date.
        """
        raise NotImplementedError

    def _revision(self, value: object) -> int:
        """Inputs: an expected revision. Outputs: a validated revision number.

        Logic: declare the Coach revision validator for type checks.
        Dependencies: Coach._revision.
        """
        raise NotImplementedError

    def _state(self) -> dict:
        """Inputs: none. Outputs: the stored learning state.

        Logic: declare the Coach state reader for type checks.
        Dependencies: Coach._state.
        """
        raise NotImplementedError

    def list_problems(self) -> dict:
        """Inputs: none. Outputs: the current problem catalog.

        Logic: declare the Coach catalog reader for type checks.
        Dependencies: Coach.list_problems.
        """
        raise NotImplementedError

    def _hash(self, payload: dict) -> str:
        """Inputs: a JSON payload. Outputs: its stable content hash.

        Logic: declare the Coach payload hasher for type checks.
        Dependencies: Coach._hash.
        """
        raise NotImplementedError

    def _replay(self, submission_id: str, payload_hash: str) -> dict | None:
        """Inputs: an operation ID and payload hash. Outputs: a stored receipt or None.

        Logic: declare the Coach idempotent replay reader for type checks.
        Dependencies: Coach._replay.
        """
        raise NotImplementedError

    def receipt(self, submission_id: str) -> dict:
        """Inputs: an operation ID. Outputs: its stored receipt.

        Logic: declare the Coach receipt reader for type checks.
        Dependencies: Coach.receipt.
        """
        raise NotImplementedError

    def _refresh_state(self) -> dict:
        """Inputs: none. Outputs: the recomputed learning state.

        Logic: declare the Coach state refresher for type checks.
        Dependencies: Coach._refresh_state.
        """
        raise NotImplementedError

    def _attempts(self) -> list[dict]:
        """Inputs: none. Outputs: effective attempts with context and evidence.

        Logic: declare the records mixin reader for type checks.
        Dependencies: PracticeRecordsMixin._attempts.
        """
        raise NotImplementedError

    def _attempt(self, attempt_id: str) -> dict:
        """Inputs: an attempt ID. Outputs: one effective attempt.

        Logic: declare the records mixin reader for type checks.
        Dependencies: PracticeRecordsMixin._attempt.
        """
        raise NotImplementedError

    def _selection_context(self, training_date: str) -> dict:
        """Inputs: a training date. Outputs: the selection history context.

        Logic: declare the records mixin reader for type checks.
        Dependencies: PracticeRecordsMixin._selection_context.
        """
        raise NotImplementedError

    def _complexity_item(self, attempt: dict) -> dict:
        """Inputs: one attempt row. Outputs: its scoped complexity evidence.

        Logic: declare the complexity mixin reader for type checks.
        Dependencies: ComplexityMixin._complexity_item.
        """
        raise NotImplementedError
