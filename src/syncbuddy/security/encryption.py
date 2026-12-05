import subprocess
import os

from pathlib import Path
from typing import Optional
from syncbuddy.globals import Globals
from syncbuddy.log import logger
from syncbuddy.security.encryption_mode import EncryptionMode

def encrypt_file(config, file_to_encrypt : Path, out_file : Path):

    # Remove ciphertext from previous synchronization run
    if out_file.exists():
        out_file.unlink()
        logger.debug(f"Old ciphertext removed: {out_file}")

    try:
        gpg_recipient = config["gpg"]["recipient"]
    except (KeyError, IndexError) as e:
        logger.error(f"Invalid configuration: {e}")
        return False


    gpg_cmd = [
        "gpg", "--encrypt",
        "--recipient", gpg_recipient,
        "--output", str(out_file),
        str(file_to_encrypt)
    ]

    try:
        subprocess.run(gpg_cmd, check=True)
    except (subprocess.CalledProcessError, OSError) as e:
        logger.error(f"GPG encryption failed: {e}")
        return False
    return True

def _encrypt_as_archive(config, input_dir, excludes, output_dir):
    """
    Archives and encrypts an entire directory as a single file.

    This function first creates an archive of the specified input directory,
    excluding any paths specified in the `excludes` list. It then encrypts the archive
    using the `encrypt_file` function and saves the result to the output directory with
    a predefined ciphertext suffix.

    Parameters:
        config (dict): Configuration dictionary containing encryption parameters.
        input_dir (Path): Absolute path to the directory to archive and encrypt.
        excludes (list[Path]): Paths to exclude from the archive (relative to input_dir).
        output_dir (Path): Destination directory for the archive and encrypted output.

    Returns:
        Path | None: Path to the encrypted archive file on success, or None on failure.
    """
    logger.debug("Encryption in 'directory' mode")

    archive_path = output_dir.with_suffix(Globals.ARCHIVE_ENDING)
    ciphertext_path = output_dir.with_suffix(Globals.ARCHIVE_ENDING + Globals.CIPHERTEXT_ENDING)

    # Build tar command
    tar_cmd = [
        "tar", "-czf", str(archive_path),
        "-C", str(input_dir.parent),
        *sum([["--exclude", str(ex)] for ex in excludes], []),
        input_dir.name
    ]

    try:
        subprocess.run(tar_cmd, check=True)
    except subprocess.CalledProcessError:
        logger.error(f"Failed to create archive from: {input_dir}")
        return None
    except Exception as e:
        logger.error(f"Unexpected error during archiving: {e}")
        return None

    if not encrypt_file(config, archive_path, ciphertext_path):
        return None

    if not ciphertext_path.exists():
        logger.error(f"Encryption succeeded but ciphertext not found: {ciphertext_path}")
        return None

    return ciphertext_path

def _encrypt_files_individually(config, input_dir : Path, output_dir : Path):
    """
    Recursively encrypts each file in the input directory individually.

    This function traverses the input directory tree and encrypts every file
    it encounters. The encrypted files are saved to the output directory,
    preserving the relative directory structure and appending a ciphertext
    suffix to each filename.

    Parameters:
        config (dict): Configuration dictionary containing encryption parameters.
        input_dir (Path): Root directory containing files to encrypt.
        output_dir (Path): Destination directory for encrypted files.

    Returns:
        Path: Path to the output directory containing all encrypted files.
    """
    logger.debug("Encryption in 'file' mode")

    # Check if input is a single file (possible in pick mode)
    if input_dir.is_file():
        input_file_path = input_dir
        output_file_path = (output_dir / input_dir.name).with_suffix(input_dir.suffix + Globals.CIPHERTEXT_ENDING)
        return output_file_path if encrypt_file(config, input_file_path, output_file_path) else None
    
    if not input_dir.is_dir():
        logger.error(f"Source directory does not exist or is inaccessible: {input_dir}")
        return None

    def raise_walk_error(error):
        raise error

    try:
        for root, _, files in os.walk(input_dir, onerror=raise_walk_error):
            for file in files:
                input_file_path = Path(root) / file
                relative_path = input_file_path.relative_to(input_dir)
                output_file_path = (output_dir / relative_path).with_suffix(relative_path.suffix + Globals.CIPHERTEXT_ENDING)
                output_file_path.parent.mkdir(parents=True, exist_ok=True)
                if not encrypt_file(config, input_file_path, output_file_path):
                    return None
    except OSError as e:
        logger.error(f"Failed to read or encrypt source directory {input_dir}: {e}")
        return None

    return output_dir


def encrypt_srcdir(config, job) -> Optional[Path]:
    """
    Encrypts the source directory of the provided job in one of two modes:
    - DIRECTORY: Archive the whole directory and encrypt the archive.
    - FILE: Encrypt each file individually.
    Returns the path to the encrypted data or None on failure.
    """

    dir_to_encrypt = job.src
    excludes = job.excludes
    enc_mode = job.encryption_mode

    logger.debug(f"Encrypting directory {dir_to_encrypt}")

    # Abort if directory does not exist
    #if not dir_to_encrypt.is_dir():
    #    logger.error(f"Directory to encrypt does not exist: {dir_to_encrypt}")
    #    return None
    
    # Get directory for temporary files
    tmp_dir = config.get("gpg", {}).get("tmp_dir")
    if not tmp_dir:
        logger.error("Invalid configuration: missing 'gpg.tmp_dir'")
        return None
    
    # Specify output directory
    input_dir = dir_to_encrypt.get_abs_path()
    if enc_mode == EncryptionMode.DIRECTORY and input_dir == input_dir.parent:
        logger.error("Encrypting a filesystem root as an archive is not supported.")
        return None
    tmp_input_dir = input_dir.parent  if input_dir.is_file() else input_dir
    relative_dir = Path(*tmp_input_dir.resolve().parts[1:])
    output_dir = Path(tmp_dir) / relative_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    # Encrypt directory depending on the encryption mode
    if enc_mode == EncryptionMode.DIRECTORY:
        return _encrypt_as_archive(config, input_dir, excludes, output_dir)

    elif enc_mode == EncryptionMode.FILE:
        return _encrypt_files_individually(config, input_dir, output_dir)

    else:
        logger.error(f"Unsupported encryption mode: {enc_mode}")
        return None