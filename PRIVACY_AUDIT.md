# Privacy audit

This public export was generated from an allowlist and scanned before release.

Excluded categories:

- individual developer names and usernames;
- local absolute paths and saved UI state;
- physical instrument serial numbers and device-specific VISA resources;
- measurement CSV/HDF5 files and generated calibration data;
- notebooks containing retained hardware output;
- raw input photographs;
- Python environments, offline installers, wheels, compiled applications,
  distribution archives, caches, and temporary build files.

Retained categories:

- application source and automated tests;
- Pico firmware and protocol documentation;
- institutional branding assets;
- generic templates and example calibration format;
- vendor adapter source carrying its original company attribution;
- Windows source-build definitions, but no executable or runtime.

Before pushing future changes, repeat searches for names, email addresses,
user-directory paths, device serials, measurement output, and large binaries.
