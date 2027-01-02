import json
import re
import subprocess
import time
import unicodedata
import urllib.request

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


LIVE = Path("live.txt")
OFFICIAL = Path("official.json")

SOURCES = [
    "http://8.138.7.223/live.txt"
]

LIVE_URL = "https://liuxinglangya.github.io/liuxing-tvbox-source/live.txt"


CAPS = [
    ("央视频道", 40),
    ("卫视频道", 50),
    ("体育频道", 20),
    ("少儿频道", 15),
    ("影视频道", 25),
    ("其他频道", 30)
]


def key_of(name):
    name = unicodedata.normalize(
        "NFKC", name
    ).strip().upper()

    name = name.replace(
        "中央电视台", "CCTV"
    ).replace("央视", "CCTV")

    name = re.sub(r"[\s_-]+", "", name)

    if name in ("CCTV4K", "CCTV8K"):
        return name

    match = re.fullmatch(
        r"CCTV0*(\d+)(.*)", name
    )

    if match:
        number, suffix = match.groups()

        if "8K" in suffix:
            quality = "8K"
        elif "4K" in suffix:
            quality = "4K"
        elif "+" in suffix:
            quality = "+"
        else:
            quality = ""

        return "CCTV" + str(int(number)) + quality

    return re.sub(
        r"(高清|超清|标清|1080P|720P|HD|SD)$",
        "",
        name
    )


def group_of(name):
    if key_of(name).startswith("CCTV"):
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


def order_of(name):
    parts = re.split(
        r"(\d+)", key_of(name)
    )

    return tuple(
        (0, int(part))
        if part.isdigit()
        else (1, part)
        for part in parts
    )


def parse(text):
    result = []

    for line in text.splitlines():
        if "," not in line:
            continue

        if line.lstrip().startswith("#"):
            continue

        name, url = (
            part.strip()
            for part in line.split(",", 1)
        )

        if name and url.lower().startswith((
            "http://",
            "https://",
            "rtmp://",
            "rtsp://",
            "rtp://",
            "udp://"
        )):
            result.append((name, url))

    return result


def download(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(
        request,
        timeout=20
    ) as response:
        data = response.read(5242881)

    if len(data) > 5242880:
        raise ValueError("Source too large")

    return data.decode(
        "utf-8-sig",
        errors="replace"
    )


def score_url(url):
    start = time.monotonic()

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

        if not pixels:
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
    grouped = defaultdict(list)
    downloaded = 0

    for source in SOURCES:
        try:
            entries = parse(download(source))

            if entries:
                downloaded += 1

            for name, url in entries:
                grouped[key_of(name)].append(
                    (name, url)
                )

        except Exception as error:
            print(
                "Download failed:",
                error,
                flush=True
            )

    if not downloaded:
        raise RuntimeError(
            "No usable sources; old file preserved"
        )

    old = {}

    if LIVE.exists():
        text = LIVE.read_text(
            encoding="utf-8-sig"
        )

        for name, url in parse(text):
            old.setdefault(
                key_of(name),
                (name, url)
            )

    output = defaultdict(list)
    total = 0
    verified = 0

    for group, cap in CAPS:
        keys = sorted(
            (
                k for k in grouped
                if group_of(grouped[k][0][0]) == group
            ),
            key=order_of
        )

        for key in keys[:cap]:
            choices = []

            if key in old:
                pool = [old[key]] + grouped[key]
            else:
                pool = grouped[key]

            for pair in pool:
                existing_urls = [
                    item[1] for item in choices
                ]

                if pair[1] not in existing_urls:
                    choices.append(pair)

                if len(choices) == 3:
                    break

            with ThreadPoolExecutor(
                max_workers=3
            ) as executor:
                scores = list(
                    executor.map(
                        lambda pair: score_url(pair[1]),
                        choices
                    )
                )

            valid = [
                (score, pair)
                for score, pair in zip(scores, choices)
                if score is not None
            ]

                                    if valid:
                valid.sort(
                    key=lambda item: item[0],
                    reverse=True
                )

                name, primary_url = valid[0][1]
                verified += 1

                backup_url = None

                if len(valid) > 1:
                    backup_url = valid[1][1][1]

            else:
                name, primary_url = old.get(
                    key,
                    choices[0]
                )

                backup_url = None

                for candidate_name, candidate_url in choices:
                    if candidate_url != primary_url:
                        backup_url = candidate_url
                        break

            if backup_url:
                url = primary_url + "#" + backup_url
            else:
                url = primary_url

            if key_of(name).startswith("CCTV"):
                label = key_of(name)
            else:
                label = name

            output[group].append((label, url))
            total += 1



    if total < 20 or total > 180:
        raise RuntimeError(
            "Invalid channel count; old file preserved"
        )

    lines = []

    for group, _ in CAPS:
        items = output[group]


        if not items:
            continue

        lines.append(group + ",#genre#")

        items = sorted(
            items,
            key=lambda pair: order_of(pair[0])
        )

        for name, url in items:
            lines.append(name + "," + url)

    temporary = LIVE.with_name(
        "live.txt.tmp"
    )

    temporary.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8"
    )

    temporary.replace(LIVE)

    print(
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

    seen = set()
    sites = []

    for site in config["sites"]:
        if not isinstance(site, dict):
            continue

        key = site.get("key")

        if (
            isinstance(key, str)
            and key
            and key not in seen
        ):
            seen.add(key)
            sites.append(site)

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
    update_live()
    update_official()

    print(
        "Update completed",
        flush=True
    )


if __name__ == "__main__":
    main()
