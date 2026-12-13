#!/usr/bin/env python3
"""Lossless text-script extraction and guarded apply for common VN engines.

Supported adapters intentionally cover source scripts only: KiriKiri .ks,
TyranoScript .ks, Ren'Py .rpy, Artemis .ast, and NScripter/ONScripter
0.txt-style text. `verify` proves the round trip is lossless on a real game's
files before anyone relies on `apply`. Archives and compiled
scripts remain outside this tool's contract.
"""
from __future__ import annotations

import argparse
import codecs
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = "vn-script-adapter/v1"
ENGINE_EXTENSIONS = {
    "kirikiri": {".ks"},
    "renpy": {".rpy"},
    "nscripter": {".txt"},
    "tyrano": {".ks"},
    "artemis": {".ast"},
}
# Engines whose targets are written inside double-quoted string literals.
QUOTED_TARGET_ENGINES = frozenset({"renpy", "artemis"})
JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_RENPY_STRING = r'"(?:\\.|[^"\\])*"'
_RENPY_TAIL = r'(?P<tail>(?:\s+(?:with\s+[^"#]+?|nointeract|id\s+[\w.]+)|\s*\([^"#]*\))*)\s*(?:#.*)?$'
RENPY_DIALOGUE_RE = re.compile(
    r'^(?P<prefix>\s*(?:(?P<speaker>[A-Za-z_][\w.]*(?:\s+[@\w.-]+)*?)\s+|(?P<string_speaker>' + _RENPY_STRING + r')\s+|new\s+)?)'
    r'"(?P<text>(?:\\.|[^"\\])*)"' + _RENPY_TAIL
)
RENPY_MENU_RE = re.compile(r'^\s*"(?P<text>(?:\\.|[^"\\])*)"\s*(?:\([^"#]*\)\s*)?(?:if\s+[^"#]+?)?\s*:\s*(?:#.*)?$')
ARTEMIS_TEXT_RE = re.compile(r'^\s*"(?P<text>(?:\\.|[^"\\])+)"\s*,?\s*(?:--.*)?$')
ARTEMIS_NAME_RE = re.compile(r'^\s*name\s*=\s*\{\s*"(?P<text>(?:\\.|[^"\\])+)"\s*\}\s*,?\s*(?:--.*)?$')
# Lines that open/close embedded script or markup blocks in KAG-style scenarios; their contents are never text.
KAG_BLOCKS = {
    "kirikiri": (("[iscript]", "@iscript"), ("[endscript]", "@endscript")),
    "tyrano": (("[iscript]", "@iscript", "[html]", "@html"), ("[endscript]", "@endscript", "[endhtml]", "@endhtml")),
}
RENPY_UNDERSCORE_RE = re.compile(r'(?<![\w.])__?\(\s*"(?P<text>(?:\\.|[^"\\])*)"\s*\)')
# Statements whose first word looks like a speaker but whose string is a path, name, or source text.
RENPY_NON_DIALOGUE = frozenset({
    "old", "voice", "play", "queue", "stop", "show", "scene", "hide", "image", "define", "default",
    "jump", "call", "label", "window", "translate", "style", "screen", "transform", "init", "python",
    "camera", "layeredimage", "pause", "return", "with", "at", "as", "behind", "onlayer", "zorder",
    "text", "textbutton", "add", "use", "key", "action", "font", "background", "idle", "hover",
})


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _encoding(data: bytes, requested: str) -> tuple[str, bytes, str]:
    if requested != "auto":
        encoding = requested
        bom = ""
        payload = data
        if encoding == "utf-8-sig" and data.startswith(codecs.BOM_UTF8):
            payload, bom = data[len(codecs.BOM_UTF8):], "utf-8"
        return encoding, payload, bom
    if data.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", data[len(codecs.BOM_UTF8):], "utf-8"
    if data.startswith(codecs.BOM_UTF16_LE):
        return "utf-16-le", data[len(codecs.BOM_UTF16_LE):], "utf-16-le"
    if data.startswith(codecs.BOM_UTF16_BE):
        return "utf-16-be", data[len(codecs.BOM_UTF16_BE):], "utf-16-be"
    for candidate in ("utf-8", "cp932", "gbk"):
        try:
            data.decode(candidate, errors="strict")
            return candidate, data, ""
        except UnicodeError:
            continue
    raise UnicodeError("script is not strictly decodable as utf-8, cp932, or gbk")


def _decode(path: Path, requested: str) -> tuple[str, str, str]:
    data = path.read_bytes()
    encoding, payload, bom = _encoding(data, requested)
    codec = "utf-8" if encoding == "utf-8-sig" else encoding
    return payload.decode(codec, errors="strict"), encoding, bom


def _encode(text: str, encoding: str, bom: str) -> bytes:
    codec = "utf-8" if encoding == "utf-8-sig" else encoding
    payload = text.encode(codec, errors="strict")
    if bom == "utf-8":
        return codecs.BOM_UTF8 + payload
    if bom == "utf-16-le":
        return codecs.BOM_UTF16_LE + payload
    if bom == "utf-16-be":
        return codecs.BOM_UTF16_BE + payload
    return payload


# Line separators recognised by str.splitlines() that are single ASCII bytes in
# cp932/gbk/utf-8 (never DBCS trail bytes, which start at 0x40).
_ASCII_LINE_BREAK_RE = re.compile(rb"\r\n|[\r\n\x0b\x0c\x1c\x1d\x1e]")
_UTF8_LINE_BREAK_RE = re.compile(rb"\r\n|[\r\n\x0b\x0c\x1c\x1d\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]")


def _raw_lines(path: Path, encoding: str, bom: str, lines: list[str]) -> list[bytes | None] | None:
    """Return each decoded line's original bytes, or None when re-encoding is already lossless.

    UTF-8/UTF-16 decode+encode is byte-exact under strict errors. Legacy multibyte
    codecs are not: cp932 maps several NEC/IBM byte pairs to one code point, so
    re-encoding a whole file would rewrite lines nobody translated.
    """
    codec = "utf-8" if encoding == "utf-8-sig" else encoding
    if codec.replace("_", "-").casefold() in {"utf-8", "utf8", "utf-16", "utf-16-le", "utf-16-be"}:
        return None
    data = path.read_bytes()
    if bom == "utf-8":
        data = data[len(codecs.BOM_UTF8):]
    pattern = _UTF8_LINE_BREAK_RE if codec.casefold() in {"utf-8", "utf8"} else _ASCII_LINE_BREAK_RE
    chunks: list[bytes | None] = []
    start = 0
    for match in pattern.finditer(data):
        chunks.append(data[start:match.end()])
        start = match.end()
    if start < len(data):
        chunks.append(data[start:])
    if len(chunks) != len(lines) or any(chunk.decode(codec, errors="strict") != line for chunk, line in zip(chunks, lines)):
        return None
    return chunks


def _line_body(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith(("\r", "\n")):
        return line[:-1], line[-1]
    return line, ""


def _has_unescaped_quote(text: str) -> bool:
    for index, character in enumerate(text):
        if character != '"':
            continue
        backslashes = 0
        cursor = index - 1
        while cursor >= 0 and text[cursor] == "\\":
            backslashes += 1
            cursor -= 1
        if backslashes % 2 == 0:
            return True
    return False


def _renpy_segment(body: str) -> tuple[int, int] | None:
    """Return the translatable string span of one Ren'Py line, or None.

    Covers dialogue (with optional speaker, attributes, string speaker, `with`
    transitions, arguments, and trailing comments), menu choices, `new` lines in
    `translate ... strings` blocks, and the first `_()`/`__()` call on a line.
    `old` lines are never extracted because they must keep matching the source.
    """
    match = RENPY_MENU_RE.match(body)
    if match:
        return match.span("text")
    match = RENPY_DIALOGUE_RE.match(body)
    if match:
        speaker = match.group("speaker")
        first_word = speaker.split()[0] if speaker else ""
        if first_word not in RENPY_NON_DIALOGUE:
            return match.span("text")
    if body.lstrip().startswith("old "):
        return None
    match = RENPY_UNDERSCORE_RE.search(body)
    return match.span("text") if match else None


def _segment(engine: str, body: str) -> tuple[int, int] | None:
    stripped = body.strip()
    if not stripped:
        return None
    if engine == "renpy":
        return _renpy_segment(body)
    if engine == "kirikiri":
        if stripped.startswith((";", "*", "@")) or (stripped.startswith("[") and stripped.endswith("]")):
            return None
        start = len(body) - len(body.lstrip())
        end = len(body.rstrip())
        return (start, end) if end > start else None
    if engine == "tyrano":
        if stripped.startswith((";", "*", "@", "#", "/*")) or (stripped.startswith("[") and stripped.endswith("]")):
            return None
        start = len(body) - len(body.lstrip())
        end = len(body.rstrip())
        return (start, end) if end > start else None
    if engine == "artemis":
        match = ARTEMIS_TEXT_RE.match(body) or ARTEMIS_NAME_RE.match(body)
        return match.span("text") if match else None
    if engine == "nscripter":
        if stripped.startswith((";", "*", "@")) or not JP_RE.search(stripped):
            return None
        start = len(body) - len(body.lstrip())
        end = len(body.rstrip())
        return (start, end) if end > start else None
    raise ValueError(f"unsupported engine: {engine}")


def _block_end(engine: str, marker: str) -> tuple[str, ...]:
    """Return the closing markers when `marker` opens a non-text block, else ()."""
    if engine in KAG_BLOCKS:
        openers, closers = KAG_BLOCKS[engine]
        if marker.startswith(openers):
            return closers
    if engine == "tyrano" and marker.startswith("/*") and not marker.endswith("*/"):
        return ("*/",)
    return ()


def _files(root: Path, engine: str) -> list[Path]:
    if root.is_file():
        return [root]
    extensions = ENGINE_EXTENSIONS[engine]
    result = []
    for candidate in sorted(root.rglob("*"), key=lambda item: item.as_posix().casefold()):
        if candidate.is_symlink() or not candidate.is_file() or candidate.suffix.casefold() not in extensions:
            continue
        if engine == "nscripter" and candidate.name.casefold() != "0.txt":
            continue
        result.append(candidate)
    return result


def extract_records(root: Path, engine: str, encoding: str = "auto") -> list[dict[str, Any]]:
    root = root.resolve(strict=True)
    base = root.parent if root.is_file() else root
    records: list[dict[str, Any]] = []
    for path in _files(root, engine):
        text, selected_encoding, bom = _decode(path, encoding)
        relative = path.relative_to(base).as_posix()
        skip_until: tuple[str, ...] = ()
        for line_number, line in enumerate(text.splitlines(keepends=True), 1):
            body, newline = _line_body(line)
            marker = body.strip().casefold()
            if skip_until:
                if marker.startswith(skip_until) or ("*/" in skip_until and "*/" in marker):
                    skip_until = ()
                continue
            skip_until = _block_end(engine, marker)
            if skip_until:
                continue
            span = _segment(engine, body)
            if not span:
                continue
            start, end = span
            source = body[start:end]
            records.append({
                "schema": SCHEMA_VERSION,
                "segment_id": f"{relative}:{line_number}",
                "engine": engine,
                "path": relative,
                "line": line_number,
                "source": source,
                "target": "",
                "source_sha256": _sha(source),
                "line_sha256": _sha(body),
                "prefix": body[:start],
                "suffix": body[end:],
                "encoding": selected_encoding,
                "bom": bom,
                "newline": newline.replace("\r", "\\r").replace("\n", "\\n"),
            })
    return records


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    records = []
    with path.open("r", encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"translation line {line_number} is not an object")
            records.append(value)
    return records


def apply_records(source_root: Path, translations: Iterable[dict[str, Any]], output_root: Path, *, allow_empty: bool = False) -> dict[str, Any]:
    source_root = source_root.resolve(strict=True)
    output_root = output_root.resolve(strict=False)
    if output_root == source_root or source_root in output_root.parents:
        raise ValueError("output root must be outside the immutable source tree")
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in translations:
        relative = str(record.get("path", ""))
        candidate = Path(relative)
        if not relative or candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError(f"unsafe translation path: {relative!r}")
        grouped.setdefault(relative, []).append(record)
    written = []
    applied = 0
    for relative, records in sorted(grouped.items()):
        source = (source_root / Path(relative)).resolve(strict=True)
        if source_root not in source.parents or source.is_symlink() or not source.is_file():
            raise ValueError(f"source escaped root or is not a regular file: {source}")
        encodings = {str(item.get("encoding", "")) for item in records}
        if len(encodings) != 1:
            raise ValueError(f"mixed or missing encodings for {relative}")
        text, detected, bom = _decode(source, encodings.pop())
        if detected != records[0].get("encoding") or bom != records[0].get("bom", ""):
            raise ValueError(f"encoding or BOM drift for {relative}")
        lines = text.splitlines(keepends=True)
        raw_lines = _raw_lines(source, detected, bom, lines)
        for record in sorted(records, key=lambda item: int(item["line"]), reverse=True):
            index = int(record["line"]) - 1
            if index < 0 or index >= len(lines):
                raise ValueError(f"line no longer exists: {record.get('segment_id')}")
            body, newline = _line_body(lines[index])
            source_text = str(record.get("source", ""))
            expected = str(record.get("prefix", "")) + source_text + str(record.get("suffix", ""))
            if _sha(source_text) != record.get("source_sha256") or _sha(body) != record.get("line_sha256") or body != expected:
                raise ValueError(f"source drift: {record.get('segment_id')}")
            target = record.get("target")
            if not isinstance(target, str) or (not target and not allow_empty):
                raise ValueError(f"translation is empty: {record.get('segment_id')}")
            if "\r" in target or "\n" in target:
                raise ValueError(f"multiline target is unsupported by the v1 line adapter: {record.get('segment_id')}")
            if record.get("engine") in QUOTED_TARGET_ENGINES and _has_unescaped_quote(target):
                raise ValueError(f"{record.get('engine')} target contains an unescaped quote: {record.get('segment_id')}")
            lines[index] = str(record.get("prefix", "")) + target + str(record.get("suffix", "")) + newline
            if raw_lines is not None:
                raw_lines[index] = None
            applied += 1
        destination = (output_root / Path(relative)).resolve(strict=False)
        if output_root != destination and output_root not in destination.parents:
            raise ValueError(f"output escaped root: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if raw_lines is None:
            payload = _encode("".join(lines), detected, bom)
        else:
            # Untouched lines keep their original bytes so legacy duplicate code points
            # (for example NEC row-13 symbols in cp932) are not silently normalized.
            codec = "utf-8" if detected == "utf-8-sig" else detected
            payload = (codecs.BOM_UTF8 if bom == "utf-8" else b"") + b"".join(
                raw if raw is not None else line.encode(codec, errors="strict") for raw, line in zip(raw_lines, lines)
            )
        destination.write_bytes(payload)
        written.append(relative)
    return {"schema": SCHEMA_VERSION, "status": "APPLIED", "segments": applied, "files": written, "source_files_changed": 0}


def _probe_target(index: int) -> str:
    # Kana keeps the probe detectable by the NScripter adapter and encodable in cp932, gbk, and UTF-8/16.
    return f"テスト{index:06d}"


def _first_difference(left: bytes, right: bytes) -> int | None:
    for offset, (a, b) in enumerate(zip(left, right)):
        if a != b:
            return offset
    return None if len(left) == len(right) else min(len(left), len(right))


def verify_roundtrip(root: Path, engine: str, encoding: str = "auto", *, probe: bool = True) -> dict[str, Any]:
    """Prove the adapter is lossless on real files without writing next to them.

    1. identity: extract, apply every segment with target == source into a temp
       root, and require byte-identical output for every file.
    2. probe (optional): apply a unique placeholder to every segment, re-extract
       the temp output, and require the same segment ids, line count, prefixes,
       and suffixes with the probe as the new source. This catches adapters that
       would lose track of a line once its text is translated.
    """
    root = root.resolve(strict=True)
    base = root.parent if root.is_file() else root
    records = extract_records(root, engine, encoding)
    files: dict[str, dict[str, Any]] = {}
    for path in _files(root, engine):
        relative = path.relative_to(base).as_posix()
        files[relative] = {"path": relative, "segments": 0, "identity": "NO_SEGMENTS"}
    for record in records:
        entry = files[record["path"]]
        entry["segments"] += 1
        entry["encoding"] = record["encoding"]
        entry["bom"] = record["bom"]
    failures: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="vn-script-verify-") as temp_value:
        temp = Path(temp_value)
        identity_root = temp / "identity"
        identity = [dict(record, target=record["source"]) for record in records]
        if identity:
            apply_records(base, identity, identity_root, allow_empty=True)
        for relative, entry in files.items():
            if not entry["segments"]:
                continue
            original = (base / relative).read_bytes()
            rebuilt = (identity_root / relative).read_bytes()
            offset = _first_difference(original, rebuilt)
            if offset is None:
                entry["identity"] = "IDENTICAL"
            else:
                entry["identity"] = "MISMATCH"
                entry["first_difference_offset"] = offset
                failures.append({"check": "identity", "path": relative, "offset": offset})
        if probe and records:
            probe_root = temp / "probe"
            probed = []
            for index, record in enumerate(records):
                probed.append(dict(record, target=_probe_target(index)))
            apply_records(base, probed, probe_root)
            expected = {record["segment_id"]: record for record in probed}
            seen: set[str] = set()
            for record in extract_records(probe_root, engine, encoding):
                segment_id = record["segment_id"]
                original = expected.get(segment_id)
                if original is None:
                    failures.append({"check": "probe", "segment_id": segment_id, "reason": "unexpected segment after apply"})
                    continue
                seen.add(segment_id)
                if (record["source"], record["prefix"], record["suffix"]) != (original["target"], original["prefix"], original["suffix"]):
                    failures.append({"check": "probe", "segment_id": segment_id, "reason": "segment boundaries moved after apply", "extracted": record["source"]})
            for segment_id in sorted(set(expected) - seen):
                failures.append({"check": "probe", "segment_id": segment_id, "reason": "segment no longer extracted after apply"})
            for relative, entry in files.items():
                if not entry["segments"]:
                    continue
                before = len((base / relative).read_bytes().splitlines())
                after = len((probe_root / relative).read_bytes().splitlines())
                if before != after:
                    failures.append({"check": "probe", "path": relative, "reason": f"line count changed {before} -> {after}"})
    for entry in files.values():
        entry["status"] = "FAIL" if any(item.get("path") == entry["path"] or str(item.get("segment_id", "")).startswith(entry["path"] + ":") for item in failures) else "PASS"
    return {
        "schema": SCHEMA_VERSION,
        "command": "verify",
        "engine": engine,
        "status": "FAIL" if failures else ("PASS" if records else "NO_SEGMENTS"),
        "files": sorted(files.values(), key=lambda item: item["path"]),
        "file_count": len(files),
        "segments": len(records),
        "probe": bool(probe and records),
        "failures": failures,
        "source_files_changed": 0,
    }


def _write_jsonl(path: Path, records: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _outside(path: Path, root: Path) -> None:
    resolved = path.resolve(strict=False)
    root = root.resolve(strict=True)
    if resolved == root or root in resolved.parents:
        raise ValueError("generated output must be outside the source tree")


def _selftest() -> int:
    assert _segment("kirikiri", "  こんにちは[wait]") == (2, 13)
    assert _segment("kirikiri", "@bg storage=room") is None
    assert _segment("renpy", '    e "Hello {name}\\n"') == (7, 21)
    assert _segment("nscripter", "彼女「こんにちは」") == (0, 9)
    assert _segment("nscripter", "bg room.jpg") is None
    assert _segment("renpy", '        "はい":') == (9, 11)
    assert _segment("renpy", '    voice "v001.ogg"') is None
    assert _segment("tyrano", "#あかね") is None and _segment("tyrano", "こんにちは[p]") == (0, 8)
    assert _segment("artemis", '\t"おはよう。",') == (2, 7)
    assert _segment("artemis", '{"rt2"},') is None
    assert _has_unescaped_quote('say \\"hello\\"') is False
    assert _has_unescaped_quote('say "hello"') is True
    with tempfile.TemporaryDirectory(prefix="vn-script-adapter-") as temp_value:
        temp = Path(temp_value)
        source = temp / "source"
        output = temp / "output"
        source.mkdir()
        original = codecs.BOM_UTF8 + "*start\r\nこんにちは[wait]\r\n".encode("utf-8")
        (source / "scene.ks").write_bytes(original)
        records = extract_records(source, "kirikiri")
        assert len(records) == 1 and records[0]["encoding"] == "utf-8-sig" and records[0]["newline"] == "\\r\\n", records
        records[0]["target"] = records[0]["source"]
        result = apply_records(source, records, output)
        assert result["source_files_changed"] == 0 and (output / "scene.ks").read_bytes() == original, result
        assert (source / "scene.ks").read_bytes() == original
    print("selftest OK")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Lossless source-script adapter for KiriKiri, TyranoScript, Ren'Py, Artemis .ast, and NScripter.")
    parser.add_argument("--selftest", action="store_true")
    sub = parser.add_subparsers(dest="command")
    extract = sub.add_parser("extract")
    extract.add_argument("source")
    extract.add_argument("--engine", choices=tuple(ENGINE_EXTENSIONS), required=True)
    extract.add_argument("--encoding", default="auto")
    extract.add_argument("--output", required=True)
    apply = sub.add_parser("apply")
    apply.add_argument("source_root")
    apply.add_argument("translations")
    apply.add_argument("--output-root", required=True)
    apply.add_argument("--allow-empty", action="store_true")
    verify = sub.add_parser("verify", help="extract -> apply -> byte-compare in a temp dir; never writes next to the source")
    verify.add_argument("source")
    verify.add_argument("--engine", choices=tuple(ENGINE_EXTENSIONS), required=True)
    verify.add_argument("--encoding", default="auto")
    verify.add_argument("--no-probe", action="store_true", help="skip the placeholder re-extraction check")
    verify.add_argument("--report", help="write the JSON report here (outside the source tree)")
    args = parser.parse_args(argv)
    if args.selftest:
        return _selftest()
    if args.command == "extract":
        source = Path(args.source)
        output = Path(args.output)
        _outside(output, source)
        records = extract_records(source, args.engine, args.encoding)
        _write_jsonl(output, records)
        print(f"schema={SCHEMA_VERSION} engine={args.engine} records={len(records)} source_files_changed=0")
        return 0
    if args.command == "apply":
        report = apply_records(Path(args.source_root), _load_jsonl(Path(args.translations)), Path(args.output_root), allow_empty=args.allow_empty)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    if args.command == "verify":
        source = Path(args.source)
        if args.report:
            _outside(Path(args.report), source)
        report = verify_roundtrip(source, args.engine, args.encoding, probe=not args.no_probe)
        if args.report:
            report_path = Path(args.report)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        for item in report["files"]:
            print(f"{item['status']:4} {item['identity']:11} segments={item['segments']:<6} {item['path']}")
        for failure in report["failures"][:20]:
            print("  " + json.dumps(failure, ensure_ascii=False, sort_keys=True))
        if len(report["failures"]) > 20:
            print(f"  ... {len(report['failures']) - 20} more failures (see --report)")
        print(f"status={report['status']} engine={args.engine} files={report['file_count']} segments={report['segments']} probe={report['probe']} source_files_changed=0")
        return 1 if report["status"] == "FAIL" else 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
