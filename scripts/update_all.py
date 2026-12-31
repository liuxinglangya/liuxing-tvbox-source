import json
import re
import subprocess
import time
import urllib.request

from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed


# =========================
# 基础配置
# =========================

OFFICIAL = Path("official.json")
LIVE = Path("live.txt")

LIVE_SOURCES = [
    "http://8.138.7.223/live.txt"
]

LIVE_URL = (
    "https://raw.githubusercontent.com/"
    "liuxinglangya/liuxing-tvbox-source/"
    "main/live.txt"
)

PROBE_TIMEOUT = 8
MAX_WORKERS = 8
MAX_PROBES = 600


# =========================
# 下载直播源
# =========================

def download(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0"
        }
    )

    with urllib.request.urlopen(
        req,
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


# =========================
# 频道名称标准化
# =========================

def normalize_name(name):
    name = name.strip().upper()

    name = name.replace(
        "中央电视台",
        "CCTV"
    )

    name = name.replace(
        "央视",
        "CCTV"
    )

    name = re.sub(
        r"[\s_\-]+",
        "",
        name
    )

    name = re.sub(
        r"(超清|高清|标清|蓝光|4K|8K|1080P|720P|HD|SD)$",
        "",
        name
    )

    return name


# =========================
# 解析直播频道
# =========================

def parse_live(text):
    result = []

    for line in text.splitlines():
        line = line.strip()

        if not line:
            continue

        if line.startswith("#"):
            continue

        if "," not in line:
            continue

        name, url = line.split(",", 1)

        name = name.strip()
        url = url.strip()

        if not name or not url:
            continue

        if url == "#genre#":
            continue

        if not url.startswith((
            "http://",
            "https://",
            "rtmp://",
            "rtsp://",
            "rtp://",
            "udp://"
        )):
            continue

        result.append((name, url))

    return result


# =========================
# 检测直播清晰度
# =========================

def probe(url):
    command = [
        "ffprobe",
        "-v", "error",
        "-show_entries",
        "stream=codec_type,width,height",
        "-of", "json",
        url
    ]

    start = time.monotonic()

    try:
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT
        )

        elapsed = time.monotonic() - start

        if process.returncode != 0:
            return None

        data = json.loads(
            process.stdout
        )

        videos = [
            item
            for item in data.get("streams", [])
            if item.get("codec_type") == "video"
        ]

        if not videos:
            return None

        resolution = max(
            int(v.get("width") or 0)
            * int(v.get("height") or 0)
            for v in videos
        )

        if resolution <= 0:
            return None

        score = (
            resolution / 1000000 * 100
            - elapsed * 5
        )

        return score

    except (
        subprocess.TimeoutExpired,
        json.JSONDecodeError,
        ValueError,
        OSError
    ):
        return None


# =========================
# 直播合并与优选
# =========================

def update_live():
    groups = defaultdict(list)

    downloaded = 0

    for source in LIVE_SOURCES:
        try:
            text = download(source)

            channels = parse_live(text)

            if not channels:
                continue

            downloaded += 1

            for name, url in channels:
                key = normalize_name(name)

                if key:
                    groups[key].append(
                        (name, url)
                    )

        except Exception as error:
            print(
                "Live source failed:",
                source,
                error
            )

    if downloaded == 0:
        print("No live sources downloaded")
        return False

    unique = {}

    for key, items in groups.items():
        seen = set()
        unique_items = []

        for name, url in items:
            if url in seen:
                continue

            seen.add(url)
            unique_items.append(
                (name, url)
            )

        unique[key] = unique_items

    urls = list(dict.fromkeys(
        url
        for items in unique.values()
        for _, url in items
    ))

    if len(urls) > MAX_PROBES:
        print("Too many streams")
        return False

    scores = {}

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(
                probe,
                url
            ): url
            for url in urls
        }

        for future in as_completed(futures):
            url = futures[future]

            try:
                scores[url] = future.result()
            except Exception:
                scores[url] = None

    selected = []

    for key, items in unique.items():
        candidates = []

        for name, url in items:
            score = scores.get(url)

            if score is not None:
                candidates.append(
                    (score, name, url)
                )

        if not candidates:
            continue

        best = max(
            candidates,
            key=lambda item: item[0]
        )

        selected.append(
            (best[1], best[2])
        )

    if not selected:
        print("No valid live streams")
        return False

    content = "\n".join(
        f"{name},{url}"
        for name, url in selected
    ) + "\n"

    LIVE.write_text(
        content,
        encoding="utf-8"
    )

    print(
        "Live channels:",
        len(selected)
    )

    return True


# =========================
# 点播站点去重
# =========================

def deduplicate_sites(sites):
    result = []
    seen = set()

    for site in sites:
        if not isinstance(site, dict):
            continue

        key = site.get("key")

        if not key:
            continue

        if key in seen:
            continue

        seen.add(key)
        result.append(site)

    return result


# =========================
# 更新统一配置
# =========================

def update_official():
    if not OFFICIAL.exists():
        raise SystemExit(
            "official.json not found"
        )

    with OFFICIAL.open(
        "r",
        encoding="utf-8"
    ) as file:
        config = json.load(file)

    if not isinstance(config, dict):
        raise SystemExit(
            "Invalid official.json"
        )

    sites = config.get("sites", [])

    if isinstance(sites, list):
        config["sites"] = deduplicate_sites(
            sites
        )

    config["lives"] = [
        {
            "name": "流星琅琊高清直播",
            "type": 0,
            "url": LIVE_URL,
            "playerType": 1
        }
    ]

    with OFFICIAL.open(
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            config,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("Unified config updated")


# =========================
# 主程序
# =========================

def main():
    print("Starting TVBox unified update")

    live_success = update_live()

    if live_success:
        print("Live update successful")
    else:
        print("Keeping previous live.txt")

    update_official()

    print("Unified update completed")


if __name__ == "__main__":
    main()
