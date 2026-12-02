"""HTTP stream transmission shares the provider lifetime and joins retained cleanup."""

import asyncio

import structlog
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from app.core.observability import GATEWAY_STREAM_CASE_DROPS
from app.gateway.context import GatewayResult
from app.gateway.stream_case import StreamCaseCapture
from app.gateway.stream_case_receipt import StreamCaseReceipt

logger = structlog.get_logger(__name__)
_STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class GatewayStreamingResponse(StreamingResponse):
    """A provider stream, always closed when the response ends, however it ends."""

    def __init__(self, result: GatewayResult) -> None:
        if result.stream is None:
            raise ValueError("A streaming response requires a stream")
        # No cache may keep a stream, and no proxy in front (nginx and the like) may buffer it:
        # tokens must reach the client as they arrive.
        super().__init__(
            result.stream, status_code=result.status, headers={**result.headers, **_STREAM_HEADERS}
        )
        self._stream = result.stream
        self._result = result

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        send_pending = False

        async def transmit(message: Message) -> None:
            nonlocal send_pending
            send_pending = True
            await send(message)
            send_pending = False

        receipt = self._result.stream_case_receipt
        observed = _Transmission(transmit, receive, receipt) if receipt is not None else None
        served = False
        try:
            async with asyncio.timeout_at(self._result.stream_deadline):
                if observed is None:
                    await super().__call__(scope, receive, transmit)
                else:
                    await super().__call__(scope, observed.receive, observed.send)
            served = True
        except TimeoutError:
            if send_pending:
                self._result.stream_error = "the response send exceeded the stream lifetime"
                logger.warning("gateway.stream_response_timeout")
            elif self._result.stream_error is None:
                self._result.stream_error = "the stream exceeded its lifetime"
                logger.warning("gateway.stream_total_timeout")
            raise
        finally:
            # Covers a client gone before the first chunk and a send that failed: closing writes
            # the span now instead of whenever the generator is collected. Idempotent.
            # Keep admission until the retained finalizer completes, even under repeated cancel.
            cancelled = False
            while True:
                try:
                    await self._stream.aclose()
                    break
                except asyncio.CancelledError:
                    cancelled = True
            if observed is not None:
                self._result.stream_case_receipt = None
                observed.complete(self._result, served and not cancelled)
            if cancelled:
                raise asyncio.CancelledError


class _Transmission:
    """Inspect only bytes the ASGI server accepted, after the gateway usage filter."""

    def __init__(self, send: Send, receive: Receive, receipt: StreamCaseReceipt) -> None:
        self._send, self._receive, self._receipt = send, receive, receipt
        self._capture: StreamCaseCapture | None = StreamCaseCapture()
        self._final_sent = self._disconnected = False

    async def send(self, message: Message) -> None:
        await self._send(message)
        if message["type"] != "http.response.body" or self._capture is None:
            return
        try:
            self._capture.feed(message.get("body", b""))
            self._final_sent = not message.get("more_body", False)
        except Exception:  # noqa: BLE001 - an optional observer never breaks a send
            self._capture = None
            GATEWAY_STREAM_CASE_DROPS.labels("observer_error").inc()

    async def receive(self) -> Message:
        message = await self._receive()
        if message["type"] == "http.disconnect" and not self._final_sent:
            self._disconnected = True
        return message

    def complete(self, result: GatewayResult, served: bool) -> None:
        # Starlette can return normally on a disconnect with ASGI < 2.4.
        if self._capture is None:
            return
        if not served or not self._final_sent or self._disconnected or result.client_disconnected:
            GATEWAY_STREAM_CASE_DROPS.labels("transmission_incomplete").inc()
            return
        if self._capture.overflowed:
            GATEWAY_STREAM_CASE_DROPS.labels("capture_limit").inc()
            return
        if result.cut_by_fault or result.fault is not None:
            return
        try:
            self._receipt.sent(self._capture.finish())
        except Exception:  # noqa: BLE001 - do not log provider data or change the HTTP result
            GATEWAY_STREAM_CASE_DROPS.labels("observer_error").inc()
