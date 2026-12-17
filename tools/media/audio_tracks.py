#!/usr/bin/env python3
"""Inspect media streams; optionally remux only English audio without re-encoding."""

import argparse
import json
import os
import shutil
import stat
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path

FORMATS = {".mkv": "matroska", ".mp4": "mp4", ".m4v": "mp4", ".mov": "mov"}


def executable(name):
    """Resolve required tools without a shell."""
    found = shutil.which(name)
    if not found:
        raise ValueError(f"Не найден {name}. Установите FFmpeg с ffprobe.")
    return found


def probe(path):
    """Read stream, chapter and container metadata."""
    command = [
        executable("ffprobe"),
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-show_chapters",
        "-of",
        "json",
        str(path),
    ]
    # Fixed resolved tool and argv; no shell is used.
    result = subprocess.run(  # nosec B603
        command, capture_output=True, text=True, check=False, timeout=120
    )
    if result.returncode:
        raise ValueError(f"ffprobe не смог прочитать файл:\n{result.stderr.strip()}")
    data = json.loads(result.stdout)
    if not any(s.get("codec_type") == "video" for s in data.get("streams", [])):
        raise ValueError("Видеопоток не найден; файл не изменён.")
    return data


def language(stream):
    """Normalize common English language tags without guessing from titles."""
    return stream.get("tags", {}).get("language", "und").strip().lower()


def is_english(stream):
    """Recognize ISO codes and English regional variants."""
    return language(stream).replace("_", "-").split("-")[0] in {"en", "eng", "english"}


def show_streams(data):
    """Show global stream indexes used by --english-track."""
    print("ID\tТип\tКодек\tЯзык\tПараметры\tНазвание")
    for stream in data["streams"]:
        kind = stream.get("codec_type", "?")
        details = ""
        if kind == "video":
            details = f"{stream.get('width', '?')}×{stream.get('height', '?')}"
        elif kind == "audio":
            details = (
                stream.get("channel_layout") or f"{stream.get('channels', '?')} ch"
            )
        title = stream.get("tags", {}).get("title", "")
        print(
            f"{stream['index']}\t{kind}\t{stream.get('codec_name', '?')}\t"
            f"{language(stream)}\t{details}\t{title}"
        )


def select_streams(data, explicit):
    """Fail closed when language labels do not establish which audio to retain."""
    audio = [s for s in data["streams"] if s.get("codec_type") == "audio"]
    if explicit:
        keep = set(explicit)
        if not keep.issubset({s["index"] for s in audio}):
            raise ValueError(
                "--english-track должен указывать ID аудиодорожки из таблицы."
            )
    else:
        if any(language(s) in {"", "und", "unknown", "unk"} for s in audio):
            raise ValueError(
                "Есть аудио без языка. Укажите английские ID через "
                "--english-track; файл не изменён."
            )
        keep = {s["index"] for s in audio if is_english(s)}
    if not keep:
        raise ValueError("Английские аудиодорожки не найдены; файл не изменён.")
    return [
        s
        for s in data["streams"]
        if s.get("codec_type") != "audio" or s["index"] in keep
    ]


def signature(stream):
    """Compare retained codecs and essential video/audio parameters after remux."""
    return tuple(
        stream.get(key)
        for key in (
            "codec_type",
            "codec_name",
            "width",
            "height",
            "channels",
            "sample_rate",
        )
    )


def verify(before, after, selected):
    """Reject lost streams/chapters or a materially shortened remux."""
    if [signature(s) for s in selected] != [signature(s) for s in after["streams"]]:
        raise ValueError(
            "Проверка результата: изменились состав или параметры потоков."
        )
    if len(before.get("chapters", [])) != len(after.get("chapters", [])):
        raise ValueError("Проверка результата: изменилось число глав.")
    old = float(before.get("format", {}).get("duration", 0))
    new = float(after.get("format", {}).get("duration", 0))
    if old and abs(new - old) > max(2, old * 0.001):
        raise ValueError("Проверка результата: изменилась длительность.")


def copy_streams(source, selected, temporary, suffix):
    """Remux selected streams and mark the retained audio as English."""
    command = [
        executable("ffmpeg"),
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-stats",
        "-y",
        "-i",
        str(source),
    ]
    for stream in selected:
        command += ["-map", f"0:{stream['index']}"]
    command += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy"]
    for index, stream in enumerate(
        s for s in selected if s.get("codec_type") == "audio"
    ):
        command += [f"-metadata:s:a:{index}", "language=eng"]
    command += ["-f", FORMATS[suffix], str(temporary)]
    result = subprocess.run(command, check=False)  # nosec B603
    if result.returncode:
        raise ValueError("FFmpeg завершился с ошибкой; оригинал сохранён.")


def remux(source, data, selected, output, replace):
    """Write and inspect a temporary file before publishing; never overwrite output."""
    suffix = source.suffix.lower()
    if suffix not in FORMATS:
        raise ValueError("Запись поддерживается для MKV, MP4, M4V и MOV.")
    destination = source if replace else output
    backup = source.with_name(source.name + ".bak")
    if not replace and destination.suffix.lower() != suffix:
        raise ValueError("Расширение результата должно совпадать с исходным файлом.")
    if not replace and (destination == source or os.path.lexists(destination)):
        raise ValueError("Выходной файл уже существует или совпадает с исходным.")
    if replace and os.path.lexists(backup):
        raise ValueError(f"Резервная копия уже существует: {backup}")
    original = source.stat()
    fd, name = tempfile.mkstemp(
        prefix=".audio-tracks-", suffix=suffix, dir=destination.parent
    )
    os.close(fd)
    temporary = Path(name)
    try:
        copy_streams(source, selected, temporary, suffix)
        verify(data, probe(temporary), selected)
        current = source.stat()
        if (
            original.st_dev,
            original.st_ino,
            original.st_size,
            original.st_mtime_ns,
        ) != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns):
            raise ValueError(
                "Исходный файл изменился во время обработки; замена отменена."
            )
        temporary.chmod(stat.S_IMODE(original.st_mode))
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        if replace:
            os.link(source, backup)
            os.replace(temporary, source)
            print(f"Готово: {source}\nОригинал сохранён: {backup}")
        else:
            os.link(temporary, destination)
            print(f"Готово: {destination}\nОригинал сохранён: {source}")
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    """Inspect by default; mutation requires an explicit command-line option."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="Медиафайл")
    parser.add_argument(
        "--keep-english", action="store_true", help="Оставить только английское аудио"
    )
    parser.add_argument(
        "--english-track",
        type=int,
        action="append",
        metavar="ID",
        help="Явно выбрать английскую аудиодорожку по ID; можно повторять",
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument(
        "--output", type=Path, help="Путь копии; по умолчанию ИМЯ.english.РАСШИРЕНИЕ"
    )
    target.add_argument(
        "--replace", action="store_true", help="Заменить оригинал, сохранив ИМЯ.bak"
    )
    args = parser.parse_args(argv)
    if (args.output or args.replace or args.english_track) and not args.keep_english:
        parser.error("Для записи добавьте --keep-english")
    try:
        source = args.file.absolute()
        if source.is_symlink() or not source.is_file():
            raise ValueError(
                "Нужен обычный существующий файл, не символическая ссылка."
            )
        data = probe(source)
        show_streams(data)
        if args.keep_english:
            selected = select_streams(data, args.english_track)
            if len(selected) == len(data["streams"]) and not args.english_track:
                print("Все аудиодорожки уже английские; изменений нет.")
                return 0
            output = (
                args.output.absolute()
                if args.output
                else source.with_name(source.stem + ".english" + source.suffix)
            )
            remux(source, data, selected, output, args.replace)
        return 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
