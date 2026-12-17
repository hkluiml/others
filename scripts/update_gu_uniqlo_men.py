#!/usr/bin/env python3
"""Fetch GU Hong Kong + UNIQLO Hong Kong men's products and write products.json.

Uses the official stores' public product-search API (the same endpoint their
category pages call):
  GU:     POST https://d.gu-global.com/hk/p/search/products/by-category
  UNIQLO: POST https://d.uniqlo.com.hk/p/search/products/by-category

Standard library only. Run from anywhere:
  python3 scripts/update_gu_uniqlo_men.py

Safety: if fewer than 80 products in total, or fewer than 30 for either
brand, the script exits non-zero WITHOUT overwriting the existing
products.json, so a bad day at the official stores cannot shrink the
catalog. The file is written atomically (temp file + rename).
"""

import argparse
import concurrent.futures
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HKT = timezone(timedelta(hours=8), name="Asia/Hong_Kong")

# Note: a Chrome user-agent makes GU's bot protection hang the request;
# a Safari UA is served normally by both stores.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15"
)

PAGE_SIZE = 72          # products requested per page; all pages are fetched
MAX_PAGES = 40          # safety cap per category (40 x 72 = 2880 products)
MIN_TOTAL = 80
MIN_PER_BRAND = 30
REQUEST_TIMEOUT = 30
RETRIES = 3
PAUSE_SECONDS = 0.4     # be polite between requests

BRANDS = [
    {
        "brand": "GU",
        "api_url": "https://d.gu-global.com/hk/p/search/products/by-category",
        "detail_base": "https://d.gu-global.com/hk",
        "site_base": "https://www.gu-global.com/hk/zh_HK",
        "image_base": "https://www.gu-global.com/hk",
        "catalog_url": "https://www.gu-global.com/hk/zh_HK/men.html",
        "all_category": "men-all",
        "categories": [
            ("men-outer", "外套"),
            ("men-tshirtsweat", "上衣"),
            ("men-shirtpolo", "上衣"),
            ("men-sweat", "上衣"),
            ("men-knitcardigan", "針織"),
            ("men-bottoms", "褲裝"),
            ("men-shoes-all", "鞋款"),
            ("men-bagsaccessories", "配飾"),
            ("men-underwearsocks", "內衣．襪子"),
            ("men-loungeset-all", "居家服"),
        ],
    },
    {
        "brand": "UNIQLO",
        "api_url": "https://d.uniqlo.com.hk/p/search/products/by-category",
        "detail_base": "https://d.uniqlo.com.hk",
        "site_base": "https://www.uniqlo.com.hk/zh_HK",
        "image_base": "https://www.uniqlo.com.hk",
        "catalog_url": "https://www.uniqlo.com.hk/zh_HK/men.html",
        "all_category": "all-men",
        "categories": [
            ("all-men-outerwear", "外套"),
            ("all-men-tops-tshirts", "上衣"),
            ("all-men-shirts-polo", "上衣"),
            ("all-men-tops-sweat", "上衣"),
            ("all-men-tops-fleece", "上衣"),
            ("all-men-tops-knitwear", "針織"),
            ("all-men-bottoms", "褲裝"),
            ("all-men-accessories-shoes", "鞋款"),
            ("all-men-accessories", "配飾"),
            ("all-men-innerwear", "內衣．襪子"),
            ("all-men-loungewear", "居家服"),
        ],
    },
]


def fetch_category(brand_cfg, category_code, page=1):
    """POST one category search page; return (raw product list, total)."""
    payload = {
        "pageInfo": {"page": page, "pageSize": PAGE_SIZE},
        "belongTo": "pc",
        "rank": "overall",
        "priceRange": {"low": 0, "high": 0},
        "color": [],
        "size": [],
        "identity": [],
        "exist": [],
        "categoryCode": category_code,
        "byCateCodeWithLineUp": False,
        "searchFlag": False,
        "description": "",
        "stockFilter": "warehouse",
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "langCode": "zh_HK",
        "Referer": f"{brand_cfg['site_base']}/c/{category_code}.html",
    }
    last_error = None
    for attempt in range(1, RETRIES + 1):
        try:
            request = urllib.request.Request(
                brand_cfg["api_url"], data=body, headers=headers, method="POST"
            )
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as resp:
                data = json.load(resp)
            if not data.get("success") or not data.get("resp"):
                raise ValueError(f"unexpected API response: {str(data)[:200]}")
            resp = data["resp"][0]
            return resp.get("productList") or [], resp.get("productSum") or 0
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < RETRIES:
                time.sleep(2 * attempt)
    raise RuntimeError(f"{brand_cfg['brand']} {category_code}: {last_error}")


def fetch_category_all(brand_cfg, category_code):
    """Fetch every page of a category so no products are left behind."""
    items = []
    page = 1
    while page <= MAX_PAGES:
        page_items, total = fetch_category(brand_cfg, category_code, page)
        items.extend(page_items)
        if not page_items or len(items) >= total:
            break
        page += 1
        time.sleep(PAUSE_SECONDS)
    return items


def is_mens(item):
    """Men's or unisex only; these items all come from men's categories."""
    sex = str(item.get("sex") or item.get("gender") or "")
    if "男女通用" in sex or "男裝" in sex:
        return True
    if any(word in sex for word in ("女", "童", "嬰", "幼兒")):
        return False
    return True  # no gender marker, but listed in a men's category


def reclassify(name, category_label):
    """Correct the category from the product name when the source category
    is a broad merchandising bucket. E.g. GU's sweat category and UNIQLO's
    fleece/sweat categories also contain sweat pants and shorts, which
    belong in 褲裝, not 上衣. Innerwear keeps its label even though
    平腳短褲 contains 短褲, and lounge sets stay in 居家服."""
    lower = name.lower()
    if any(k in lower for k in ("boxer", "briefs")) or any(
        k in name for k in ("平腳", "內褲", "襪")
    ):
        return "內衣．襪子"
    if any(k in name for k in ("居家", "睡衣")) or any(
        k in lower for k in ("lounge set", "pajamas", "pyjamas")
    ):
        return "居家服"
    if any(k in lower for k in ("shoes", "sneakers", "loafers", "boots")) or "鞋" in name:
        return "鞋款"
    # Word boundaries so BAGGY jeans don't match "bag"; 帽子/ending 帽 so
    # 連帽 (hooded) jackets and hoodies don't match "hat".
    if re.search(
        r"\b(bag|backpack|pouch|cap|beanie|belt|gloves|scarf|necklace|bracelet)\b",
        lower,
    ) or any(
        k in name for k in ("袋", "背包", "帽子", "腰帶", "手套", "圍巾", "項鍊", "手鏈")
    ) or name.rstrip().endswith("帽"):
        return "配飾"
    if any(
        k in lower
        for k in ("pants", "shorts", "jeans", "trousers", "joggers", "leggings", "slacks")
    ) or "褲" in name:
        return "褲裝"
    if category_label == "其他":
        # Items only found via the all-men category: guess from the name.
        if any(k in lower for k in ("jacket", "coat", "parka", "blouson", "vest")) or any(
            k in name for k in ("外套", "大衣", "背心")
        ):
            return "外套"
        if any(k in lower for k in ("knit", "cardigan", "sweater")) or any(
            k in name for k in ("針織", "冷衫")
        ):
            return "針織"
        if any(
            k in lower
            for k in ("t-shirt", "tee", "shirt", "polo", "sweat", "hoodie", "tank")
        ) or any(k in name for k in ("上衣", "恤衫", "衛衣", "恤")):
            return "上衣"
    return category_label


def product_tags(name, category):
    """Extra cross-category tags. Lui likes oversize / short (boxy) fits,
    so tops and outerwear with those cuts get their own filter chip."""
    tags = []
    if category in ("上衣", "外套", "針織"):
        lower = name.lower()
        if any(k in lower for k in ("oversized", "oversize", "boxy", "cropped")) or any(
            k in name for k in ("短身", "短版", "寬版")
        ):
            tags.append("oversize-short")
    return tags


def normalize(brand_cfg, category_label, item):
    product_code = str(item.get("productCode") or "").strip()
    name = str(item.get("name") or item.get("shortName") or "").strip()
    price = item.get("minPrice")
    if not product_code or not name or not isinstance(price, (int, float)) or price <= 0:
        return None
    if not is_mens(item):
        return None
    if str(item.get("stock") or "Y").upper() == "N":
        return None

    origin = item.get("originPrice")
    original_price = origin if isinstance(origin, (int, float)) and origin > price else None

    min_size = str(item.get("minSize") or "").strip()
    max_size = str(item.get("maxSize") or "").strip()
    if min_size and max_size and min_size != max_size:
        sizes = [f"{min_size}–{max_size}"]
    elif min_size or max_size:
        sizes = [min_size or max_size]
    else:
        sizes = []

    main_pic = str(item.get("mainPic") or "").strip()
    if main_pic.startswith("http"):
        image = main_pic
    elif main_pic:
        image = brand_cfg["image_base"] + "/" + main_pic.lstrip("/")
    else:
        image = ""

    # Official colour-chip images, shown as dots on each card like the
    # stores' own listing pages (patterned fabrics get patterned chips).
    # Derive chips from colorPic (one entry per colour in colorNums)
    # because chipPic occasionally omits a colour.
    colors = []
    chip_paths = [
        str(pic).replace("/sku/225/", "/chip/22/")
        for pic in (item.get("colorPic") or [])
    ] or list(item.get("chipPic") or [])
    for chip in chip_paths:
        chip = str(chip or "").strip()
        if not chip:
            continue
        url = chip if chip.startswith("http") else (
            brand_cfg["image_base"] + "/" + chip.lstrip("/")
        )
        if url not in [c["img"] for c in colors]:
            colors.append({"img": url, "soldOut": False})

    return {
        "brand": brand_cfg["brand"],
        "name": name,
        "price": price,
        "originalPrice": original_price,
        "category": reclassify(name, category_label),
        "tags": product_tags(name, reclassify(name, category_label)),
        "image": image,
        "colors": colors,
        "url": f"{brand_cfg['site_base']}/product-detail.html?productCode={product_code}",
        "sizes": sizes,
        "code": str(item.get("code") or product_code),
    }


def fetch_detail_colors(brand_cfg, product):
    """Replace listing colours with the product-detail colour list.

    The category API only returns colours that still have stock, so a
    clearance item can show 1 dot while its product page lists 3 colours
    (2 sold out). The detail API's colorList has every colour; a colour
    is sold out when every size's stock for it is zero. On any failure
    the listing colours are kept unchanged.
    """
    product_code = product["url"].rsplit("productCode=", 1)[-1]
    url = f"{brand_cfg['detail_base']}/p/product/detail/?productCode={product_code}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "langCode": "zh_HK",
            "Referer": product["url"],
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:
            data = json.load(resp)
        detail = data["resp"][0]
        color_list = detail["spuInfo"]["summary"]["colorList"]
        rows = detail["spuInfo"].get("rows") or []
        stocks = (detail.get("stockInfo") or {}).get("skuStocks") or {}
    except Exception:
        return product
    if not color_list:
        return product
    stock_by_color = {}
    for row in rows:
        color_no = row.get("colorNo")
        stock_by_color[color_no] = stock_by_color.get(color_no, 0) + (
            stocks.get(row.get("productId")) or 0
        )
    colors = []
    for entry in color_list:
        chip = str(entry.get("chipPic") or "").strip()
        if not chip:
            continue
        img = chip if chip.startswith("http") else (
            brand_cfg["image_base"] + "/" + chip.lstrip("/")
        )
        # Multi-batch products repeat the same colour chip per batch code.
        if img in [c["img"] for c in colors]:
            continue
        colors.append({
            "img": img,
            "name": str(entry.get("styleText") or "").strip(),
            "soldOut": stock_by_color.get(entry.get("colorNo"), 0) <= 0,
        })
    if colors:
        product["colors"] = colors
    return product


def enrich_colors(brand_cfg, products):
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(lambda p: fetch_detail_colors(brand_cfg, p), products))


def fetch_brand(brand_cfg):
    """Fetch every product: all pages of each category, plus the parent
    all-men category to catch anything the subcategories miss."""
    per_category = []
    seen = set()
    category_list = list(brand_cfg["categories"]) + [
        (brand_cfg["all_category"], "其他")
    ]
    for category_code, label in category_list:
        try:
            raw_items = fetch_category_all(brand_cfg, category_code)
        except RuntimeError as exc:
            print(f"WARNING: {exc}", file=sys.stderr)
            raw_items = []
        products = []
        for item in raw_items:
            product = normalize(brand_cfg, label, item)
            if product is None:
                continue
            key = (product["brand"], product["url"])
            if key in seen:
                continue
            seen.add(key)
            products.append(product)
        print(f"{brand_cfg['brand']} {category_code} ({label}): {len(products)} products")
        per_category.append(products)
        time.sleep(PAUSE_SECONDS)

    # Round-robin across categories so the catalog stays diverse instead
    # of being dominated by the first categories fetched. No cap: every
    # fetched product is included.
    selected = []
    index = 0
    while True:
        progressed = False
        for products in per_category:
            if index < len(products):
                selected.append(products[index])
                progressed = True
        if not progressed:
            break
        index += 1
    return enrich_colors(brand_cfg, selected)


def interleave(brands_products):
    merged = []
    index = 0
    while True:
        progressed = False
        for products in brands_products:
            if index < len(products):
                merged.append(products[index])
                progressed = True
        if not progressed:
            return merged
        index += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_output = (
        Path(__file__).resolve().parent.parent
        / "gu-uniqlo-men" / "data" / "products.json"
    )
    parser.add_argument("--output", type=Path, default=default_output)
    args = parser.parse_args()

    brands_products = [fetch_brand(cfg) for cfg in BRANDS]
    counts = {cfg["brand"]: len(products)
              for cfg, products in zip(BRANDS, brands_products)}
    total = sum(counts.values())
    print(f"Fetched: {counts} total={total}")

    if total < MIN_TOTAL or any(n < MIN_PER_BRAND for n in counts.values()):
        print(
            f"ERROR: too few products (total={total}, per brand={counts}); "
            "keeping the existing products.json untouched.",
            file=sys.stderr,
        )
        return 1

    products = interleave(brands_products)
    payload = {
        "updatedAt": datetime.now(HKT).isoformat(timespec="seconds"),
        "counts": counts,
        "sources": [
            {
                "brand": cfg["brand"],
                "api": cfg["api_url"],
                "catalog": cfg["catalog_url"],
                "categories": [code for code, _label in cfg["categories"]],
            }
            for cfg in BRANDS
        ],
        "products": products,
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = args.output.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp_path, args.output)
    print(f"Wrote {len(products)} products to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
