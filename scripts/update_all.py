import json
import re
import subprocess
import time
import urllib.request

from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed


# ==================================
# 基础设置
# ==================================

OFFICIAL = Path("official.json")
LIVE = Path("live.txt")

LIVE_SOURCES = [
    "http://8.138.7.223/live.txt",
]

LIVE_URL = (
    "https://raw.githubusercontent.com/"
    "liuxinglangya/liuxing-tvbox-source/"
    "main/live.txt"
)

# 单条线路检测超时
PROBE_TIMEOUT = 6

# 并发检测数量
MAX_WORKERS = 8

# 每个频道最多检测3条线路
MAX_CANDIDATES = 3

# 每次最多检测500条线路
MAX_TOTAL_PROBES = 500


# ==================================
# 下载直播列表
# ==================================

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


# ==================================
# 频道名称标准化
# ==================================

def normalize_name(name):
    name = name.strip().upper()

    name = name.replace("中央电视台", "CCTV")
    name = name.replace("央视", "CCTV")

    name = re.sub(
        r"[\s_\-]+",
        "",
        name
    )

    # 统一 CCTV 常见名称
    match = re.match(
        r"^CCTV(\d+)(.*)$",
        name
    )

    if match:
        number = match.group(1)
        suffix = match.group(2)

        # 保留4K、8K等独立频道
        if "4K" in suffix or "8K" in suffix:
            return "CCTV" + number + suffix

        return "CCTV" + number

    # 删除普通频道末尾清晰度标记
    name = re.sub(
        r"(超清|高清|标清|1080P|720P|HD|SD)$",
        "",
        name
    )

    return name


# ==================================
# 自动分类
# ==================================

def classify(name):
    key = normalize_name(name)

    if key.startswith("CCTV"):
        return "央视频道"

    if "卫视" in name:
        return "卫视频道"

    if any(
        word in name
        for word in ("电影", "影视", "剧场")
    ):
        return "影视频道"

    if any(
        word in name
        for word in ("体育", "足球", "篮球")
    ):
        return "体育频道"

    if any(
        word in name
        for word in ("少儿", "卡通", "动画")
    ):
        return "少儿频道"

    return "其他频道"


# ==================================
# 解析 TXT 直播列表
# ==================================

def parse_live(text):
    channels = []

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

        channels.append((name, url))

    return channels


# ==================================
# FFprobe 检测线路
# ==================================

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
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT
        )

        elapsed = time.monotonic() - start

        if result.returncode != 0:
            return None

        data = json.loads(result.stdout)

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

        # 流畅优先，同时考虑清晰度
        score = (
            min(resolution / 1000000, 2.1) * 30
            - elapsed * 25
        )

        return {
            "score": score,
            "resolution": resolution,
            "elapsed": elapsed
        }

    except (
        subprocess.TimeoutExpired,
        json.JSONDecodeError,
        ValueError,
        OSError
    ):
        return None


# ==================================
# 直播合并、去重、优选
# ==================================

def update_live():
    groups = defaultdict(list)

    downloaded = 0

    for source in LIVE_SOURCES:
        print("Downloading:", source)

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
            print("Download failed:", error)

    if downloaded == 0:
        print("All downloads failed")
        print("Keeping old live.txt")
        return False

    # 每个频道按URL去重
    candidates = {}

    for key, items in groups.items():
        seen = set()
        unique = []

        for name, url in items:
            if url in seen:
                continue

            seen.add(url)
            unique.append((name, url))

            if len(unique) >= MAX_CANDIDATES:
                break

        if unique:
            candidates[key] = unique

    # 汇总检测地址
    urls = list(dict.fromkeys(
        url
        for items in candidates.values()
        for _, url in items
    ))

    if len(urls) > MAX_TOTAL_PROBES:
        print("Too many candidates")
        print("Keeping old live.txt")
        return False

    print("Testing:", len(urls), "streams")

    results = {}

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(probe, url): url
            for url in urls
        }

        for future in as_completed(futures):
            url = futures[future]

            try:
                results[url] = future.result()
            except Exception:
                results[url] = None

    selected = []

    for key, items in candidates.items():
        valid = []

        for name, url in items:
            result = results.get(url)

            if result is None:
                continue

            valid.append(
                (
                    result["score"],
                    name,
                    url
                )
            )

        if not valid:
            continue

        best = max(
            valid,
            key=lambda item: item[0]
        )

        selected.append(
            (best[1], best[2])
        )

    if not selected:
        print("No valid streams")
        print("Keeping old live.txt")
        return False

    # 自动分组
    categories = defaultdict(list)

    for name, url in selected:
        category = classify(name)
        categories[category].append(
            (name, url)
        )

    order = [
        "央视频道",
        "卫视频道",
        "影视频道",
        "体育频道",
        "少儿频道",
        "其他频道"
    ]

    lines = []

    for category in order:
        items = categories.get(category, [])

        if not items:
            continue

        lines.append(
            f"{category},#genre#"
        )

        for name, url in sorted(
            items,
            key=lambda item: item[0]
        ):
            lines.append(
                f"{name},{url}"
            )

    if not lines:
        return False

    LIVE.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8"
    )

    print("Sources downloaded:", downloaded)
    print("Channel groups:", len(groups))
    print("Selected channels:", len(selected))
    print("Live update completed")

    return True


# ==================================
# 点播接口去重
# ==================================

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


# ==================================
# 更新统一配置
# ==================================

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

    sites = config.get("sites")

    if not isinstance(sites, list) or not sites:
        raise SystemExit(
            "Invalid or empty sites"
        )

    config["sites"] = deduplicate_sites(sites)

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

    print("Unified configuration updated")


# ==================================
# 主程序
# ==================================

def main():
    print("Starting unified TVBox update")

    live_success = update_live()

    if live_success:
        print("Live update successful")
    else:
        print("Old live.txt preserved")

    update_official()

    print("Unified update completed")


if __name__ == "__main__":
    main()
