import re
import shutil
import sys
from importlib.metadata import distribution
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files


project = Path(SPECPATH)
name = "DJMAX-Score-Tool"
icon = str(project / "djmax-score-tool.ico")
datas = collect_data_files("rapidocr_onnxruntime", includes=["config.yaml", "models/*.onnx"])
datas.append((icon, "."))
datas += [(str(path), "licenses") for path in (project / "third_party").iterdir() if path.is_file()]
python_dir = Path(sys.base_prefix)
datas += [
    (str(python_dir / "LICENSE.txt"), "licenses/Python"),
    (str(python_dir / "tcl" / "tk8.6" / "license.terms"), "licenses/Tk"),
]
for package in ("numpy", "onnxruntime", "opencv-python", "Pillow", "pyclipper", "PyYAML",
                "setuptools", "shapely", "six", "tkinterdnd2"):
    installed = distribution(package)
    for path in installed.files:
        if re.search(r"license|notice|copying", path.name, re.IGNORECASE):
            folder = (Path("licenses") / package / path.parent).as_posix()
            datas.append((str(installed.locate_file(path)), folder))

a = Analysis(
    [str(project / "app.py")],
    datas=datas,
    excludes=["PIL.AvifImagePlugin", "PIL._avif"],
)


def keep_binary(entry):
    destination = Path(entry[0])
    # This application uses static images and ONNX Runtime's Python CPU extension.
    return (not destination.name.startswith("opencv_videoio_ffmpeg")
            and destination.as_posix() != "onnxruntime/capi/onnxruntime.dll")


pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, icon=icon, console=False, upx=False)
bundle = COLLECT(exe, list(filter(keep_binary, a.binaries)), list(filter(keep_binary, a.datas)),
                 name=name, upx=False)
for filename in ("README.md", "LICENSE"):
    shutil.copy2(project / filename, Path(bundle.name) / filename)
