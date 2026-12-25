# -*- mode: python ; coding: utf-8 -*-

import os
import sys

src_dir = os.path.dirname(os.path.abspath(SPEC))
src_path = os.path.join(src_dir, 'src')
is_macos = sys.platform == 'darwin'
is_windows = os.name == 'nt'
console_build = os.environ.get('WHAI_CONSOLE_BUILD') == '1'
application_name = 'WHai-image-station-debug' if console_build else 'WHai-image-station'

if is_windows:
    app_icon = os.path.join(src_path, 'ui', 'assets', 'app.ico')
elif is_macos:
    icns_path = os.path.join(src_path, 'ui', 'assets', 'app.icns')
    app_icon = icns_path if os.path.isfile(icns_path) else os.path.join(src_path, 'ui', 'assets', 'logo.png')
else:
    app_icon = os.path.join(src_path, 'ui', 'assets', 'logo.png')

_COMMON_EXCLUDES = [
    'setuptools',
    'pkg_resources',
    'pygame',
    'yt_dlp',
    'tkinter',
    '_tkinter',
    'unittest',
    'pydoc',
    'doctest',
    'pytest',
    'pip',
]

_UNUSED_QT_EXCLUDES = [
    'PySide6.QtWebEngineCore',
    'PySide6.QtWebEngineWidgets',
    'PySide6.QtWebEngineQuick',
    'PySide6.Qt3DCore',
    'PySide6.Qt3DRender',
    'PySide6.Qt3DInput',
    'PySide6.Qt3DLogic',
    'PySide6.Qt3DExtras',
    'PySide6.Qt3DAnimation',
    'PySide6.QtMultimedia',
    'PySide6.QtMultimediaWidgets',
    'PySide6.QtCharts',
    'PySide6.QtPdf',
    'PySide6.QtPdfWidgets',
    'PySide6.QtSql',
    'PySide6.QtTest',
    'PySide6.QtDesigner',
    'PySide6.QtHelp',
    'PySide6.QtBluetooth',
    'PySide6.QtNfc',
    'PySide6.QtPositioning',
    'PySide6.QtLocation',
    'PySide6.QtSensors',
    'PySide6.QtSerialPort',
    'PySide6.QtWebSockets',
    'PySide6.QtOpenGLWidgets',
    'PySide6.QtPrintSupport',
    'PySide6.QtXml',
    'PySide6.QtQuick3D',
    'PySide6.QtQuickWidgets',
]

gui_a = Analysis(
    [os.path.join(src_path, 'main.py')],
    pathex=[src_dir],
    binaries=[],
    datas=[(os.path.join(src_path, 'ui'), 'src/ui')],
    hiddenimports=['PySide6.QtSvg'],
    hookspath=[os.path.join(src_dir, 'tools', 'pyinstaller_hooks')],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_COMMON_EXCLUDES + _UNUSED_QT_EXCLUDES,
    noarchive=False,
    optimize=1,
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
    excludes=['PySide6', 'shiboken6'] + _COMMON_EXCLUDES,
    noarchive=False,
    optimize=1,
)

def _keep_qt_data(entry):
    dest = entry[0].replace('\\', '/').lower()
    if '/translations/' in dest and dest.endswith('.qm'):
        name = os.path.basename(dest)
        return name.startswith(('qt_zh_cn', 'qtbase_zh_cn', 'qt_en', 'qtbase_en'))
    return True

gui_a.datas = [entry for entry in gui_a.datas if _keep_qt_data(entry)]

if is_windows:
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
    icon=app_icon,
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
    icon=app_icon if is_windows else None,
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

if is_macos:
    app = BUNDLE(
        collect,
        name=f'{application_name}.app',
        icon=app_icon,
        bundle_identifier='com.whai.image-station',
        info_plist={
            'CFBundleName': 'WHai Image Station',
            'CFBundleDisplayName': 'WHai Image Station',
            'CFBundleShortVersionString': '2.1.0',
            'CFBundleVersion': '2.1.0',
            'NSHighResolutionCapable': True,
            'LSMinimumSystemVersion': '12.0',
        },
    )
