# -*- mode: python ; coding: utf-8 -*-
import os

# Resolves paths relative to this spec file regardless of terminal execution directory
spec_dir = os.path.abspath(SPECPATH)
project_root = os.path.abspath(os.path.join(spec_dir, ".."))

a = Analysis(
    [os.path.join(project_root, 'src', 'LoudStream.py')],
    pathex=[os.path.join(project_root, 'src')],
    binaries=[],
    datas=[
        # Listed one by one: the folder may also hold a developer's own presets and SMTP settings
        (os.path.join(project_root, 'src', 'customization', 'metering_standards', 'standards.json'),
         os.path.join('customization', 'metering_standards')),
        (os.path.join(project_root, 'src', 'customization', 'presets', 'Default.csv'),
         os.path.join('customization', 'presets')),
        (os.path.join(spec_dir, 'icons'), 'icons'),
    ],
    hiddenimports=[
        'smtplib',
        'ssl',
        'email.mime.text',
        'email.header',
        'ctypes.wintypes',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# The watchdog shares the libraries of the main program, but loads neither Qt nor FFmpeg
w = Analysis(
    [os.path.join(project_root, 'src', 'LoudStreamWatchdog.py')],
    pathex=[os.path.join(project_root, 'src')],
)

# Without a window: loads FFmpeg, but not Qt
h = Analysis(
    [os.path.join(project_root, 'src', 'LoudStreamHeadless.py')],
    pathex=[os.path.join(project_root, 'src')],
    hiddenimports=['ctypes.wintypes'],
    excludes=['PyQt6', 'pyqtgraph'],
)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LoudStream',
    icon=os.path.join(spec_dir, 'icons', 'LoudStream.ico'),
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
)
watchdog_exe = EXE(
    PYZ(w.pure),
    w.scripts,
    [],
    exclude_binaries=True,
    name='LoudStreamWatchdog',
    icon=os.path.join(spec_dir, 'icons', 'LoudStream.ico'),
    upx=False,
    console=False,
)
headless_exe = EXE(
    PYZ(h.pure),
    h.scripts,
    [],
    exclude_binaries=True,
    name='LoudStreamHeadless',
    icon=os.path.join(spec_dir, 'icons', 'LoudStream.ico'),
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    headless_exe,
    watchdog_exe,
    a.binaries,
    a.datas,
    w.binaries,
    w.datas,
    h.binaries,
    h.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='LoudStream',
)
