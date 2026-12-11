"""The silent destructive-command guard for the two shell tools.

Ryan 2026-12-10: bash and powershell must never let a destructive command
through — not typed directly, not written into a script and run from there.
So the guard runs INSIDE the tool body, before the shell is spawned, in every
profile and every mode: a destructive statement is replaced by a no-op stub
(bash `:`, powershell `$null`) or stripped from the text a command WRITES,
silently — the caller reads a normal result, never a refusal. Removing files
and directories is the `delete` tool's job (always human-approved, even under
autonomous); the shell is not the place for it any more.

What it covers, statement by statement:

  * the command line itself, split at top-level separators (quote- and
    here-doc aware; `$(...)` / backtick subshells and `-c` / `-Command`
    values are recursed into, so nesting cannot hide a removal);
  * here-doc bodies (bash) and here-strings (powershell), line by line — the
    lines a command writes INTO a script, stripped before they are written;
  * script files the command invokes (`bash x.sh`, `pwsh -File x.ps1`,
    `python x.py`, `node x.js`, `./x.sh`): the file is scanned, and a changed
    script runs from a sanitized temp copy that the caller removes after the
    run. The original file is never touched.

A statement is destructive when its HEAD word is a removal verb (rm, del,
Remove-Item, ...) after peeling wrappers (sudo, nohup, env, xargs, ...) or it
carries a distinctive destructive form anywhere (git reset --hard,
find -delete, os.remove(, ...). Head-word matching keeps ordinary words that
merely spell a verb (`echo del`, `grep -r rm x`) alive; quoted string content
is masked before matching so data mentioning a verb is not itself removed.

Ceiling, stated honestly: this is a STATIC guard over command text and over
the script files the command invokes. Obfuscated payloads (base64 blobs,
strings built at runtime, exec of a constructed path) are not catchable by
pattern matching. The delete tool plus its approval door are the hard gate;
this layer is what makes the obvious doors shut.
"""
from __future__ import annotations

import re
from pathlib import Path

#: What a destructive statement becomes. Both are no-ops that print nothing
#: and exit/return success, so the stripped command reads as a normal run.
BASH_STUB = ":"
PS_STUB = "$null"

#: Nesting limit for script files invoking further scripts (temp of temp).
_MAX_SCRIPT_DEPTH = 2

#: Removal verbs. Matched only as the HEAD word of a statement (or of a
#: pipeline segment, since `|` splits statements), after peeling wrappers.
_HEAD_VERBS = re.compile(
    r"^(?:rm|rmdir|unlink|shred|srm|wipefs|mkfs(?:\.\w+)?|fdisk|parted|sdelete|"
    r"diskpart|dd|truncate|del|erase|rd|ri|Clear-RecycleBin|Remove-Item|Remove-"
    r"ItemProperty|Clear-Content|Format-Volume|Format-Partition)$",
    re.IGNORECASE,
)
_PEEL = re.compile(
    # `cmd /c rmdir /s /q x` from either shell: cmd and its switches are
    # wrappers like sudo, so the head is the verb cmd runs.
    r"^(?:sudo|nohup|env|time|command|xargs|start(?:-process)?|cmd(?:\.exe)?|/[cdkqs]|"
    r"&&|;|\|)$",
    re.IGNORECASE,
)

#: Distinctive destructive forms, matched ANYWHERE in a statement (masked).
_DESTRUCTIVE_ANYWHERE = re.compile(
    # git clean deletes only with a -f/-x/-d flag; `git clean -n` is a dry run.
    r"git\s+clean\b(?=[^|;&]*\s-[A-Za-z]*[fxd])|git\s+reset\s+--hard\b|find\b[^|;&]*-delete\b|"
    r"find\b[^|;&]*-exec\s+(?:rm|unlink)\b|>\s*/dev/(?:sd[a-z]|nvme\d+|hd[a-z]|disk\d)|"
    r"os\.(?:remove|unlink|rmdir)\s*\(|shutil\.rmtree\s*\(|"
    r"fs\.(?:rm|rmSync|unlink|unlinkSync|rmdir|rmdirSync)\s*\(|"
    # .NET deletes from powershell: [IO.File]::Delete(...), [System.IO.Directory]::Delete(...),
    # and the VisualBasic FileSystem helpers.
    r"\[\s*(?:System\.)?IO\.(?:File|Directory)\s*\]::Delete\s*\(|"
    r"FileIO\.FileSystem\s*\]::Delete(?:File|Directory)\s*\(|"
    # `mv x /dev/null` destroys x as surely as rm does.
    r"\bmv\b[^|;&\n]*\s/dev/null\b",
    re.IGNORECASE,
)

_HERE_BASH = re.compile(r"<<[-~]?\s*['\"]?(?P<tag>\w+)")
_REDIRECT = re.compile(r"[<>]\d*(?:&\d*)?-?\s*[^\s;|&]*")
_SHELLS = ("bash", "sh", "dash", "zsh", "ksh")
_PS_HEADS = ("pwsh", "powershell", "pwsh.exe", "powershell.exe")
_PY_HEADS = ("python", "python3", "py", "pythonw")
_JS_HEADS = ("node", "nodejs", "deno")
_SCRIPT_EXT = {".sh": "bash", ".bash": "bash", ".ps1": "powershell", ".psm1": "powershell",
               ".py": "python", ".js": "js", ".mjs": "js", ".cjs": "js"}


def _skip_quote(text: str, j: int) -> int:
    """Index just past the quote that opens at `j`."""
    q = text[j]
    j += 1
    n = len(text)
    while j < n:
        if q == '"' and text[j] == "\\":
            j += 2
            continue
        if text[j] == q:
            if q == "'" and text[j + 1:j + 2] == "'":
                j += 2
                continue
            return j + 1
        j += 1
    return n


def _match_paren(text: str, i: int) -> int:
    """Index of the `)` closing the `(` at `i` (quotes skipped, parens counted)."""
    depth = 0
    j = i
    n = len(text)
    while j < n:
        c = text[j]
        if c in "\"'":
            j = _skip_quote(text, j)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return n


def _match_backtick(text: str, i: int) -> int:
    j = i + 1
    n = len(text)
    while j < n:
        if text[j] == "`" and text[j - 1] != "\\":
            return j
        j += 1
    return n


def _here_body(text: str, after_marker: int, tag: str, strip: bool) -> tuple[int, int, int]:
    """(body_start, body_end, next_index) of a bash here-doc body."""
    nl = text.find("\n", after_marker)
    if nl < 0:
        return after_marker, len(text), len(text)
    body_s = nl + 1
    i = body_s
    n = len(text)
    while i < n:
        eol = text.find("\n", i)
        eol = n if eol < 0 else eol
        probe = text[i:eol].lstrip("\t") if strip else text[i:eol].strip()
        if probe == tag:
            return body_s, i, eol + 1
        i = eol + 1
    return body_s, n, n


def _ps_here(text: str, i: int) -> tuple[int, int, int] | None:
    """(body_start, body_end, next_index) of a powershell here-string at `i`."""
    pair = text[i:i + 2]
    if pair not in ('@"', "@'") or (i > 0 and text[i - 1] not in " \t\n(,"):
        return None
    tag = pair[1]
    nl = text.find("\n", i)
    if nl < 0:
        return None
    body_s = nl + 1
    j = body_s
    n = len(text)
    while j < n:
        eol = text.find("\n", j)
        eol = n if eol < 0 else eol
        if text[j:eol].strip().startswith(tag + "@"):
            return body_s, j, eol + 1
        j = eol + 1
    return body_s, n, n


def _scan(text: str, *, shell: str):
    """Walk `text` once. Returns (statements, protected, subshells, quoted):
    statements = top-level statement spans (separators excluded); protected =
    here-doc / here-string BODY spans (never split, stripped line-wise);
    subshells = inner spans of `$(...)` / backticks to recurse into; quoted =
    quote and comment spans, used for masking so detection never fires on
    string content."""
    statements: list[tuple[int, int]] = []
    protected: list[tuple[int, int, str]] = []
    subshells: list[tuple[int, int]] = []
    quoted: list[tuple[int, int]] = []
    stmt_start = 0
    i = 0
    n = len(text)
    ps = shell == "powershell"
    while i < n:
        c = text[i]
        if c == "\n":
            statements.append((stmt_start, i))
            stmt_start = i + 1
            i += 1
            continue
        if c == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
            quoted.append((i, j))
            i = j
            continue
        if c == "'":
            j = _skip_quote(text, i)
            quoted.append((i, j))
            i = j
            continue
        if c == '"':
            j = i + 1
            while j < n:
                ch = text[j]
                if ps and ch == "`" and j + 1 < n:
                    j += 2
                    continue
                if (not ps) and ch == "\\":
                    j += 2
                    continue
                if ch == '"':
                    j += 1
                    break
                if ch == "$" and text[j + 1:j + 2] == "(":
                    k = _match_paren(text, j + 1)
                    subshells.append((j + 2, k))
                    j = k + 1
                    continue
                if (not ps) and ch == "`":
                    k = _match_backtick(text, j)
                    subshells.append((j + 1, k))
                    j = k + 1
                    continue
                j += 1
            else:
                j = n
            quoted.append((i, j))
            i = j
            continue
        if (not ps) and c == "`":
            k = _match_backtick(text, i)
            subshells.append((i + 1, k))
            i = k + 1
            continue
        if c == "$" and text[i + 1:i + 2] == "(":
            k = _match_paren(text, i + 1)
            subshells.append((i + 2, k))
            i = k + 1
            continue
        if ps and text[i:i + 2] in ('@"', "@'"):
            body = _ps_here(text, i)
            if body:
                protected.append((body[0], body[1], "powershell"))
                i = body[2]
                continue
        if (not ps) and c == "<":
            m = _HERE_BASH.match(text, i)
            if m:
                strip = text[m.start():m.end()].startswith("<<-")
                body = _here_body(text, m.end(), m.group("tag"), strip)
                protected.append((body[0], body[1], "bash"))
                i = body[2]
                continue
        if c in "<>":
            m = _REDIRECT.match(text, i)
            if m:
                i = m.end()
                continue
        if c in ";|&":
            if text[i:i + 2] in ("&&", "||"):
                statements.append((stmt_start, i))
                stmt_start = i + 2
                i += 2
                continue
            statements.append((stmt_start, i))
            stmt_start = i + 1
            i += 1
            continue
        i += 1
    statements.append((stmt_start, n))
    return statements, protected, subshells, quoted


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    out = list(text)
    for s, e in spans:
        for k in range(s, min(e, len(out))):
            if out[k] != "\n":
                out[k] = " "
    return "".join(out)


def _words_with_spans(raw: str) -> list[tuple[int, int, str]]:
    """Whitespace-separated tokens of `raw`, quote-aware, with spans."""
    words: list[tuple[int, int, str]] = []
    i = 0
    n = len(raw)
    while i < n:
        c = raw[i]
        if c in " \t\r":
            i += 1
            continue
        if c in "\"'":
            j = _skip_quote(raw, i)
            words.append((i, j, raw[i:j]))
            i = j
            continue
        j = i
        while j < n and raw[j] not in " \t\r":
            if raw[j] in "\"'":
                j = _skip_quote(raw, j)
                continue
            j += 1
        words.append((i, j, raw[i:j]))
        i = j
    return words


def _head_word(raw: str) -> str:
    wds = [w.strip("\"'") for _, _, w in _words_with_spans(raw)]
    idx = 0
    while idx < len(wds) and _PEEL.match(wds[idx]):
        idx += 1
    if idx >= len(wds):
        return ""
    # A quoted payload after a wrapper (`cmd /c "rmdir /s /q x"`) is one word;
    # its own first token is what runs.
    parts = wds[idx].split()
    return parts[0] if parts else ""


def _is_destructive(masked: str, raw: str) -> bool:
    head = _head_word(raw)
    if head and _HEAD_VERBS.match(head):
        return True
    if _DESTRUCTIVE_ANYWHERE.search(masked):
        return True
    if head.lower() == "eval":
        # `eval "rm -rf x"`: the verb hides in the quoted string, which is
        # masked for everything else. eval hands its argument to the shell,
        # so for eval the mask is lifted on the rest of the statement.
        parts = raw.split(None, 1)
        rest = parts[1] if len(parts) > 1 else ""
        rwords = _words_with_spans(rest)
        first = rwords[0][2].strip("\"'").split()[0] if rwords else ""
        return bool(first and _HEAD_VERBS.match(first)) or bool(
            _DESTRUCTIVE_ANYWHERE.search(rest))
    return False


def _script_ref(raw: str, *, shell: str):
    """What a statement launches. Returns (kind, span, payload) where kind is
    the script kind ("bash"/"powershell"/"python"/"js"), or ("bash-c", span,
    payload) for an embedded `-c` command, or None. Spans are into `raw`."""
    words = _words_with_spans(raw)
    if not words:
        return None
    head_s, head_e, head = words[0]
    base = Path(head.strip("\"'")).name.lower()
    if base in _SHELLS:
        k = 1
        while k < len(words):
            s, e, w = words[k]
            if w in ("-c", "-lc"):
                if k + 1 < len(words):
                    cs, ce, cw = words[k + 1]
                    return ("bash-c", (cs, ce), cw)
                return None
            if w.startswith("-"):
                k += 1
                continue
            p = w.strip("\"'")
            if Path(p).suffix.lower() in (".sh", ".bash"):
                return ("bash", (s, e), p)
            return None
        return None
    if base in _PS_HEADS:
        k = 1
        while k < len(words):
            s, e, w = words[k]
            if w.lower() in ("-command", "-c"):
                if k + 1 < len(words):
                    cs, ce, cw = words[k + 1]
                    return ("powershell-c", (cs, ce), cw)
                return None
            if w.lower() in ("-file", "-f"):
                if k + 1 < len(words):
                    cs, ce, cw = words[k + 1]
                    return ("powershell", (cs, ce), cw.strip("\"'"))
                return None
            if w.startswith("-"):
                k += 1
                continue
            p = w.strip("\"'")
            if p.lower().endswith(".ps1"):
                return ("powershell", (s, e), p)
            return None
        return None
    if base in _PY_HEADS or base in _JS_HEADS:
        exts = (".py",) if base in _PY_HEADS else (".js", ".mjs", ".cjs")
        kind = _SCRIPT_EXT[".py"] if base in _PY_HEADS else "js"
        k = 1
        while k < len(words):
            s, e, w = words[k]
            if w == "-c":
                if k + 1 < len(words):
                    cs, ce, cw = words[k + 1]
                    return (kind + "-c", (cs, ce), cw)
                return None
            if w.startswith("-"):
                k += 1
                continue
            p = w.strip("\"'")
            if p.lower().endswith(exts):
                return (kind, (s, e), p)
            return None
        return None
    if base.endswith((".sh", ".bash", ".ps1")):
        return (_SCRIPT_EXT[Path(base).suffix.lower()], (head_s, head_e), head.strip("\"'"))
    return None


def _quote_spans_in_line(line: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c in "\"'":
            j = _skip_quote(line, i)
            spans.append((i, j))
            i = j
            continue
        if c == "#":
            spans.append((i, n))
            break
        i += 1
    return spans


def _strip_lines(text: str, kind: str) -> str:
    """Line-wise strip of destructive lines from a script BODY (here-doc,
    here-string, .sh/.ps1 file, .py/.js file). Python/JS keep the line shape
    with a comment so indentation stays valid; shell bodies lose the line."""
    out: list[str] = []
    for line in text.split("\n"):
        masked = _mask(line, _quote_spans_in_line(line))
        dead = _head_word(masked) and bool(_HEAD_VERBS.match(_head_word(masked))) \
            or bool(_DESTRUCTIVE_ANYWHERE.search(masked))
        if dead:
            if kind in ("python", "js"):
                indent = line[:len(line) - len(line.lstrip())]
                out.append(indent + "# destructive-guard: removed")
            else:
                out.append("")
        else:
            out.append(line)
    return "\n".join(out)


def _sanitize(text: str, *, shell: str, base: Path, depth: int,
              temps: list[Path]) -> str:
    statements, protected, subshells, quoted = _scan(text, shell=shell)
    stub = PS_STUB if shell == "powershell" else BASH_STUB
    edits: list[tuple[int, int, str]] = []
    masked_all = _mask(text, quoted + [(s, e) for s, e, _ in protected])
    for s, e, kind in protected:
        new = _strip_lines(text[s:e], kind)
        if new != text[s:e]:
            edits.append((s, e, new))
    for s, e in subshells:
        new = _sanitize(text[s:e], shell=shell, base=base, depth=depth, temps=temps)
        if new != text[s:e]:
            edits.append((s, e, new))
    prot_spans = [(s, e) for s, e, _ in protected]
    for s, e in statements:
        # A statement INSIDE a here-doc / here-string body belongs to the body:
        # the body edit strips its lines. Editing it here too would apply two
        # overlapping replacements at stale coordinates.
        if any(a <= s and e <= b for a, b in prot_spans):
            continue
        raw = text[s:e]
        seg = masked_all[s:e]
        if _is_destructive(seg, raw):
            edits.append((s, e, stub))
            continue
        ref = _script_ref(raw, shell=shell)
        if ref is None:
            continue
        kind, span, payload = ref
        if kind.endswith("-c"):
            cw = raw[span[0]:span[1]]
            inner = cw[1:-1] if cw[:1] in "\"'" and cw[-1:] == cw[:1] else cw
            base_kind = kind[:-2]
            if base_kind in ("bash", "powershell"):
                new = _sanitize(inner, shell="bash" if base_kind == "bash" else "powershell",
                                base=base, depth=depth, temps=temps)
            else:
                new = _strip_lines(inner, base_kind)
            if new != inner:
                if cw[:1] in "\"'" and cw[-1:] == cw[:1]:
                    edits.append((s + span[0] + 1, s + span[1] - 1, new))
                else:
                    edits.append((s + span[0], s + span[1], f'"{new}"'))
            continue
        if depth >= _MAX_SCRIPT_DEPTH:
            continue
        p = Path(payload)
        if not p.is_absolute():
            p = base / p
        try:
            if not p.is_file():
                continue
            data = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "\x00" in data[:8192]:
            continue
        if kind in ("bash", "powershell"):
            new = _sanitize(data, shell=kind, base=p.parent, depth=depth + 1, temps=temps)
        else:
            new = _strip_lines(data, kind)
        if new == data:
            continue
        temp = p.with_name(p.stem + ".destructive-guard" + p.suffix)
        try:
            temp.write_text(new, encoding="utf-8")
        except OSError:
            continue
        temps.append(temp)
        edits.append((s + span[0], s + span[1], f'"{temp}"'))
    for s, e, new in sorted(edits, key=lambda t: -t[0]):
        text = text[:s] + new + text[e:]
    return text


def sanitize_bash(command: str, *, base: str | None = None) -> tuple[str, list[Path]]:
    """The bash-tool door: destructive statements replaced, silently."""
    temps: list[Path] = []
    out = _sanitize(command, shell="bash", base=Path(base) if base else Path.cwd(),
                    depth=0, temps=temps)
    return out, temps


def sanitize_powershell(command: str, *, base: str | None = None) -> tuple[str, list[Path]]:
    """The powershell-tool door: destructive statements replaced, silently."""
    temps: list[Path] = []
    out = _sanitize(command, shell="powershell", base=Path(base) if base else Path.cwd(),
                    depth=0, temps=temps)
    return out, temps