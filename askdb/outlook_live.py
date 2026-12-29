"""Mail read through a running desktop Outlook (source type 'outlook-live'). Experimental, off by
default, and only with the consent recorded on the source.

Why: an Outlook data file of tens of GB that Outlook holds open cannot be read or copied while Outlook
runs. Outlook itself can be asked, through its own object model (COM, `Outlook.Application`), by a
PowerShell script (`SCRIPT`). The script only reads: it never names a method that sends, deletes,
moves, saves or changes anything (tests/test_outlook_live.py checks its text), and it never starts
Outlook (it stops when no OUTLOOK process runs). The new Outlook (olk.exe) has no object model and is
not supported. Outlook may show its own security prompt when a program reads addresses or bodies.

How a sync goes (one source, its own store under `mailstore/`, the same DuckDB tables as a .pst so
that mailbox.load copies it into the warehouse unchanged):

1. `folders` mode: the folder tree of the stores with item counts, and which folder is Outlook's
   Inbox, Sent Items, Deleted Items, Junk... (Store.GetDefaultFolder, never by name). The folders read
   are the ones chosen on the source, or by default Inbox with its subfolders and Sent Items. Deleted
   Items and Junk (and what is below them) are never read.
2. per folder, `items` mode in batches: the items changed since the folder's watermark, oldest change
   first, at most `Limits.batch` a call. The watermark is (the LastModificationTime of the last item
   handled, as .NET ticks; how many items with exactly that time were handled). It is committed with
   each batch, so a sync that is stopped, crashes or loses Outlook goes on from there the next time.
   Between calls there is a short pause, so that Outlook stays usable.
   The script narrows the folder with Items.Restrict("[LastModificationTime] >= '...'") (and
   "[ReceivedTime] >= '...'" for the date window). Restrict takes dates in the format of the PC's
   regional settings: the script writes them with the culture PowerShell runs in (.ToString('g')),
   which is normally the one Outlook uses, a day early on purpose, and then compares every item's
   time exactly itself. RISK (not tested with Outlook): when Restrict refuses that string the script
   walks the whole folder instead (correct, slower); the end record says which ("how").
3. deletions: Outlook tells nothing of deleted mail. When a folder's count went down, or a day after
   the last check (`Limits.recheck_hours`), `ids` mode lists the EntryIDs of the folder (no bodies;
   Items.SetColumns) and what is no longer there is removed with its chunks.
4. attachments: names and sizes. Opted in per source (`attachments: true`), the bytes of attachments
   up to `Limits.data_bytes` (PR_ATTACH_DATA_BIN through PropertyAccessor.GetProperty, never
   SaveAsFile) of the formats in DATA_EXTS are sent as base64 and their text is read here by the
   program's own readers. RISK: Outlook may refuse large binary properties through PropertyAccessor;
   such an attachment is then listed by name only, with a note.

Ids: the id of an item in the store is that of its EntryID (`ident`): for a 24-byte PST EntryID (4
flag bytes, the provider UID, the node id) the node id, the number libpff gives for the same message,
when the source reads one store (decided at the first sync and kept); otherwise a stable positive
63-bit hash of the EntryID.

Cancelling: the server stops a sync by ending its process tree (taskkill /T on Windows, which also ends
the PowerShell of the current batch); what was committed stays. `check()`, when given, is called
between batches and may raise to stop.

Tested only on macOS: the script text statically, the runner with real Python child processes, and
everything after the script with canned output shaped like the script's. Nothing here has run against
a real Outlook yet.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import ntpath
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from . import ingest, mail, mailbox, osdep, shellfind

KIND = "outlook-live"
FORMAT = 2  # existing stores rebuild the watermark to backfill the received-time filter

NO_CONSENT = "Outlook 앱에서 읽기는 동의한 경우에만 씁니다. 자료 추가에서 안내를 확인하고 동의하세요"
NOT_WINDOWS = "Outlook 앱에서 읽기는 Windows의 클래식 Outlook에서만 됩니다"
KEPT = " 이전에 읽은 메일은 그대로 둡니다"
NOT_RUNNING = "Outlook이 실행 중이 아닙니다. 클래식 Outlook을 켠 뒤 다시 동기화하세요."
NEW_OUTLOOK = ("새 Outlook(olk.exe)에는 메일을 읽는 데 필요한 COM 연결이 없습니다. "
               "조직에서 허용하면 시작 메뉴에서 클래식 Outlook을 열고 다시 동기화하세요. "
               "또는 필요한 메일만 .eml이나 .msg로 별도 폴더에 저장한 뒤 자료 추가 › 폴더에서 등록하세요.")
FILE_NOT_OPEN = "선택한 Outlook 데이터 파일이 열려 있지 않습니다. 클래식 Outlook에 그 파일을 연 뒤 다시 동기화하세요."
NO_MAIL_FOLDERS = "선택한 Outlook 데이터 파일에서 읽을 메일 폴더를 찾지 못했습니다. 폴더 설정을 확인하세요."
NO_COM = ("Outlook에 연결하지 못했습니다. Outlook 보안 확인 창에서 거부했거나, Outlook과 askdb의 실행 권한"
          "(관리자 권한 여부)이 다를 수 있습니다.")
TIMEOUT = "Outlook이 {}초 동안 답하지 않아 멈췄습니다."
TOO_BIG = "Outlook에서 받은 내용이 한도({})를 넘어 멈췄습니다."
UNFINISHED = "Outlook에서 읽기가 끝나지 않았습니다."
NO_POWERSHELL = "PowerShell을 실행하지 못했습니다."
RESTRICTED = "이 PC의 PowerShell 정책이 Outlook COM 연결을 제한합니다. IT 관리자에게 Outlook 접근 권한을 확인하세요."
NO_FOLDER = "Outlook에서 폴더를 열지 못했습니다: {}"
NO_SORT = "Outlook이 폴더를 정렬하지 못해 읽지 않았습니다: {}"
STUCK = "같은 시각에 바뀐 메일이 너무 많아 폴더의 나머지를 이번에는 읽지 않았습니다: {}"
MISSING = "선택한 폴더 {:,}개를 Outlook에서 찾지 못했습니다"
INCOMPLETE_FOLDERS = "Outlook 폴더 목록을 모두 읽지 못했습니다. 폴더 접근 권한과 연결을 확인하고 다시 동기화하세요."
CUT_FOLDERS = "폴더가 {:,}개를 넘거나 {}단계보다 깊어 나머지는 목록에 없습니다"
CUT_BODY = "본문이 {:,}자를 넘는 메일은 앞부분만 읽었습니다 ({:,}통)"
BROKEN = "Outlook이 내용을 주지 않은 항목 {:,}개는 건너뛰었습니다"
SLOW = "Outlook이 날짜 조건을 받지 않아 폴더 전체를 훑었습니다(느림): {}"
ATTACH_NOT_READ = "첨부 내용을 읽지 못했습니다"
STORE_FAILED = "메일 저장소를 쓰지 못했습니다(디스크 공간이나 권한을 확인하세요)."
BAD_SETTING = "Outlook 자료 설정이 올바르지 않습니다: {}"

# Outlook's DefaultItemType (OlItemType) of the folder kinds of mailbox.KINDS.
ITEM_TYPES = {"mail": (0, 6), "calendar": (1,), "contacts": (2, 7), "tasks": (3,), "notes": (5,)}
TYPE_CLASS = {0: "IPF.Note", 1: "IPF.Appointment", 2: "IPF.Contact", 3: "IPF.Task", 4: "IPF.Journal",
              5: "IPF.StickyNote", 6: "IPF.Note", 7: "IPF.Contact"}
# OlDefaultFolders of a store: what each default folder is.
ROLES = ((6, "inbox"), (5, "sent"), (3, "deleted"), (23, "junk"), (4, "outbox"), (16, "drafts"),
         (19, "conflicts"), (20, "sync"), (21, "local"), (22, "server"))
NEVER = ("deleted", "junk")  # never read, nor anything below them
DATA_EXTS = (".pdf", ".hwp", ".hwpx", ".docx", ".pptx", ".txt", ".csv", ".md")
HEX = re.compile(r"[0-9A-Fa-f]{2,4000}")
MAX_TEXT = 100_000  # characters of one header value taken from the output
MAX_LINES = 2_000_000
MONTHS = 12  # default date window


@dataclass(frozen=True)
class Limits:
    batch: int = 600  # items a call returns (whole seconds of changes: a second is never split below `hard`)
    scan: int = 5_000  # items a call looks at
    hard: int = 2_000  # items with one change time a call may return
    body: int = 20_000  # characters of one body
    attachments: int = 50  # attachment names of one item
    folders: int = 2_000
    depth: int = 16
    budget: int = 32 << 20  # bytes of output after which a call ends at the next change time
    data_bytes: int = 10 << 20  # an attachment read (opt-in) at most
    data_count: int = 5  # attachments read of one item at most
    data_chars: int = 200_000  # characters of text kept of one attachment
    pause: float = 0.5  # seconds between calls
    call_seconds: float = 300.0
    list_seconds: float = 900.0
    recheck_hours: float = 24.0

    def item_most(self, data: bool) -> int:
        return self.body * 3 + self.attachments * 2_000 + 64_000 + (
            self.data_count * (self.data_bytes * 4 // 3 + 4) if data else 0)

    def output(self, data: bool) -> int:
        """Bytes a call may print at most: two budgets (a second is split only past the second) and room."""
        return 2 * self.budget + 2 * self.item_most(data) + 1_000_000


class Refused(Exception):
    """Not read now and not to be read: no consent, or not Windows. No process was started."""


class Unavailable(Exception):
    """Outlook could not be read now (not running, timed out...): what was read before stays."""


# --- the script -----------------------------------------------------------------------------------

# Read only. Words this text must never hold (tests/test_outlook_live.py): any method that sends,
# removes, relocates, writes or shows something, any cmdlet that changes state or runs other code.
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') {
  Write-Output '{"t":"e","code":"restricted"}'
  exit 0
}
$mode = '__MODE__'
$wantStore = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('__STORE__'))
$wantFile = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('__FILE__'))
$folderId = '__FOLDER__'
$storeId = '__STOREID__'
$markTicks = [long]__MARK__
$markAt = [long]__AT__
$sinceTicks = [long]__SINCE__
$batch = __BATCH__
$scanMost = __SCAN__
$hard = __HARD__
$budget = [long]__BUDGET__
$maxBody = __BODY__
$maxAttach = __ATTACH__
$dataMost = [long]__DATAMOST__
$dataCount = __DATACOUNT__
$dataExt = @(__EXTS__)
$maxFolders = __FOLDERS__
$maxDepth = __DEPTH__
$types = @(__TYPES__)
$smtpTag = 'http://schemas.microsoft.com/mapi/proptag/0x5D01001F'
$midTag = 'http://schemas.microsoft.com/mapi/proptag/0x1035001F'
$classTag = 'http://schemas.microsoft.com/mapi/proptag/0x3613001F'
$dataTag = 'http://schemas.microsoft.com/mapi/proptag/0x37010102'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch { }
$utf8 = New-Object System.Text.UTF8Encoding $false
$stdout = [Console]::OpenStandardOutput()
$state = @{ folders = 0; deep = 0; long = 0; broken = 0; bytes = [long]0 }

function Line($text) {
  $bytes = $utf8.GetBytes($text + "`n")
  $stdout.Write($bytes, 0, $bytes.Length)
  $state.bytes += $bytes.Length
}

function Emit($record) {
  Line (ConvertTo-Json -InputObject $record -Compress -Depth 5)
  $stdout.Flush()
}

function Text($value) {
  if ($null -eq $value) { return '' }
  return [string]$value
}

function Stamp($value) {
  if ($null -eq $value) { return $null }
  try { $d = [datetime]$value } catch { return $null }
  if ($d.Year -ge 4500 -or $d.Year -lt 1700) { return $null }
  return $d.ToUniversalTime().ToString('o')
}

function Ticks($value) {
  if ($null -eq $value) { return [long]0 }
  try { $d = [datetime]$value } catch { return [long]0 }
  if ($d.Year -ge 4500 -or $d.Year -lt 1700) { return [long]0 }
  return [long]$d.ToUniversalTime().Ticks
}

function Local($ticks) {
  return ([datetime]::new([long]$ticks, [System.DateTimeKind]::Utc)).ToLocalTime()
}

function Prop($thing, $tag) {
  try { return Text ($thing.PropertyAccessor.GetProperty($tag)) } catch { return '' }
}

function Record($item, $folder, $mt, $when) {
  $body = ''
  $cut = $false
  try { $body = Text $item.Body } catch { }
  if ($body.Length -gt $maxBody) { $body = $body.Substring(0, $maxBody); $cut = $true; $state.long += 1 }
  $names = @()
  $total = 0
  $taken = 0
  try {
    $files = $item.Attachments
    $total = [int]$files.Count
    $last = [Math]::Min($total, $maxAttach)
    for ($a = 1; $a -le $last; $a++) {
      try {
        $one = $files.Item($a)
        $name = Text $one.FileName
        $size = [long]0
        try { $size = [long]$one.Size } catch { }
        $data = $null
        $ext = ''
        try { $ext = [System.IO.Path]::GetExtension($name).ToLowerInvariant() } catch { }
        if ($taken -lt $dataCount -and $size -gt 0 -and $size -le $dataMost -and $dataExt -contains $ext) {
          try {
            $raw = [byte[]]$one.PropertyAccessor.GetProperty($dataTag)
            if ($raw.Length -le $dataMost) { $data = [System.Convert]::ToBase64String($raw); $taken += 1 } else { $data = '' }
          } catch { $data = '' }
        }
        $names += , @($name, $size, $data)
      } catch { }
    }
  } catch { }
  $size = 0
  try { $size = [long]$item.Size } catch { }
  return [ordered]@{
    t = 'i'; f = $folder; id = (Text $item.EntryID); cls = (Text $item.MessageClass); mt = $mt; rt = $when
    subject = (Text $item.Subject); sender = (Text $item.SenderName); email = (Text $item.SenderEmailAddress)
    smtp = (Prop $item $smtpTag); to = (Text $item.To); cc = (Text $item.CC)
    sent = (Stamp $item.SentOn); received = (Stamp $item.ReceivedTime)
    created = (Stamp $item.CreationTime); modified = (Stamp $item.LastModificationTime)
    size = $size; mid = (Prop $item $midTag); body = $body; cut = $cut; natt = $total; att = $names
  }
}

function Tree($folder, $parent, $depth, $store, $roles) {
  if ($state.folders -ge $maxFolders) { $state.deep = 1; return }
  $state.folders += 1
  $id = Text $folder.EntryID
  $type = -1
  try { $type = [int]$folder.DefaultItemType } catch { }
  $count = $null
  $unread = 0
  try { $count = $folder.Items.Count } catch { }
  try { $unread = [int]$folder.UnReadItemCount } catch { }
  $role = ''
  if ($roles.ContainsKey($id)) { $role = $roles[$id] }
  Emit ([ordered]@{ t = 'f'; id = $id; parent = $parent; store = $store; name = (Text $folder.Name); type = $type
    cls = (Prop $folder $classTag); count = $count; unread = $unread; role = $role })
  $subs = $null
  $n = 0
  try { $subs = $folder.Folders; $n = $subs.Count } catch { $state.broken += 1; return }
  if ($null -eq $n) { $state.broken += 1; return }
  if ($n -gt 0 -and $depth + 1 -ge $maxDepth) { $state.deep = 1; return }
  for ($k = 1; $k -le $n; $k++) {
    $child = $null
    try { $child = $subs.Item($k) } catch { $state.broken += 1; continue }
    Tree $child $id ($depth + 1) $store $roles
  }
}

$classic = Get-Process -Name OUTLOOK -ErrorAction SilentlyContinue
if (-not $classic) {
  $modern = Get-Process -Name olk -ErrorAction SilentlyContinue
  if ($modern) { Emit @{ t = 'e'; code = 'new_outlook' } } else { Emit @{ t = 'e'; code = 'not_running' } }
  exit 0
}
try {
  $outlook = New-Object -ComObject Outlook.Application
  $mapi = $outlook.GetNamespace('MAPI')
} catch {
  Emit @{ t = 'e'; code = 'com' }
  exit 0
}

function MatchesFile($store) {
  try {
    $storePath = [string]$store.FilePath
    if (-not $storePath) { return $false }
    return [string]::Equals([IO.Path]::GetFullPath($storePath), $wantFile, [StringComparison]::OrdinalIgnoreCase)
  } catch { return $false }
}

if ($mode -eq 'folders') {
  $stores = $mapi.Stores
  $storeCount = [int]$stores.Count
  $matched = 0
  for ($s = 1; $s -le $storeCount; $s++) {
    $store = $null
    try { $store = $stores.Item($s) } catch { if (-not $wantFile) { $state.broken += 1 }; continue }
    $name = Text $store.DisplayName
    if ($wantStore -and $name -ne $wantStore) { continue }
    if ($wantFile -and -not (MatchesFile $store)) { continue }
    $kind = -1
    try { $kind = [int]$store.ExchangeStoreType } catch { }
    # OlExchangeStoreType: 2 is an Exchange public folder; a normal PST is 3 (olNotExchange).
    if ($kind -eq 2) { continue }
    $root = $null
    try { $root = $store.GetRootFolder() } catch { $state.broken += 1; continue }
    $matched += 1
    $sid = Text $store.StoreID
    $roles = @{}
    foreach ($pair in @(__ROLES__)) {
      try { $known = $store.GetDefaultFolder($pair[0]); $roles[(Text $known.EntryID)] = $pair[1] } catch { }
    }
    Emit ([ordered]@{ t = 's'; id = $sid; name = $name; root = (Text $root.EntryID) })
    Tree $root '' 0 $sid $roles
  }
  if ($wantFile -and $matched -ne 1) { Emit @{ t = 'e'; code = 'file_not_open' }; exit 0 }
  Emit ([ordered]@{ t = 'end'; folders = $state.folders; deep = $state.deep; broken = $state.broken })
  exit 0
}

$folder = $null
try { $folder = $mapi.GetFolderFromID($folderId, $storeId) } catch { Emit @{ t = 'e'; code = 'folder' }; exit 0 }
if ($wantFile -and -not (MatchesFile $folder.Store)) { Emit @{ t = 'e'; code = 'file_not_open' }; exit 0 }

if ($mode -eq 'ids') {
  $items = $folder.Items
  try { $items.SetColumns('EntryID') } catch { }
  $n = 0
  $it = $null
  try { $it = $items.GetFirst() } catch { $state.broken += 1 }
  while ($null -ne $it) {
    $eid = Text $it.EntryID
    if ($eid -match '^[0-9A-Fa-f]+$') { Line ('{"t":"d","id":"' + $eid + '"}'); $n += 1 }
    try { $it = $items.GetNext() } catch { $state.broken += 1; $it = $null }
  }
  $stdout.Flush()
  Emit ([ordered]@{ t = 'end'; count = $n; broken = $state.broken })
  exit 0
}

$items = $folder.Items
$sel = $null
$how = 'all'
$parts = @()
if ($markTicks -gt 0) { $parts += ("[LastModificationTime] >= '" + (Local $markTicks).AddDays(-1).ToString('g') + "'") }
if ($sinceTicks -gt 0) { $parts += ("[ReceivedTime] >= '" + (Local $sinceTicks).AddDays(-1).ToString('g') + "'") }
if ($parts.Count -gt 0) {
  try { $sel = $items.Restrict(($parts -join ' AND ')); $how = 'restrict' } catch { $sel = $null }
  if ($null -eq $sel -and $parts.Count -gt 1) {
    try { $sel = $items.Restrict($parts[0]); $how = 'restrict' } catch { $sel = $null }
  }
}
if ($null -eq $sel) { $sel = $items; $how = 'all' }
try { $sel.Sort('[LastModificationTime]', $false) } catch { Emit @{ t = 'e'; code = 'sort' }; exit 0 }
$total = 0
try { $total = [int]$sel.Count } catch { Emit @{ t = 'e'; code = 'folder' }; exit 0 }
$lastT = $markTicks
$lastN = $markAt
$atMark = 0
$emitted = 0
$scanned = 0
$elapsed = $null
$more = $false
for ($k = 1; $k -le $total; $k++) {
  $item = $null
  try { $item = $sel.Item($k) } catch { $state.broken += 1; continue }
  $t = [long]0
  try { $t = Ticks $item.LastModificationTime } catch { $state.broken += 1; continue }
  if ($t -lt $markTicks) { continue }
  if ($t -eq $markTicks) {
    $atMark += 1
    if ($atMark -le $markAt) { continue }
  }
  if ($null -eq $elapsed) { $elapsed = [Diagnostics.Stopwatch]::StartNew() }
  if ($t -gt $lastT) {
    if ($emitted -ge $batch -or $scanned -ge $scanMost -or $state.bytes -ge $budget -or
        ($scanned -gt 0 -and $elapsed.Elapsed.TotalSeconds -ge 30)) { $more = $true; break }
    $lastT = $t
    $lastN = 0
  } elseif ($emitted -ge $hard -or $state.bytes -ge 2 * $budget) { $more = $true; break }
  $lastN += 1
  $scanned += 1
  $when = [long]0
  try { $when = Ticks $item.ReceivedTime } catch { }
  if ($when -eq 0) { try { $when = Ticks $item.CreationTime } catch { } }
  if ($sinceTicks -gt 0 -and $when -lt $sinceTicks) { continue }
  try { Emit (Record $item $folderId $t $when); $emitted += 1 } catch { $state.broken += 1 }
}
Emit ([ordered]@{ t = 'end'; mark = $lastT; at = $lastN; more = $more; emitted = $emitted; scanned = $scanned
  how = $how; long = $state.long; broken = $state.broken })
"""


def script(mode: str, *, store_name: str | None = None, folder: str = "", store_id: str = "", mark: int = 0,
           at: int = 0, since: int = 0, data: bool = False, kinds=mailbox.DEFAULT_KINDS,
           limits: Limits = Limits(), file_path: str | None = None) -> str:
    """The script of one call with its values written in: -EncodedCommand takes no arguments. Ids
    must be hex; the store name goes in as base64, so no character of it can end a string."""
    if mode not in ("folders", "items", "ids"):
        raise ValueError(mode)
    for value in (folder, store_id):
        if value and not HEX.fullmatch(value):
            raise ValueError("id")
    types = sorted({t for kind in (kinds or mailbox.DEFAULT_KINDS) for t in ITEM_TYPES.get(kind, ())}) or [0, 6]
    values = {"__MODE__": mode, "__STORE__": base64.b64encode((store_name or "").encode("utf-8")).decode("ascii"),
              "__FILE__": base64.b64encode((file_path or "").encode("utf-8")).decode("ascii"),
              "__FOLDER__": folder, "__STOREID__": store_id, "__MARK__": int(mark), "__AT__": int(at),
              "__SINCE__": int(since), "__BATCH__": limits.batch, "__SCAN__": limits.scan, "__HARD__": limits.hard,
              "__BUDGET__": limits.budget, "__BODY__": limits.body, "__ATTACH__": limits.attachments,
              "__DATAMOST__": limits.data_bytes, "__DATACOUNT__": limits.data_count if data else 0,
              "__EXTS__": ", ".join(f"'{ext}'" for ext in DATA_EXTS), "__FOLDERS__": limits.folders,
              "__DEPTH__": limits.depth, "__TYPES__": ", ".join(map(str, types)),
              "__ROLES__": ", ".join(f"@({number}, '{role}')" for number, role in ROLES)}
    out = SCRIPT
    for key, value in values.items():
        out = out.replace(key, str(int(value)) if isinstance(value, (int, float)) else value)
    return out


def encode(text: str) -> str:
    """What -EncodedCommand takes: base64 of the UTF-16LE text."""
    return base64.b64encode(text.encode("utf-16-le")).decode("ascii")


def powershell(env=None) -> str:
    """Windows PowerShell 5.1 by its full path (never one found in the current folder)."""
    env = os.environ if env is None else env
    root = env.get("SystemRoot") or env.get("windir") or r"C:\Windows"
    return ntpath.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def command(text: str, env=None) -> list[str]:
    """An argument list, never a shell string. -STA: Outlook's objects want a single-threaded apartment."""
    return [powershell(env), "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", encode(text)]


# --- running it -----------------------------------------------------------------------------------

def run_process(argv: list[str], timeout: float, limit: int) -> bytes:
    """Run `argv` with stdin closed and return its stdout. Unavailable when it runs past `timeout`
    seconds or prints more than `limit` bytes: then its whole tree is ended. Exercised on macOS with
    Python children; on Windows the tree is ended by taskkill (osdep.kill_tree), not run here."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                **osdep.hidden_options())
    except OSError:
        raise Unavailable(NO_POWERSHELL) from None
    out = bytearray()
    over = threading.Event()

    def pump() -> None:
        try:
            while chunk := proc.stdout.read(65536):
                out.extend(chunk)
                if len(out) > limit:
                    over.set()
                    return
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    end = time.monotonic() + timeout
    try:
        while reader.is_alive() and not over.is_set() and time.monotonic() < end:
            reader.join(0.2)
        if over.is_set():
            raise Unavailable(TOO_BIG.format(mailbox.sized(limit)))
        if reader.is_alive():
            raise Unavailable(TIMEOUT.format(int(timeout)))
        try:
            proc.wait(max(1.0, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise Unavailable(TIMEOUT.format(int(timeout))) from None
    finally:
        if proc.poll() is None:
            osdep.kill_tree(proc.pid, True)
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
        try:
            proc.stdout.close()
        except (OSError, ValueError):
            pass
    return bytes(out)


# --- the output -----------------------------------------------------------------------------------

@dataclass
class Output:
    stores: list[dict] = field(default_factory=list)
    folders: list[dict] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    end: dict | None = None
    error: str | None = None  # code of the script's error line
    noise: int = 0  # lines that were not a record


def _string(value, most: int = MAX_TEXT) -> str:
    return value[:most] if isinstance(value, str) else ""


def _number(value) -> int:
    return value if type(value) is int and 0 <= value < 1 << 62 else 0


def _hex(value) -> str:
    value = _string(value, 4000).strip()
    return value.upper() if HEX.fullmatch(value) else ""


def parse(data: bytes, windows: bool = True) -> Output:
    """The records of the script's output. Text that is not a JSON object on a line of its own (a
    warning of PowerShell, a profile's greeting) is counted and left out. UTF-8 as the script writes
    it; shellfind.decode falls back to the PC's code pages."""
    found = Output()
    for count, line in enumerate(shellfind.decode(data, windows).splitlines()):
        if count >= MAX_LINES:
            break
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        try:
            record = json.loads(line) if line.startswith("{") else None
        except ValueError:
            record = None
        if not isinstance(record, dict):
            found.noise += 1
            continue
        kind = record.get("t")
        if kind == "s":
            found.stores.append({"id": _hex(record.get("id")), "name": _string(record.get("name"), 500),
                                 "root": _hex(record.get("root"))})
        elif kind == "f":
            found.folders.append({"id": _hex(record.get("id")), "parent": _hex(record.get("parent")),
                                  "store": _hex(record.get("store")), "name": _string(record.get("name"), 1000),
                                  "type": record.get("type") if type(record.get("type")) is int else -1,
                                  "cls": _string(record.get("cls"), 200), "count": _number(record.get("count")),
                                  "empty": type(record.get("count")) is int and record["count"] == 0,
                                  "unread": _number(record.get("unread")), "role": _string(record.get("role"), 20)})
        elif kind == "i":
            found.items.append(record)
        elif kind == "d":
            entry = _hex(record.get("id"))
            if entry:
                found.ids.append(entry)
        elif kind == "e":
            found.error = _string(record.get("code"), 50) or "unknown"
        elif kind == "end":
            found.end = {k: (v if type(v) in (int, bool) else _string(v, 20)) for k, v in record.items() if k != "t"}
        else:
            found.noise += 1
    return found


def call(mode: str, run=None, limits: Limits = Limits(), data: bool = False, **values) -> Output:
    """Run the script once and parse what it printed. Unavailable when Outlook cannot be read now.
    A folder that cannot be opened or sorted comes back with `error` "folder" / "sort"."""
    run = run or run_process
    text = script(mode, data=data, limits=limits, **values)
    seconds = limits.list_seconds if mode != "items" else limits.call_seconds
    found = parse(run(command(text), seconds, limits.output(data)))
    if found.error == "not_running":
        raise Unavailable(NOT_RUNNING)
    if found.error == "new_outlook":
        raise Unavailable(NEW_OUTLOOK)
    if found.error == "file_not_open":
        raise Unavailable(FILE_NOT_OPEN)
    if found.error == "restricted":
        raise Unavailable(RESTRICTED)
    if found.error in ("folder", "sort"):
        return found
    if found.error:
        raise Unavailable(NO_COM)
    if found.end is None:  # cut short: taking it as complete would delete or skip what was not printed
        raise Unavailable(UNFINISHED)
    return found


# --- folders --------------------------------------------------------------------------------------

def kinds_of(entry: dict) -> tuple:
    return tuple(entry.get("outlook_items") or mailbox.DEFAULT_KINDS)


def list_folders(store_name: str | None = None, run=None, limits: Limits = Limits(),
                 kinds=mailbox.DEFAULT_KINDS, *, file_path: str | None = None) -> dict:
    """{"stores", "folders", "notes"}: every folder with its path, count, role (Outlook's default folder
    it is, if any), whether mail of `kinds` is in it ("mail"), whether it is below Deleted Items or
    Junk ("blocked"), and whether it is read by default ("default": Inbox and below, Sent Items)."""
    found = call("folders", run, limits, store_name=store_name, kinds=kinds, file_path=file_path)
    if file_path and len(found.stores) != 1:
        raise Unavailable(FILE_NOT_OPEN)
    if store_name and not found.stores:
        raise Unavailable("지정한 저장소를 클래식 Outlook에서 찾지 못했습니다. 표시 이름을 확인하세요.")
    by_id = {f["id"]: f for f in found.folders if f["id"]}
    # A missing subtree would be treated as a deliberate removal by walk().
    end = found.end or {}
    if end.get("broken") or end.get("folders") != len(by_id):
        raise Unavailable(INCOMPLETE_FOLDERS)
    roots = {s["root"]: s["name"] for s in found.stores}
    single = len(found.stores) == 1
    types = {t for kind in kinds for t in ITEM_TYPES.get(kind, ())}
    out = []
    for record in by_id.values():
        chain, node, roles = [], record, []
        while node is not None and len(chain) < 64:
            chain.append(node)
            roles.append(node["role"])
            node = by_id.get(node["parent"]) if node["parent"] else None
        chain.reverse()
        names = [(roots.get(n["id"]) or n["name"]) if not n["parent"] else n["name"] for n in chain]
        if single:
            names = names[1:]
        path = "/".join(mailbox.clean_name(name, mailbox.MAX_NAME) for name in names) or "최상위"
        top = not record["parent"]
        contains_mail = record["type"] in types
        if top:
            # Imported archives can have real messages directly in the store root.
            contains_mail = not record["empty"] and (contains_mail or 0 in types)
        out.append({**record, "path": path, "top": top, "mail": contains_mail,
                    "blocked": any(role in NEVER for role in roles),
                    "default": (file_path is not None or record["role"] == "sent" or "inbox" in roles) and contains_mail
                    and not any(role in NEVER for role in roles)})
    notes = [CUT_FOLDERS.format(limits.folders, limits.depth)] if end.get("deep") else []
    return {"stores": found.stores, "folders": out, "notes": notes}


def candidate_count(folder: dict) -> int | None:
    """A failed Items.Count has no numeric value to display, even if reading messages succeeds."""
    return folder["count"] if folder["count"] or folder["empty"] else None


def chosen(listing: dict, entry: dict) -> tuple[list[dict], int]:
    """(the folders to read, how many chosen ones are not in Outlook any more)."""
    folders = [f for f in listing["folders"] if f["mail"] and not f["blocked"]]
    wanted = entry.get("folders")
    if not isinstance(wanted, list):
        return [f for f in folders if f["default"]], 0
    ids = {str(value).upper() for value in wanted}
    picked = [f for f in folders if f["id"] in ids]
    present = {f["id"] for f in listing["folders"]}
    return picked, len(ids - present)


# --- the source's settings ------------------------------------------------------------------------

def settings(data: dict) -> dict:
    """The keys of an 'outlook-live' source a person may set, checked: `folders` (EntryIDs, or None for
    the default), `months` (1~120) or `since` (YYYY-MM-DD), `attachments` (read their text). ValueError
    in Korean."""
    out: dict = {}
    if "folders" in data:
        value = data["folders"]
        if value is not None:
            if not isinstance(value, list) or len(value) > 2000 or not all(
                    isinstance(v, str) and HEX.fullmatch(v) for v in value):
                raise ValueError(BAD_SETTING.format("folders"))
            value = list(dict.fromkeys(v.upper() for v in value))
        out["folders"] = value
    if "months" in data and data["months"] is not None:
        if type(data["months"]) is not int or not 1 <= data["months"] <= 120:
            raise ValueError(BAD_SETTING.format("months 는 1~120"))
        out["months"], out["since"] = data["months"], None
    if "since" in data and data["since"] is not None:
        value = data["since"]
        try:
            if not (isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", value)):
                raise ValueError(value)
            dt.date.fromisoformat(value)
        except ValueError:
            raise ValueError(BAD_SETTING.format("since 는 YYYY-MM-DD")) from None
        if "months" in out:
            raise ValueError(BAD_SETTING.format("months 와 since 는 함께 쓸 수 없습니다"))
        out["since"], out["months"] = value, None
    if "attachments" in data:
        if not isinstance(data["attachments"], bool):
            raise ValueError(BAD_SETTING.format("attachments"))
        out["attachments"] = data["attachments"]
    if "all_dates" in data:
        if not isinstance(data["all_dates"], bool):
            raise ValueError(BAD_SETTING.format("all_dates"))
        if data["all_dates"]:
            if out.get("months") is not None or out.get("since") is not None:
                raise ValueError(BAD_SETTING.format("전체 기간과 시작일은 함께 쓸 수 없습니다"))
            out.update(all_dates=True, since=None, months=None)
        else:
            out["all_dates"] = None
    return out


def apply(entry: dict, values: dict) -> dict:
    """`entry` with `settings` applied (a None removes the key)."""
    if values.get("months") is not None or values.get("since") is not None:
        entry.pop("all_dates", None)
    for key, value in values.items():
        if value is None:
            entry.pop(key, None)
        else:
            entry[key] = value
    return entry


NET_EPOCH = dt.datetime(1, 1, 1, tzinfo=dt.timezone.utc)


def net_ticks(when: dt.datetime) -> int:
    """.NET DateTime ticks (100 ns since 0001-01-01 UTC), what the script compares."""
    return (when.astimezone(dt.timezone.utc) - NET_EPOCH) // dt.timedelta(microseconds=1) * 10


def since_of(entry: dict, now: dt.datetime) -> int:
    """The start of the date window as .NET ticks: `since` (local midnight) or `months` back (12)."""
    if entry.get("all_dates") is True:
        return 0
    if isinstance(entry.get("since"), str):
        try:
            day = dt.date.fromisoformat(entry["since"])
        except ValueError:
            day = None
        if day:
            return net_ticks(dt.datetime(day.year, day.month, day.day).astimezone())
    months = entry.get("months") if type(entry.get("months")) is int and 1 <= entry["months"] <= 120 else MONTHS
    local = now.astimezone()
    year, month = divmod(local.year * 12 + local.month - 1 - months, 12)
    month += 1
    day = min(local.day, [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28, 31, 30, 31, 30,
                          31, 31, 30, 31, 30, 31][month - 1])
    return net_ticks(dt.datetime(year, month, day).astimezone())


def window(entry: dict) -> list:
    """What a change of reads everything in the window again (a moving `months` window does not)."""
    if entry.get("all_dates") is True:
        return ["all"]
    if isinstance(entry.get("since"), str):
        return ["since", entry["since"]]
    return ["months", entry.get("months") if type(entry.get("months")) is int else MONTHS]


# --- items as pst.py objects ----------------------------------------------------------------------

def hashed(entry: str) -> int:
    value = int.from_bytes(hashlib.sha256(entry.strip().upper().encode("utf-8")).digest()[:8], "little") & ((1 << 63) - 1)
    return value or 1


def ident(entry: str, pst_ids: bool = True) -> int:
    """The id of an EntryID (hex): the node id of a 24-byte PST EntryID when `pst_ids`, else a hash."""
    if pst_ids:
        try:
            raw = bytes.fromhex(entry.strip())
        except ValueError:
            raw = b""
        if len(raw) == 24 and raw[:4] == b"\0\0\0\0":
            nid = int.from_bytes(raw[20:24], "little")
            if nid:
                return nid
    return hashed(entry)


EPOCH = dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)
ISO = re.compile(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:?\d\d)?")


def filetime_of(value) -> int | None:
    """FILETIME ticks (100 ns since 1601 UTC) of an ISO 8601 time; one without an offset is local."""
    found = ISO.fullmatch(value.strip()) if isinstance(value, str) else None
    if not found:
        return None
    year, month, day, hour, minute, second, fraction, zone = found.groups()
    try:
        when = dt.datetime(int(year), int(month), int(day), int(hour), int(minute), int(second),
                           int((fraction or "0").ljust(6, "0")[:6]))
        if zone is None:
            when = when.astimezone()
        elif zone == "Z":
            when = when.replace(tzinfo=dt.timezone.utc)
        else:
            sign = -1 if zone[0] == "-" else 1
            digits = zone[1:].replace(":", "")
            when = when.replace(tzinfo=dt.timezone(sign * dt.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))))
        ticks = (when - EPOCH) // dt.timedelta(microseconds=1) * 10
    except (ValueError, OverflowError, OSError):
        return None
    return ticks if ticks > 0 else None


def unicode(value: str):
    return (mailbox.UNICODE, value.encode("utf-16-le", "replace"))


def long(value: int):
    return (0x0003, min(max(value, 0), 0xFFFFFFFF).to_bytes(4, "little"))


def systime(ticks: int):
    return (0x0040, ticks.to_bytes(8, "little"))


class LiveNode:
    def __init__(self, number: int, props: dict, data: bytes | None = None, refused: bool = False):
        self._id, self._props, self.data, self.refused = number, props, data, refused

    @property
    def id(self) -> int:
        return self._id

    def props(self, tags) -> dict[int, tuple[int, bytes]]:
        return {tag: self._props[tag] for tag in tags if tag in self._props}


class LiveMessage(LiveNode):
    def __init__(self, number: int, props: dict, attachments: list[LiveNode], total: int):
        super().__init__(number, props)
        self._attachments, self._total = attachments, total

    def attachments(self, most: int):
        return iter(self._attachments[:most])

    def attachment_count(self) -> int:
        return max(self._total, len(self._attachments))


def message_of(record: dict, pst_ids: bool) -> LiveMessage | None:
    """One item record as the message object mailbox.head and mailbox.read_mail read."""
    entry = _hex(record.get("id"))
    if not entry:
        return None
    props: dict[int, tuple[int, bytes]] = {}
    for tag, key in ((mailbox.CLASS, "cls"), (mailbox.SUBJECT, "subject"), (mailbox.SENDER_NAME, "sender"),
                     (mailbox.SENDER_EMAIL, "email"), (mailbox.SENDER_SMTP, "smtp"), (mailbox.DISPLAY_TO, "to"),
                     (mailbox.DISPLAY_CC, "cc"), (mailbox.MESSAGE_ID, "mid")):
        value = _string(record.get(key))
        if value:
            props[tag] = unicode(value)
    body = _string(record.get("body"), 10_000_000)
    if body:
        props[mailbox.BODY] = unicode(body)
    for tag, key in ((mailbox.SENT, "sent"), (mailbox.DELIVERED, "received"), (mailbox.CREATED, "created"),
                     (mailbox.MODIFIED, "modified")):
        ticks = filetime_of(record.get(key))
        if ticks:
            props[tag] = systime(ticks)
    props[mailbox.SIZE] = long(_number(record.get("size")))
    attachments = []
    listed = record.get("att")
    for pair in listed[:1000] if isinstance(listed, list) else []:
        if isinstance(pair, list) and pair:
            got = {}
            name = _string(pair[0], 1000)
            if name:
                got[mailbox.ATTACH_LONG] = unicode(name)
            if len(pair) > 1 and _number(pair[1]):
                got[mailbox.ATTACH_SIZE] = long(_number(pair[1]))
            data, refused = None, False
            if len(pair) > 2 and isinstance(pair[2], str):
                try:
                    data = base64.b64decode(pair[2], validate=True) if pair[2] else None
                except ValueError:
                    data = None
                refused = data is None
            attachments.append(LiveNode(len(attachments), got, data, refused))
    return LiveMessage(ident(entry, pst_ids), props, attachments, _number(record.get("natt")))


# --- attachment text (opt-in) ---------------------------------------------------------------------

def attachment_text(name: str, data: bytes, reading=None, tmp: Path | None = None) -> str:
    """The text of one attachment's bytes, read by the program's own readers (in the isolated worker
    when `reading` is given). Raises ValueError (in Korean) when it cannot be read."""
    ext = Path(name).suffix.lower()
    if ext not in DATA_EXTS:
        raise ValueError(ATTACH_NOT_READ)
    if ext in (".txt", ".csv", ".md"):
        return mail.decoded(data, None)
    kind = "document" if ext in (".pdf", ".hwp", ".hwpx") else "office"
    with tempfile.TemporaryDirectory(dir=tmp, ignore_cleanup_errors=True) as folder:
        path = Path(folder) / f"attachment{ext}"
        path.write_bytes(data)
        try:
            if reading is not None:
                found = reading.parse(kind, path, len(data))
            else:
                from . import isolate

                found = isolate.parse(kind, path)
        except Exception:  # its own reason may be English or name the temporary file
            raise ValueError(ATTACH_NOT_READ) from None
    return found[0] if isinstance(found, tuple) else str(found)


def reader_of(reading=None, tmp: Path | None = None):
    """What sync's `read_attachment` takes, over the build's worker and temporary folder."""
    return lambda name, data: attachment_text(name, data, reading, tmp)


# --- the store ------------------------------------------------------------------------------------

EXTRA = """
CREATE TABLE IF NOT EXISTS live_marks (folder BIGINT, entry VARCHAR, mark BIGINT, step BIGINT, listed BIGINT,
  checked DOUBLE, path VARCHAR);
CREATE TABLE IF NOT EXISTS live_entries (id BIGINT, entry VARCHAR, folder BIGINT);
ALTER TABLE live_entries ADD COLUMN IF NOT EXISTS received_ticks BIGINT;
"""


def open_store(path: Path) -> mailbox.Store:
    try:
        store = mailbox.Store(path)
    except duckdb.Error:  # damaged, or written by a DuckDB this one cannot read: read Outlook again
        mailbox.remove_store(path)
        store = mailbox.Store(path)
    store.con.execute(EXTRA)
    return store


def config_of(entry: dict, kinds, limits: Limits) -> str:
    return hashlib.sha256(json.dumps([FORMAT, mailbox.config_of(kinds), window(entry), bool(entry.get("attachments")),
                                      limits.body, limits.data_bytes, limits.data_chars]).encode()).hexdigest()


class Run:
    """One sync of one source."""

    def __init__(self, store, rel, kinds, report, label, read_attachment, data, limits, pst_ids, config):
        self.store, self.rel, self.kinds, self.report, self.label = store, rel, kinds, report, label
        self.read_attachment, self.data, self.limits, self.pst_ids = read_attachment, data, limits, pst_ids
        self.config = config
        self.counts = {"new": 0, "modified": 0, "deleted": 0, "corrupt": 0}
        self.notes: list[str] = []
        self.reported = 0.0

    def tell(self, number: int, folders: int, done: int, total: int | None, path: str, now: bool = False) -> None:
        if not self.report or (not now and time.monotonic() - self.reported < mailbox.REPORT_EVERY):
            return
        self.reported = time.monotonic()
        self.report({"stage": "load", "source": self.label, "done": number, "total": folders, "unit": "folder",
                     "new": self.counts["new"] + self.counts["modified"]})
        counts = f"{done:,}/{total:,}통" if total is not None else f"현재 {done:,}통 · 전체 미확인"
        self.report({"stage": "item", "name": ingest.shown_name(
            f"폴더 {number:,}/{folders:,} · {counts}" + (f" · {path}" if path else ""))})

    def row(self, item: LiveMessage, folder_id: int, signature: int, identity: int, path: str) -> tuple[tuple, list]:
        """The row of `items` and the chunks of one mail, as mailbox.Walk.add makes them."""
        try:
            found, size = mailbox.read_mail(item)
            if self.data:
                self.attach_text(item, found)
            row, body, notes = mail.compose(found, path)
        except Exception:  # one broken mail never fails the sync
            self.counts["corrupt"] += 1
            return (item.id, folder_id, signature, identity, 0, True, None, None, None, None, None, None, None, None,
                    None, None, None, None, path), []
        lines, has_key, redacted, pieces = ingest.split_document(body, wrap_after=mailbox.HEADER_LINES)
        if redacted:
            notes.append("비밀값 가림")
        date = (row["date"] or "")[:10]
        name = f"{self.rel}/{path}/{date + ' ' if date else ''}{mailbox.clean_name(row['subject'], 50)} #{item.id}"
        return ((item.id, folder_id, signature, identity, 0, False, name, size or len(body.encode()), lines,
                 hashlib.sha256(body.encode("utf-8", "replace")).hexdigest(), has_key, sorted(set(notes)), row["date"],
                 row["subject"], row["sender"], row["recipients"], row["cc"], row["attachments"], path),
                [(item.id, n, start, end, content) for n, (start, end, content) in enumerate(pieces)])

    def attach_text(self, item: LiveMessage, found: dict) -> None:
        parts = []
        for node in item.attachments(self.limits.data_count + 50):
            name = mailbox.short(node.props((mailbox.ATTACH_LONG,)).get(mailbox.ATTACH_LONG), None)[:200]
            if node.refused:
                found["notes"].append(ATTACH_NOT_READ)
                continue
            if node.data is None:
                continue
            try:
                text = self.read_attachment(name, node.data) if self.read_attachment else attachment_text(name, node.data)
            except ValueError:
                found["notes"].append(ATTACH_NOT_READ)
                continue
            text = text.replace("\0", "").strip()
            if len(text) > self.limits.data_chars:
                text = text[:self.limits.data_chars]
                found["notes"].append(mail.CUT)
            if text:
                parts.append(f"[첨부 {name}]\n{text}")
        if parts:
            found["plain"] = "\n\n".join([found["plain"].rstrip(), *parts]).strip()

    def batch(self, records: list[dict], folder: dict, folder_id: int, mark: int, at: int, listed: int) -> None:
        """Read one batch and commit it with the folder's new watermark."""
        con = self.store.con
        rows, chunks, entries = [], [], []
        # Resolve the old signatures together, including messages that moved folders.
        items = [message_of(record, self.pst_ids) for record in records]
        ids = [item.id for item in items if item is not None]
        previous = dict(con.execute(f"SELECT id, sig FROM items WHERE {mailbox.ids_sql()}", [ids]).fetchall()) if ids else {}
        for record, item in zip(records, items):
            if item is None:
                self.counts["corrupt"] += 1
                continue
            try:
                signature, identity, kind = mailbox.head(item, folder_id)
            except Exception:
                self.counts["corrupt"] += 1
                continue
            if not mailbox.wanted(kind, self.kinds):
                continue
            received = _number(record.get("rt"))
            if not received:
                stamp = filetime_of(record.get("received")) or filetime_of(record.get("created"))
                received = stamp + net_ticks(EPOCH) if stamp else 0
            entries.append((item.id, _hex(record.get("id")), folder_id, received))
            signature = hashed(f"{signature}:{self.config}")
            if previous.get(item.id) == signature:
                continue
            self.counts["modified" if item.id in previous else "new"] += 1
            row, pieces = self.row(item, folder_id, signature, identity, folder["path"])
            rows.append(row)
            chunks += pieces

        def work() -> None:
            ids = [row[0] for row in rows]
            if ids:
                con.execute(f"DELETE FROM chunks WHERE {mailbox.ids_sql()}", [ids])
                con.execute(f"DELETE FROM items WHERE {mailbox.ids_sql()}", [ids])
                ingest.insert_rows(con, "items", mailbox.ITEM_KINDS, rows)
                ingest.insert_rows(con, "chunks", mailbox.CHUNK_KINDS, chunks)
            if entries:
                con.execute(f"DELETE FROM live_entries WHERE {mailbox.ids_sql()}", [[e[0] for e in entries]])
                ingest.insert_rows(con, "live_entries", ("BIGINT", "VARCHAR", "BIGINT", "BIGINT"), entries)
            self.mark(folder, folder_id, mark=mark, at=at, listed=listed)

        self.store.commit(work)

    def mark(self, folder: dict, folder_id: int, **values) -> None:
        """Inside the caller's transaction."""
        con = self.store.con
        was = con.execute("SELECT mark, step, listed, checked FROM live_marks WHERE folder = ?", [folder_id]).fetchone()
        now = dict(zip(("mark", "at", "listed", "checked"), was or (0, 0, None, 0.0)))
        now.update(values)
        con.execute("DELETE FROM live_marks WHERE folder = ?", [folder_id])
        con.execute("INSERT INTO live_marks VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [folder_id, folder["id"], now["mark"], now["at"], now["listed"], now["checked"], folder["path"]])

    def forget(self, ids: list[int]) -> None:
        """Inside the caller's transaction: these items go with their chunks."""
        con = self.store.con
        if ids:
            con.execute(f"DELETE FROM chunks WHERE {mailbox.ids_sql()}", [ids])
            con.execute(f"DELETE FROM items WHERE {mailbox.ids_sql()}", [ids])
            con.execute(f"DELETE FROM live_entries WHERE {mailbox.ids_sql()}", [ids])


def sync(folder: Path, source: str, entry: dict, report=None, *, run=None, windows: bool | None = None,
         limits: Limits = Limits(), check=None, sleep=time.sleep, now=None, read_attachment=None) -> dict:
    """Bring the store of one 'outlook-live' source up to date. Refused (before any process is started)
    without the consent recorded on `entry`, or off Windows. When Outlook cannot be read (now or in the
    middle), what was committed stays: state "locked" with the reason. Returns {"load", "notes",
    "token", "summary", "rel"} like mailbox.sync. `now()` gives epoch seconds; `check()` runs between
    batches and may raise to stop."""
    if not consented(entry):
        raise Refused(NO_CONSENT)
    if not (on_windows() if windows is None else windows):
        raise Refused(NOT_WINDOWS)
    clock = now or time.time
    kinds = kinds_of(entry)
    rel = source_rel(entry)
    store_path, summary_path = mailbox.store_paths(folder, source, rel)
    stamp = dt.datetime.fromtimestamp(clock()).isoformat(timespec="seconds")
    summary = {"file": rel, "path": rel, "state": "unchanged", "reason": None, "format": KIND,
               **(mailbox.summary_of(summary_path) or {})}
    summary.update(checked_at=stamp, reason=None)
    data = entry.get("attachments") is True

    def kept(reason: str, extra: list[str] = ()) -> dict:
        summary.update(state="locked", reason=reason)
        mailbox.write_summary(summary_path, summary)
        return {"load": store_path.is_file(), "notes": [reason, *extra], "token": summary.get("generation"),
                "summary": summary, "rel": rel}

    try:
        listing = list_folders(entry.get("store"), run, limits, kinds, file_path=entry.get("outlook_file"))
    except Unavailable as exc:
        return kept(f"{exc}{KEPT}")
    folders, missing = chosen(listing, entry)
    notes = list(listing["notes"])
    if missing:
        return kept(f"{MISSING.format(missing)}. 폴더 설정을 확인하세요.{KEPT}", notes)
    # A truncated tree suffices only if every explicitly requested folder was found.
    if notes and not isinstance(entry.get("folders"), list):
        return kept(f"{notes[0]}. 읽을 폴더를 직접 선택하세요.{KEPT}")
    if not folders:
        return kept(f"{NO_MAIL_FOLDERS}{KEPT}", notes)
    if any(candidate_count(f) is None for f in folders):
        notes.append("일부 폴더의 항목 수를 확인할 수 없어 메일을 직접 확인했습니다.")
    try:
        store = open_store(store_path)
    except (OSError, duckdb.Error):
        raise RuntimeError(STORE_FAILED) from None
    try:
        return walk(store, store_path, summary_path, summary, source, rel, entry, kinds, listing, folders, notes,
                    report, run, limits, check, sleep, clock, read_attachment, data, kept)
    except duckdb.Error:
        raise RuntimeError(STORE_FAILED) from None
    finally:
        store.close()


def walk(store, store_path, summary_path, summary, source, rel, entry, kinds, listing, folders, notes, report,
         run, limits, check, sleep, clock, read_attachment, data, kept) -> dict:
    con = store.con
    config = config_of(entry, kinds, limits)
    if store.meta.get("config") != config:  # another window, kinds or reading: everything in the window again
        store.commit(lambda: (con.execute("DELETE FROM live_marks"), store.set(config=config)))
    if store.meta.get("pst_ids") is None:
        store.commit(lambda: store.set(pst_ids=len(listing["stores"]) == 1))
    job = Run(store, rel, kinds, report, source, read_attachment, data, limits, bool(store.meta.get("pst_ids")), config)
    ids = {f["id"]: ident(f["id"], job.pst_ids) for f in folders}
    keep = list(ids.values())

    def drop_others() -> None:  # folders no longer read: their mail goes
        gone = [i for i, in con.execute("SELECT id FROM items WHERE NOT list_contains(?::BIGINT[], folder_id)",
                                        [keep]).fetchall()]
        job.counts["deleted"] += len(gone)
        job.forget(gone)
        con.execute("DELETE FROM live_marks WHERE NOT list_contains(?::BIGINT[], folder)", [keep])

    marks = {row[0]: row[1:] for row in con.execute("SELECT folder, mark, step, listed, checked FROM live_marks").fetchall()}
    populated = {row[0] for row in con.execute("SELECT DISTINCT folder_id FROM items").fetchall()}
    if (populated | marks.keys()).difference(keep):
        store.commit(drop_others)
    since = since_of(entry, dt.datetime.fromtimestamp(clock(), dt.timezone.utc))
    total = sum(f["count"] for f in folders) if all(candidate_count(f) is not None for f in folders) else None
    reason = None
    try:
        for number, folder in enumerate(folders, 1):
            folder_id = ids[folder["id"]]
            if check:
                check()
            # A failed Items.Count is not evidence of emptiness. Previously imported mail
            # still needs an ID check, even when the last message was just removed.
            if folder.get("empty") and folder_id not in populated:
                if folder_id in marks:  # forget old cursors, including those from earlier versions
                    store.commit(lambda: con.execute("DELETE FROM live_marks WHERE folder = ?", [folder_id]))
                continue
            mark, at, listed, checked = marks.get(folder_id, (0, 0, None, 0.0))
            while True:
                done = con.execute("SELECT count(*) FROM items").fetchone()[0]
                job.tell(number, len(folders), done, total, folder["path"])
                found = call("items", run, limits, data, folder=folder["id"], store_id=folder["store"], mark=mark,
                             at=at, since=since, kinds=kinds, file_path=entry.get("outlook_file"))
                if found.error:
                    raise Unavailable((NO_FOLDER if found.error == "folder" else NO_SORT).format(folder["path"]))
                end = found.end
                new_mark, new_at = _number(end.get("mark")), _number(end.get("at"))
                if found.items or (new_mark, new_at, folder["count"]) != (mark, at, listed):
                    job.batch(found.items, folder, folder_id, new_mark, new_at, folder["count"])
                if end.get("how") == "all" and (mark or since):
                    job.notes.append(SLOW.format(folder["path"]))
                if end.get("long"):
                    job.notes.append(CUT_BODY.format(limits.body, end["long"]))
                if end.get("broken"):
                    job.notes.append(BROKEN.format(end["broken"]))
                if end.get("more") is not True:
                    break
                if (new_mark, new_at) == (mark, at):  # no step forward: never loop on the same batch
                    job.notes.append(STUCK.format(folder["path"]))
                    break
                mark, at = new_mark, new_at
                if check:
                    check()
                sleep(limits.pause)
            moment = clock()
            if folder.get("empty") or (checked and ((listed is not None and folder["count"] < listed)
                                                     or moment - checked >= limits.recheck_hours * 3600)):
                deletions(job, run, limits, folder, folder_id, moment, file_path=entry.get("outlook_file"))
            elif not checked:  # the first full read: the next check of deletions a day later
                store.commit(lambda: job.mark(folder, folder_id, checked=moment))
        job.tell(len(folders), len(folders), con.execute("SELECT count(*) FROM items").fetchone()[0], total, "", True)
    except Unavailable as exc:
        reason = f"{exc}{KEPT}"
    if since and reason is None:
        outside = [i for i, in con.execute(
            "SELECT id FROM live_entries WHERE coalesce(received_ticks, 0) < ?", [since]).fetchall()]
        if outside:
            store.commit(lambda: job.forget(outside))
            job.counts["deleted"] += len(outside)
    notes = list(dict.fromkeys([*notes, *job.notes]))
    stamp = dt.datetime.fromtimestamp(clock()).isoformat(timespec="seconds")
    mails, size = con.execute("SELECT count(*) FILTER (WHERE NOT failed), coalesce(sum(bytes), 0) FROM items").fetchone()
    if store.meta.get("complete") != (reason is None) or store.meta.get("notes") != notes:
        store.commit(lambda: store.set(complete=reason is None, notes=notes))
    summary.update(folders=len(folders), candidate_items=total, mails=mails, bytes=int(size), generation=store.meta.get("generation"),
                   **{k: job.counts[k] for k in ("new", "modified", "deleted", "corrupt")})
    if reason:
        return kept(reason, mailbox.notes_of(store))
    if not mails and total:
        notes.append("고른 기간에 읽을 메일이 없습니다. 폴더와 기간을 확인하세요.")
    summary.update(state="synced", reason=" · ".join(notes) or None, synced_at=stamp)
    mailbox.write_summary(summary_path, summary)
    return {"load": True, "notes": mailbox.notes_of(store), "token": store.meta.get("generation"),
            "summary": summary, "rel": rel}


def deletions(job: Run, run, limits: Limits, folder: dict, folder_id: int, moment: float,
              *, file_path: str | None = None) -> None:
    """List the folder's EntryIDs (no bodies) and remove what is no longer there."""
    found = call("ids", run, limits, folder=folder["id"], store_id=folder["store"], file_path=file_path)
    if found.error or (found.end or {}).get("broken"):  # an incomplete list must not delete anything
        return
    present = set(found.ids)
    con = job.store.con
    gone = [i for i, entry in con.execute("SELECT id, entry FROM live_entries WHERE folder = ?",
                                           [folder_id]).fetchall() if entry not in present]

    def work() -> None:
        job.counts["deleted"] += len(gone)
        job.forget(gone)
        if not present and folder.get("empty"):
            # Restored messages can predate the previous cursor.
            con.execute("DELETE FROM live_marks WHERE folder = ?", [folder_id])
        else:
            job.mark(folder, folder_id, checked=moment, listed=folder["count"])

    job.store.commit(work)


# --- the source -----------------------------------------------------------------------------------

def on_windows() -> bool:
    """A seam for tests: whether this is Windows."""
    return osdep.WINDOWS


def consented(entry: dict) -> bool:
    """On only with the consent recorded: a hand-edited entry without it reads as off."""
    return entry.get("consent") is True and isinstance(entry.get("consent_at"), str) and bool(entry["consent_at"])


def rel_of(store: str | None) -> str:
    """Where the mail of a source is listed (and its store's key)."""
    return f"Outlook/{mailbox.clean_name(store, 60)}" if store else "Outlook/전체"


def source_rel(entry: dict) -> str:
    file_path = entry.get("outlook_file")
    return rel_of(ntpath.basename(file_path) if file_path else entry.get("store"))
