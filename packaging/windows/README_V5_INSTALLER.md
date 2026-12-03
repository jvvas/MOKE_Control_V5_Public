# MOKE Control V5 Windows installer

The installed application is a self-contained 64-bit Windows program. The
measurement computer does not need a separately installed Python runtime.

## Build platform

Build the installer on 64-bit Windows 10 or 11 with Python 3.12 and Inno Setup 6.
PyInstaller cannot create a Windows executable from macOS. The Anafatec and
VISA vendor drivers are external system drivers and are not embedded in the
application installer.

The generated installer supports 64-bit Windows 10 from build 10240 onward and
64-bit Windows 11. Instrument vendor drivers must independently support the
target Windows version.

The build script prefers an installed Python 3.12 through the Windows `py`
launcher or PATH. If neither is available, it uses `runtime\python.exe` as
created by `SETUP_PORTABLE_RUNTIME_V5.bat`. Python does not need to be added to
PATH when either the `py` launcher or private runtime is available.

## Build

From the project folder, double-click:

```text
packaging\windows\BUILD_V5_INSTALLER.bat
```

or run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\packaging\windows\build_installer_v5.ps1
```

The finished files are:

```text
dist\installer\Amity_MOKE_Control_V5_Setup.exe
dist\installer\Amity_MOKE_Control_V5_Setup.exe.sha256
```

## Offline build option

For a Windows build computer without internet access, place all wheels needed
by `requirements-build-v5.txt`, including PyInstaller and its dependencies,
under `packaging\windows\build-wheelhouse`. Place a portable Inno Setup 6
compiler under `packaging\windows\inno` so that `ISCC.exe` is present. The
build script then uses those local files and does not contact the internet.

## Installation and hardware notes

- The installer requests administrator access and installs under Program
  Files. The approved hardware-limits file is installed read-only.
- The program starts in Simulation mode and does not enable the PWS4305 merely
  by launching or connecting.
- Install the compatible VISA runtime, Anafatec USB driver, and Pico firmware
  separately before using Hardware mode.
- The generated installer is unsigned. Windows SmartScreen may warn until the
  executable and installer are signed with the institution's certificate.
