"""Check actual executable architecture and encode/decode on an ARM64 host."""
import ctypes
import os
from pathlib import Path
import struct
import subprocess
import sys
import sysconfig

from tool_install import packages, detected_bounded
from app_paths import DATA_ROOT

def machine(path):
    with open(path, "rb") as f:
        assert f.read(2) == b"MZ"
        f.seek(0x3c)
        offset = struct.unpack("<I", f.read(4))[0]
        f.seek(offset)
        assert f.read(4) == b"PE\0\0"
        return struct.unpack("<H", f.read(2))[0]

# Check both guest process machine and physical host machine.
process = ctypes.c_ushort()
native = ctypes.c_ushort()
kernel = ctypes.windll.kernel32
kernel.GetCurrentProcess.restype = ctypes.c_void_p
kernel.IsWow64Process2.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
assert kernel.IsWow64Process2(kernel.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native))
def assert_hybrid_architecture(native_machine, process_machine, executable_machine, python_platform):
    # IsWow64Process2 documents IMAGE_FILE_MACHINE_UNKNOWN (0) for a
    # non-WOW64-classified process. On the ARM64 runner the x64 process
    # may report this value. The host and PE architecture are independent
    # and remain mandatory; this does not allow a native ARM Python or
    # an x64 host through the test.
    assert native_machine == 0xaa64, hex(native_machine)
    assert process_machine in (0x0, 0x8664), hex(process_machine)
    assert executable_machine == 0x8664, hex(executable_machine)
    assert python_platform == "win-amd64", python_platform


assert_hybrid_architecture(native.value, process.value, machine(sys.executable),
                           sysconfig.get_platform())
print(f"Windows ARM64 host with x64 Python emulation confirmed "
      f"(IsWow64Process2 process={process.value:#06x}, host={native.value:#06x}).", flush=True)

paths = {}
for p in packages():
    detected = detected_bounded(p)
    assert len(detected) == len(p["executables"]), (p["id"], detected)
    for name in p["executables"]:
        path = DATA_ROOT / "Tools" / p["id"] / (name + ".exe")
        expected = 0xaa64 if p["machine"] == "arm64" else 0x8664
        # Some portable ExifTool launchers can be x86 even in 64-bit packages.
        actual = machine(path)
        assert actual == expected or (name == "exiftool" and actual == 0x14c), (name, hex(actual))
        assert detected[name].resolve() == path.resolve(), (name, detected[name])
        paths[name] = path
        print(name, hex(actual), flush=True)

output = Path(os.environ["MB_WORK"]) / "arm-test-results"
output.mkdir(exist_ok=True)
ff = paths["ffmpeg"]
probe = paths["ffprobe"]

def run(*args):
    return subprocess.run([str(x) for x in args], check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace", timeout=180).stdout

for name in ("encoders", "decoders", "filters", "hwaccels"):
    listing = run(ff, "-hide_banner", "-" + name)
    (output / (name + ".txt")).write_text(listing, encoding="utf-8")

encoders = (output / "encoders.txt").read_text()
filters = (output / "filters.txt").read_text()
for name in ("libx264", "libx265", "libsvtav1", "eac3", "ac3", "aac", "flac", "libmp3lame", "libopus"):
    assert any(line.split()[1:2] == [name] for line in encoders.splitlines()), name
for name in ("scale", "zscale", "tonemap", "loudnorm", "dynaudnorm"):
    assert any(line.split()[1:2] == [name] for line in filters.splitlines()), name
for encoder, codec in (("libx264", "h264"), ("libx265", "hevc"), ("libsvtav1", "av1")):
    target = output / (encoder + ".mkv")
    run(ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=128x128:rate=25", "-frames:v", "8",
        "-pix_fmt", "yuv420p", "-c:v", encoder, "-f", "matroska", target)
    actual = run(probe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=codec_name", "-of", "default=noprint_wrappers=1:nokey=1", target)
    assert actual.strip() == codec, actual
    run(ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", target, "-f", "null", "-")
    if codec == "h264":
        remux = output / "mkvtoolnix-test.mkv"
        elementary = output / "mkvtoolnix-track.h264"
        run(paths["mkvmerge"], "-o", remux, target)
        run(paths["mkvpropedit"], remux, "--edit", "info", "--set", "title=Media-Buddy ARM test")
        run(paths["mkvextract"], remux, "tracks", "0:" + str(elementary))
        assert elementary.stat().st_size > 0
        metadata = run(probe, "-v", "error", "-show_entries", "format_tags=title",
                       "-of", "default=noprint_wrappers=1:nokey=1", remux)
        assert metadata.strip() == "Media-Buddy ARM test", metadata
        remux.unlink()
        elementary.unlink()
        print("MKVToolNix remux, tag and extract passed.", flush=True)
    target.unlink()
    print(encoder + " native encode/decode OK", flush=True)
print("Hardware acceleration advertised:", (output / "hwaccels.txt").read_text())
print("Media Foundation encoders:", [line for line in encoders.splitlines() if "_mf " in line])

import numpy as np
import pyjpegxl as jxl
jxl_path = output / "test.jxl"
pixels = np.arange(64 * 64 * 3, dtype=np.uint16).reshape(64, 64, 3)
jxl.write_from_numpy(str(jxl_path), pixels, quality=0, lossless=True, icc=None)
_, decoded = jxl.read_to_numpy(str(jxl_path))
assert decoded.dtype == np.uint16 and np.array_equal(decoded, pixels)
jxl_path.unlink()
print("Lossless 16-bit JPEG XL round-trip passed.")
