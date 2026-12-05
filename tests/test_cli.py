from unittest.mock import patch

from syncbuddy.main import main
from syncbuddy.parser import get_sync_arguments


def test_minimal_required_arguments(tmp_path):
    config = tmp_path / "config.yaml"
    config.touch()
    with patch("sys.argv", ["prog", "--src", "local", "--dst", "remote", "--config", str(config)]):
        args = get_sync_arguments()

    assert args is not None
    assert args["src"] == "local"
    assert args["dst"] == "remote"
    assert args["config_file"] == str(config)
    assert not args["dry_run"]
    assert not args["remove_remote_files"]


def test_main_returns_failure_for_unsuccessful_sync():
    with patch("syncbuddy.main.init", return_value=({}, {})), \
         patch("syncbuddy.main.sync_locations", return_value=False):
        assert main() == 1
