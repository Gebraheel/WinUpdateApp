# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Windows Update Catalog Assistant
# Produces a single .exe that runs on Windows 10 / 11 x64 without any
# Python installation on the target machine.

block_cipher = None

a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=[],
    datas=[],
    hiddenimports=[
        # Local package
        'winupdate',
        'winupdate.system_info',
        'winupdate.catalog_client',
        'winupdate.download_manager',
        'winupdate.ui',
        # Windows built-ins that PyInstaller sometimes misses
        'winreg',
        # lxml internals required by BeautifulSoup's lxml parser
        'lxml',
        'lxml.etree',
        'lxml._elementpath',
        'lxml.html',
        # bs4
        'bs4',
        'bs4.builder',
        'bs4.builder._lxml',
        'bs4.builder._html5lib',
        'bs4.builder._htmlparser',
        # requests extras
        'requests',
        'requests.adapters',
        'requests.auth',
        'requests.cookies',
        'requests.structures',
        'charset_normalizer',
        'idna',
        'certifi',
        'urllib3',
        'urllib3.contrib',
        'urllib3.packages',
        # PyQt6 core modules
        'PyQt6',
        'PyQt6.QtCore',
        'PyQt6.QtGui',
        'PyQt6.QtWidgets',
        'PyQt6.sip',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Trim unused large packages to reduce exe size
        'tkinter',
        'matplotlib',
        'numpy',
        'scipy',
        'pandas',
        'PIL',
        'cv2',
        'test',
        'unittest',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='WinUpdateCatalogAssistant',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,           # UPX can cause false-positive AV flags; leave off
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,       # No console window (GUI app)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # Embed basic version info visible in Windows file properties
    version_string=None,
    icon=None,
)
