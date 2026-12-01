"""Lightweight imports and a time-budgeted listening list."""

import csv
import io
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .local import public_url, save_item


LIMIT_BYTES = 2 * 1024 * 1024
LIMIT_ROWS = 1000
TIME = r"(\d{2,}:[0-5]\d:[0-5]\d[,.]\d{3})"
RANGE = re.compile(TIME + r"\s*-->\s*" + TIME + r"(?:[ \t].*)?$")


def read_source(path, suffixes):
    path = Path(path)
    if path.suffix.lower() not in suffixes:
        raise ValueError(f"支持的文件格式为 {', '.join(suffixes)}")
    with path.open("rb") as handle:
        data = handle.read(LIMIT_BYTES + 1)
    if len(data) > LIMIT_BYTES:
        raise ValueError("单个导入文件上限为 2 MiB")
    text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("文件为空")
    return text


def ms_of(stamp):
    hour, minute, second, millis = map(int, re.split(r"[:,.]", stamp))
    return ((hour * 60 + minute) * 60 + second) * 1000 + millis


def timed_url(url, seconds):
    parts = urlsplit(url)
    host = parts.hostname.lower()
    if host not in {
        "www.youtube.com",
        "m.youtube.com",
        "youtube.com",
        "youtu.be",
        "www.bilibili.com",
        "bilibili.com",
    }:
        return url
    pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k not in {"t", "start"}
    ]
    pairs.append(("t", str(seconds)))
    return urlunsplit(parts._replace(query=urlencode(pairs)))


def subtitle_items(text, title, url):
    public_url(url)
    items, group = [], []
    start_ms, last_start = 0, -1

    def flush():
        if group:
            first = group[0][0]
            body = "\n".join(
                f"[{start} – {end}] {caption}" for start, end, caption in group
            )
            items.append(
                (f"{title} · {first}", timed_url(url, ms_of(first) // 1000), body)
            )
            group.clear()

    for n, block in enumerate(re.split(r"\n[ \t]*\n+", text), 1):
        lines = block.strip().splitlines()
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        match = RANGE.fullmatch(lines[0].strip()) if lines else None
        if not match or len(lines) < 2:
            raise ValueError(f"第 {n} 段字幕缺少时间或正文")
        start, end = [s.replace(".", ",") for s in match.groups()]
        timestamp = ms_of(start)
        if timestamp < last_start or ms_of(end) < timestamp:
            raise ValueError(f"第 {n} 段字幕的时间顺序有误")
        caption = " ".join(line.strip() for line in lines[1:]).strip()
        if not caption:
            raise ValueError(f"第 {n} 段字幕正文为空")
        if group and (
            timestamp - start_ms >= 30000
            or sum(len(c[2]) for c in group) + len(caption) > 800
        ):
            flush()
        if not group:
            start_ms = timestamp
        group.append((start, end, caption))
        last_start = timestamp
    flush()
    return items


def order_items(text):
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    if (
        not reader.fieldnames
        or "title" not in reader.fieldnames
        or len(set(reader.fieldnames)) != len(reader.fieldnames)
    ):
        raise ValueError("CSV 需要 title 表头，可选 note、url 和 date")
    unknown = set(reader.fieldnames) - {"title", "note", "url", "date"}
    if unknown:
        raise ValueError(f"不支持的 CSV 列：{', '.join(sorted(unknown))}")
    items = []
    try:
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f"CSV 第 {reader.line_num} 行列数不符")
            title = row["title"].strip()
            if not title:
                raise ValueError(f"CSV 第 {reader.line_num} 行缺少商品标题")
            url = row.get("url", "").strip()
            if url:
                public_url(url)
            body = [f"商品：{title}"]
            for key, label in (("date", "日期"), ("note", "备注")):
                value = row.get(key, "").strip()
                if value:
                    body.append(f"{label}：{value}")
            items.append((title, url, "\n".join(body)))
    except csv.Error as e:
        raise ValueError(f"CSV 第 {reader.line_num} 行格式有误") from e
    return items


def doc_items(text, title, url):
    if url:
        public_url(url)
    result = []
    while text:
        boundary = len(text)
        if len(text) > 1200:
            boundary = text.rfind("\n", 400, 1200)
            if boundary < 0:
                boundary = 1200
        result.append((f"{title} · 第 {len(result) + 1} 段", url, text[:boundary]))
        text = text[boundary:].lstrip()
    return result


def listen(db, minutes, topic):
    if not 1 <= minutes <= 1440:
        raise ValueError("清单时长范围为 1–1440 分钟")
    items = list(
        db.execute(
            "SELECT title, url, minutes FROM audio WHERE instr(lower(topic),lower(?))>0 AND minutes<=? ORDER BY rowid",
            (topic, minutes),
        )
    )
    # Each reachable total points to the previous total and the item used to reach it.
    choices = {0: None}
    for i, (_, _, duration) in enumerate(items):
        for before in sorted(choices, reverse=True):
            after = before + duration
            if after <= minutes and after not in choices:
                choices[after] = (before, i)
        if minutes in choices:
            break
    total = current = max(choices)
    if not total:
        return "当前条件下没有符合时长的待听内容。"
    lines = []
    while current:
        current, index = choices[current]
        title, url, duration = items[index]
        lines.append(f"- {title} · {duration} 分钟 · {url}")
    return "\n".join([f"待听清单 · 共 {total} / {minutes} 分钟", *reversed(lines)])


def add_commands(subparsers):
    def command(name, help_text):
        parser = subparsers.add_parser(name, help=help_text)
        parser.set_defaults(pilot_command=name)
        return parser

    subs = command("import-srt", "导入带时间点的 UTF-8 视频字幕")
    subs.add_argument("file", type=Path)
    subs.add_argument("--url", required=True)
    subs.add_argument("--title")
    orders = command("import-orders", "从 UTF-8 CSV 导入自己保存的商品记录")
    orders.add_argument("file", type=Path)
    docs = command("import-doc", "将授权的 TXT/Markdown 文件导入当前资料库")
    docs.add_argument("file", type=Path)
    docs.add_argument("--title")
    docs.add_argument("--url", default="")
    audio = command("audio-add", "登记可播放的音视频与时长")
    audio.add_argument("url")
    audio.add_argument("--title", required=True)
    audio.add_argument("--minutes", required=True, type=int)
    audio.add_argument("--topic", default="")
    queue = command("listen", "按主题生成限时待听清单")
    queue.add_argument("--minutes", type=int, default=60)
    queue.add_argument("--topic", default="")


def run_command(args, db, client):
    command = args.pilot_command
    if command == "listen":
        return listen(db, args.minutes, args.topic)
    if command == "audio-add":
        url = public_url(args.url)
        title = args.title.strip()
        if not title or not 1 <= args.minutes <= 1440:
            raise ValueError("请提供标题和 1–1440 分钟的时长")
        save_item(db, client, title, url)
        with db:
            db.execute(
                """INSERT INTO audio (url,title,minutes,topic) VALUES (?,?,?,?)
                          ON CONFLICT(url) DO UPDATE SET title=excluded.title,minutes=excluded.minutes,topic=excluded.topic""",
                (url, title, args.minutes, args.topic.strip()),
            )
        return f"已登记 {title}，{args.minutes} 分钟"
    if command == "import-srt":
        items = subtitle_items(
            read_source(args.file, (".srt",)), args.title or args.file.stem, args.url
        )
    elif command == "import-orders":
        items = order_items(read_source(args.file, (".csv",)))
    elif command == "import-doc":
        items = doc_items(
            read_source(args.file, (".txt", ".md")),
            args.title or args.file.stem,
            args.url,
        )
    else:
        raise ValueError(f"未知试点命令 {command}")
    if not 1 <= len(items) <= LIMIT_ROWS:
        raise ValueError("每次导入支持 1–1000 条记录")
    for title, url, content in items:
        save_item(db, client, title, url, content)
    return f"已处理 {len(items)} 条，可在当前资料库搜索"
