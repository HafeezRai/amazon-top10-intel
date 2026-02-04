import asyncio
import json
import csv
import sys
import os
from pathlib import Path
from argparse import ArgumentParser
from loguru import logger
from scrape.fetcher import fetch_amazon
from scrape.parsers import parse_amazon_search

async def scrape_amazon_products(keyword: str, n: int = 10, use_local_html: bool = False) -> list[dict]:
    """Core scraping function (callable from CLI or API)"""
    if n < 1 or n > 20:
        raise ValueError("n must be between 1 and 20")
    
    html = await fetch_amazon(keyword, use_local_html)
    products = parse_amazon_search(html, max_results=n)
    
    if not products:
        raise ValueError("No products found. Check HTML structure or fallback files.")
    
    # Save to JSONL
    Path("data").mkdir(exist_ok=True)
    jsonl_path = Path("data/products.jsonl")
    with open(jsonl_path, "w") as f:
        for p in products:
            f.write(json.dumps(p) + "\n")
    
    # Save to CSV
    csv_path = Path("data/products.csv")
    with open(csv_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=products[0].keys())
        writer.writeheader()
        writer.writerows(products)
    
    logger.info(f"✅ Saved {len(products)} products to data/")
    return products

def main():
    parser = ArgumentParser(description="Scrape Amazon top-N products")
    parser.add_argument("--q", required=True, help="Search keyword")
    parser.add_argument("--n", type=int, default=10, help="Number of results (1-20)")
    parser.add_argument("--use-local-html", action="store_true", help="Use html_snapshots fallback")
    parser.add_argument("--use-browser", action="store_true", default=True, help="Use Playwright browser (default)")
    parser.add_argument("--use-proxy", action="store_true", help="Use proxy with browser")
    parser.add_argument("--headful", action="store_true", help="Show browser window (debug mode)")
    args = parser.parse_args()
    
    # Set headful mode via environment variable
    if args.headful:
        os.environ["PLAYWRIGHT_HEADFUL"] = "1"
    
    try:
        products = asyncio.run(scrape_amazon_products(
            keyword=args.q,
            n=args.n,
            use_local_html=args.use_local_html
        ))
        print(f"\n✨ Scraped {len(products)} products for '{args.q}'")
        print(f"   ASINs: {', '.join(p['asin'] for p in products[:3])}...")
    except Exception as e:
        logger.error(f"❌ Scraping failed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()