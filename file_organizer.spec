# PyInstaller spec — produces a single self-contained executable.
# Build with:  pyinstaller file_organizer.spec
# Output:      dist/file-organizer  (or dist/file-organizer.exe on Windows)

from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

# Packages that ship data files (certs, locale data, etc.) that must travel
# alongside the frozen binary.
datas = []
datas += collect_data_files("geopy")      # timezone / geocoder data
datas += collect_data_files("certifi")    # SSL root certificates (used by geopy/httpx)
datas += collect_data_files("exifread")   # EXIF tag definitions

hiddenimports = [
    # geopy resolves geocoders by string at runtime
    "geopy.geocoders.nominatim",
    "geopy.adapters",
    # Pillow format plugins — only the ones loaded on demand via string lookup
    "PIL.JpegImagePlugin",
    "PIL.PngImagePlugin",
    "PIL.TiffImagePlugin",
    "PIL.GifImagePlugin",
    "PIL.BmpImagePlugin",
    "PIL.WebPImagePlugin",
    "PIL._imaging",
    # imagehash / pybktree are imported conditionally (--perceptual flag)
    "imagehash",
    "pybktree",
    # httpx is only imported for the optional Claude tagger
    "httpx",
    "httpx._transports.default",
]

a = Analysis(
    ["file_organizer/cli.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name="file-organizer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,           # compress the binary (requires UPX installed; ignored if absent)
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,       # keep the terminal — this is a CLI tool
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)