import json
import re
import subprocess
import time
import urllib.request
import unicodedata

from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed


# ==========================================
# 基础配置
# ==========================================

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

PROBE_TIMEOUT = 6
MAX_WORKERS = 8
MAX_CANDIDATES = 3
MAX_TOTAL_PROBES = 500

# 如果新列表比旧列表少太多，则不覆盖
MIN_RETENTION_RATIO = 0.5

ALLOWED_SCHEMES = (
    "http://",
    "https://",
    "rtmp://",
    "rtsp://",
    "rtp://",
    "udp://",
)


# ==========================================
# 下载直播列表
# ==========================================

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


# ==========================================
# 频道名称标准化
# ==========================================

def normalize_name(name):
    name = unicodedata.normalize(
        "NFKC",
        name
    )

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

    match = re.match(
        r"^CCTV(\d+)(.*)$",
        name
    )

    if match:
        number = str(int(match.group(1)))
        suffix = match.group(2)

        if "4K" in suffix:
            return f"CCTV{number}4K"

        if "8K" in suffix:
            return f"CCTV{number}8K"

        if "+" in suffix:
            return f"CCTV{number}+"

        return f"CCTV{number}"

    name = re.sub(
        r"(超清|高清|标清|1080P|720P|HD|SD)$",
        "",
        name
    )

    return name


# ==========================================
# 自动分类
# ==========================================

def classify(name):
    key = normalize_name(name)

    if key.startswith("CCTV"):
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


# ==========================================
# 解析直播 TXT
# ==========================================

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

        if not url.startswith(
            ALLOWED_SCHEMES
        ):
            continue

        result.append((name, url))

    return result


# ==========================================
# FFprobe 检测
# ==========================================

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

        elapsed = (
            time.monotonic() - start
        )

        if process.returncode != 0:
            return None

        data = json.loads(
            process.stdout
        )

        videos = [
            s
            for s in data.get("streams", [])
            if s.get("codec_type") == "video"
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
            min(
                resolution / 1000000,
                2.1
            ) * 30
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


# ==========================================
# 读取历史直播
# ==========================================

def load_old_channels():
    if not LIVE.exists():
        return {}

    try:
        text = LIVE.read_text(
            encoding="utf-8-sig"
        )
    except OSError:
        return {}

    old = {}

    for name, url in parse_live(text):
        key = normalize_name(name)

        if key and key not in old:
            old[key] = (name, url)

    return old


# ==========================================
# 直播合并、检测、去重
# ==========================================

def update_live():
    groups = defaultdict(list)

    downloaded = 0
    original_count = 0

    for source in LIVE_SOURCES:
        print("Downloading:", source)

        try:
            text = download(source)
            channels = parse_live(text)

            if not channels:
                print("No channels:", source)
                continue

            downloaded += 1
            original_count += len(channels)

            for name, url in channels:
                key = normalize_name(name)

                if key:
                    groups[key].append(
                        (name, url)
                    )

        except Exception as error:
            print(
                "Download failed:",
                source,
                error
            )

    if downloaded == 0:
        print("All sources failed")
        return False

    old_channels = load_old_channels()

    candidates = {}

    for key, items in groups.items():
        seen = set()
        unique = []

        # 优先检测历史使用线路
        old = old_channels.get(key)

        if old:
            unique.append(old)
            seen.add(old[1])

        for name, url in items:
            if url in seen:
                continue

            seen.add(url)
            unique.append((name, url))

            if len(unique) >= MAX_CANDIDATES:
                break

        candidates[key] = unique

    urls = list(dict.fromkeys(
        url
        for items in candidates.values()
        for _, url in items
    ))

    # 限制检测数量，但不放弃整次更新
    probe_urls = urls[:MAX_TOTAL_PROBES]

    print("Total candidate URLs:", len(urls))
    print("URLs to probe:", len(probe_urls))

    results = {}

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(probe, url): url
            for url in probe_urls
        }

        for future in as_completed(futures):
            url = futures[future]

            try:
                results[url] = future.result()
            except Exception:
                results[url] = None

    selected = []

    verified = 0
    fallback = 0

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

        if valid:
            best = max(
                valid,
                key=lambda x: x[0]
            )

            selected.append(
                (best[1], best[2])
            )

            verified += 1

        else:
            # 检测失败，保留历史线路
            old = old_channels.get(key)

            if old:
                selected.append(old)
            elif items:
                selected.append(items[0])

            fallback += 1

    if not selected:
        print("No channels selected")
        return False

    # 防止频道数量异常减少
    old_count = len(old_channels)

    if old_count > 0:
        ratio = len(selected) / old_count

        if ratio < MIN_RETENTION_RATIO:
            print(
                "Too many channels lost:",
                ratio
            )
            return False

    # 最终再次去重
    final = {}

    for name, url in selected:
        key = normalize_name(name)

        if key and key not in final:
            final[key] = (name, url)

    # 自动分类
    categories = defaultdict(list)

    for name, url in final.values():
        category = classify(name)

        categories[category].append(
            (name, url)
        )

    category_order = [
        "央视频道",
        "卫视频道",
        "体育频道",
        "少儿频道",
        "影视频道",
        "其他频道"
    ]

    lines = []

    for category in category_order:
        items = categories.get(
            category,
            []
        )

        if not items:
            continue

        lines.append(
            f"{category},#genre#"
        )

        for name, url in sorted(
            items,
            key=lambda x: x[0]
        ):
            lines.append(
                f"{name},{url}"
            )

    if not lines:
        return False

    content = "\n".join(lines) + "\n"

    LIVE.write_text(
        content,
        encoding="utf-8"
    )

    print("Sources downloaded:", downloaded)
    print("Original entries:", original_count)
    print("Unique channel groups:", len(groups))
    print("Streams tested:", len(probe_urls))
    print("Verified channels:", verified)
    print("Fallback channels:", fallback)
    print("Selected channels:", len(final))
    print("Duplicate channels remaining:", 0)
    print("Live update completed")

    return True


# ==========================================
# 点播站点去重
# ==========================================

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


# ==========================================
# 更新统一配置
# ==========================================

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
            "Invalid sites"
        )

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

    OFFICIAL.write_text(
        json.dumps(
            config,
            ensure_ascii=False,
            indent=2
        ) + "\n",
        encoding="utf-8"
    )

    print("Unified config updated")
    print("VOD sites:", len(config["sites"]))


# ==========================================
# 主程序
# ==========================================

def main():
    print("Starting TVBox unified update")

    live_success = update_live()

    if not live_success:
        raise SystemExit(
            "Live update failed. Old files preserved."
        )

    update_official()

    print("TVBox unified update completed")


if __name__ == "__main__":
    main()
