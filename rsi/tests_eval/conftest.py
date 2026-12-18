from typing import Any

import pytest
from ppt_eval.calibration import build_fixtures


@pytest.fixture(scope="session")
def fixtures(tmp_path_factory) -> Any:
    return build_fixtures(tmp_path_factory.mktemp("deck-fixtures") / "cases")
