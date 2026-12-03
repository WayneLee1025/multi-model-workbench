# Agent 运行回执找回与核验 SOP

适用于 Windows 本机。审核者应能回答三个问题：运行实际发生了什么，摘录来自哪份快照，收到的 ZIP 是否与打包时一致。

## 1. 找到原件，确认是哪一次运行

先记录任务日期、时区、任务名、已知 run ID、预期步骤和要找的成功或失败状态。只读检查目标仓库的 AGENTS.md、启动入口和数据目录参数，再按实际数据位置查找。依次查运行目录、发布包及归档、已有导出和备份，最后用运行时期的工具日志交叉验证。上次的线索是仓库版和实际启动版使用了不同的默认数据目录。下次应重新核对启动入口。

有 rg 时，可在 PowerShell 中用下面两条命令搜相关目录。先替换目录和 ID；ID 未知时先搜任务名。第一条查文件名，第二条只输出命中的文件路径。


```powershell
rg --files --hidden --no-ignore -g '!**/.git/**' -g '!**/node_modules/**' '待查目录' | Select-String 'state\.json|运行记录|回执|receipt'
rg -l -F --hidden --no-ignore -g '*.json' -g '*.jsonl' -g '*.log' -g '!**/.git/**' -- '目标runID' '待查目录'
```

- 对所有候选记录完整路径、字节数、修改时间、内部创建时间及其时区、run ID、mode、整体状态和各步状态。按任务时区换算日期，避免漏掉 UTC 前一天的记录。
- 逐步核对 phase、role、engine、请求型号、返回型号、status。保留空串、null 和缺失字段的区别。对失败步保留 error、result 原文，对跳过步记录数组位置和实际 status。用 mode、任务内容及步骤顺序区分预演、失败重试和归档复验。
- 记下已查目录、访问失败处及只有摘要或引用的历史日志。若只有间接证据，注明“尚未找到原始 JSON”。检索期间不重跑任务，不根据邮件或日志摘要补造回执。
- 对选定源文件运行 `Get-FileHash -LiteralPath '源文件完整路径' -Algorithm SHA256`，把结果和检索时间记入本地记录，作为下面的比对基线。

## 2. 固定原始快照

以下第 2 至 4 节在同一个 Windows PowerShell 窗口依次执行。只需先替换下面四项：源文件、检索时的哈希、仓库外证据根目录、目标 ID 列表。使用绝对路径。每次操作新建一个带时间的目录；发现哈希变化时保留本次副本和差异，回查先前版本。若决定审核新版本，应单独记录新的基线和原因。

```powershell
$ErrorActionPreference = 'Stop'
$source = 'C:\替换为实际路径\state.json'
$baseline = '替换为检索时记录的64位SHA256'
$base = 'E:\替换为仓库外本地证据目录'
$ids = @('目标runID一','目标runID二')
if ($baseline -notmatch '^[0-9a-f]{64}$') { throw '请填写检索时的 SHA-256' }
$case = Join-Path $base ('回执核验_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
if (Test-Path -LiteralPath $case) { throw '目录已存在' }
New-Item -ItemType Directory -Path $case | Out-Null
$snap = Join-Path $case 'state.json'
[IO.File]::Copy($source, $snap, $false)
$hash = (Get-FileHash -LiteralPath $snap -Algorithm SHA256).Hash
if ($hash -ne $baseline) { throw "快照已保留在 $case；实际 $hash，检索时 $baseline。请核对版本后再摘录。" }
$review = Join-Path $case '审核用摘录'
New-Item -ItemType Directory -Path $review | Out-Null
```

## 3. 提取指定运行，生成审核清单

以下命令适用于含顶层 runs 数组、运行键为 id 和 status 的 JSON。需要本机可运行 Python 3.7 或以上版本，只使用标准库；若本机入口是 `py -3`，将命令中的 `python` 换成 `py -3`。其他结构先核对实际字段并调整数组和 ID 的定位方式。按 ID 在快照中定位下标，避免沿用上次任务的数组位置。

每份摘录外层为 provenance 和 run，仅复制一个完整运行。命令回读并比对所有层级、字段值和数组顺序，以落盘字节计算摘录哈希。运行对象若含高精度小数或依赖原始数字写法，应使用保留原始 JSON 文本的提取器；下例用于常规运行状态字段。

```powershell
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
@'
import hashlib, json, sys
from pathlib import Path

snap, dest = map(Path, sys.argv[1:3])
expected, *ids = sys.argv[3:]
def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON keys")
    return obj
def parse(raw):
    return json.loads(raw, object_pairs_hook=unique)
def fingerprint(obj):
    return json.dumps(obj, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
raw = snap.read_bytes()
assert hashlib.sha256(raw).hexdigest().upper() == expected.upper()
runs = parse(raw)["runs"]
if not ids or len(set(ids)) != len(ids):
    raise ValueError("provide distinct run IDs")
rows = []
for n, rid in enumerate(ids, 1):
    hits = [(i, r) for i, r in enumerate(runs) if r.get("id") == rid]
    if len(hits) != 1:
        raise ValueError(f"{rid}: {len(hits)} matches")
    i, run = hits[0]
    ptr = f"$.runs[{i}]"
    meta = dict(evidence_type="原始状态文件摘录", snapshot_file=snap.name,
                snapshot_sha256=expected, json_path=ptr)
    rows.append((f"run-{n:02d}.json", meta, run))
if any(dest.iterdir()):
    raise ValueError("review directory must be empty")
lines = ["# 回执审核清单", "", f"源快照 SHA-256：{expected}", "",
         "| 文件名 | run ID | JSON 路径 | 运行状态 | 摘录 SHA-256 |", "|---|---|---|---|---|"]
for name, meta, run in rows:
    path = dest / name
    with path.open("x", encoding="utf-8") as f:
        json.dump(dict(provenance=meta, run=run), f, ensure_ascii=False, indent=2, allow_nan=False)
    saved = path.read_bytes()
    assert fingerprint(parse(saved)) == fingerprint(dict(provenance=meta, run=run))
    lines.append(f"| {name} | {run['id']} | {meta['json_path']} | {run['status']} | {hashlib.sha256(saved).hexdigest().upper()} |")
with (dest / "审核清单.md").open("x", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
'@ | python -B -X utf8 - $snap $review $hash @ids
if ($LASTEXITCODE -ne 0) { throw '摘录失败。请保留现有目录，检查错误后在新目录重试。' }
```

## 4. 生成审核 ZIP 并检查包内成员

打包前查看目标运行的 prompt、result、error 是否适合审核范围。若需要脱敏，另做标明删改处的派生件。完整快照保留在审核目录外。命令按目标数核对成员名单，逐个比对 ZIP 内外的文件哈希，并把 ZIP 的哈希写入同目录的 .sha256 文件。

```powershell
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = Join-Path $case '审核用摘录.zip'
$names = @(for ($i=1; $i -le $ids.Count; $i++) { 'run-{0:D2}.json' -f $i }) + @('审核清单.md')
$files = @(Get-ChildItem -LiteralPath $review -Force)
if ($files.Count -ne $names.Count -or (Compare-Object $names @($files.Name) -CaseSensitive) -or ($files | Where-Object PSIsContainer)) { throw '审核目录成员与清单不符' }
[IO.Compression.ZipFile]::CreateFromDirectory($review, $zip)
$z = [IO.Compression.ZipFile]::OpenRead($zip)
try {
    if ($z.Entries.Count -ne $names.Count -or (Compare-Object $names @($z.Entries.FullName) -CaseSensitive)) { throw 'ZIP 成员不符' }
    foreach ($entry in $z.Entries) {
        $stream = $entry.Open()
        try { $inside = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash } finally { $stream.Dispose() }
        if ($inside -ne (Get-FileHash -LiteralPath (Join-Path $review $entry.FullName) -Algorithm SHA256).Hash) { throw "成员校验失败 $($entry.FullName)" }
    }
} finally { $z.Dispose() }
$side = "$zip.sha256"
$record = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash + '  ' + [IO.Path]::GetFileName($zip)
New-Item -ItemType File -Path $side -Value $record -ErrorAction Stop | Out-Null
$side
```

## 5. 在任意目录独立复核 ZIP

只需替换第一行的绝对路径。校验文件采用“64 位十六进制 SHA-256、两个空格、ZIP 文件名”的格式。复核成功显示“校验通过”；失败时保留错误全文。“找不到路径”表示尚未完成哈希比较；“SHA-256 不匹配”表示已经找到 ZIP，但实算值有差异。交接时可另将预先记录的 ZIP 哈希与校验文件对照。

```powershell
$side = 'E:\替换为完整路径\审核用摘录.zip.sha256'
try {
    $f = Get-Item -LiteralPath $side -ErrorAction Stop
    $line = (Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8 -ErrorAction Stop).TrimEnd()
    if ($line -notmatch '^([0-9a-f]{64})  (.+\.zip)$') { throw '校验文件格式错误' }
    $want = $Matches[1]
    $name = $Matches[2]
    if ($name -cne $f.BaseName -or $name -cne [IO.Path]::GetFileName($name)) { throw 'ZIP 文件名不符' }
    $actual = (Get-FileHash -LiteralPath (Join-Path $f.DirectoryName $name) -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($actual -ne $want) { throw "SHA-256 不匹配，实算 $actual" }
    '校验通过'
} catch { throw "校验失败：$($_.Exception.Message)" }
```

## 通用审核清单（可复制）

任务 / 日期 / 时区：____　核验人 / 核验时间：____  
原始文件路径 / 字节数 / 修改时间：____  
本地快照路径 / 复制时间 / 源快照 SHA-256：____  
已查目录 / 不可访问位置 / 其他候选及判断依据：____

| 摘录文件名 | run ID | 快照 JSON 路径 | mode | 整体状态 | 各步状态（按顺序） | 摘录文件 SHA-256 |
|---|---|---|---|---|---|---|
| ____ | ____ | ____ | ____ | ____ | ____ | ____ |

- [ ] 快照实算哈希与检索基线一致，或已明确记录版本差异。
- [ ] run ID 唯一；日期、任务、运行模式和步骤与目标吻合。
- [ ] 摘录回读后逐项相同；失败及 skipped 均有步骤级字段支持。
- [ ] ZIP 成员名单准确，逐个成员与本地摘录、清单的哈希相同。
- [ ] 单独读取 .sha256 复核 ZIP，记录结果、时间及 ZIP SHA-256。
- [ ] 将未验证事项列在此处：____。保存地点及授权交付范围：____。

第 3 节会自动生成逐文件清单。上面的人工核验项可直接复制到该清单，填写后再执行第 4 节，以便 ZIP 收录最终版本。
