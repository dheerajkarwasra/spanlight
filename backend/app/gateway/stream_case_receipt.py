"""Join one gateway send and one span commit, in either order, without waiting."""

from collections.abc import Callable

from app.core.observability import GATEWAY_STREAM_CASE_DROPS


class StreamCaseReceipt:
    def __init__(self, publish: Callable[[dict[str, object]], None]) -> None:
        self._publish = publish
        self._stored: bool | None = None
        self._case: dict[str, object] | None = None
        self._done = False

    def stored(self, acknowledged: bool) -> None:
        self._stored = acknowledged
        self._check()

    def sent(self, case: dict[str, object] | None) -> None:
        """Called only after the final HTTP body send returns successfully."""
        self._case = case
        if case is None:
            self._done = True
        self._check()

    def _check(self) -> None:
        if self._done or self._stored is None or self._case is None:
            return
        self._done = True
        case, self._case = self._case, None
        if self._stored:
            self._publish(case)
        else:
            GATEWAY_STREAM_CASE_DROPS.labels("span_unconfirmed").inc()
