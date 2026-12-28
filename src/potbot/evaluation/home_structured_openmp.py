"""Precisely scoped Windows OpenMP environment observation for one pinned runtime.

Observer-only: no model launch, mutation or broad environment acceptance.
Raw registration pointer/value/flag and process environment are never returned
or written. Unknown state fails closed. The independent observer must retain
the actual initial suspended-launch observation before constructing a witness.
"""

from __future__ import annotations

import ctypes
import hashlib
import re
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.models.owner_bound_transport import _digest, _process

PROFILE_V2 = "potbot.home-structured-native-v3-profile/2"
PROOFS_V2 = "potbot.home-structured-actual-runtime-proof-records/2"
ENV = "potbot.home-structured-openmp-child-environment/1"
WITNESS = "potbot.home-structured-openmp-owned-environment-witness/1"
SOURCE = "independent_owner_bound_runtime"
NAMES = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR")
LIBOMP_SHA256 = "1e4222f195d84e7355109d778e751dfe3c085e42c947f7fe3d7853181329dd40"
BLOCKTIME_SHA256 = hashlib.sha256(b"200").hexdigest()
RULE = "owned-pid-writable-loaded-libomp-flag-v1"


def _hash(value: object) -> bool:
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def validate_record(raw: object, dependency_rows: object) -> dict[str, Any]:
    record = fields(
        raw,
        {"schema", "source", "explicit_allowlist_names", "observed_entries", "runtime_additions"},
        "exact OpenMP environment",
    )
    require(
        record["schema"] == ENV and record["source"] == SOURCE,
        "Wrong runtime environment proof version",
    )
    require(
        record["explicit_allowlist_names"] == list(NAMES)
        and type(record["observed_entries"]) is list
        and len(record["observed_entries"]) == len(NAMES),
        "Wrong initial child environment scope",
    )
    for name, entry in zip(NAMES, record["observed_entries"], strict=True):
        e = fields(entry, {"name", "value_sha256"}, "initial environment entry")
        require(
            e["name"] == name and _hash(e["value_sha256"]), "Wrong initial child environment entry"
        )
    add = fields(
        record["runtime_additions"],
        {"kmp_blocktime_value_sha256", "libomp_sha256", "registration_rule"},
        "exact OpenMP additions",
    )
    require(
        add
        == {
            "kmp_blocktime_value_sha256": BLOCKTIME_SHA256,
            "libomp_sha256": LIBOMP_SHA256,
            "registration_rule": RULE,
        },
        "Unapproved runtime environment addition",
    )
    require(type(dependency_rows) is list, "Missing actual loaded dependencies")
    dlls = [
        x
        for x in dependency_rows
        if type(x) is dict and str(x.get("name", "")).casefold() == "libomp.dll"
    ]
    require(
        len(dlls) == 1
        and dlls[0].get("file_sha256") == LIBOMP_SHA256
        and _hash(dlls[0].get("path_sha256")),
        "Exact loaded OpenMP binary not verified",
    )
    return record


def _key(pid: int) -> str:
    require(type(pid) is int and 0 < pid < 2**32, "Invalid owned process")
    return "__KMP_REGISTERED_LIB_" + str(pid)


def validate_witness(
    record: dict[str, Any], descriptor: dict[str, Any], raw: object
) -> dict[str, Any]:
    w = fields(
        raw,
        {
            "schema",
            "source",
            "pid",
            "creation_ticks",
            "stable_environment_sha256",
            "initial_suspended_exact",
            "initial_keys",
            "initial_value_hashes",
            "effective_exact",
            "effective_keys",
            "registration_key",
            "registration_value_sha256",
            "registration_shape_valid",
            "registration_exact_loaded_module_sha256",
            "registration_pointer_inside_exact_writable_image",
            "registration_four_byte_flag_equal",
            "blocktime_value_sha256",
        },
        "exact observed OpenMP runtime witness",
    )
    pid = descriptor["pid"]
    key = _key(pid)
    require(
        w["schema"] == WITNESS
        and w["source"] == SOURCE
        and type(w["pid"]) is int
        and w["pid"] == pid
        and type(w["creation_ticks"]) is int
        and w["creation_ticks"] > 0
        and w["creation_ticks"] == descriptor["creation_ticks"]
        and w["stable_environment_sha256"] == content_hash(record)
        and w["initial_keys"] == list(NAMES)
        and w["initial_value_hashes"]
        == {x["name"]: x["value_sha256"] for x in record["observed_entries"]}
        and w["effective_keys"] == sorted((*NAMES, "KMP_BLOCKTIME", key))
        and w["registration_key"] == key
        and _hash(w["registration_value_sha256"])
        and w["registration_exact_loaded_module_sha256"] == LIBOMP_SHA256
        and w["blocktime_value_sha256"] == BLOCKTIME_SHA256
        and all(
            w[k] is True
            for k in (
                "initial_suspended_exact",
                "effective_exact",
                "registration_shape_valid",
                "registration_pointer_inside_exact_writable_image",
                "registration_four_byte_flag_equal",
            )
        ),
        "Unverified or changed OpenMP runtime environment witness",
    )
    return w


def validate_effective_environment(
    environment: dict[str, str], expected: dict[str, str], pid: int
) -> str:
    """Return the registration value only for immediate private in-memory validation."""
    require(
        type(environment) is dict and set(expected) == set(NAMES),
        "Invalid expected child environment",
    )
    keys = [k.upper() for k in environment]
    key = _key(pid)
    require(
        len(keys) == len(set(keys)) and set(keys) == set((*NAMES, "KMP_BLOCKTIME", key)),
        "Unexpected or missing runtime environment key",
    )
    normalized = {k.upper(): v for k, v in environment.items()}
    require(
        all(type(v) is str for v in normalized.values())
        and all(_sha(normalized[k]) == expected[k] for k in NAMES)
        and normalized["KMP_BLOCKTIME"] == "200",
        "Runtime environment value changed",
    )
    return normalized[key]


def parse_registration(value: str) -> tuple[int, int]:
    # Exact source-backed LLVM registration format; raw values never leave caller memory.
    m = re.fullmatch(
        r"(?:0x)?([0-9a-fA-F]{1,16})-([cC][aA][fF][eE][0-9a-fA-F]{4})-libomp\.dll", value
    )
    require(m is not None, "OpenMP registration shape differs")
    assert m is not None  # narrowed type only; require above is active under -O
    pointer, flag = int(m[1], 16), int(m[2], 16)
    require(pointer > 0 and pointer % 4 == 0, "OpenMP registration alignment differs")
    return pointer, flag


def _live_registration(pid: int, creation_ticks: int, dll: Path, value: str) -> None:
    pointer, flag = parse_registration(value)
    require(
        sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8,
        "Exact Windows x64 OpenMP observer required",
    )
    require(_digest(dll) == LIBOMP_SHA256, "OpenMP binary differs")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    api = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    h = kernel.OpenProcess(0x0400 | 0x0010, False, pid)
    require(bool(h), "OpenMP owned memory unavailable")

    class Module(ctypes.Structure):
        _fields_ = [("base", ctypes.c_void_p), ("size", wintypes.DWORD), ("entry", ctypes.c_void_p)]

    class Memory(ctypes.Structure):
        _fields_ = [
            ("base", ctypes.c_void_p),
            ("allocation", ctypes.c_void_p),
            ("allocation_protect", wintypes.DWORD),
            ("partition", wintypes.WORD),
            ("region_size", ctypes.c_size_t),
            ("state", wintypes.DWORD),
            ("protect", wintypes.DWORD),
            ("kind", wintypes.DWORD),
        ]

    def same_birth() -> bool:
        times = [wintypes.FILETIME() for _ in range(4)]
        return (
            bool(kernel.GetProcessTimes(h, *(ctypes.byref(x) for x in times)))
            and ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) == creation_ticks
        )

    try:
        require(same_birth(), "OpenMP owner incarnation differs")
        api.EnumProcessModulesEx.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.HMODULE),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.DWORD,
        ]
        api.EnumProcessModulesEx.restype = wintypes.BOOL
        modules = (wintypes.HMODULE * 1024)()
        needed = wintypes.DWORD()
        require(
            bool(
                api.EnumProcessModulesEx(
                    h, modules, ctypes.sizeof(modules), ctypes.byref(needed), 3
                )
            )
            and 0 < needed.value <= ctypes.sizeof(modules)
            and needed.value % ctypes.sizeof(wintypes.HMODULE) == 0,
            "Incomplete actual module inventory",
        )
        api.GetModuleFileNameExW.argtypes = [
            wintypes.HANDLE,
            wintypes.HMODULE,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        api.GetModuleFileNameExW.restype = wintypes.DWORD
        api.GetModuleInformation.argtypes = [
            wintypes.HANDLE,
            wintypes.HMODULE,
            ctypes.POINTER(Module),
            wintypes.DWORD,
        ]
        api.GetModuleInformation.restype = wintypes.BOOL
        matches = []
        for mod in modules[: needed.value // ctypes.sizeof(wintypes.HMODULE)]:
            path = ctypes.create_unicode_buffer(32768)
            n = api.GetModuleFileNameExW(h, mod, path, len(path))
            require(0 < n < len(path) - 1, "Actual module path unavailable")
            if Path(path.value).name.casefold() == "libomp.dll":
                require(
                    Path(path.value).resolve(strict=True) == dll, "Different loaded OpenMP path"
                )
                info = Module()
                require(
                    bool(api.GetModuleInformation(h, mod, ctypes.byref(info), ctypes.sizeof(info))),
                    "Actual loaded OpenMP image unavailable",
                )
                matches.append(info)
        require(len(matches) == 1, "Expected exactly one loaded OpenMP image")
        info = matches[0]
        require(
            bool(info.base) and info.base <= pointer and pointer + 4 <= info.base + info.size,
            "Registration not inside exact loaded OpenMP image",
        )
        kernel.VirtualQueryEx.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.POINTER(Memory),
            ctypes.c_size_t,
        ]
        kernel.VirtualQueryEx.restype = ctypes.c_size_t
        region = Memory()
        require(
            kernel.VirtualQueryEx(
                h, ctypes.c_void_p(pointer), ctypes.byref(region), ctypes.sizeof(region)
            )
            == ctypes.sizeof(region)
            and region.allocation == info.base
            and bool(region.base)
            and region.base <= pointer
            and pointer + 4 <= region.base + region.region_size
            and region.state == 0x1000
            and region.kind == 0x1000000
            and region.protect in (4, 8),
            "Registration outside exact writable mapped OpenMP image",
        )
        kernel.ReadProcessMemory.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        kernel.ReadProcessMemory.restype = wintypes.BOOL
        data, count = ctypes.c_uint32(), ctypes.c_size_t()
        require(
            bool(
                kernel.ReadProcessMemory(
                    h, ctypes.c_void_p(pointer), ctypes.byref(data), 4, ctypes.byref(count)
                )
            )
            and count.value == 4
            and data.value == flag
            and same_birth(),
            "OpenMP registration flag differs",
        )
    finally:
        kernel.CloseHandle(h)


def recheck_live(
    record: dict[str, Any],
    descriptor: dict[str, Any],
    witness: dict[str, Any],
    dependencies: list[dict[str, Any]],
    binary: Path,
) -> str:
    """Revalidate same owned process immediately before/after any native request."""
    validate_record(record, dependencies)
    validate_witness(record, descriptor, witness)
    dll = (binary.parent / "libomp.dll").resolve(strict=True)
    module = next(x for x in dependencies if x["name"].casefold() == "libomp.dll")
    require(
        _sha(str(dll)) == module["path_sha256"],
        "Loaded OpenMP module path proof differs",
    )
    # Optional runtime dependency already pinned in the project lock; unavailable fails closed.
    try:
        import psutil
    except ImportError:
        require(False, "Owned runtime environment reader unavailable")
        raise
    with _process(descriptor["pid"]) as (birth, image, alive):
        require(
            birth == descriptor["creation_ticks"] and image == binary and alive(),
            "OpenMP owner changed before environment observation",
        )
        try:
            env = psutil.Process(descriptor["pid"]).environ()
        except psutil.Error:
            require(False, "Owned runtime environment unavailable")
            raise
        value = validate_effective_environment(
            env, witness["initial_value_hashes"], descriptor["pid"]
        )
        del env
        require(
            _sha(value) == witness["registration_value_sha256"], "OpenMP registration token changed"
        )
        _live_registration(descriptor["pid"], birth, dll, value)
        del value
        require(alive(), "OpenMP owner exited during environment observation")
    return content_hash(witness)
