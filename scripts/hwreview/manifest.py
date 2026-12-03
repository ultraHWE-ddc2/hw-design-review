"""Run manifest and export-baseline check.

Each run freezes what it used: SHA-256 and size of every input file, the
ruleset and every rule version, the configuration hash, the tool and Python
versions, and the model (if any) that drove the run (Astra A-02).

Hashes show *what* was used, not whether it is current. So every ECAD export
must trace to an authoritative baseline:

* a **baseline record** names the released ECAD snapshot (from PDM/vault):
  snapshot id, design revision, release time;
* an **export record** is written when the files are exported from that
  snapshot: tool, version, export settings, export time, and the SHA-256 of
  each exported file.

The run is blocked when the records disagree, when an input's hash does not
match its export record, or when the baseline was released after the export
(the export is stale). ``--allow-untraced`` lets a pilot run without the
records, but the run is then labelled incomplete and the manifest says so.
"""

from __future__ import annotations

import hashlib
import json
import platform
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .jsonio import loads as strict_loads
from . import __version__


class BaselineError(ValueError):
    """The inputs do not trace to the authoritative baseline; the run must not proceed."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("inputs do not trace to the released baseline:\n  - " + "\n  - ".join(problems))


def code_sha256() -> str:
    """Digest of the tool's own source: every .py file in this package.

    A version string does not identify the code that ran; this does. File
    paths and contents are hashed in a fixed order, with line endings
    normalised so a copy of the package on another machine gives the same value.
    """
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py"), key=lambda p: p.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class InputFile:
    role: str  # "design", "bom:BASE", "connectivity_report", "config", "netlist", ...
    path: str
    sha256: str
    size: int

    @classmethod
    def from_path(cls, role: str, path: str | Path) -> "InputFile":
        p = Path(path)
        return cls(role=role, path=str(p), sha256=sha256_file(p), size=p.stat().st_size)

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "path": self.path, "sha256": self.sha256, "size": self.size}


@dataclass(frozen=True)
class BaselineRecord:
    snapshot_id: str
    design_revision: str
    released_at: datetime

    @classmethod
    def load(cls, path: str | Path) -> "BaselineRecord":
        data = _load_json(path)
        return cls(
            snapshot_id=_need(data, "snapshot_id", path),
            design_revision=_need(data, "design_revision", path),
            released_at=_time(_need(data, "released_at", path), path),
        )


@dataclass(frozen=True)
class ExportRecord:
    snapshot_id: str
    design_revision: str
    ecad_tool: str
    ecad_tool_version: str
    export_settings: str
    exported_at: datetime
    files: Mapping[str, str]  # role -> sha256 of the exported file

    @classmethod
    def load(cls, path: str | Path) -> "ExportRecord":
        data = _load_json(path)
        files = data.get("files")
        if not isinstance(files, dict) or not all(isinstance(v, str) for v in files.values()):
            raise BaselineError([f"{path}: 'files' must map input roles to SHA-256 hashes"])
        return cls(
            snapshot_id=_need(data, "snapshot_id", path),
            design_revision=_need(data, "design_revision", path),
            ecad_tool=_need(data, "ecad_tool", path),
            ecad_tool_version=_need(data, "ecad_tool_version", path),
            export_settings=data.get("export_settings", ""),
            exported_at=_time(_need(data, "exported_at", path), path),
            files={k: v.lower() for k, v in files.items()},
        )


@dataclass(frozen=True)
class BaselineStatus:
    traced: bool
    notes: tuple[str, ...]
    snapshot_id: str | None = None
    design_revision: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "traced": self.traced,
            "snapshot_id": self.snapshot_id,
            "design_revision": self.design_revision,
            "notes": list(self.notes),
        }


#: Input roles that come out of the ECAD tool and must therefore be covered by the export record.
def _ecad_role(role: str) -> bool:
    return role in ("netlist", "connectivity_report", "pin_attributes") or role.startswith("bom:")


def check_baseline(
    export: ExportRecord | None,
    baseline: BaselineRecord | None,
    inputs: list[InputFile],
    design_revision: str,
    design_source_netlist_sha256: str | None,
    allow_untraced: bool,
) -> BaselineStatus:
    """Verify that every ECAD-derived input traces to the released baseline."""
    if export is None or baseline is None:
        missing = [name for name, rec in (("export record", export), ("baseline record", baseline)) if rec is None]
        if not allow_untraced:
            raise BaselineError([f"no {m} supplied" for m in missing] + ["pass --allow-untraced for an exploratory run"])
        return BaselineStatus(False, tuple(f"untraced run: no {m}" for m in missing))

    problems: list[str] = []
    if export.snapshot_id != baseline.snapshot_id:
        problems.append(f"export record snapshot {export.snapshot_id!r} is not the baseline snapshot {baseline.snapshot_id!r}")
    if export.design_revision != baseline.design_revision:
        problems.append(
            f"export record revision {export.design_revision!r} differs from baseline revision {baseline.design_revision!r}"
        )
    if design_revision != baseline.design_revision:
        problems.append(f"design file revision {design_revision!r} differs from baseline revision {baseline.design_revision!r}")
    if baseline.released_at > export.exported_at:
        problems.append(
            f"stale export: baseline released {baseline.released_at.isoformat()} after export at "
            f"{export.exported_at.isoformat()}"
        )
    for item in inputs:
        if not _ecad_role(item.role):
            continue
        expected = export.files.get(item.role)
        if expected is None:
            problems.append(f"input {item.role} ({item.path}) is not listed in the export record")
        elif expected != item.sha256:
            problems.append(f"input {item.role} ({item.path}) does not match the export record hash")
    recorded_netlist = export.files.get("netlist")
    if recorded_netlist is None:
        problems.append("export record lists no 'netlist' hash, so the design file cannot be traced")
    elif design_source_netlist_sha256 is None:
        problems.append("design file does not state source_netlist_sha256, so it cannot be traced to the export")
    elif design_source_netlist_sha256.lower() != recorded_netlist:
        problems.append("design file was parsed from a netlist other than the exported one (source_netlist_sha256 mismatch)")
    if problems:
        raise BaselineError(problems)
    return BaselineStatus(
        True,
        (f"traced to snapshot {baseline.snapshot_id}, exported {export.exported_at.isoformat()} "
         f"with {export.ecad_tool} {export.ecad_tool_version}",),
        baseline.snapshot_id,
        baseline.design_revision,
    )


@dataclass(frozen=True)
class RunManifest:
    content_id: str  # hash of inputs + ruleset + rule versions + config + code: identical inputs give the same id
    run_at: str
    tool_version: str
    code_sha256: str  # digest of the hwreview package source that produced the run
    python_version: str
    ruleset_id: str
    rules: Mapping[str, str]  # rule id -> version
    config_sha256: str
    inputs: tuple[InputFile, ...]
    baseline: BaselineStatus
    model: str | None = None  # the model that drove the run, when one did
    prompts: tuple[str, ...] = ()
    card_revisions: tuple[str, ...] = field(default_factory=tuple)  # empty until 1B

    def to_dict(self) -> dict[str, Any]:
        return {
            "content_id": self.content_id,
            "run_at": self.run_at,
            "tool_version": self.tool_version,
            "code_sha256": self.code_sha256,
            "python_version": self.python_version,
            "ruleset_id": self.ruleset_id,
            "rules": dict(sorted(self.rules.items())),
            "config_sha256": self.config_sha256,
            "inputs": [i.to_dict() for i in sorted(self.inputs, key=lambda i: i.role)],
            "baseline": self.baseline.to_dict(),
            "model": self.model,
            "prompts": list(self.prompts),
            "card_revisions": list(self.card_revisions),
        }


def build_manifest(
    inputs: list[InputFile],
    ruleset_id: str,
    rules: Mapping[str, str],
    config_sha256: str,
    baseline: BaselineStatus,
    run_at: str,
    model: str | None = None,
) -> RunManifest:
    code = code_sha256()
    basis = json.dumps(
        {
            "inputs": sorted((i.role, i.sha256) for i in inputs),
            "ruleset": ruleset_id,
            "rules": sorted(rules.items()),
            "config": config_sha256,
            "tool": __version__,
            "code": code,
        },
        sort_keys=True,
    )
    return RunManifest(
        content_id=hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16],
        run_at=run_at,
        tool_version=__version__,
        code_sha256=code,
        python_version=platform.python_version(),
        ruleset_id=ruleset_id,
        rules=dict(rules),
        config_sha256=config_sha256,
        inputs=tuple(inputs),
        baseline=baseline,
        model=model,
    )


def _load_json(path: str | Path) -> dict[str, Any]:
    try:
        data = strict_loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BaselineError([f"{path}: cannot read: {exc}"]) from exc
    if not isinstance(data, dict):
        raise BaselineError([f"{path}: must be a JSON object"])
    return data


def _need(data: dict[str, Any], key: str, path: str | Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BaselineError([f"{path}: '{key}' is required"])
    return value.strip()


def _time(text: str, path: str | Path) -> datetime:
    try:
        value = datetime.fromisoformat(text)
    except ValueError as exc:
        raise BaselineError([f"{path}: {text!r} is not an ISO 8601 time"]) from exc
    if value.tzinfo is None:
        raise BaselineError([f"{path}: {text!r} must include a time zone (for example +00:00 or Z)"])
    return value
