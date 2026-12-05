#!/usr/bin/env python3
"""Import a City World job made elsewhere into Urban (Urban Studio's World import).

A tool such as Scenario PRO (Road Converter, City Builder) hands a World over
as a City World job (docs/asset-contract.md section 6.3). Urban Studio
receives one in the browser, as a zip of the job folder or as the folder's
files, and imports it here:

1. The upload goes to a staging folder, `<imports>/.incoming/<token>/`.
2. finish() finds the job in it (a single top folder is the job), checks
   that every file the builders read lies inside the job (relative paths
   only, none leading out), and checks it against the contract
   (tools/city_world_job.py). On an error the staging folder is deleted and
   nothing is registered.
3. The job is moved to `<imports>/<id>/` (urban.manifest.yaml
   `assets.imported_city_jobs`); Urban Studio then registers it
   (tools/urban_assets.py register-city).

The whole job folder is kept as it came; only what the contract names is read.
delete() unregisters an imported City and removes Urban's copy.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import threading
import xml.etree.ElementTree as ET
import zipfile

import city_world_job
import urban_manifest


IMPORTED_CITY_JOBS = urban_manifest.path("assets.imported_city_jobs")
INCOMING = ".incoming"
MAX_TOTAL_BYTES = 2 * 1024 ** 3
MAX_FILES = 10_000
# Kept free on the disk after an upload, so an import never fills it.
DISK_MARGIN_BYTES = 1024 ** 3
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TOKEN_PATTERN = re.compile(r"^[0-9a-f]{32}$")
STATE_FILE = ".upload.json"
CHUNK = 1024 * 1024
IGNORED_TOP = "__MACOSX/"
IGNORED_NAMES = {".DS_Store", "__MACOSX", "Thumbs.db"}

_lock = threading.Lock()


class WorldImportError(RuntimeError):
    """An upload or import refused; the message is shown to the user."""

    def __init__(self, message: str, problems: list[dict] | None = None, keep: bool = False):
        super().__init__(message)
        self.problems = problems or []
        self.keep = keep  # the upload is kept (fix the id and finish again)


@dataclass(frozen=True)
class Imported:
    id: str
    job: Path
    receipt: Path
    title: str


# --- Ids --------------------------------------------------------------------------------

def suggest_id(name: str) -> str:
    """A City Asset id from a folder or zip name: lower case, [a-z0-9_-], at most 64."""
    text = re.sub(r"[^a-z0-9_-]+", "-", Path(name).stem.lower() if name.lower().endswith(".zip") else name.lower())
    text = text.strip("-_")[:64].strip("-_")
    return text or "imported-world"


def check_id(asset_id: str) -> None:
    if not isinstance(asset_id, str) or not ID_PATTERN.match(asset_id):
        raise WorldImportError(f"ID は英小文字・数字・- _ で 64 文字まで（先頭は英数字）にしてください: {asset_id!r}", keep=True)


# --- Staging ----------------------------------------------------------------------------

def _root(root: Path | None) -> Path:
    return (root or IMPORTED_CITY_JOBS).expanduser()


def _staging(token: str, root: Path | None = None) -> Path:
    if not isinstance(token, str) or not TOKEN_PATTERN.match(token):
        raise WorldImportError(f"このアップロードは見つかりません: {token!r}")
    folder = _root(root) / INCOMING / token
    if not folder.is_dir():
        raise WorldImportError(f"このアップロードは見つかりません（完了または中止済み）: {token}")
    return folder


def _read_state(folder: Path) -> dict:
    return json.loads((folder / STATE_FILE).read_text(encoding="utf-8"))


def _write_state(folder: Path, data: dict) -> None:
    (folder / STATE_FILE).write_text(json.dumps(data), encoding="utf-8", newline="\n")


def begin(root: Path | None = None) -> str:
    """Start an upload: a new, empty staging folder; returns its token."""
    token = secrets.token_hex(16)
    folder = _root(root) / INCOMING / token
    folder.mkdir(parents=True)
    _write_state(folder, {"bytes": 0, "files": 0, "zip": False})
    return token


def cancel(token: str, root: Path | None = None) -> None:
    shutil.rmtree(_staging(token, root), ignore_errors=True)


def _reserve(folder: Path, size: int, files: int) -> None:
    """Count size bytes in files more files against the limits and the free disk."""
    with _lock:
        data = _read_state(folder)
        total, count = data["bytes"] + size, data["files"] + files
        if total > MAX_TOTAL_BYTES:
            raise WorldImportError(f"World が大きすぎます（上限 {MAX_TOTAL_BYTES // 1024 ** 3} GB）")
        if count > MAX_FILES:
            raise WorldImportError(f"ファイルが多すぎます（上限 {MAX_FILES} 個）")
        if shutil.disk_usage(folder).free < size + DISK_MARGIN_BYTES:
            raise WorldImportError("ディスクの空きが足りません")
        data.update(bytes=total, files=count)
        _write_state(folder, data)


def safe_relative(name: str) -> PurePosixPath:
    """A relative path inside the upload: no absolute path, drive, '..', or empty part."""
    path = PurePosixPath(name.replace("\\", "/"))
    if (not name or path.is_absolute() or ":" in name or any(part in ("", ".", "..") for part in path.parts)
            or name.startswith("/") or path.name == STATE_FILE):
        raise WorldImportError(f"使えないファイル名です: {name!r}")
    return path


def _copy(stream, target: Path, length: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    remaining = length
    with target.open("xb") as out:
        while remaining > 0:
            chunk = stream.read(min(CHUNK, remaining))
            if not chunk:
                raise WorldImportError("アップロードが途中で切れました")
            out.write(chunk)
            remaining -= len(chunk)


def add_file(token: str, name: str, stream, length: int, root: Path | None = None) -> None:
    """One file of a folder upload, at its path relative to the picked folder."""
    folder = _staging(token, root)
    relative = safe_relative(name)
    _reserve(folder, length, 1)
    target = folder / "files" / relative
    if target.exists():
        raise WorldImportError(f"同じファイルが2回届きました: {name}")
    _copy(stream, target, length)


def add_zip(token: str, stream, length: int, root: Path | None = None) -> None:
    """A zip of the job folder: kept, then unpacked with every entry checked."""
    folder = _staging(token, root)
    _reserve(folder, length, 0)
    archive = folder / "upload.zip"
    _copy(stream, archive, length)
    try:
        with zipfile.ZipFile(archive) as bundle:
            # A zip made by the macOS Finder carries __MACOSX/ (resource forks): not the World.
            entries = [entry for entry in bundle.infolist()
                       if not entry.is_dir() and not entry.filename.startswith(IGNORED_TOP)]
            for entry in entries:
                safe_relative(entry.filename)
                if stat.S_ISLNK(entry.external_attr >> 16):
                    raise WorldImportError(f"zip にリンクは入れられません: {entry.filename}")
            # The unpacked size counts, not the zip's (a small zip can unpack to a huge one).
            _reserve(folder, sum(entry.file_size for entry in entries), len(entries))
            files = folder / "files"
            for entry in entries:
                target = files / safe_relative(entry.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(entry) as source, target.open("xb") as out:
                    written = 0
                    while chunk := source.read(CHUNK):
                        written += len(chunk)
                        if written > entry.file_size:
                            raise WorldImportError(f"zip の中身が申告より大きいです: {entry.filename}")
                        out.write(chunk)
    except zipfile.BadZipFile as exc:
        raise WorldImportError(f"zip として読めません: {exc}") from exc
    finally:
        archive.unlink(missing_ok=True)


def _job_in(folder: Path) -> Path:
    """The job folder of an upload: its files, or their single top folder."""
    files = folder / "files"
    receipt = Path(city_world_job.load_schema()["layout"]["receipt"])
    if (files / receipt).is_file():
        return files
    children = [child for child in files.iterdir() if child.name not in IGNORED_NAMES] if files.is_dir() else []
    if len(children) == 1 and children[0].is_dir():
        return children[0]
    raise WorldImportError(f"World のフォルダが見つかりません（{receipt.as_posix()} がありません）")


def describe(token: str, root: Path | None = None) -> dict:
    """What an upload holds: the suggested id and title, for the page to fill in."""
    folder = _staging(token, root)
    job = _job_in(folder)
    title = None
    try:
        title = json.loads((job / "job.json").read_text(encoding="utf-8")).get("title")
    except (OSError, ValueError, AttributeError):
        pass
    name = job.name if job.name != "files" else (_read_state(folder).get("name") or "imported-world")
    data = _read_state(folder)
    return {"token": token, "id": suggest_id(name), "title": title or name,
            "bytes": data["bytes"], "files": data["files"]}


def set_name(token: str, name: str, root: Path | None = None) -> None:
    """The picked file's name, for the suggested id of a zip whose files sit at its top."""
    folder = _staging(token, root)
    with _lock:
        data = _read_state(folder)
        data["name"] = str(name)[:200]
        _write_state(folder, data)


# --- Checks -----------------------------------------------------------------------------

def _inside(job: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(job.resolve())
        return True
    except ValueError:
        return False


def outside_references(job: Path, schema: dict | None = None) -> list[dict]:
    """Files the builders read that are not inside the job: absolute paths or
    paths leading out. Provenance (producer, sources) is not read and not checked."""
    schema = schema or city_world_job.load_schema()
    receipt_path = job / schema["layout"]["receipt"]
    problems: list[dict] = []

    def problem(where: str, value: str) -> None:
        problems.append({"severity": "error", "where": where,
                         "message": f"World のフォルダの外を指しています: {value}"})

    def reference(where: str, base: Path, value) -> Path | None:
        if not isinstance(value, str) or not value:
            return None
        if Path(value).is_absolute() or PurePosixPath(value).is_absolute() or re.match(r"^[A-Za-z]:", value):
            problem(where, value)
            return None
        path = (base.parent / value).resolve()
        if not _inside(job, path):
            problem(where, value)
            return None
        return path

    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return problems  # the contract check reports it
    xml_files = []
    rules = {**schema["receipt"]["required"], **schema["receipt"]["optional"]}
    for name, rule in rules.items():
        if rule.get("type") != "path":
            continue
        try:
            value = city_world_job._get(receipt, name)
        except KeyError:
            continue
        path = reference(f"receipt: {name}", receipt_path, value)
        if path is not None and path.suffix.lower() == ".xml":
            xml_files.append(path)
        if path is not None and name == "components.terrain_xml":
            terrain_receipt = path.with_name(schema["terrain"]["receipt"])
            try:
                terrain = json.loads(terrain_receipt.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                terrain = {}
            for terrain_name, terrain_rule in {**schema["terrain"]["required"],
                                               **schema["terrain"]["optional"]}.items():
                if terrain_rule.get("type") == "path":
                    try:
                        reference(f"terrain receipt: {terrain_name}", terrain_receipt,
                                  city_world_job._get(terrain, terrain_name))
                    except KeyError:
                        pass
    extra = (receipt.get("components") or {}).get("extra_mjcf") if isinstance(receipt.get("components"), dict) else None
    for index, value in enumerate(extra if isinstance(extra, list) else []):
        path = reference(f"receipt: components.extra_mjcf[{index}]", receipt_path, value)
        if path is not None:
            xml_files.append(path)
    # Files the MJCF itself loads (hfield, meshes, includes), relative to that MJCF.
    for xml in dict.fromkeys(xml_files):
        try:
            root = ET.parse(xml).getroot()
        except (OSError, ET.ParseError):
            continue
        for element in root.iter():
            value = element.get("file")
            if value is not None:
                reference(f"{xml.relative_to(job.resolve()).as_posix()}: <{element.tag} file>", xml, value)
    return problems


def finish(token: str, asset_id: str, title: str | None, taken: set[str],
           root: Path | None = None, workspace: Path | None = city_world_job.WORKSPACE) -> Imported:
    """Check an upload and move it to `<imports>/<id>`. taken: ids already in the catalog.

    An id that is taken keeps the upload (choose another and finish again);
    a World that breaks the contract deletes it."""
    folder = _staging(token, root)
    check_id(asset_id)
    target = _root(root) / asset_id
    if asset_id in taken or target.exists():
        raise WorldImportError(f"ID {asset_id} はもう使われています。別の ID にしてください", keep=True)
    try:
        job = _job_in(folder)
        schema = city_world_job.load_schema()
        problems = outside_references(job, schema)
        _job, found = city_world_job.check(job, schema, workspace=workspace)
        problems += [problem.as_json() for problem in found]
        errors = [problem for problem in problems if problem["severity"] == "error"]
        if errors:
            raise WorldImportError("World の形が決まりに合わないため、登録しませんでした", problems)
    except WorldImportError as exc:
        if not exc.keep:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    with _lock:
        if target.exists():
            raise WorldImportError(f"ID {asset_id} はもう使われています。別の ID にしてください", keep=True)
        job.rename(target)
    shutil.rmtree(folder, ignore_errors=True)
    if title is None or not str(title).strip():
        title = asset_id
    return Imported(id=asset_id, job=target, receipt=(target / schema["layout"]["receipt"]).resolve(), title=str(title).strip())


# --- Imported Worlds --------------------------------------------------------------------

def imported(root: Path | None = None) -> list[Path]:
    """The imported job folders, newest first."""
    folder = _root(root)
    if not folder.is_dir():
        return []
    return sorted((path for path in folder.iterdir() if path.is_dir() and not path.name.startswith(".")),
                  key=lambda path: path.stat().st_mtime, reverse=True)


def delete(asset_id: str, root: Path | None = None, assets: Path | None = None) -> None:
    """Unregister an imported City and remove Urban's copy of its job."""
    import urban_assets

    if not isinstance(asset_id, str) or not ID_PATTERN.match(asset_id):
        raise WorldImportError(f"取り込んだ World ではありません: {asset_id!r}")
    job = _root(root) / asset_id
    if not job.is_dir():
        raise WorldImportError(f"取り込んだ World ではありません: {asset_id}")
    try:
        urban_assets.unregister_city(asset_id, assets)
    except urban_assets.AssetError:
        pass  # not registered (its registration failed): the copy still goes
    shutil.rmtree(job)


def clean_incoming(root: Path | None = None, max_age_sec: float = 24 * 3600) -> None:
    """Remove uploads left unfinished for a day (a closed page)."""
    import time

    incoming = _root(root) / INCOMING
    if not incoming.is_dir():
        return
    now = time.time()
    for folder in incoming.iterdir():
        try:
            # The state file is written with every file received: the upload's last activity.
            marker = folder / STATE_FILE
            if now - (marker if marker.exists() else folder).stat().st_mtime > max_age_sec:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass
