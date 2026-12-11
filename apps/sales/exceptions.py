"""Hold domain errors. They are plain exceptions; `apps.common.exceptions` maps them to HTTP codes."""


class InvalidHoldRequest(Exception):
    """The request is malformed (duplicate seats, bad quantity, foreign seat, over the ticket limit)."""


class EventNotOnSale(Exception):
    """Holds can only be created while the event is on sale."""


class HoldLimitExceeded(Exception):
    """The buyer already has an active hold for this event."""


class HoldContention(Exception):
    """The hold could not be created because of repeated database deadlocks; the client may retry."""


class HoldNotActive(Exception):
    """Checkout needs an ACTIVE, unexpired hold (it was released, expired or already converted)."""


class EventNotVisible(Exception):
    """Unknown, foreign or unpublished (draft) event: indistinguishable from "does not exist" (HTTP 404)."""
