"""The closed, content-free v1 stream case downloaded for local regression testing."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Event = Literal["assistant_role", "assistant_role_text_delta", "text_delta"]
UnavailableReason = Literal["evidence_missing", "evidence_invalid", "not_gateway_owned"]
MAX_CASE_BYTES = 4096


class StreamCaseOut(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1]
    protocol: Literal["openai.chat.completions.sse"]
    status: Literal[200]
    events: list[Event] = Field(min_length=1, max_length=64)
    termination: Literal["clean_http_end_before_finish_and_done"]

    @field_validator("version", "status", mode="before")
    @classmethod
    def strict_integer(cls, value: object) -> object:
        # Literal integers alone also accept numerically equivalent booleans and floats.
        if type(value) is not int:
            raise ValueError("A case version and status must be integers")
        return value

    @model_validator(mode="after")
    def supported_sequence(self) -> Self:
        if any(event != "text_delta" for event in self.events[1:]):
            raise ValueError("An assistant role may occur only in the initial event")
        if not any(event != "assistant_role" for event in self.events):
            raise ValueError("A case requires at least one text-bearing event")
        return self
