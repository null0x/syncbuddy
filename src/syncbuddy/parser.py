import argparse
import yaml
import os
import glob
from pathlib import PurePosixPath

from syncbuddy.log import logger
from syncbuddy.globals import Globals


class _UniqueKeyLoader(yaml.SafeLoader):
	def construct_mapping(self, node, deep=False):
		self.flatten_mapping(node)
		mapping = {}
		for key_node, value_node in node.value:
			key = self.construct_object(key_node, deep=deep)
			try:
				duplicate = key in mapping
			except TypeError:
				raise yaml.constructor.ConstructorError(
					"while constructing a mapping", node.start_mark,
					"mapping key must be hashable", key_node.start_mark
				)
			if duplicate:
				raise yaml.constructor.ConstructorError(
					"while constructing a mapping", node.start_mark,
					f"duplicate key {key!r}", key_node.start_mark
				)
			mapping[key] = self.construct_object(value_node, deep=deep)
		return mapping


def parse_config(path_to_config):
	"""Load and validate a version 2 configuration."""
	try:
		with open(path_to_config) as f:
			config = yaml.load(f, Loader=_UniqueKeyLoader)
		validate_config(config)
	except (OSError, yaml.YAMLError, ValueError) as e:
		logger.error(f"Invalid configuration \"{path_to_config}\": {e}")
		return None

	logger.debug(f"Configuration contains {len(config['locations'])} locations.")
	return config


def _mapping(value, label, allowed):
	if not isinstance(value, dict):
		raise ValueError(f"{label} must be a mapping")
	unknown = set(value) - set(allowed)
	if unknown:
		raise ValueError(f"{label} has unknown fields: {', '.join(map(str, sorted(unknown, key=str)))}")


def _string(value, label):
	if not isinstance(value, str) or not value.strip():
		raise ValueError(f"{label} must be a non-empty string")


def _relative_path(value, label):
	_string(value, label)
	path = PurePosixPath(value)
	if path.is_absolute() or ".." in path.parts or glob.has_magic(value):
		raise ValueError(f"{label} must be a relative path without '..' or wildcards")


def validate_config(config):
	"""Reject ambiguous or unsafe dataset configuration before planning jobs."""
	_mapping(config, "configuration", {"version", "locations", "datasets", "gpg"})
	if type(config.get("version")) is not int or config["version"] != 2:
		raise ValueError("version must be 2")
	locations = config.get("locations")
	if not isinstance(locations, dict) or not locations:
		raise ValueError("locations must be a non-empty mapping")
	for name, location in locations.items():
		_string(name, "location name")
		_mapping(location, f"location {name}", {"root", "trusted", "ssh"})
		_string(location.get("root"), f"location {name}.root")
		if not PurePosixPath(location["root"]).is_absolute():
			raise ValueError(f"location {name}.root must be absolute")
		if type(location.get("trusted")) is not bool:
			raise ValueError(f"location {name}.trusted must be true or false")
		if "ssh" in location:
			ssh = location["ssh"]
			_mapping(ssh, f"location {name}.ssh", {"host", "username", "hostname", "port"})
			if "host" in ssh:
				_string(ssh.get("host"), f"location {name}.ssh.host")
				if set(ssh) != {"host"}:
					raise ValueError(f"location {name}.ssh.host cannot be combined with username, hostname or port")
				continue
			_string(ssh.get("username"), f"location {name}.ssh.username")
			_string(ssh.get("hostname"), f"location {name}.ssh.hostname")
			if "port" in ssh and (type(ssh["port"]) is not int or not 1 <= ssh["port"] <= 65535):
				raise ValueError(f"location {name}.ssh.port must be an integer from 1 to 65535")

	datasets = config.get("datasets")
	if not isinstance(datasets, dict):
		raise ValueError("datasets must be a mapping")
	for name, dataset in datasets.items():
		_string(name, "dataset name")
		_mapping(dataset, f"dataset {name}", {"paths", "sensitive", "sensitive_paths", "exclude", "encryption"})
		paths = dataset.get("paths")
		if not isinstance(paths, dict) or not paths:
			raise ValueError(f"dataset {name}.paths must be a non-empty mapping")
		for location, path in paths.items():
			if location not in locations:
				raise ValueError(f"dataset {name} references unknown location {location}")
			_relative_path(path, f"dataset {name}.paths.{location}")
		if "sensitive" in dataset and type(dataset["sensitive"]) is not bool:
			raise ValueError(f"dataset {name}.sensitive must be true or false")
		mode = dataset.get("encryption", "file")
		if not isinstance(mode, str) or mode not in {"file", "directory"}:
			raise ValueError(f"dataset {name}.encryption must be file or directory")
		for field in ("sensitive_paths", "exclude"):
			values = dataset.get(field, [])
			if not isinstance(values, list):
				raise ValueError(f"dataset {name}.{field} must be a list")
			for value in values:
				if field == "sensitive_paths":
					_relative_path(value, f"dataset {name}.{field}")
					if PurePosixPath(value) == PurePosixPath("."):
						raise ValueError(f"dataset {name}: use sensitive: true for the whole dataset")
				else:
					_string(value, f"dataset {name}.{field}")
		if dataset.get("sensitive") and dataset.get("sensitive_paths"):
			raise ValueError(f"dataset {name}: sensitive_paths cannot be combined with sensitive: true")
		if dataset.get("sensitive") and dataset.get("exclude"):
			raise ValueError(f"dataset {name}: exclusions cannot be used inside a sensitive dataset")
		for exclusion in dataset.get("exclude", []):
			parts = PurePosixPath(exclusion.lstrip("/")).parts
			literal = []
			for part in parts:
				if glob.has_magic(part):
					break
				literal.append(part)
			for sensitive in dataset.get("sensitive_paths", []):
				sensitive_parts = PurePosixPath(sensitive).parts
				if literal and tuple(literal[:len(sensitive_parts)]) == sensitive_parts:
					raise ValueError(f"dataset {name}: exclusion {exclusion!r} is inside sensitive path {sensitive!r}")
				if len(literal) == len(parts) and sensitive_parts[:len(literal)] == tuple(literal):
					raise ValueError(f"dataset {name}: exclusion {exclusion!r} overlaps sensitive path {sensitive!r}")

	if "gpg" in config:
		_mapping(config["gpg"], "gpg", {"recipient", "tmp_dir"})
		_string(config["gpg"].get("recipient"), "gpg.recipient")
		_string(config["gpg"].get("tmp_dir"), "gpg.tmp_dir")


def find_config_file(user_provided_file):
	"""
	Search for a configuration file.

	If `user_provided_file` is given and exists, return it.
	Otherwise, search for the default config file in predefined directories.

	Args:
		user_provided_file (str or None): Path to a user-specified config file.

	Returns:
		str or None: Full path to the found config file, or None if not found.
	"""

	if user_provided_file:
		expanded_path = os.path.expanduser(user_provided_file)
		if os.path.isfile(expanded_path):
			return expanded_path
		else:
			print(f'Configuration file "{user_provided_file}" not found.')
			return None

	# Look for configuration file in default directories
	for directory in Globals.DEFAULT_CONFIG_DIRS:
		potential_path = os.path.expanduser(os.path.join(directory, Globals.DEFAULT_CONFIG_FILE))
		if os.path.isfile(potential_path):
			return potential_path

	print(f"No configuration file found.")
	return None

def get_sync_arguments():
	"""
	Parses and validates command-line arguments for SyncBuddy.

	Returns:
		dict: A dictionary of parsed and validated arguments,
				or None if validation fails.
	"""
	parser = argparse.ArgumentParser(description="Synchronizes a source location with a destination location.")
	parser.add_argument("--config", type=str, help="Path to the configuration YAML file")
	parser.add_argument("--src", help="Source location (e.g., local")
	parser.add_argument("--dst", help="Destination location (e.g., usb")
	parser.add_argument("--dry", action="store_true",  help="Make a dry (test) run.")
	parser.add_argument("--remove", action="store_const", const=True, default=False, help="Remove files from destination that do not exist on source.")
	parser.add_argument("--encrypt", action="store_true", default=False, help="Encrypt source if you are in pick mode.")
	parser.add_argument("--yes", action="store_true", default=False,  help="Automatically answer 'yes' to all prompts (non-interactive mode).")
	args = parser.parse_args()

	dry_run = args.dry
	remove_remote_files = args.remove 
	auto_answer = args.yes
	
	config_file = find_config_file(args.config)
	if config_file == None:
		return None
	
	logger.debug("Configuration file: {config_file}")
	
	return {
		"src" : args.src,
		"dst" : args.dst,
		"dry_run" : dry_run, 
		"encrypt_src" : args.encrypt,
		"config_file" : config_file,
		"auto_answer" : auto_answer, 
		"remove_remote_files" : remove_remote_files}


def check_pick_mode(config, args):
	"""Create an ad-hoc dataset when both pick paths are provided."""
	src_path = args.get("src_path")
	dst_path = args.get("dst_path")
	if src_path is None and dst_path is None:
		if args.get("encrypt_src"):
			logger.error("--encrypt requires pick mode with source and destination paths")
			return None
		return config
	if src_path is None or dst_path is None:
		logger.error("Pick mode requires both source and destination paths")
		return None
	try:
		_relative_path(src_path, "pick source")
		_relative_path(dst_path, "pick destination")
	except ValueError as e:
		logger.error(str(e))
		return None
	if args.get("encrypt_src") and src_path.endswith(Globals.CIPHERTEXT_ENDING):
		logger.error("Cannot encrypt an already encrypted pick source")
		return None
	config["datasets"] = {
		"pick": {
			"paths": {args["src_location"]: src_path, args["dst_location"]: dst_path},
			"sensitive": args.get("encrypt_src", False) or src_path.endswith(Globals.CIPHERTEXT_ENDING),
		}
	}
	if args.get("encrypt_src"):
		config["locations"][args["src_location"]]["trusted"] = True
		config["locations"][args["dst_location"]]["trusted"] = False
	return config