"""Readable native inventory presentation using the projected public contract."""

from __future__ import annotations

from typing import Any


def summary(row: dict[str, Any]) -> str:
    metadata = row.get("metadata")
    if not metadata:
        return "No metadata details"
    if metadata["kind"] == "models":
        files = metadata["fileSet"]
        state = files["status"].replace("_", " ")
        counts = (
            f"{files['presentFiles']}/{files['expectedFiles']} files"
            if files["expectedFiles"] is not None
            else state
        )
        return f"{metadata['format']} · {counts}"
    return f"{len(metadata['consoleScripts'])} console / {len(metadata['guiScripts'])} GUI commands"


def matches(row: dict[str, Any], needle: str, facet: str) -> bool:
    metadata = row.get("metadata") or {}
    if facet == "incomplete" and metadata.get("fileSet", {}).get("status") != "incomplete":
        return False
    if facet in {"gguf", "safetensors", "onnx", "pytorch_bin"} and metadata.get("format") != facet:
        return False
    if facet in {"console", "gui"} and not metadata.get(
        "consoleScripts" if facet == "console" else "guiScripts"
    ):
        return False
    return not needle or needle in details(row).casefold()


def details(row: dict[str, Any]) -> str:
    lines = [
        row["name"],
        "Version: " + (row["version"] or "Not reported"),
        "Location: " + row["location"],
        row["detail"],
    ]
    evidence = [
        "Presence: " + row["presence"].replace("_", " "),
        "Qualification: " + row["qualification"],
        "Recorded health: " + row["runtime"],
        "Task permission: " + row["permission"].replace("_", " "),
        "File verification: " + row["verification"].replace("_", " "),
        "Origin: " + row["origin"].replace("_", " "),
        "Observation ID: " + row["id"],
    ]
    metadata = row.get("metadata")
    if not metadata:
        return "\n".join(lines + [""] + evidence)
    if metadata["kind"] == "models":
        files = metadata["fileSet"]
        lines += [
            "",
            "File format: " + metadata["format"],
            "Directory configuration: " + metadata["configStatus"],
        ]
        for key, title in (
            ("modelType", "Reported model type"),
            ("dtype", "Reported dtype"),
            ("contextTokens", "Reported context tokens"),
            ("quantizationMethod", "Reported quantization"),
            ("quantizationBits", "Reported quantization bits"),
        ):
            if metadata[key] is not None:
                lines.append(title + ": " + str(metadata[key]))
        if metadata["architectures"]:
            lines.append("Reported architectures: " + ", ".join(metadata["architectures"]))
        lines += [
            "Shard index: " + files["indexStatus"],
            "File set: " + files["status"].replace("_", " "),
        ]
        if files["expectedFiles"] is not None:
            lines.append(f"Present shards: {files['presentFiles']} of {files['expectedFiles']}")
        if files["missingFiles"]:
            lines.append("Missing or unavailable shards: " + ", ".join(files["missingFiles"]))
        if files["missingFilesTruncated"]:
            lines.append("Only the first 16 missing shard names are shown.")
        lines.append(
            "Directory declarations and file presence do not verify weight identity or model loading."
        )
    else:
        lines += [
            "",
            "Package headers: " + metadata["metadataStatus"],
            "Requires Python (declared): " + (metadata["requiresPython"] or "Not reported"),
            "Dependency names (declared): "
            + (", ".join(metadata["dependencyNames"]) or "None reported"),
            "Entry-point metadata: " + metadata["entryPointsStatus"],
            "Console commands (declared): "
            + (", ".join(metadata["consoleScripts"]) or "None reported"),
            "GUI commands (declared): " + (", ".join(metadata["guiScripts"]) or "None reported"),
        ]
        if metadata["dependenciesTruncated"] or metadata["entryPointsTruncated"]:
            lines.append("Some declarations were omitted or exceeded the inspection limit.")
        lines.append(
            "Dependencies, version compatibility and executable availability have not been checked."
        )
    return "\n".join(lines + [""] + evidence)
