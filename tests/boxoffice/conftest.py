from tests.sales.conftest import *  # noqa: F401,F403  (venue, seated (10 seats), ga_section (cap 10), e, seats)

import pytest  # noqa: E402

from apps.boxoffice.services import open_shift  # noqa: E402
from apps.tenancy.models import Role  # noqa: E402


@pytest.fixture
def cashier(member):
    """APIClient of a box_office member (`.user`)."""
    return member(Role.BOX_OFFICE)


@pytest.fixture
def shift(org, cashier):
    return open_shift(org, cashier.user)
