import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.setup.lists import without_default_user_filter  # noqa: E402


def test_default_user_filter_removed():
    data = json.dumps({"last_view": "List", "List": {"filters": [["User", "enabled", "=", 1, False]],
                                                      "sort_by": "modified"}})
    out = json.loads(without_default_user_filter(data))
    assert out["List"]["filters"] == [] and out["List"]["sort_by"] == "modified"


def test_own_filters_kept():
    data = json.dumps({"List": {"filters": [["User", "user_type", "=", "System User", False]]}})
    assert without_default_user_filter(data) is None
    assert without_default_user_filter("not json") is None
    assert without_default_user_filter("{}") is None
