import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from syncbuddy.log import logger
from syncbuddy.security.encryption import encrypt_srcdir
from syncbuddy.security.decryption import decrypt_dir
from syncbuddy.security.encryption_mode import EncryptionMode
from syncbuddy.path_wrapper import MyPath
from syncbuddy.utils import ask_yes_no
from syncbuddy.globals import Globals
from syncbuddy.sync.job import SyncJob
from syncbuddy.sync.helper import preprocess_location, build_sync_jobs, assemble_rsync_cmd, select_sync_jobs
from syncbuddy.sync.matching import check_matching_locations


def sync_locations(config, args):
	"""
    Synchronizes the source location with the destination location.

    Parameters:
    config : YAML configuration with all available locations and paths to be excluded from synchronization
    args : User-selected locations and synchronization parameters 

    Returns:
    bool: True if synchronization worked
    """
	src_name = args["src_location"]
	dst_name = args["dst_location"]
	src_config = config["locations"][src_name]
	dst_config = config["locations"][dst_name]
	src = {"name": src_name, "root_dir": src_config["root"], "trusted": src_config["trusted"],
	       "ssh": src_config.get("ssh"), "type": "src", "dirs": []}
	dst = {"name": dst_name, "root_dir": dst_config["root"], "trusted": dst_config["trusted"],
	       "ssh": dst_config.get("ssh"), "type": "dst", "dirs": []}

	for name, dataset in config["datasets"].items():
		paths = dataset["paths"]
		if src_name not in paths:
			logger.info(f"Skipping dataset '{name}': no path at source '{src_name}'.")
			continue
		if dst_name not in paths:
			logger.error(f"Dataset '{name}' has no path at destination '{dst_name}'.")
			return False
		common = {
			"sensitive": dataset.get("sensitive", False),
			"sensitive_folders": dataset.get("sensitive_paths", []),
			"exclude_folders": dataset.get("exclude", []),
			"encryption_mode": dataset.get("encryption", "file"),
		}
		src["dirs"].append({**common, "path": paths[src_name]})
		dst["dirs"].append({**common, "path": paths[dst_name]})

	if not src["dirs"]:
		logger.error("No datasets have a path at the selected source.")
		return False
	
	# Preprocess paths
	if not preprocess_location(src):
		logger.debug(f"Failed to preprocess source location \"{src['name']}\"")
		return False
	if not preprocess_location(dst):
		logger.debug(f"Failed to preprocess destination location \"{dst['name']}\"")
		return False

	logger.debug("Directories successfully processed.")

	if not check_matching_locations(src["processed_dirs"], dst["processed_dirs"]):
		return False
		
	logger.debug("Location matching check was successful.")

	# Build synchronization jobs
	try:
		sync_jobs = build_sync_jobs(src, dst)
	except OSError as e:
		logger.error(f"Failed to inspect a sensitive source: {e}")
		return False
	if sync_jobs is None:
		return False

	if len(sync_jobs) == 0:
		logger.debug(f"No synchronization jobs created.")
		return True
	else:
		logger.debug(f"A total of {len(sync_jobs)} synchronization jobs were created.")

	# Present synchronization jobs to the user and ask for confirmation
	sync_jobs = select_sync_jobs(args, sync_jobs)
	
	if not sync_jobs:
		return False

	if not execute_sync_jobs(config, args, sync_jobs):
		return False
	
	print("All synchronization jobs were successfully executed.")
	return True



def execute_sync_jobs(config, args, sync_jobs : list[SyncJob]) -> bool:
	"""
	Execute a list of synchronization jobs using rsync, with optional encryption and decryption.

	Each job may:
		- Encrypt the source directory before transmission
		- Use rsync to transfer files
		- Decrypt `globals.CIPHERTEXT_ENDING` files at the destination

	Parameters:
		config (dict): Global configuration dictionary.
		args (dict): Runtime arguments, such as dry-run and deletion flags.
		sync_jobs (list): List of SyncJob objects defining source, destination, and encryption behavior.

	Returns:
		bool: True if all jobs succeeded without errors, False otherwise.
	"""
	if any((job.encrypt or job.decrypt or job.encrypted_source) and
	       (job.source_excludes or job.excludes) for job in sync_jobs):
		logger.error("Encrypted data with exclusions is not supported; no jobs were executed.")
		return False
	if not args.get("dry_run") and any(job.encrypt for job in sync_jobs):
		gpg = config.get("gpg", {})
		tmp_dir = gpg.get("tmp_dir")
		if not tmp_dir or not gpg.get("recipient"):
			logger.error("Invalid configuration: encryption requires 'gpg.recipient' and 'gpg.tmp_dir'")
			return False
		try:
			Path(tmp_dir).mkdir(parents=True, exist_ok=True)
			with TemporaryDirectory(prefix="syncbuddy-", dir=tmp_dir) as work_dir:
				work_config = {**config, "gpg": {**config["gpg"], "tmp_dir": work_dir}}
				return _execute_sync_jobs(work_config, args, sync_jobs)
		except OSError as e:
			logger.error(f"Synchronization or temporary workspace failed: {e}")
			return False

	return _execute_sync_jobs(config, args, sync_jobs)


def _is_file_job(job: SyncJob) -> bool:
	"""A plain transfer of one local file; its destination is the file, not a directory."""
	return (not job.encrypt and not job.decrypt and not job.encrypted_source
	        and job.src.ssh_info is None and job.src.get_abs_path().is_file())


def _destination_dir(job: SyncJob) -> MyPath:
	if not _is_file_job(job):
		return job.dst
	dst = job.dst
	return MyPath(str(dst.get_abs_path().parent), ssh_info=dst.ssh_info)


def _approve_remote_directories(args, sync_jobs: list[SyncJob]) -> bool:
	"""Ask before creating missing directories on remote hosts."""
	missing = {}
	for job in sync_jobs:
		directory = _destination_dir(job)
		if directory.ssh_info and str(directory) not in missing and not directory.exists():
			missing[str(directory)] = directory
	if not missing:
		return True
	print("\nThe following directories do not exist on the remote host and would be created via ssh:")
	for directory in missing:
		print(f"  - {directory}")
	if args.get("dry_run") or args.get("auto_answer"):
		return True
	return ask_yes_no("\nCreate them? (y/n): ")


def _execute_sync_jobs(config, args, sync_jobs: list[SyncJob]) -> bool:
	num_errors = 0
	if not _approve_remote_directories(args, sync_jobs):
		logger.error("Creation of remote directories was declined; no jobs were executed.")
		return False
	for index, job in enumerate(sync_jobs):

		if args.get("dry_run"):
			if job.encrypt:
				logger.warning(f"Dry run: encrypted job not previewed: {job.describe()}")
				continue
			if not job.dst.exists():
				logger.warning(f"Dry run: destination {job.dst} does not exist; rsync preview skipped.")
				continue
		elif job.decrypt and job.dst.ssh_info:
			logger.error(f"Decryption at a remote destination is not supported: {job.dst}")
			num_errors += 1
			continue

		if job.encrypt and job.src.ssh_info:
			logger.error(f"Encryption of a remote source is not supported: {job.src}")
			num_errors += 1
			continue

		# Create destination path if necessary (rsync only creates the parent)
		file_job = _is_file_job(job)
		destination_dir = _destination_dir(job)
		if not args.get("dry_run") and not destination_dir.create_dir():
			logger.error(f"Failed to create destination directory \"{str(destination_dir)}\"")
			num_errors += 1
			continue

		# Encrypt source if required
		if job.encrypt:
			job_config = {
				**config,
				"gpg": {**config["gpg"], "tmp_dir": str(Path(config["gpg"]["tmp_dir"]) / str(index))},
			}
			src_path = encrypt_srcdir(job_config, job)
		else:
			src_path = job.src
		if src_path is None:
			num_errors += 1
			continue

		# Copy source into the destination directory
		raw_dst_path = str(job.dst)
		if not file_job and not raw_dst_path.endswith("/"):
			raw_dst_path += "/"

		# Append a trailing slash to the source path to copy only the directory's contents (not the directory itself).
		# Do this only when the directory is unencrypted, because for encrypted directories,
		# the ciphertext is a single file and adding a slash would cause incorrect transfer.
		raw_src_path = str(src_path)
		strip_outer_dir = False
		try:
			is_directory = src_path.is_dir()
		except OSError as e:
			logger.error(f"Failed to inspect source {src_path}: {e}")
			num_errors += 1
			continue
		if is_directory:

			# Case: Unencrypted transfer — include directory contents, not the directory itself
			# Case: Encrypting contents of a sensitive directory in 'file' mode — include directory contents
			if not job.encrypt or job.encryption_mode == EncryptionMode.FILE:
				raw_src_path += "/"

			# Case: Decrypting a previously encrypted directory — remove the outer directory level
			if job.decrypt and job.encryption_mode == EncryptionMode.DIRECTORY:
				strip_outer_dir = True


		rsync_cmd = assemble_rsync_cmd(args, job)		
		rsync_cmd += [raw_src_path, raw_dst_path]
		logger.debug(rsync_cmd)

		existing_ciphertexts = set()
		if job.decrypt and not args.get("dry_run"):
			existing_ciphertexts = set(job.dst.get_abs_path().rglob(f"*{Globals.CIPHERTEXT_ENDING}"))

		try:
			subprocess.run(rsync_cmd, check=True)
		except (subprocess.CalledProcessError, OSError) as e:
			logger.error(f"Rsync failed for current job: {e}")
			num_errors+=1
			continue

		# Post-processing: decryption
		if job.decrypt and not args.get("dry_run"):
			dst_path = job.dst.get_abs_path()
			if job.decrypt_paths is None:
				gpg_files = list(dst_path.rglob(f"*{Globals.CIPHERTEXT_ENDING}"))
			else:
				gpg_files = []
				for relative_path in job.decrypt_paths:
					path = dst_path / relative_path
					if job.encryption_mode == EncryptionMode.DIRECTORY:
						archive = path.with_suffix(Globals.ARCHIVE_ENDING + Globals.CIPHERTEXT_ENDING)
						if archive.is_file():
							gpg_files.append(archive)
					else:
						if path.is_dir():
							gpg_files.extend(path.rglob(f"*{Globals.CIPHERTEXT_ENDING}"))
						ciphertext = path.with_name(path.name + Globals.CIPHERTEXT_ENDING)
						if ciphertext.is_file():
							gpg_files.append(ciphertext)

			for ciphertext in gpg_files:
				decrypted = False
				try:
					decrypted = decrypt_dir(ciphertext, strip_outer_dir if job.decrypt_paths is None else False)
				finally:
					if not decrypted and ciphertext not in existing_ciphertexts:
						try:
							ciphertext.unlink(missing_ok=True)
						except OSError as e:
							logger.error(f"Failed to remove ciphertext {ciphertext}: {e}")
				if not decrypted:
					num_errors+=1
		
	return num_errors == 0