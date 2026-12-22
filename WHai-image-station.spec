# -*- mode: python ; coding: utf-8 -*-

import os

src_dir = os.path.dirname(os.path.abspath(SPEC))
src_path = os.path.join(src_dir, 'src')
console_build = os.environ.get('WHAI_CONSOLE_BUILD') == '1'
application_name = 'WHai-image-station-debug' if console_build else 'WHai-image-station'

gui_a = Analysis(
    [os.path.join(src_path, 'main.py')],
    pathex=[src_dir],
    binaries=[],
    datas=[(os.path.join(src_path, 'ui'), 'src/ui')],
    hiddenimports=['PySide6.QtSvg'],
    hookspath=[os.path.join(src_dir, 'tools', 'pyinstaller_hooks')],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['setuptools', 'pkg_resources', 'pygame', 'yt_dlp'],
    noarchive=False,
    optimize=0,
)

cli_a = Analysis(
    [os.path.join(src_path, 'cli_main.py')],
    pathex=[src_dir],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6', 'shiboken6', 'setuptools', 'pkg_resources', 'pygame', 'yt_dlp'],
    noarchive=False,
    optimize=0,
)

if os.name == 'nt':
    # Qt uses the Windows ICU ABI; a different ICU on PATH breaks QtCore loading.
    for analysis in (gui_a, cli_a):
        analysis.binaries = [
            entry
            for entry in analysis.binaries
            if not os.path.basename(entry[0]).lower().startswith(('icuuc', 'icuin', 'icudt'))
        ]

gui_pyz = PYZ(gui_a.pure)
cli_pyz = PYZ(cli_a.pure)

gui_exe = EXE(
    gui_pyz,
    gui_a.scripts,
    [],
    exclude_binaries=True,
    name=application_name,
    icon=os.path.join(src_path, 'ui', 'assets', 'app.ico'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=console_build,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

cli_exe = EXE(
    cli_pyz,
    cli_a.scripts,
    [],
    exclude_binaries=True,
    name='whai',
    icon=os.path.join(src_path, 'ui', 'assets', 'app.ico'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

collect = COLLECT(
    gui_exe,
    gui_a.binaries,
    gui_a.datas,
    cli_exe,
    cli_a.binaries,
    cli_a.datas,
    strip=False,
    upx=False,
    name=application_name,
)
