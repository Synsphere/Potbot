"""Metadata-only, bounded sidecar inspection inside an operator-selected project.

Weight payloads, package code, direct URL records and entry-point targets are
never read as executable inputs, imported, resolved, hashed or returned.
"""

from __future__ import annotations

import configparser
import copy
import json
import os
import re
import stat
import time
from email.parser import Parser
from pathlib import Path
from typing import Any

from potbot.domain.inventory_details import SCHEMA, integer, project_metadata, token


def _link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


INDEX_FORMATS = {
    "model.safetensors.index.json": "safetensors",
    "pytorch_model.bin.index.json": "pytorch_bin",
}


class _EntryPoints(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        return optionstr


class MetadataInspection:
    def __init__(self, project: Path, deadline: float) -> None:
        self.project, self.deadline = project, deadline
        self.remaining_bytes = 1_048_576
        self.remaining_stats = 2048
        self.limited = False
        self._models: dict[tuple[Path, str], tuple[dict[str, Any], set[str]]] = {}

    def _stat(self, path: Path) -> os.stat_result:
        if self.remaining_stats <= 0 or time.monotonic() >= self.deadline:
            self.limited = True
            raise TimeoutError
        self.remaining_stats -= 1
        relative = path.relative_to(self.project)
        parent = self.project
        info = parent.lstat()
        if _link(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError("Unavailable metadata project")
        for part in relative.parts[:-1]:
            parent /= part
            info = parent.lstat()
            if _link(info) or not stat.S_ISDIR(info.st_mode):
                raise OSError("Unavailable metadata parent")
        return path.lstat()

    def _read(self, path: Path, maximum: int, *, prefix: bool = False) -> tuple[str, bytes]:
        try:
            info = self._stat(path)
            if _link(info) or not stat.S_ISREG(info.st_mode):
                return "unavailable", b""
            if self.remaining_bytes < min(info.st_size, maximum + 1):
                self.limited = True
                return "limited", b""
            if info.st_size > maximum and not prefix:
                return "limited", b""
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_BINARY", 0)
            )
            descriptor = os.open(path, flags)
            try:
                opened = os.fstat(descriptor)
                if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
                    info.st_dev,
                    info.st_ino,
                ):
                    return "unavailable", b""
                allowance = min(maximum + 1, self.remaining_bytes)
                raw = os.read(descriptor, allowance)
                self.limited |= len(raw) < min(opened.st_size, maximum + 1)
                self.remaining_bytes -= len(raw)
                after = os.fstat(descriptor)
                if (opened.st_mtime_ns, opened.st_ctime_ns, opened.st_size) != (
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                    after.st_size,
                ):
                    return "unavailable", b""
                final = self._stat(path)
                if (final.st_dev, final.st_ino) != (opened.st_dev, opened.st_ino) or _link(final):
                    return "unavailable", b""
            finally:
                os.close(descriptor)
            return (
                "limited" if len(raw) > maximum or opened.st_size > len(raw) else "observed"
            ), raw[:maximum]
        except FileNotFoundError:
            return "missing", b""
        except TimeoutError:
            return "limited", b""
        except (OSError, ValueError):
            return "unavailable", b""

    def _json(self, path: Path, maximum: int) -> tuple[str, dict[str, Any]]:
        state, raw = self._read(path, maximum)
        if state != "observed":
            return state, {}

        def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        try:
            value = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=unique,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
            )
            if not isinstance(value, dict):
                raise ValueError
            return state, value
        except (ValueError, UnicodeError, RecursionError):
            return "invalid", {}

    def model(self, path: Path) -> dict[str, Any]:
        format_name = (
            INDEX_FORMATS.get(path.name)
            or {
                ".gguf": "gguf",
                ".safetensors": "safetensors",
                ".onnx": "onnx",
                ".bin": "pytorch_bin",
            }[path.suffix.lower()]
        )
        key = (path.parent, format_name)
        if key not in self._models:
            self._models[key] = self._model_directory(path.parent, format_name)
        cached, listed = self._models[key]
        result = copy.deepcopy(cached)
        if listed and path.name not in listed and path.name not in INDEX_FORMATS:
            result["fileSet"].update(
                status="not_listed",
                expectedFiles=None,
                presentFiles=None,
                missingFiles=[],
                missingFilesTruncated=False,
            )
        return project_metadata(result, "models")

    def _model_directory(
        self, directory: Path, format_name: str
    ) -> tuple[dict[str, Any], set[str]]:
        config_state, config = self._json(directory / "config.json", 65536)
        result: dict[str, Any] = {
            "schema": SCHEMA,
            "kind": "models",
            "format": format_name,
            "configStatus": config_state,
            "modelType": None,
            "architectures": [],
            "dtype": None,
            "contextTokens": None,
            "quantizationMethod": None,
            "quantizationBits": None,
        }
        try:
            for source, target in (
                ("model_type", "modelType"),
                ("torch_dtype", "dtype"),
                ("dtype", "dtype"),
            ):
                if source in config:
                    result[target] = token(config[source])
            if "architectures" in config:
                architectures = config["architectures"]
                if not isinstance(architectures, list) or len(architectures) > 8:
                    raise ValueError
                result["architectures"] = sorted({token(value) for value in architectures})
            if "max_position_embeddings" in config:
                result["contextTokens"] = integer(config["max_position_embeddings"])
            quant = config.get("quantization_config", {})
            if not isinstance(quant, dict):
                raise ValueError
            if "quant_method" in quant:
                result["quantizationMethod"] = token(quant["quant_method"])
            if "bits" in quant:
                result["quantizationBits"] = integer(quant["bits"], 64)
        except ValueError:
            result.update(
                configStatus="invalid",
                modelType=None,
                architectures=[],
                dtype=None,
                contextTokens=None,
                quantizationMethod=None,
                quantizationBits=None,
            )
        index_name = {
            "safetensors": "model.safetensors.index.json",
            "pytorch_bin": "pytorch_model.bin.index.json",
        }.get(format_name)
        state, index = self._json(directory / index_name, 262144) if index_name else ("missing", {})
        file_set: dict[str, Any] = {
            "indexStatus": state,
            "status": "not_indexed" if state == "missing" else "unknown",
            "expectedFiles": None,
            "presentFiles": None,
            "missingFiles": [],
            "missingFilesTruncated": False,
        }
        listed: set[str] = set()
        if state == "observed":
            try:
                mapping = index.get("weight_map")
                if not isinstance(mapping, dict) or not 1 <= len(mapping) <= 8192:
                    raise ValueError
                suffix = ".safetensors" if format_name == "safetensors" else ".bin"
                for value in mapping.values():
                    if (
                        not isinstance(value, str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", value)
                        or not value.endswith(suffix)
                    ):
                        raise ValueError
                    listed.add(value)
                if len(listed) > 256:
                    raise ValueError
                missing = []
                for name in sorted(listed):
                    try:
                        info = self._stat(directory / name)
                        present = stat.S_ISREG(info.st_mode) and not _link(info)
                    except FileNotFoundError:
                        present = False
                    if not present:
                        missing.append(name)
                file_set.update(
                    status="incomplete" if missing else "complete",
                    expectedFiles=len(listed),
                    presentFiles=len(listed) - len(missing),
                    missingFiles=missing[:16],
                    missingFilesTruncated=len(missing) > 16,
                )
            except TimeoutError:
                file_set.update(indexStatus="limited")
                listed.clear()
            except OSError:
                file_set.update(indexStatus="unavailable")
                listed.clear()
            except ValueError:
                file_set.update(indexStatus="invalid")
                listed.clear()
        result["fileSet"] = file_set
        return result, listed

    def package(self, directory: Path) -> tuple[str, str, dict[str, Any]] | None:
        state, raw = self._read(directory / "METADATA", 16384, prefix=True)
        if not raw:
            return None
        try:
            text = raw.decode("utf-8").replace("\r\n", "\n")
            headers, separator, _body = text.partition("\n\n")
            headers = re.sub(r"\n[ \t]+", " ", headers)
            message = Parser().parsestr(headers + "\n\n", headersonly=True)
            names, versions = message.get_all("Name", []), message.get_all("Version", [])
            if len(names) != 1 or len(versions) != 1:
                return None
            name, version = str(names[0]), str(versions[0])
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.+!-]{0,79}", version
            ):
                return None
            dependencies: set[str] = set()
            truncated = state == "limited" and not separator
            for value in message.get_all("Requires-Dist", []):
                match = re.match(
                    r"^([A-Za-z0-9][A-Za-z0-9_.-]{0,99})(?=$|\s|\[|[<>=!~;(])", str(value)
                )
                if match:
                    dependencies.add(re.sub(r"[-_.]+", "-", match[1]).lower())
                else:
                    truncated = True
            python = message.get_all("Requires-Python", [])
            requires_python = (
                str(python[0])
                if len(python) == 1 and re.fullmatch(r"[<>=!~0-9.*,+ ()-]{1,120}", str(python[0]))
                else None
            )
            entry_state, entry_raw = self._read(directory / "entry_points.txt", 16384)
            scripts: dict[str, list[str]] = {"console_scripts": [], "gui_scripts": []}
            entry_truncated = False
            if entry_state == "observed":
                try:
                    parser = _EntryPoints(interpolation=None, strict=True)
                    parser.read_string(entry_raw.decode("utf-8"))
                    for group in scripts:
                        if not parser.has_section(group):
                            continue
                        # Defaults are not command declarations.
                        if parser.defaults():
                            raise ValueError
                        for command in sorted(parser.options(group)):
                            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", command):
                                scripts[group].append(command)
                            else:
                                entry_truncated = True
                        entry_truncated |= len(scripts[group]) > 24
                        scripts[group] = scripts[group][:24]
                except (ValueError, UnicodeError, configparser.Error):
                    entry_state = "invalid"
                    scripts = {"console_scripts": [], "gui_scripts": []}
            details = {
                "schema": SCHEMA,
                "kind": "tools",
                "metadataStatus": "limited" if truncated else "observed",
                "requiresPython": requires_python,
                "dependencyNames": sorted(dependencies)[:32],
                "dependenciesTruncated": truncated or len(dependencies) > 32,
                "entryPointsStatus": entry_state,
                "consoleScripts": scripts["console_scripts"],
                "guiScripts": scripts["gui_scripts"],
                "entryPointsTruncated": entry_truncated,
            }
            return name, version, project_metadata(details, "tools")
        except (ValueError, UnicodeError):
            return None
