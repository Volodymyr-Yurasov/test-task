"""Box-office domain errors (plain exceptions mapped to HTTP in `apps.common.exceptions`)."""


class ShiftNotOpen(Exception):
    """409: a sale needs the cashier's open shift; a closed shift cannot be closed or sold on again."""


class ShiftAlreadyOpen(Exception):
    """409: the cashier already has an open shift in this organization."""
