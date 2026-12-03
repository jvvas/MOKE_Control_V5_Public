from pathlib import Path


project_root = Path(SPECPATH).resolve().parents[1]
icon_path = project_root / "assets" / "branding" / "moke_app.ico"

datas = [
    (str(project_root / "config" / "hardware_limits_v3.json"), "config"),
    (str(project_root / "input" / "logo.png"), "input"),
    (
        str(project_root / "input" / "ChatGPT Image 24 Nov 2026, 16_39_37.png"),
        "input",
    ),
    (str(project_root / "input" / "sample_hall_probe_calibration.csv"), "input"),
    (str(project_root / "input" / "phi_calibration_template.csv"), "input"),
    (str(project_root / "input" / "processing_script_template.py"), "input"),
    (str(project_root / "assets" / "branding"), "assets/branding"),
]

a = Analysis(
    [str(project_root / "run_moke_control_v5.py")],
    pathex=[str(project_root), str(project_root / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "drivers.pico_serial",
        "drivers.tektronix_pws4305",
        "drivers.angular_stage",
        "drivers.phi_calibration",
        "drivers.phi_calibration_builder",
        "drivers.anafatec_usblockin250",
        "drivers.LockIn_IOCTL",
        "drivers.win32file_ctypes",
        "serial.tools.list_ports",
        "pyvisa_py",
        "pyvisa_py.highlevel",
        "h5py",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MOKE_Control_V5",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_path),
    contents_directory="_internal",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MOKE_Control_V5",
)
