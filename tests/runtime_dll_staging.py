"""Standalone CMake regression; no Foundation or MuJoCo checkout required.

Run in a native compiler shell, for example:
    python tests/runtime_dll_staging.py --generator Ninja
or use a Visual Studio generator and --config Release (selected internally).
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time


MODULE = Path(__file__).resolve().parents[1] / "cmake" / "StageRuntimeDlls.cmake"


URBAN = True
FIXTURE = r"""
cmake_minimum_required(VERSION 3.21)
project(runtime_dll_staging C)
add_executable(app main.c)
set_target_properties(app PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
foreach(config IN LISTS CMAKE_CONFIGURATION_TYPES)
    string(TOUPPER "${config}" config_upper)
    set_target_properties(app PROPERTIES "RUNTIME_OUTPUT_DIRECTORY_${config_upper}" "${CMAKE_BINARY_DIR}/bin")
endforeach()
include("@MODULE@")
file(GLOB dlls CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/foundation/*.dll")
hako_stage_runtime_dlls(runtime_dlls "${CMAKE_BINARY_DIR}/bin" ${dlls})
add_dependencies(app runtime_dlls)
"""


def run(*args: str) -> str:
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, check=False)
    if result.returncode:
        raise AssertionError(result.stdout)
    return result.stdout


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(generator: str | None) -> None:
    with tempfile.TemporaryDirectory(prefix="hako dll staging ") as temporary:
        root = Path(temporary)
        source = root / "source"
        source.mkdir()
        foundation = source / "foundation"
        foundation.mkdir()
        dll = foundation / "shakoc.dll"
        dll.write_bytes(b"original Foundation DLL")
        other = foundation / "mujoco.dll"
        other.write_bytes(b"unchanged DLL")
        (source / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
        (source / "CMakeLists.txt").write_text(
            FIXTURE.replace("@MODULE@", MODULE.as_posix()), encoding="utf-8"
        )
        build = root / "build"
        args = ["cmake", "-S", str(source), "-B", str(build)]
        if generator:
            args.extend(["-G", generator])
        run(*args)
        cache = (build / "CMakeCache.txt").read_text(encoding="utf-8")
        multi = "CMAKE_CONFIGURATION_TYPES:" in cache
        out = build / ("bin" if URBAN else "Release" if multi else ".")
        out.mkdir(parents=True, exist_ok=True)
        copied = out / dll.name
        # Simulate a stale copy already present when the fix is configured.
        copied.write_bytes(b"stale existing consumer DLL")

        def build_target(target: str = "app") -> str:
            return run("cmake", "--build", str(build), "--config", "Release",
                       "--target", target)

        build_target()
        assert digest(copied) == digest(dll)
        assert digest(out / other.name) == digest(other)
        exe = out / ("app.exe" if os.name == "nt" else "app")
        exe_time = exe.stat().st_mtime_ns
        old_other_time = (out / other.name).stat().st_mtime_ns

        def no_op() -> None:
            before = {p: p.stat().st_mtime_ns for p in build.rglob("*.stamp")}
            before[copied] = copied.stat().st_mtime_ns
            output = build_target()
            assert "Staging runtime DLL" not in output, output
            assert all(p.stat().st_mtime_ns == stamp for p, stamp in before.items())

        time.sleep(1.1)
        dll.write_bytes(b"new Foundation DLL")
        build_target()
        assert digest(copied) == digest(dll)
        assert exe.stat().st_mtime_ns == exe_time, "DLL sync must not relink app"
        assert (out / other.name).stat().st_mtime_ns == old_other_time
        no_op()

        time.sleep(1.1)
        dll.touch()
        build_target()
        assert digest(copied) == digest(dll)
        no_op()
        copied.unlink()
        build_target()
        assert digest(copied) == digest(dll)
        no_op()
        assert exe.stat().st_mtime_ns == exe_time

        if URBAN:
            added = foundation / "assets.dll"
            added.write_bytes(b"new Foundation runtime component")
            build_target()
            assert digest(out / added.name) == digest(added)
            no_op()
        else:
            # Building another executable alone also has the shared DLL dependency.
            copied.unlink()
            build_target("app2")
            assert digest(copied) == digest(dll)
            no_op()

        print("PASS: first sync, DLL-only update, no relink, touch, missing copy and no-op")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--generator")
    check(parser.parse_args().generator)
