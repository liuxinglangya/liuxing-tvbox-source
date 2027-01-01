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

SOURCES = [
    "http://8.138.7.223/live.txt"
]

LIVE_URL = (
    "https://raw.githubusercontent.com/"
    "liuxinglangya/liuxing-tvbox-source/main/live.txt"
)

LIMITS = {
    "央视频道": 40,
    "卫视频道": 50,
    "体育频道": 20,
    "少儿频道": 15,
    "影视频道": 25,
    "其他频道": 30
}

MAX_CHANNELS = 180
MAX_CANDIDATES = 3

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

    text = re.sub(r"[\s_-]+", "", text)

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
        r"(高清|超清|标清|1080P|720P|HD|SD)$",
        "",
        text
    )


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
    channels = []

    for line in text.splitlines():
        if "," not in line:
            continue

        if line.lstrip().startswith("#"):
            continue

        name, url = (
            part.strip()
            for part in line.split(",", 1)
        )

        if name and url.lower().startswith(SCHEMES):
            channels.append((name, url))

    return channels


def download(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(
        request,
        timeout=20
    ) as response:
        raw = response.read(5242881)

    if len(raw) > 5242880:
        raise ValueError("Source too large")

    return raw.decode(
        "utf-8-sig",
        errors="replace"
    )


def probe(url):
    started = time.monotonic()

    try:
        process = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries",
                "stream=codec_type,width,height",
                "-of", "json",
                url
            ],
            capture_output=True,
            text=True,
            timeout=6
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

        elapsed = time.monotonic() - started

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
    success = 0

    for source in SOURCES:
        try:
            entries = parse(download(source))

            if entries:
                success += 1

            for name, url in entries:
                groups[normalize(name)].append(
                    (name, url)
                )

        except Exception as error:
            print(
                "Download failed:",
                error,
                flush=True
            )

    if success == 0:
        raise RuntimeError(
            "No usable source; old files preserved"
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

    keys = sorted(
        groups,
        key=lambda key: (
            list(LIMITS).index(
                category(groups[key][0][0])
            ),
            sort_key(key)
        )
    )

    chosen = []
    counts = defaultdict(int)

    for key in keys:
        group = category(groups[key][0][0])

        if counts[group] >= LIMITScontinue

        if len(chosen) >= MAX_CHANNELS:
            break

        chosen.append(key)
        counts[group] += 1

    if len(chosen) < 20:
        raise RuntimeError(
            "Too few channels; old files preserved"
        )

    candidates = {}

    for key in chosen:
        items = []
        seen = set()

        if key in previous:
            pool = [previous[key]] + groups[key]
        else:
            pool = groups[key]

        for name, url in pool:
            if url in seen:
                continue

            seen.add(url)
            items.append((name, url))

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
        max_workers=8
    ) as executor:

        futures = {
            executor.submit(probe, url): url
            for url in urls
        }

        for future in as_completed(futures):
            url = futures[future]
            scores[url] = future.result()

    sections = defaultdict(list)
    verified = 0

    for key in chosen:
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

        if normalize(name).startswith("CCTV"):
            label = normalize(name)
        else:
            label = name

        sections[category(name)].append(
            (label, url)
        )

    lines = []
    total = 0

    for group in LIMITS:
        items = sorted(
            sections[group],
            key=lambda item: sort_key(item[0])
        )

        if not items:
            continue

        lines.append(group + ",#genre#")

        for name, url in items:
            lines.append(name + "," + url)
            total += 1

    if not 20 <= total <= MAX_CHANNELS:
        raise RuntimeError(
            "Invalid channel count; old files preserved"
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
        "Sources:", success,
        "Channels:", total,
        "Verified:", verified,
        "Fallback:", total - verified,
        flush=True
    )


def update_official():
    config = json.loads(
        OFFICIAL.read_text(
            encoding="utf-8-sig"
        )
    )

    if not isinstance(config, dict):
        raise ValueError("Invalid official.json")

    if not isinstance(config.get("sites"), list):
        raise ValueError("Invalid sites")

    sites = []
    seen = set()

    for site in config["sites"]:
        if not isinstance(site, dict):
            continue

        key = site.get("key")

        if (
            isinstance(key, str)
            and key
            and key not in seen
        ):
            sites.append(site)
            seen.add(key)

    if not sites:
        raise ValueError("No VOD sites")

    config["sites"] = sites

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
        len(sites),
        flush=True
    )


def main():
    print(
        "Starting TVBox update",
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
