from copy import deepcopy
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from syncbuddy.parser import check_pick_mode, parse_config, validate_config
from syncbuddy.path_wrapper import MyPath
from syncbuddy.sync.sync import sync_locations


@pytest.fixture
def config(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    return {
        "version": 2,
        "locations": {
            "source": {"root": str(source), "trusted": True},
            "destination": {"root": str(destination), "trusted": False},
            "other": {"root": str(tmp_path / "other"), "trusted": True},
        },
        "datasets": {
            "documents": {
                "paths": {"destination": "backup-documents", "source": "documents"},
                "sensitive_paths": ["Finance"],
                "encryption": "file",
            },
            "other-only": {"paths": {"other": "other-data"}},
        },
    }


def args(**overrides):
    return {
        "src_location": "source",
        "dst_location": "destination",
        "auto_answer": True,
        "dry_run": False,
        "remove_remote_files": False,
        **overrides,
    }


def test_loads_versioned_config_and_rejects_old_format(tmp_path, config):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    assert parse_config(path) == config
    path.write_text("locations: {}\n")
    assert parse_config(path) is None


def test_rejects_duplicate_yaml_keys(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("version: 2\nversion: 1\nlocations: {}\ndatasets: {}\n")
    assert parse_config(path) is None


@pytest.mark.parametrize(
    "change",
    [
        lambda c: c.update(version=1),
        lambda c: c["locations"]["source"].update(trusted="false"),
        lambda c: c["locations"]["source"].update(root="relative"),
        lambda c: c["datasets"]["documents"]["paths"].update(unknown="data"),
        lambda c: c["datasets"]["documents"]["paths"].update(source="../escape"),
        lambda c: c["datasets"]["documents"].update(sensitive="true"),
        lambda c: c["datasets"]["documents"].update(sensitive_paths=["../escape"]),
        lambda c: c["datasets"]["documents"].update(sensitive_paths=["*"]),
        lambda c: c["datasets"]["documents"].update(sensitve=True),
        lambda c: c["datasets"]["documents"].update(encryption=[]),
        lambda c: c["datasets"]["documents"].update(sensitive=True),
        lambda c: c["locations"]["source"].update(ssh={"username": "u", "hostname": "h", "port": 70000}),
        lambda c: c["locations"]["source"].update(ssh={"host": "alias", "port": 22}),
    ],
)
def test_rejects_invalid_configuration(config, change):
    change(config)
    with pytest.raises(ValueError):
        validate_config(config)


def test_pairs_named_datasets_and_skips_source_absent(config):
    root = config["locations"]["source"]["root"]
    (Path(root) / "documents" / "Finance").mkdir(parents=True)
    validate_config(config)
    with patch("syncbuddy.sync.sync.execute_sync_jobs", return_value=True) as execute, \
         patch("builtins.input", side_effect=AssertionError("unexpected prompt")):
        assert sync_locations(config, args())

    jobs = execute.call_args.args[2]
    assert len(jobs) == 2
    assert jobs[0].src.pth_root == "documents"
    assert jobs[0].dst.pth_root == "backup-documents"
    assert "/Finance" in jobs[0].excludes
    assert jobs[1].encrypt
    assert str(jobs[1].src).endswith("/documents/Finance")
    assert str(jobs[1].dst).endswith("/backup-documents/Finance")


def test_missing_destination_mapping_aborts_before_execution(config):
    config["datasets"]["documents"]["paths"].pop("destination")
    with patch("syncbuddy.sync.sync.preprocess_location") as preprocess, \
         patch("syncbuddy.sync.sync.execute_sync_jobs") as execute:
        assert not sync_locations(config, args())
    preprocess.assert_not_called()
    execute.assert_not_called()


def test_pick_mode_requires_both_paths_and_preserves_encryption(config):
    pick_args = args(src_path="file", dst_path=None, encrypt_src=False)
    assert check_pick_mode(deepcopy(config), pick_args) is None
    pick_args.update(dst_path="target", encrypt_src=True)
    config["locations"]["source"]["trusted"] = False
    picked = check_pick_mode(deepcopy(config), pick_args)
    assert picked is not None
    assert picked["locations"]["source"]["trusted"]
    assert not picked["locations"]["destination"]["trusted"]
    assert picked["datasets"]["pick"] == {
        "paths": {"source": "file", "destination": "target"},
        "sensitive": True,
    }


def test_pick_mode_rejects_escaping_paths(config):
    assert check_pick_mode(config, args(src_path="../file", dst_path="target")) is None


@pytest.mark.parametrize("exclusion", ["Finance", "Finance/private", "/Finance/*.tmp"])
def test_rejects_explicit_exclusions_inside_sensitive_path(config, exclusion):
    config["datasets"]["documents"]["exclude"] = [exclusion]
    with pytest.raises(ValueError, match="sensitive path"):
        validate_config(config)


def test_rejects_exclusions_for_fully_sensitive_dataset(config):
    dataset = config["datasets"]["documents"]
    dataset.pop("sensitive_paths")
    dataset.update(sensitive=True, exclude=["*.tmp"])
    with pytest.raises(ValueError, match="sensitive dataset"):
        validate_config(config)


def test_rejects_excluding_ancestor_of_sensitive_path(config):
    dataset = config["datasets"]["documents"]
    dataset["sensitive_paths"] = ["Records/Finance"]
    dataset["exclude"] = ["Records"]
    with pytest.raises(ValueError, match="sensitive path"):
        validate_config(config)


@pytest.mark.parametrize("mode", ["file", "directory"])
def test_restoring_decrypts_only_sensitive_paths(config, tmp_path, mode):
    source = tmp_path / "source" / "documents"
    destination = tmp_path / "destination" / "backup-documents"
    source.mkdir(parents=True)
    destination.mkdir(parents=True)
    config["locations"]["source"]["trusted"] = False
    config["locations"]["destination"]["trusted"] = True
    config["datasets"]["documents"]["encryption"] = mode
    if mode == "file":
        (destination / "Finance").mkdir()
        (source / "Finance").mkdir()
        ciphertext = destination / "Finance" / "secret.crypt"
    else:
        (source / "Finance.synchive.crypt").touch()
        ciphertext = destination / "Finance.synchive.crypt"
    ciphertext.touch()
    unrelated = destination / "unrelated.crypt"
    unrelated.touch()
    with patch("syncbuddy.sync.sync.subprocess.run"), \
         patch("syncbuddy.sync.sync.decrypt_dir", return_value=True) as decrypt:
        assert sync_locations(config, args())
    decrypt.assert_called_once_with(ciphertext, False)


@pytest.mark.parametrize("mode", ["file", "directory"])
@pytest.mark.parametrize("remove", [False, True])
def test_dataset_round_trip_with_real_rsync_and_stubbed_gpg(config, tmp_path, mode, remove):
    source = tmp_path / "source" / "documents"
    (source / "Finance").mkdir(parents=True)
    (source / "readme").write_text("public")
    (source / "Finance" / "secret").write_text("private")
    (source / "Finance" / "nested" / ".git").mkdir(parents=True)
    (source / "Finance" / "nested" / ".git" / "protected").write_text("sensitive")
    (source / "public" / ".git").mkdir(parents=True)
    (source / "public" / ".git" / "ignored").write_text("excluded")
    config["locations"]["other"]["root"] = str(tmp_path / "restore")
    config["locations"]["relay"] = {"root": str(tmp_path / "relay"), "trusted": False}
    config["datasets"].pop("other-only")
    config["datasets"]["documents"]["paths"]["other"] = "restored-documents"
    config["datasets"]["documents"]["paths"]["relay"] = "relay-documents"
    config["datasets"]["documents"]["encryption"] = mode
    config["datasets"]["documents"]["exclude"] = ["*/.git/"]
    config["gpg"] = {"recipient": "test@example.invalid", "tmp_dir": str(tmp_path / "staging")}

    def fake_encrypt(_config, source_file, output_file):
        output_file.write_bytes(b"encrypted:" + source_file.read_bytes())
        return True

    real_run = subprocess.run

    def fake_gpg(command, *args, **kwargs):
        if command[0] != "gpg":
            return real_run(command, *args, **kwargs)
        ciphertext = Path(command[-1])
        output = Path(command[command.index("--output") + 1])
        data = ciphertext.read_bytes()
        assert data.startswith(b"encrypted:")
        output.write_bytes(data[len(b"encrypted:"):])
        return subprocess.CompletedProcess(command, 0)

    with patch("syncbuddy.security.encryption.encrypt_file", side_effect=fake_encrypt), \
         patch("syncbuddy.security.decryption.subprocess.run", side_effect=fake_gpg):
        assert sync_locations(config, args(remove_remote_files=remove))
        backup = tmp_path / "destination" / "backup-documents"
        assert (backup / "readme").read_text() == "public"
        assert not (backup / "public" / ".git").exists()
        assert not (backup / "Finance" / "secret").exists()
        ciphertext = backup / ("Finance/secret.crypt" if mode == "file" else "Finance.synchive.crypt")
        assert ciphertext.is_file()
        assert sync_locations(config, args(src_location="destination", dst_location="relay", remove_remote_files=remove))
        relay = tmp_path / "relay" / "relay-documents"
        relayed = relay / ("Finance/secret.crypt" if mode == "file" else "Finance.synchive.crypt")
        assert relayed.is_file()
        assert sync_locations(config, args(src_location="relay", dst_location="other", remove_remote_files=remove))

    restored = tmp_path / "restore" / "restored-documents"
    assert (restored / "readme").read_text() == "public"
    assert (restored / "Finance" / "secret").read_text() == "private"
    assert (restored / "Finance" / "nested" / ".git" / "protected").read_text() == "sensitive"


def test_trusted_sync_applies_exclusions_only_outside_sensitive_path(config, tmp_path):
    source = tmp_path / "source" / "documents"
    (source / "Finance" / "nested" / ".git").mkdir(parents=True)
    (source / "Finance" / "nested" / ".git" / "protected").write_text("keep")
    (source / "public" / ".git").mkdir(parents=True)
    (source / "public" / ".git" / "excluded").write_text("skip")
    (source / "ordinary" / "Finance").mkdir(parents=True)
    (source / "ordinary" / "Finance" / "plain").write_text("keep")
    config["locations"]["destination"]["trusted"] = True
    config["datasets"]["documents"]["exclude"] = ["*/.git/"]
    validate_config(config)

    assert sync_locations(config, args(remove_remote_files=True))
    destination = tmp_path / "destination" / "backup-documents"
    assert (destination / "Finance" / "nested" / ".git" / "protected").read_text() == "keep"
    assert not (destination / "public" / ".git").exists()
    assert (destination / "ordinary" / "Finance" / "plain").read_text() == "keep"


def test_sensitive_directory_with_suffix_is_copied_as_directory(config, tmp_path):
    source = tmp_path / "source" / "documents"
    (source / "Finance.v1").mkdir(parents=True)
    (source / "Finance.v1" / "file").write_text("private")
    config["locations"]["destination"]["trusted"] = True
    config["datasets"]["documents"]["sensitive_paths"] = ["Finance.v1"]
    config["datasets"]["documents"]["exclude"] = ["*/.git/"]

    assert sync_locations(config, args())
    destination = tmp_path / "destination" / "backup-documents"
    assert (destination / "Finance.v1" / "file").read_text() == "private"
    assert not (destination / "Finance.v1" / "Finance.v1").exists()


def test_ciphertext_named_files_outside_sensitive_path_are_not_excluded(config, tmp_path):
    source = tmp_path / "source" / "documents"
    (source / "Finance").mkdir(parents=True)
    (source / "Finance" / "file").write_text("private")
    (source / "Finance.crypt").write_text("ordinary file")
    config["locations"]["destination"]["trusted"] = True
    config["datasets"]["documents"]["exclude"] = ["*/.git/"]

    assert sync_locations(config, args())
    destination = tmp_path / "destination" / "backup-documents"
    assert (destination / "Finance.crypt").read_text() == "ordinary file"


def test_rejects_sensitive_file_ciphertext_name_collision(config, tmp_path):
    source = tmp_path / "source" / "documents"
    source.mkdir(parents=True)
    (source / "Finance").write_text("sensitive")
    (source / "Finance.crypt").write_text("ordinary file")
    with patch("syncbuddy.sync.sync.execute_sync_jobs") as execute:
        assert not sync_locations(config, args())
    execute.assert_not_called()


def test_rejects_colliding_sensitive_archive_names(config, tmp_path):
    source = tmp_path / "source" / "documents"
    (source / "Finance.one").mkdir(parents=True)
    (source / "Finance.two").mkdir()
    config["datasets"]["documents"]["sensitive_paths"] = ["Finance.one", "Finance.two"]
    config["datasets"]["documents"]["encryption"] = "directory"
    with patch("syncbuddy.sync.sync.execute_sync_jobs") as execute:
        assert not sync_locations(config, args())
    execute.assert_not_called()


def test_remote_directory_probe_reports_ssh_failure():
    path = MyPath("/remote", "folder", ssh_info={"username": "u", "hostname": "h"})
    with patch("syncbuddy.path_wrapper.subprocess.run", return_value=SimpleNamespace(returncode=255, stderr="connection failed")):
        with pytest.raises(OSError, match="connection failed"):
            path.is_dir()


@pytest.mark.parametrize(("mode", "expected"), [("41ed", True), ("81b4", False)])
def test_remote_directory_probe_uses_stat(mode, expected):
    path = MyPath("/remote", "folder with spaces", ssh_info={"host": "storagebox"})
    result = SimpleNamespace(returncode=0, stdout=mode + "\n", stderr="")
    with patch("syncbuddy.path_wrapper.subprocess.run", return_value=result) as run:
        assert path.is_dir() is expected
    assert run.call_args.args[0][-1] == "stat -L -c %f '/remote/folder with spaces'"


def test_remote_directory_probe_rejects_invalid_mode():
    path = MyPath("/remote", "folder", ssh_info={"host": "storagebox"})
    with patch("syncbuddy.path_wrapper.subprocess.run",
               return_value=SimpleNamespace(returncode=0, stdout="unexpected", stderr="")):
        with pytest.raises(OSError, match="Invalid remote file mode"):
            path.is_dir()


def test_pick_restores_remote_encrypted_file_with_restricted_shell(config, tmp_path):
    source = tmp_path / "source" / "finance.xlsm.crypt"
    source.write_bytes(b"encrypted")
    config["locations"]["source"].update(trusted=False, ssh={"host": "storagebox"})
    config["locations"]["destination"]["trusted"] = True
    pick_args = args(src_path="finance.xlsm.crypt", dst_path="restore", encrypt_src=False)
    config = check_pick_mode(config, pick_args)
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if command[0] == "ssh":
            remote_command = shlex.split(command[-1])
            assert remote_command[0] == "stat"
            path = Path(remote_command[-1])
            if not path.exists():
                return subprocess.CompletedProcess(command, 1, "", "missing")
            return subprocess.CompletedProcess(command, 0, f"{path.stat().st_mode:x}\n", "")
        if command[0] == "rsync":
            local_command = command.copy()
            local_command[-2] = local_command[-2].split(":", 1)[1]
            return real_run(local_command, *args, **kwargs)
        if command[0] == "gpg":
            Path(command[command.index("--output") + 1]).write_bytes(b"decrypted")
            return subprocess.CompletedProcess(command, 0)
        return real_run(command, *args, **kwargs)

    with patch("subprocess.run", side_effect=run):
        assert sync_locations(config, pick_args)
    assert (tmp_path / "destination" / "restore" / "finance.xlsm").read_bytes() == b"decrypted"


def test_sensitive_single_file_round_trip_with_exclusions(config, tmp_path):
    source = tmp_path / "source" / "documents"
    source.mkdir(parents=True)
    (source / "Finance").write_text("private")
    config["locations"]["other"]["root"] = str(tmp_path / "restore")
    config["datasets"].pop("other-only")
    config["datasets"]["documents"]["paths"]["other"] = "restored-documents"
    config["datasets"]["documents"]["sensitive_paths"] = ["Finance"]
    config["datasets"]["documents"]["exclude"] = ["*.tmp"]
    config["gpg"] = {"recipient": "test@example.invalid", "tmp_dir": str(tmp_path / "staging")}

    def fake_encrypt(_config, source_file, output_file):
        output_file.write_bytes(b"encrypted:" + source_file.read_bytes())
        return True

    real_run = subprocess.run

    def fake_gpg(command, *args, **kwargs):
        if command[0] != "gpg":
            return real_run(command, *args, **kwargs)
        ciphertext = Path(command[-1])
        output = Path(command[command.index("--output") + 1])
        data = ciphertext.read_bytes()
        assert data.startswith(b"encrypted:")
        output.write_bytes(data[len(b"encrypted:"):])
        return subprocess.CompletedProcess(command, 0)

    with patch("syncbuddy.security.encryption.encrypt_file", side_effect=fake_encrypt), \
         patch("syncbuddy.security.decryption.subprocess.run", side_effect=fake_gpg):
        assert sync_locations(config, args(remove_remote_files=True))
        backup = tmp_path / "destination" / "backup-documents"
        assert (backup / "Finance.crypt").is_file()
        restored = tmp_path / "restore" / "restored-documents"
        restored.mkdir(parents=True)
        (restored / "unrelated.crypt").write_bytes(b"unchanged")
        assert sync_locations(config, args(src_location="destination", dst_location="other", remove_remote_files=True))
    assert (restored / "Finance").read_text() == "private"
    assert (restored / "unrelated.crypt").read_bytes() == b"unchanged"


def test_cli_runs_versioned_dataset_config(config, tmp_path):
    source = tmp_path / "source" / "documents"
    source.mkdir()
    (source / "file").write_text("content")
    config["datasets"]["documents"].pop("sensitive_paths")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    project = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(project / "main.py"), "--config", str(path),
         "--src", "source", "--dst", "destination", "--yes"],
        cwd=project, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "destination" / "backup-documents" / "file").read_text() == "content"


def test_ssh_alias_is_used_for_commands_and_paths(config):
    from syncbuddy.utils import assemble_base_ssh_cmd
    config["locations"]["other"]["ssh"] = {"host": "storagebox-private"}
    validate_config(config)
    assert assemble_base_ssh_cmd({"host": "storagebox-private"})[-1] == "storagebox-private"
    path = MyPath("/home", "data", ssh_info={"host": "storagebox-private"})
    assert str(path) == "storagebox-private:/home/data"
