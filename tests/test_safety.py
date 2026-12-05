from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from syncbuddy.path_wrapper import DirectoryWrapper, MyPath
from syncbuddy.security.decryption import decrypt_dir
from syncbuddy.security.encryption import _encrypt_files_individually
from syncbuddy.security.helper import check_security
from syncbuddy.sync.helper import preprocess_location
from syncbuddy.sync.job import SyncJob
from syncbuddy.sync.sync import execute_sync_jobs


def make_job(src, dst, *, encrypt=False, decrypt=False):
    return SyncJob(
        src=MyPath(str(src.parent), src.name),
        dst=MyPath(str(dst.parent), dst.name),
        encrypt=encrypt,
        decrypt=decrypt,
        excludes=[],
    )


def test_missing_source_aborts_before_matching(tmp_path):
    (tmp_path / "present").mkdir()
    location = {
        "type": "src",
        "root_dir": str(tmp_path),
        "dirs": [{"path": "missing"}, {"path": "present"}],
    }

    assert not preprocess_location(location)


def test_dry_run_does_not_create_destination_or_encrypt(tmp_path):
    src = tmp_path / "source"
    src.mkdir()
    job = make_job(src, tmp_path / "missing", encrypt=True)
    with patch("syncbuddy.sync.sync.encrypt_srcdir") as encrypt, \
         patch("syncbuddy.sync.sync.subprocess.run") as run:
        assert execute_sync_jobs({}, {"dry_run": True}, [job])

    encrypt.assert_not_called()
    run.assert_not_called()
    assert not job.dst.get_abs_path().exists()


def test_dry_run_never_decrypts_existing_files(tmp_path):
    src = tmp_path / "source"
    dst = tmp_path / "destination"
    src.mkdir()
    dst.mkdir()
    ciphertext = dst / "existing.crypt"
    ciphertext.write_bytes(b"untouched")
    job = make_job(src, dst, decrypt=True)
    with patch("syncbuddy.sync.sync.subprocess.run") as run, \
         patch("syncbuddy.sync.sync.decrypt_dir") as decrypt:
        assert execute_sync_jobs({}, {"dry_run": True}, [job])

    assert "--dry-run" in run.call_args.args[0]
    decrypt.assert_not_called()
    assert ciphertext.read_bytes() == b"untouched"


def test_dry_run_skips_missing_unencrypted_destination(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    job = make_job(source, tmp_path / "missing")
    with patch("syncbuddy.sync.sync.subprocess.run") as run:
        assert execute_sync_jobs({}, {"dry_run": True}, [job])
    run.assert_not_called()
    assert not job.dst.get_abs_path().exists()


def test_destination_creation_failure_is_failure(tmp_path):
    job = make_job(tmp_path / "source", tmp_path / "destination")
    with patch.object(job.dst, "create_dir", return_value=False):
        assert not execute_sync_jobs({}, {}, [job])


def test_failed_file_encryption_aborts(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_text("data")
    with patch("syncbuddy.security.encryption.encrypt_file", return_value=False):
        assert _encrypt_files_individually({}, source, tmp_path / "output") is None


def test_encryption_failure_prevents_rsync_delete(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    existing = destination / "existing.crypt"
    existing.write_bytes(b"keep")
    job = make_job(source, destination, encrypt=True)
    config = {"gpg": {"tmp_dir": str(tmp_path / "staging"), "recipient": "test@example.invalid"}}
    with patch("syncbuddy.sync.sync.encrypt_srcdir", return_value=None), \
         patch("syncbuddy.sync.sync.subprocess.run") as run:
        assert not execute_sync_jobs(config, {"remove_remote_files": True}, [job])
    run.assert_not_called()
    assert existing.read_bytes() == b"keep"


def test_missing_or_unreadable_encryption_source_aborts(tmp_path):
    source = tmp_path / "source"
    assert _encrypt_files_individually({}, source, tmp_path / "output") is None
    source.mkdir()

    def unreadable(path, onerror):
        onerror(PermissionError("cannot read source"))

    with patch("syncbuddy.security.encryption.os.walk", side_effect=unreadable):
        assert _encrypt_files_individually({}, source, tmp_path / "output") is None


def test_encryption_workspace_is_isolated_and_cleaned(tmp_path):
    src = tmp_path / "source"
    src.mkdir()
    dst = tmp_path / "destination"
    parent = tmp_path / "staging"
    parent.mkdir()
    existing = parent / "existing"
    existing.write_text("keep")
    job = make_job(src, dst, encrypt=True)
    config = {"gpg": {"tmp_dir": str(parent), "recipient": "test@example.invalid"}}

    def fake_encrypt(work_config, job):
        work_dir = Path(work_config["gpg"]["tmp_dir"])
        assert work_dir.parent.parent == parent
        work_dir.mkdir()
        (work_dir / "intermediate").write_text("data")
        return None if fail else work_dir

    for fail in (False, True):
        with patch("syncbuddy.sync.sync.encrypt_srcdir", side_effect=fake_encrypt), \
             patch("syncbuddy.sync.sync.subprocess.run"):
            assert execute_sync_jobs(config, {}, [job]) is not fail

        assert existing.read_text() == "keep"
        assert list(parent.iterdir()) == [existing]


def test_trusted_sensitive_source_does_not_require_decryption():
    source = DirectoryWrapper("/source", "data", sensitive=True)
    assert check_security(source, True, True) == (False, False)
    assert check_security(source, True, False) == (False, True)


def test_plain_job_does_not_decrypt_existing_files(tmp_path):
    src = tmp_path / "source"
    dst = tmp_path / "destination"
    src.mkdir()
    dst.mkdir()
    (dst / "existing.crypt").write_bytes(b"untouched")
    job = make_job(src, dst)
    with patch("syncbuddy.sync.sync.subprocess.run"), \
         patch("syncbuddy.sync.sync.decrypt_dir") as decrypt:
        assert execute_sync_jobs({}, {}, [job])
    decrypt.assert_not_called()


def test_failed_archive_extraction_preserves_ciphertext(tmp_path):
    ciphertext = tmp_path / "archive.synchive.crypt"
    ciphertext.write_bytes(b"ciphertext")

    def run(command, check):
        if command[0] == "tar":
            raise subprocess.CalledProcessError(1, command)

    with patch("syncbuddy.security.decryption.subprocess.run", side_effect=run):
        assert not decrypt_dir(ciphertext)

    assert ciphertext.read_bytes() == b"ciphertext"


@pytest.mark.parametrize("already_exists", [False, True])
def test_failed_decryption_cleans_only_new_ciphertext(tmp_path, already_exists):
    source = tmp_path / "source" / "finance.xlsm.crypt"
    source.parent.mkdir()
    source.write_bytes(b"ciphertext")
    destination = tmp_path / "destination"
    destination.mkdir()
    ciphertext = destination / source.name
    unrelated = destination / "unrelated.crypt"
    unrelated.write_bytes(b"keep")
    if already_exists:
        ciphertext.write_bytes(b"ciphertext")
    job = make_job(source, destination, decrypt=True)
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if command[0] == "gpg":
            raise subprocess.CalledProcessError(1, command)
        return real_run(command, *args, **kwargs)

    with patch("syncbuddy.security.decryption.subprocess.run", side_effect=run):
        assert not execute_sync_jobs({}, {}, [job])

    assert ciphertext.exists() is already_exists
    assert unrelated.read_bytes() == b"keep"


def test_failed_decryption_reports_cleanup_failure(tmp_path, caplog):
    source = tmp_path / "source" / "finance.xlsm.crypt"
    source.parent.mkdir()
    source.write_bytes(b"ciphertext")
    destination = tmp_path / "destination"
    job = make_job(source, destination, decrypt=True)
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if command[0] == "gpg":
            raise subprocess.CalledProcessError(1, command)
        return real_run(command, *args, **kwargs)

    with patch("syncbuddy.security.decryption.subprocess.run", side_effect=run), \
         patch.object(Path, "unlink", side_effect=PermissionError("permission denied")):
        assert not execute_sync_jobs({}, {}, [job])

    assert (destination / source.name).exists()
    assert "Failed to remove ciphertext" in caplog.text


def test_interrupted_decryption_cleans_new_ciphertext(tmp_path):
    source = tmp_path / "source" / "finance.xlsm.crypt"
    source.parent.mkdir()
    source.write_bytes(b"ciphertext")
    destination = tmp_path / "destination"
    job = make_job(source, destination, decrypt=True)
    with patch("syncbuddy.sync.sync.decrypt_dir", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            execute_sync_jobs({}, {}, [job])
    assert not (destination / source.name).exists()


def test_real_rsync_dry_run_does_not_write_or_delete(tmp_path):
    src = tmp_path / "source"
    dst = tmp_path / "destination"
    src.mkdir()
    dst.mkdir()
    (src / "new").write_text("new")
    (dst / "existing").write_text("keep")

    assert execute_sync_jobs(
        {}, {"dry_run": True, "remove_remote_files": True}, [make_job(src, dst)]
    )
    assert not (dst / "new").exists()
    assert (dst / "existing").read_text() == "keep"


def test_single_file_job_creates_only_parent_directory(tmp_path):
    source = tmp_path / "source" / "config.yaml"
    source.parent.mkdir()
    source.write_text("data")
    job = make_job(source, tmp_path / "dest" / "nested" / "config.yaml")
    assert execute_sync_jobs({}, {}, [job])
    assert (tmp_path / "dest" / "nested" / "config.yaml").is_file()


def test_declined_remote_directory_creation_aborts(tmp_path):
    job = make_job(tmp_path / "source", tmp_path / "destination")
    job.dst.ssh_info = {"host": "alias"}
    with patch("syncbuddy.sync.sync.MyPath.exists", return_value=False), \
         patch("syncbuddy.sync.sync.ask_yes_no", return_value=False), \
         patch("syncbuddy.sync.sync.subprocess.run") as run:
        assert not execute_sync_jobs({}, {}, [job])
    run.assert_not_called()
