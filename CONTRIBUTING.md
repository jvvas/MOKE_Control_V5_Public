# Contributing

Do not commit measurement data, personal information, local paths, physical
instrument serials, generated calibration files, runtimes, or binaries.

Changes affecting hardware must preserve passive connection, explicit output
enable, zero-current relay switching, protected limits, raw-data retention,
and worker-thread separation from Tk. Add regression tests and document which
claims are software-tested versus physically verified.
