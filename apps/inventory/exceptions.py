from apps.common.exceptions import Conflict


class SeatsUnavailable(Conflict):
    """One or more requested seats are not free (or do not exist for the event)."""

    default_code = "seats_unavailable"
    default_detail = "Some of the requested seats are not available."

    def __init__(self, seat_ids):
        self.seat_ids = sorted(seat_ids)
        super().__init__(self.default_detail)
        self.detail = {"detail": self.default_detail, "code": self.default_code, "seat_ids": self.seat_ids}


class CapacityExceeded(Conflict):
    """Not enough general-admission capacity left in the section."""

    default_code = "capacity_exceeded"
    default_detail = "Not enough tickets left in this section."

    def __init__(self, section_id, available):
        self.section_id = section_id
        self.available = max(int(available), 0)
        super().__init__(self.default_detail)
        self.detail = {"detail": self.default_detail, "code": self.default_code,
                       "section_id": section_id, "available": self.available}


class InventoryStateError(Conflict):
    """A seat was not in the state the caller verified (e.g. already sold). Maps to 409."""

    default_code = "inventory_state"
    default_detail = "Seat state changed; operation refused."
