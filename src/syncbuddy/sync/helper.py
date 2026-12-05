from syncbuddy.log import logger
from syncbuddy.path_wrapper import DirectoryWrapper, MyPath
from syncbuddy.sync.job import SyncJob
from syncbuddy.globals import Globals
from syncbuddy.security.helper import check_security
from syncbuddy.security.encryption_mode import EncryptionMode
from syncbuddy.utils import ask_yes_no
from pathlib import Path
from typing import Optional

def preprocess_location(location):
	"""
    Preprocesses a location configuration by computing absolute paths, cleaning them,
    ensuring remote directories exist, and constructing remote access paths when needed.

    Parameters
    ----------
    location : dict

    Returns
    -------
    bool
        True if preprocessing succeeded, False otherwise.
    """
	logger.debug(f'Processing location "{location.get("name")}"')
	ssh_info = location.get("ssh")
	location_type = location.get("type")
	root_dir = location.get("root_dir")
	location["processed_dirs"] = []

	# Parse directories
	for loc_to_sync in location.get("dirs", []):
		sensitive = loc_to_sync.get("sensitive", False)
		raw_path = loc_to_sync.get("path")

		try:
			encryption_mode = EncryptionMode(loc_to_sync.get("encryption_mode", "file"))
		except ValueError:
			raise ValueError(f"Invalid encryption mode: {loc_to_sync.get('encryption_mode')}")
		

		loc = DirectoryWrapper(root_dir, raw_path, ssh_info, sensitive, encryption_mode)

		# Check if source directory exist
		dir_path = loc.get_dir_path()
		if location_type == "src" and not dir_path.exists():
			logger.error(f"Source directory {dir_path} does not exist. Aborting to preserve directory matching.")
			return False

		else:
			logger.debug(f"Directory {dir_path} exists.")

				
		# Process exclude and sensitive directories
		try:
			if location_type == "src":
				if "exclude_folders" in loc_to_sync:
					loc.process_exclude_paths(loc_to_sync["exclude_folders"])
				if "sensitive_folders" in loc_to_sync:
					loc.process_sensitive_folders(loc_to_sync["sensitive_folders"])
		except FileNotFoundError as e:
			logger.error(f"Error processing directory: {e}")
			return False

		location["processed_dirs"].append(loc)
	

	return True


def _sensitive_job(src_dir, dst_dir, sens_dir, src_trusted, dst_trusted) -> Optional[tuple[SyncJob, Optional[str]]]:
	"""Plan a complete sensitive subtree independently of dataset exclusions."""
	relative = Path(sens_dir.sub_pth)
	source = sens_dir
	encrypted_source = not src_trusted
	archive = encrypted_source and src_dir.encryption_mode == EncryptionMode.DIRECTORY

	if archive:
		archive_path = relative.with_suffix(Globals.ARCHIVE_ENDING + Globals.CIPHERTEXT_ENDING)
		source = MyPath(src_dir.root_path.sys_root, src_dir.root_path.pth_root, str(archive_path), src_dir.ssh_info)
		is_directory = False
	elif encrypted_source and (not sens_dir.exists() or not sens_dir.is_dir()):
		ciphertext_path = str(relative) + Globals.CIPHERTEXT_ENDING
		source = MyPath(src_dir.root_path.sys_root, src_dir.root_path.pth_root, ciphertext_path, src_dir.ssh_info)
		is_directory = False
	else:
		is_directory = sens_dir.is_dir()

	if not source.exists():
		logger.error(f"Sensitive source {source} does not exist; no jobs will be executed.")
		return None

	encrypt = src_trusted and not dst_trusted
	decrypt = encrypted_source and dst_trusted
	ciphertext_relative = None
	if encrypted_source or encrypt:
		if src_dir.encryption_mode == EncryptionMode.DIRECTORY:
			ciphertext_relative = str(relative.with_suffix(Globals.ARCHIVE_ENDING + Globals.CIPHERTEXT_ENDING))
		elif not is_directory:
			ciphertext_relative = str(relative) + Globals.CIPHERTEXT_ENDING
	if encrypt and ciphertext_relative:
		collision = MyPath(src_dir.root_path.sys_root, src_dir.root_path.pth_root, ciphertext_relative, src_dir.ssh_info)
		if collision.exists():
			logger.error(f"Encrypted output for {sens_dir} conflicts with source {collision}.")
			return None
	destination_relative = relative if is_directory and not (encrypt and src_dir.encryption_mode == EncryptionMode.DIRECTORY) else relative.parent
	destination = MyPath(dst_dir.root_path.sys_root, dst_dir.root_path.pth_root, str(destination_relative), dst_dir.ssh_info)
	decrypt_paths = [relative.name] if decrypt and not is_directory else None
	job = SyncJob(
		src=source,
		dst=destination,
		encrypt=encrypt,
		decrypt=decrypt,
		excludes=[],
		ssh=dst_dir.ssh_info or src_dir.ssh_info,
		encryption_mode=src_dir.encryption_mode,
		decrypt_paths=decrypt_paths,
		encrypted_source=encrypted_source,
	)
	return job, ciphertext_relative


def build_sync_jobs(src_location: dict, dst_location: dict) -> Optional[list[SyncJob]]:
	"""
	Constructs a list of synchronization jobs between processed source and destination directories.

	Each sync job contains source and destination paths, encryption/decryption flags,
	SSH configuration, and exclude lists. Sensitive paths are handled separately so
	dataset exclusions do not apply inside them.

	Args:
		src_location (dict): Dictionary containing processed source directory objects, keyed by "processed_dirs".
		dst_location (dict): Dictionary containing processed destination directory objects, keyed by "processed_dirs",
								and a boolean "trusted" flag indicating if the destination is secure.

	Returns:
		list[SyncJob] | None: Planned jobs, or None if a sensitive path cannot be planned.
	"""
	sync_jobs = []
	dst_trusted = dst_location.get("trusted", False)
	src_trusted = src_location.get("trusted", False)

	for src_dir, dst_dir in zip(src_location["processed_dirs"], dst_location["processed_dirs"]):
		dst_ssh = dst_dir.ssh_info
		src_ssh = src_dir.ssh_info

		# Check if exclude directories exist --> if not, print warning
		src_dir.exclude_dir_exist()

		# Check if current job requires encryption or decryption
		encrypt, decrypt = check_security(src_dir, dst_trusted, src_trusted)
		excludes = src_dir.get_exclude_dirs(False)
		sensitive_jobs = []
		ciphertext_paths = set()
		for sensitive_path in src_dir.sensitive_folders:
			relative = Path(sensitive_path.sub_pth)
			excludes.append("/" + relative.as_posix())
			result = _sensitive_job(src_dir, dst_dir, sensitive_path, src_trusted, dst_trusted)
			if result is None:
				return None
			job, ciphertext_relative = result
			sensitive_jobs.append(job)
			if ciphertext_relative:
				if ciphertext_relative in ciphertext_paths:
					logger.error(f"Multiple sensitive paths use encrypted output {ciphertext_relative}.")
					return None
				ciphertext_paths.add(ciphertext_relative)
				excludes.append("/" + Path(ciphertext_relative).as_posix())

		# Create new job
		sync_jobs.append(SyncJob(
			src=src_dir.get_dir_path(),
			dst=dst_dir.get_dir_path(),
			encrypt=encrypt,
			decrypt=decrypt,
			excludes=excludes,
			ssh=dst_ssh or src_ssh,
			encryption_mode=src_dir.encryption_mode,
			source_excludes=src_dir.get_exclude_dirs(False),
			encrypted_source=not src_trusted and src_dir.is_sensitive
		))

		sync_jobs.extend(sensitive_jobs)

	logger.debug("Created %d synchronization job(s).", len(sync_jobs))
	return sync_jobs


def assemble_rsync_cmd(args, sync_job: SyncJob) -> list[str]:
	"""
	Assemble the rsync command used to synchronize files for a given sync job.

	Parameters:
		args (dict): Global arguments such as 'dry_run' and 'remove_remote_files'.
		sync_job (SyncJob): Job configuration, including excludes and optional SSH info.

	Returns:
		list[str]: A list of rsync command components ready to be executed via subprocess.
	"""
	rsync_command = ["rsync", "-avz", "--info=progress2"]

	# Add exclude patterns
	rsync_command.extend(["--exclude", str(ex)] for ex in sync_job.excludes)
	rsync_command = [item for sublist in rsync_command for item in (sublist if isinstance(sublist, list) else [sublist])]

	# Add dry-run flag
	if args.get("dry_run", False):
		rsync_command.append("--dry-run")

	# Enable deletion of remote files not present locally
	if args.get("remove_remote_files", False):
		rsync_command.append("--delete")

		# Caution: Without exclusions, rsync may delete encrypted files at the destination 
		# if their plaintext equivalents exist only locally.
		# To prevent this, exclude ciphertext files from deletion if the job is not encrypted.
		if not sync_job.encrypt and not sync_job.decrypt and not sync_job.encrypted_source:
			rsync_command.extend(["--exclude", "*" + Globals.CIPHERTEXT_ENDING])



	# Use SSH if port is specified (aliases from ~/.ssh/config carry their own port)
	ssh_info = sync_job.ssh
	if ssh_info and not ssh_info.get("host") and ssh_info.get("port"):
		rsync_command.extend(["-e", f"ssh -p {ssh_info['port']}"])
	if ssh_info and Globals.ENFORCE_IPV4:
		rsync_command.append("-4")

	return rsync_command


def select_sync_jobs(args: dict, jobs: list) -> list:
	"""
	Display planned synchronization jobs and key settings, then prompt the user for selection.

	Parameters:
		config (dict): Configuration flags like 'dry_run' and 'remove_remote_files'.
		jobs (list): List of synchronization job objects, each must have a `describe()` method.

	Returns:
		list: List of selected jobs, or an empty list if the user cancels.
	"""
	if not jobs:
		print("No synchronization jobs scheduled.")
		return []
	
	if args.get("auto_answer"):
		selected = list(enumerate(jobs))
	elif len(jobs) > 1:
		

		print("\nThe following synchronization jobs are scheduled:\n")
		for i, job in enumerate(jobs, 1):
			print(f"  {i}. {job.describe()}")

		while True:
			selection = input("\nSelect jobs to execute ([all], [X], [X:Y], [X,Y,Z], or [q] to quit): ").strip().lower()

			if selection in {"q", "quit"}:
				print("Selection canceled. No jobs selected.")
				return []

			# Select all jobs
			if selection == "all":
				selected = list(enumerate(jobs))
				break

			# Single index
			if selection.isdigit():
				index = int(selection)
				if 1 <= index <= len(jobs):
					selected = [(index - 1, jobs[index - 1])]
					break
				else:
					print(f"Invalid number: must be between 1 and {len(jobs)}.")

			# Range X:Y
			elif ":" in selection:
				try:
					start, end = map(int, selection.split(":"))
					if 1 <= start < end <= len(jobs):
						selected = [(i, jobs[i]) for i in range(start - 1, end)]
						break
					else:
						print(f"Invalid range: start must be < end and both in 1–{len(jobs)}.")
				except ValueError:
					print("Invalid format. Use X:Y with numeric values.")

			# Comma-separated list X,Y,Z
			elif "," in selection:
				try:
					indices = [int(x.strip()) for x in selection.split(",")]
					if all(1 <= i <= len(jobs) for i in indices):
						seen = set()
						unique = [i for i in indices if not (i in seen or seen.add(i))]
						selected = [(i - 1, jobs[i - 1]) for i in unique]
						break
					else:
						print(f"Invalid input: numbers must be in 1–{len(jobs)}.")
				except ValueError:
					print("Invalid format. Use digits separated by commas, like 1,3,5.")

			else:
				print("Unrecognized input. Try again.")
	else:
		selected = list(enumerate(jobs))

	if not args.get("dry_run") and not args.get("auto_answer"):
		args["dry_run"] = ask_yes_no("\nPerform a dry run (no changes are made)? (y/n): ")

	# Show selected jobs
	print("Please confirm the following synchronization jobs:\n")
	for i, job in selected:
		print(f"  {i + 1}. {job.describe()}")

	print("\nSettings:")
	print(f"  • Dry Run:                         {'Yes' if args.get('dry_run') else 'No'}")
	print(f"  • Remove files at destination:     {'Yes' if args.get('remove_remote_files') else 'No'}")

	if not args["auto_answer"] and not ask_yes_no("\nDo you want to continue? (y/n): "):
		return []

	return [job for _, job in selected]
