
<img src="logo.png" width="500"/>


**SyncBuddy** helps you synchronize your data between multiple locations with just a few clicks. Once configured properly, it allows you to quickly and securely transfer data between trusted and untrusted destinations.

Configuration is handled via a separate file that defines *locations*. A location can be your personal computer, a connected hard drive or USB stick, or even a remote machine over SSH.

If data is marked as *sensitive* and the destination is *untrusted*, SyncBuddy automatically encrypts it. Similarly, it decrypts data behind the scenes when transferring to trusted locations.

SyncBuddy supports a **pick mode** that enables quick transmission of a specific file or directory between two locations without modifying the configuration file. This mode is especially useful when the general synchronization setup should remain unchanged, but you need immediate access to a particular set of data. 

Under the hood, SyncBuddy uses `rsync` for efficient file synchronization, `gpg` for encryption and decryption, and `ssh` for secure remote access. Instead of manually building complex command-line calls, SyncBuddy provides a simple, robust interface for seamless data sync.


## Install

To install SyncBuddy for development, navigate to the project's root directory and run:

```
pip install -e .
```

This installs the project in editable mode, so you can run it and make changes without reinstalling. For a regular (non-editable) install, simply omit the `-e` flag.

Alternatively, you can use our install.sh script to install SyncBuddy globally on your system via pipx, which isolates the app and makes the CLI command available everywhere:

```
./install.sh
```

## Usage

The usage of **SyncBuddy** is easy and straightforward:

```python
syncbuddy [--src=<source-location>] [--dst=<destination-location>] [--dry] [--remove] [--config] [--yes]
```

Before running SyncBuddy, you must define one or more locations in your configuration file. These locations can be used as both source and destination targets. If `--src` and `--dst` are not provided, SyncBuddy will prompt you to select them interactively from your configured locations.

The optional `dry` parameter previews changes without creating destinations, encrypting, or decrypting files. Encrypted jobs and jobs whose destination does not exist are listed but cannot be previewed by rsync. The `remove` argument is also passed to `rsync` indicating to delete those files at the destination location that no longer exist at the source location. The `config` parameter enables the user to specify a configuration file with a custom name.


### Dataset Matching

Each dataset maps location names to paths. SyncBuddy pairs paths belonging to the same dataset; their order is irrelevant. Datasets without a path at the selected source are skipped. If a dataset has a source path but no destination path, SyncBuddy stops before executing any jobs. Select the jobs to run at the confirmation prompt, or use `--yes` to select all jobs.



### Pick Mode

Pick mode enables quick transmission of a specific file or directory without using the configured datasets. Append a *relative path* to both the source and destination location using a colon (`:`). Both paths must be relative to their location's root directory.


The following command transfers the directory `this/is_a/path` from the `<source-location>` to `copy/data/here` inside the `<destination-location>`:


```python
syncbuddy --src=<source-location>:this/is_a/path --dst=<destination-location>:copy/data/here [--encrypt]
```

If the `--encrypt` flag is provided, SyncBuddy will encrypt the source directory before transmission. 

If the source path ends with `.crypt`, SyncBuddy assumes the data is encrypted. If the destination location is marked as trusted in the configuration, SyncBuddy will automatically decrypt the data:

```python
syncbuddy --src=<source-location>:this/is_an/encrypted/file.crypt --dst=<destination-location>:copy/data/here
```


## Configuration

SyncBuddy is configured via a `config.yaml`. To get started, copy `config.example.yaml` to `config.yaml` and replace the example paths, SSH host alias, and GPG recipient with your own settings. The repository's `config.yaml` is ignored by Git to keep local settings out of future commits.

SyncBuddy searches for `config.yaml` in the current directory, `~/.config/syncbuddy`, and `/etc/syncbuddy`, in that order. Use `--config` to specify another configuration file. Version 2 defines locations and named datasets; the old location-based `dirs` format is no longer supported.


### Trusted vs. Untrusted Locations
Data is not **encrypted** when transferred between **trusted** locations (though SSH ensures a secure transmission). A trusted location might be your personal computer or an encrypted external hard drive.

In contrast, an **untrusted** location could be a remote server or storage system you do not control. When transferring to an untrusted location, **sensitive data** will be automatically encrypted.

### Locations and Datasets

Each location has an absolute `root`, an explicit `trusted` boolean, and optionally `ssh` connection settings. Its mapping key is its name.

Each dataset has a `paths` mapping from location names to paths relative to their roots. Dataset paths cannot contain wildcards or `..`. Optional dataset settings apply at every location:

- `sensitive: true` marks the entire dataset sensitive.
- `sensitive_paths` lists literal relative paths inside a non-sensitive dataset that are sensitive. It cannot be combined with `sensitive: true`.
- `exclude` lists rsync exclusion patterns relative to the dataset root.
- `encryption` is `file` (default) or `directory`.

Exclusions apply only outside sensitive paths. A sensitive path is synchronized in full, even if a wildcard exclusion would match something inside it. Explicit exclusions inside or overlapping a sensitive path are rejected; a fully sensitive dataset cannot have exclusions. SyncBuddy validates configuration fields, paths, location references, and types before planning a sync.

### Remote Locations

If the location is remote, an `ssh` block must be provided. Either reference a host alias from `~/.ssh/config` (user, port and identity key come from there):

```yaml
ssh:
  host: storagebox-private
```

or specify `username` (SSH login user), `hostname` (address of the remote machine) and optionally `port` (default 22). `host` cannot be combined with these fields.

### Encryption Mode

SyncBuddy supports two encryption modes, configurable via the dataset's `encryption` field:

  1. *directory:* Encrypts the entire directory as a single archive. This hides both the directory structure and all filenames. However, accessing a single file requires decrypting the entire archiv
  2. *file:* Encrypts each file individually. This allows selective updates and retrieval of specific files. However, the directory structure and filenames remain visible. This is the **default mode**.

### Example Configuration

```yaml
version: 2

locations:
  laptop:
    root: /home/user/personal_files
    trusted: true

  backup:
    root: /home/remote-user
    trusted: false
    ssh:
      username: remote-user
      hostname: remote-user.my-remote-storage.com
      port: 23

datasets:
  pictures:
    paths:
      laptop: pictures/vacation_2025
      backup: pictures/vacation/2025
    exclude:
      - Videos/Large/Stuff

  documents:
    paths:
      laptop: documents
      backup: documents
    sensitive_paths:
      - letters/family
    encryption: directory

  finances:
    paths:
      laptop: finances
      backup: finances
    sensitive: true
    encryption: file

gpg:
  recipient: my_email@address.com
  tmp_dir: /tmp/SyncBuddy
```

### GPG

The optional `gpg` block is required when synchronizing sensitive data with an untrusted location. In this case, SyncBuddy encrypts the data using GPG before transmission and decrypts it upon receipt when pulling from an untrusted to a trusted location.

The user must set up GPG in advance, ensuring that a valid key pair and associated identity exist.

```yaml
gpg:
  recipient: my_gpg_identity@email.com
  tmp_dir: /tmp/sync
```

The `recipient` field specifies the GPG identity (public key) to use for encryption. `tmp_dir` defines the parent directory for intermediate encryption data. SyncBuddy creates a private per-run subdirectory and removes it when the run finishes; existing contents of `tmp_dir` are not removed. An interrupted or forcibly terminated process can leave intermediate files behind.

If decryption fails, SyncBuddy removes the failed ciphertext if it was newly transferred during that run. Ciphertext already present at the destination before the run is retained on failure.

## License
This project is licensed under the MIT License – see the [LICENSE](LICENSE) file for details.