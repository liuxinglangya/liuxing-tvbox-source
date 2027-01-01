import json
import re
import subprocess
import time
import unicodedata
import urllib.request

from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed


OFFICIAL = Path("official.json")
LIVE = Path("live.txt")

LIVE_SOURCES = [
    "http://8.138.7.223/live.txt"
]

LIVE_URL = (
    "https://raw.githubusercontent.com/"
    "liuxinglangya/liuxing-tvbox-source/main/live.txt"
)

CATEGORY_LIMITS = {
    "央视频道": 40,
    "卫视频道": 50,
    "体育频道": 20,
    "少儿频道": 15,
    "影视频道": 25,
    "其他频道": 30
}

MAX_CHANNELS = 180
MIN_CHANNELS = 20
MAX_CANDIDATES = 3
MAX_WORKERS = 8
PROBE_TIMEOUT = 6

SCHEMES = (
    "http://",
    "https://",
    "rtmp://",
    "rtsp://",
    "rtp://",
    "udp://"
)


def normalize(name):
    text = unicodedata.normalize(
        "NFKC", name
    ).strip().upper()

    text = text.replace(
        "中央电视台", "CCTV"
    ).replace("央视", "CCTV")

    text = re.sub(r"[\s_\-]+", "", text)

    if text in ("CCTV4K", "CCTV8K"):
        return text

    match = re.fullmatch(
        r"CCTV0*(\d+)(.*)", text
    )

    if match:
        number = str(int(match.group(1)))
        suffix = match.group(2)

        if "8K" in suffix:
            return "CCTV" + number + "8K"

        if "4K" in suffix:
            return "CCTV" + number + "4K"

        if "+" in suffix:
            return "CCTV" + number + "+"

        return "CCTV" + number

    return re.sub(
        r"(超清|高清|标清|1080P|720P|HD|SD)$",
        "",
        text
    )


def display(name):
    key = normalize(name)

    if re.fullmatch(
        r"CCTV\d+(?:4K|8K|\+)?",
        key
    ):
        return key

    return name.strip()


def sort_key(name):
    parts = re.split(
        r"(\d+)", normalize(name)
    )

    return tuple(
        (0, int(x)) if x.isdigit()
        else (1, x)
        for x in parts
    )


def category(name):
    if normalize(name).startswith("CCTV"):
        return "央视频道"

    if "卫视" in name:
        return "卫视频道"

    if any(
        x in name
        for x in ("体育", "足球", "篮球")
    ):
        return "体育频道"

    if any(
        x in name
        for x in ("少儿", "卡通", "动画")
    ):
        return "少儿频道"

    if any(
        x in name
        for x in ("电影", "影视", "剧场")
    ):
        return "影视频道"

    return "其他频道"


def parse(text):
    output = []

    for line in text.splitlines():
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        if "," not in line:
            continue

        name, url = (
            x.strip()
            for x in line.split(",", 1)
        )

        if name and url.lower().startswith(SCHEMES):
            output.append((name, url))

    return output


def download(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=20
    ) as response:
        raw = response.read(
            5 * 1024 * 1024 + 1
        )

    if len(raw) > 5 * 1024 * 1024:
        raise ValueError("Source too large")

    return raw.decode(
        "utf-8-sig",
        errors="replace"
    )


def probe(url):
    start = time.monotonic()

    command = [
        "ffprobe",
        "-v", "error",
        "-show_entries",
        "stream=codec_type,width,height",
        "-of", "json",
        url
    ]

    try:
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT
        )

        if process.returncode != 0:
            return None

        streams = json.loads(
            process.stdout
        ).get("streams", [])

        pixels = max(
            (
                int(s.get("width") or 0)
                * int(s.get("height") or 0)
                for s in streams
                if s.get("codec_type") == "video"
            ),
            default=0
        )

        if pixels == 0:
            return None

        elapsed = time.monotonic() - start

        return (
            min(pixels / 1000000, 2.1) * 30
            - elapsed * 25
        )

    except (
        OSError,
        ValueError,
        subprocess.TimeoutExpired
    ):
        return None


def update_live():
    groups = defaultdict(list)
    downloaded = 0

    for source in LIVE_SOURCES:
        try:
            entries = parse(download(source))

            if entries:
                downloaded += 1

            for name, url in entries:
                groups[normalize(name)].append(
                    (name, url)
                )

        except Exception as error:
            print(
                "Source failed:",
                source,
                error,
                flush=True
            )

    if not downloaded:
        raise RuntimeError(
            "No source downloaded; old files preserved"
        )

    previous = {}

    if LIVE.exists():
        text = LIVE.read_text(
            encoding="utf-8-sig"
        )

        for name, url in parse(text):
            previous.setdefault(
                normalize(name),
                (name, url)
            )

    ordered = sorted(
        groups,
        key=lambda key: (
            list(CATEGORY_LIMITS).index(
                category(groups[key][0][0])
            ),
            sort_key(key)
        )
    )

    chosen_keys = []
    counts = defaultdict(int)

    for key in ordered:
        cat = category(groups[key][0][0])

        if counts[cat] >= CATEGORY_LIMITScontinue

        if len(chosen_keys) >= MAX_CHANNELS:
            break

        chosen_keys.append(key)
        counts[cat] += 1

    if len(chosen_keys) < MIN_CHANNELS:
        raise RuntimeError(
            "Too few channel groups; old files preserved"
        )

    candidates = {}

    for key in chosen_keys:
        items = []
        seen = set()

        old_items = (
            [previous[key]]
            if key in previous
            else []
        )

        for item in old_items + groupsif item[1] not in seen:
                seen.add(item[1])
                items.append(item)

            if len(items) >= MAX_CANDIDATES:
                break

        candidates[key] = items

    urls = list(dict.fromkeys(
        url
        for items in candidates.values()
        for _, url in items
    ))

    print(
        "Streams to probe:",
        len(urls),
        flush=True
    )

    scores = {}

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(probe, url): url
            for url in urls
        }

        for future in as_completed(futures):
            scores[futures[future]] = future.result()

    selected = []
    verified = 0

    for key in chosen_keys:
        items = candidates[key]

        valid = [
            (scores[url], name, url)
            for name, url in items
            if scores.get(url) is not None
        ]

        if valid:
            _, name, url = max(
                valid,
                key=lambda item: item[0]
            )
            verified += 1
        else:
            name, url = previous.get(
                key,
                items[0]
            )

        selected.append((name, url))

    sections = defaultdict(list)

    for name, url in selected:
        sections[category(name)].append(
            (display(name), url)
        )

    lines = []
    count = 0

    for cat in CATEGORY_LIMITS:
        items = sorted(
            sections[cat],
            key=lambda item: sort_key(item[0])
        )

        if not items:
            continue

        lines.append(cat + ",#genre#")

        for name, url in items:
            lines.append(name + "," + url)
            count += 1

    if not MIN_CHANNELS <= count <= MAX_CHANNELS:
        raise RuntimeError(
            "Invalid output channel count; old files preserved"
        )

    temporary = LIVE.with_name(
        "live.txt.tmp"
    )

    temporary.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8"
    )

    temporary.replace(LIVE)

    print(
        "Sources downloaded:", downloaded,
        "Unique channels:", count,
        "Verified:", verified,
        "Fallback:", count - verified,
        flush=True
    )


def update_official():
    config = json.loads(
        OFFICIAL.read_text(
            encoding="utf-8-sig"
        )
    )

    if (
        not isinstance(config, dict)
        or not isinstance(config.get("sites"), list)
        or not config["sites"]
    ):
        raise ValueError(
            "Invalid official.json sites"
        )

    unique = []
    seen = set()

    for site in config["sites"]:
        if (
            isinstance(site, dict)
            and isinstance(site.get("key"), str)
            and site["key"] not in seen
        ):
            seen.add(site["key"])
            unique.append(site)

    if not unique:
        raise ValueError(
            "No valid VOD sites"
        )

    config["sites"] = unique

    config["lives"] = [
        {
            "name": "流星琅琊高清直播",
            "type": 0,
            "url": LIVE_URL,
            "playerType": 1
        }
    ]

    temporary = OFFICIAL.with_name(
        "official.json.tmp"
    )

    temporary.write_text(
        json.dumps(
            config,
            ensure_ascii=False,
            indent=2
        ) + "\n",
        encoding="utf-8"
    )

    temporary.replace(OFFICIAL)

    print(
        "VOD sites:",
        len(unique),
        "Unified config updated",
        flush=True
    )


def main():
    print(
        "Starting unified update",
        flush=True
    )

    update_live()
    update_official()

    print(
        "Update completed",
        flush=True
    )


if __name__ == "__main__":
    main()
