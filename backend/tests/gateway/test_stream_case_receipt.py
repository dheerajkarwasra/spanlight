"""Only a successful closing send and an acknowledged span may publish a case."""

import pytest

from app.gateway.stream_case_receipt import StreamCaseReceipt


@pytest.mark.parametrize("stored_first", [False, True])
def test_both_confirmations_publish_once(stored_first: bool) -> None:
    published: list[dict[str, object]] = []
    case: dict[str, object] = {"events": ["text_delta"]}
    receipt = StreamCaseReceipt(published.append)
    if stored_first:
        receipt.stored(True)
        assert published == []
        receipt.sent(case)
    else:
        receipt.sent(case)
        assert published == []
        receipt.stored(True)

    receipt.stored(True)
    assert published == [case]


@pytest.mark.parametrize(("accepted", "case"), [(False, {"events": ["text_delta"]}), (True, None)])
def test_failed_write_or_ineligible_send_cannot_publish(
    accepted: bool, case: dict[str, object] | None
) -> None:
    published: list[dict[str, object]] = []
    receipt = StreamCaseReceipt(published.append)
    receipt.sent(case)
    receipt.stored(accepted)
    assert published == []
