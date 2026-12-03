#requires -Version 5.1
<#
.SYNOPSIS
从经基线哈希核验的状态文件生成本地审核包。需要 Python 3.7+。
.EXAMPLE
.\Export-AgentReceipts.ps1 -SourcePath 'D:\data\state.json' -BaselineSha256 $knownHash -EvidenceDirectory 'D:\evidence' -RunId 'run-a','run-b'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$SourcePath,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$BaselineSha256,
    [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string]$EvidenceDirectory,
    [Parameter(Mandatory)][ValidateNotNullOrEmpty()][string[]]$RunId
)
$ErrorActionPreference = 'Stop'
$source = (Get-Item -LiteralPath $SourcePath).FullName
$root = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($EvidenceDirectory)
$python = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$launcherArgs = @()
if (!$python) {
    $python = Get-Command py.exe -CommandType Application
    $launcherArgs = @('-3')
}
# Pass arbitrary Unicode paths and IDs without native command-line quoting issues.
$options = @{source=$source; root=$root; baseline=$BaselineSha256; ids=@($RunId)} | ConvertTo-Json -Compress
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($options))
$OutputEncoding = [Text.UTF8Encoding]::new($false)
@'
import base64
import hashlib
import json
import re
import shutil
import sys
import uuid
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON keys")
    return obj

def invalid(value):
    raise ValueError("invalid JSON constant: " + value)

decoder = json.JSONDecoder(object_pairs_hook=unique, parse_float=Decimal, parse_constant=invalid)
space = re.compile(r"[ \t\n\r]*")

def locate_runs(text):
    # The complete document has already been validated. Walk only its top-level
    # keys to locate runs, then retain each element's original JSON spelling.
    pos = space.match(text).end() + 1
    while True:
        key, end = decoder.raw_decode(text, space.match(text, pos).end())
        start = space.match(text, space.match(text, end).end() + 1).end()
        if key == "runs":
            pos = space.match(text, start + 1).end()
            while text[pos] != "]":
                run, end = decoder.raw_decode(text, pos)
                yield run, text[pos:end]
                pos = space.match(text, end).end()
                if text[pos] == ",":
                    pos = space.match(text, pos + 1).end()
            return
        _, end = decoder.raw_decode(text, start)
        pos = space.match(text, end).end() + 1

def sha(data):
    return hashlib.sha256(data).hexdigest().upper()

def cell(value):
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")

def export(opts):
    ids = opts["ids"]
    if not ids or any(not i.strip() for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("run IDs must be non-empty and distinct")
    root = Path(opts["root"])
    root.mkdir(parents=True, exist_ok=True)
    name = "回执核验_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex
    stage = root / (name + ".pending")
    stage.mkdir()
    try:
        snap = stage / "state.json"
        shutil.copyfile(opts["source"], snap)
        data = snap.read_bytes()
        baseline = sha(data)
        if baseline != opts["baseline"].upper():
            raise ValueError("快照基线不匹配，实际 SHA-256 " + baseline)
        text = data.decode("utf-8-sig")
        document = decoder.decode(text)
        if not isinstance(document, dict) or not isinstance(document.get("runs"), list):
            raise ValueError("expected a top-level runs array")
        selected = {}
        wanted = set(ids)
        for index, (run, raw) in enumerate(locate_runs(text)):
            if not isinstance(run, dict) or run.get("id") not in wanted:
                continue
            rid = run["id"]
            if rid in selected:
                raise ValueError("ambiguous run ID: " + rid)
            if not isinstance(run.get("status"), str):
                raise ValueError("missing string status for " + rid)
            selected[rid] = (index, run, raw)
        missing = [rid for rid in ids if rid not in selected]
        if missing:
            raise ValueError("run ID not found: " + repr(missing))

        review = stage / "审核用摘录"
        review.mkdir()
        members = {}
        lines = ["# 回执审核清单", "", "源快照 SHA-256 " + baseline, "",
                 "| 文件名 | run ID | JSON 路径 | 运行状态 | 摘录 SHA-256 |",
                 "|---|---|---|---|---|"]
        for n, rid in enumerate(ids, 1):
            index, run, raw = selected[rid]
            pointer = "$.runs[{}]".format(index)
            meta = dict(evidence_type="原始状态文件摘录", snapshot_file=snap.name,
                        snapshot_sha256=baseline, json_path=pointer)
            path = review / "run-{:02d}.json".format(n)
            prefix = '{"provenance": ' + json.dumps(meta, ensure_ascii=False) + ', "run": '
            content = (prefix + raw + "}\n").encode("utf-8")
            path.write_bytes(content)
            saved = path.read_bytes()
            if saved != content or decoder.decode(saved.decode()) != dict(provenance=meta, run=run):
                raise ValueError("excerpt verification failed: " + path.name)
            members[path.name] = sha(saved)
            lines.append("| " + " | ".join(map(cell, (path.name, rid, pointer, run["status"], members[path.name]))) + " |")
        checklist = review / "审核清单.md"
        checklist.write_bytes(("\n".join(lines) + "\n").encode())
        members[checklist.name] = sha(checklist.read_bytes())
        archive = stage / "审核用摘录.zip"
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED) as package:
            for filename in members:
                package.write(review / filename, filename)
        with zipfile.ZipFile(archive) as package:
            if sorted(package.namelist()) != sorted(members):
                raise ValueError("ZIP member list mismatch")
            for filename, expected in members.items():
                if sha(package.read(filename)) != expected:
                    raise ValueError("ZIP member hash mismatch: " + filename)
        side = archive.with_suffix(".zip.sha256")
        side.write_bytes((sha(archive.read_bytes()) + "  " + archive.name + "\n").encode())
        expected, filename = side.read_text(encoding="utf-8").rstrip("\n").split("  ", 1)
        if filename != archive.name or sha((stage / filename).read_bytes()) != expected:
            raise ValueError("ZIP checksum verification failed")
        final = root / name
        stage.rename(final)
    except Exception as exc:
        raise RuntimeError(f"{exc}；本次未完成目录 {stage}") from exc
    print("校验通过", final / archive.name)
    print("SHA-256", expected)

try:
    export(json.loads(base64.b64decode(sys.argv[1])))
except Exception as exc:
    sys.exit(str(exc))
'@ | & $python.Source @launcherArgs -B -X utf8 - $encoded
if ($LASTEXITCODE -ne 0) { throw '回执导出失败，具体原因见上方错误信息。' }
