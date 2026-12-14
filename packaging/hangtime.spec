# PyInstaller spec for Hangtime.exe. Build from the repository root:
#
#     python -m PyInstaller packaging\hangtime.spec
#
# (add --noconfirm to replace an earlier build). The result is dist\Hangtime\:
# Hangtime.exe, its files in _internal\, LICENSE and THIRD_PARTY_NOTICES.md.
#
# One-folder build: PySide6 and the Qt libraries stay separate files that can be
# replaced, as the LGPL-3.0 requires. All of assets\ is bundled (icon, logo, the
# Archivo font and its license); theme.asset_path finds it through sys._MEIPASS.

import re
import shutil
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

ROOT = Path(SPECPATH).parent
VERSION = re.search(
    r'__version__\s*=\s*"([^"]+)"', (ROOT / "hangtime" / "__init__.py").read_text(encoding="utf-8")
).group(1)
NUMBERS = tuple(int(part) for part in VERSION.split(".")[:3]) + (0,)

# Shown in the file's Properties > Details.
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=NUMBERS, prodvers=NUMBERS),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("FileDescription", "Hangtime"),
                        StringStruct("FileVersion", VERSION),
                        StringStruct("InternalName", "Hangtime"),
                        StringStruct("LegalCopyright", "MIT License"),
                        StringStruct("OriginalFilename", "Hangtime.exe"),
                        StringStruct("ProductName", "Hangtime"),
                        StringStruct("ProductVersion", VERSION),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

a = Analysis(
    [str(ROOT / "packaging" / "launch.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "assets"), "assets")],
    # ssl only comes along through xml.sax.saxutils -> urllib.request; both work without it.
    excludes=["tkinter", "pytest", "PyInstaller", "ssl", "_ssl", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick"],
)

# Qt parts Hangtime doesn't use. The on-screen keyboard plugin pulls in Qt Quick, QML and
# Qt Network; PDF images, network information, TLS and the software OpenGL fallback aren't
# needed either. Leaving them out makes the build smaller and leaves no network library in
# it (section 7: no network access at runtime). libcrypto stays: hashlib's SHA-256 uses it.
UNUSED_BINARIES = re.compile(
    r"^(qtvirtualkeyboardplugin|qpdf|qnetworklistmanager|qcertonlybackend|qopensslbackend|qschannelbackend"
    r"|opengl32sw|Qt6(VirtualKeyboard|Quick|Qml\w*|Pdf|Network|OpenGL)|libssl-\d+(-x64)?)\.dll$",
    re.IGNORECASE,
)
a.binaries = [entry for entry in a.binaries if not UNUSED_BINARIES.match(Path(entry[0]).name)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Hangtime",
    icon=str(ROOT / "assets" / "hangtime-icon.ico"),
    version=version_info,
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Hangtime")

# The licenses go next to Hangtime.exe, where people look for them.
for notice in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
    shutil.copy2(ROOT / notice, Path(DISTPATH) / "Hangtime" / notice)
