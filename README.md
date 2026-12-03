# MOKE Control V5

Public academic source release of the Amity Center for Spintronic Materials
MOKE control application.

The project provides a Tkinter measurement interface, a guarded Tektronix
PWS4305 current-sweep backend, Raspberry Pi Pico firmware for relay/motor/
AS5600 control, optional Anfatec USB LockIn 250 integration, angular-stage
calibration, CSV/HDF5 storage, simulation, and automated tests.

## Safety

This software controls laboratory electrical and mechanical hardware. The
included values are development settings, not a safety certification for a
different instrument, sample, relay, fixture, or stage. Connecting the UI is
designed to be passive, but a started hardware operation may enable an output
or move the stage. Verify wiring, grounding, limits, clearance, interlocks,
emergency stop, and instrument state with a qualified operator before use.

## Quick start in Simulation mode

Python 3.12 is the supported development version.

```bash
python3.12 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
python run_moke_control_v5.py
```

Select Simulation before starting a run. Hardware resources and device serial
numbers are intentionally not included in this public release.

## Tests

```bash
python -m pip install pytest
python -m pytest -q
```

## Hardware integration

- Pico protocol and firmware: `docs/pico_serial_protocol.md` and
  `firmware/pico/`
- Host drivers: `drivers/`
- Safety limits: `config/hardware_limits_v3.json`
- Windows packaging: `packaging/windows/`

The Anfatec adapter retains the vendor attribution in its source header. Set
the local instrument serial and install the vendor driver on the measurement
PC; do not commit a physical device serial to a public repository.

## Public-release exclusions

This export intentionally omits measurement records, real angular calibration
data, notebook outputs, local UI state, physical device identifiers, personal
names, local paths, offline runtimes, installers, build output, and temporary
files. See `PRIVACY_AUDIT.md`.

## License status

No project-wide open-source license has been selected in this export. Public
visibility alone does not grant reuse rights. The institution should add its
approved license before inviting external redistribution or contributions.
Third-party and vendor notices remain applicable to their respective files.
