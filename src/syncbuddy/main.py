#!/usr/bin/env python3

"""
main.py

Synchronizes a source location with a destination location, supporting encryption and decryption
of sensitive data. Utilizes tar, gpg, and rsync for archiving, encrypting, and synchronization.

Author:   Dominik Püllen
Date:     2025-06-07
Version:  1.0
"""

from syncbuddy.sync.sync import sync_locations
from syncbuddy.utils import init

def main():

	try:
		config, args = init()

		if config is None or args is None:
			return 1

		return 0 if sync_locations(config, args) else 1
	except (KeyboardInterrupt, EOFError):
		print("\n\nInterrupted by user. Aborting.")
		return 130
	
if __name__ == "__main__":
    raise SystemExit(main())