import asyncio
import time
import random
import os
from pathlib import Path
from typing import Optional
from loguru import logger

# Optional: Use Playwright if available
try:
    from playwright.async_api import async_playwright, BrowserContext, Page
    from playwright_stealth import stealth_async
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False
    logger.warning("⚠️  Playwright not installed. Using HTTP fallback.")

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
}

def _is_bot_protection(html: str) -> bool:
    """Detect Amazon bot protection pages"""
    html_lower = html.lower()
    return any(pattern in html_lower for pattern in [
        "enter the characters you see below",
        "captcha",
        "503 service unavailable",
        "just a moment...",
        "checking your browser",
    ])
def _is_amazon_error_page(html: str) -> bool:
    """Detect Amazon error pages (503, CAPTCHA, bot protection)"""
    html_lower = html.lower()
    error_indicators = [
        "something went wrong",
        "503 service unavailable",
        "captcha",
        "enter the characters you see below",
        "just a moment...",
        "checking your browser",
        "rayid",  # Cloudflare
        "cf-chl",  # Cloudflare
        'id="challenge"',  # CAPTCHA challenge
        'name="captcha"',
        "robot",
        "unusual traffic",
    ]
    return any(indicator in html_lower for indicator in error_indicators) or len(html) < 5000  # Real Amazon pages are >50KB


async def fetch_with_playwright(keyword: str, use_proxy: bool = False) -> str:
    """
    Fetch Amazon page using Playwright (bypasses bot protection)
    
    Args:
        keyword: Search term
        use_proxy: Whether to use residential proxy (recommended for production)
    
    Returns:
        HTML content
    """
    if not PLAYWRIGHT_AVAILABLE:
        raise ImportError("Playwright not installed. Run: pip install playwright playwright-stealth")
    
    logger.info(f"🎭 Launching browser for: {keyword}")
    
    # Configure launch options
    launch_options = {
        "headless": True,  # Set to False to see browser in action
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-web-security",
            "--disable-features=IsolateOrigins,site-per-process",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-breakpad",
            "--disable-client-side-phishing-detection",
            "--disable-component-update",
            "--disable-default-apps",
            "--disable-dev-shm-usage",
            "--disable-domain-reliability",
            "--disable-extensions",
            "--disable-features=AudioServiceOutOfProcess",
            "--disable-hang-monitor",
            "--disable-ipc-flooding-protection",
            "--disable-notifications",
            "--disable-popup-blocking",
            "--disable-prompt-on-repost",
            "--disable-renderer-backgrounding",
            "--disable-sync",
            "--disable-translate",
            "--metrics-recording-only",
            "--no-first-run",
            "--no-default-browser-check",
            "--password-store=basic",
            "--use-gl=swiftshader",
            "--enable-features=NetworkService,NetworkServiceInProcess",
            "--disable-features=site-per-process,OutOfBlinkCors",
        ]
    }
    
    # Optional: Add proxy for production
    if use_proxy:
        # Get proxy from environment variables
        proxy_url = os.getenv("HTTP_PROXY") or os.getenv("HTTPS_PROXY")
        if proxy_url:
            launch_options["proxy"] = {"server": proxy_url}
            logger.info(f"🔌 Using proxy: {proxy_url}")
    
    try:
        async with async_playwright() as p:
            # Launch browser
            browser = await p.chromium.launch(**launch_options)
            
            # Create context with realistic settings
            context = await browser.new_context(
                viewport={"width": 1920, "height": 1080},
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                locale="en-US",
                timezone_id="America/New_York",
                permissions=["geolocation"],
                geolocation={"latitude": 40.7128, "longitude": -74.0060},  # NYC
                color_scheme="light",
                has_touch=False,
                is_mobile=False,
                device_scale_factor=1,
            )
            
            # Create page and apply stealth
            page = await context.new_page()
            await stealth_async(page)  # Hide automation fingerprints
            
            # Set extra HTTP headers
            await page.set_extra_http_headers({
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            })
            
            # Navigate to Amazon search
            url = f"https://www.amazon.com/s?k={keyword.replace(' ', '+')}"
            logger.info(f"🌐 Navigating to: {url}")
            
            # Random delay before navigation (mimic human)
            await asyncio.sleep(random.uniform(1.0, 2.5))
            
            # Navigate with timeout and wait for network idle
            await page.goto(
                url,
                wait_until="networkidle",
                timeout=60000  # 60 seconds
            )
            
            # Random scroll to trigger lazy loading
            for _ in range(3):
                scroll_amount = random.randint(300, 800)
                await page.evaluate(f"window.scrollBy(0, {scroll_amount})")
                await asyncio.sleep(random.uniform(0.5, 1.5))
            
            # Wait for product cards to appear
            try:
                await page.wait_for_selector(
                    'div[data-component-type="s-search-result"]',
                    timeout=10000
                )
                logger.info("✅ Product cards detected")
            except Exception:
                logger.warning("⚠️  No product cards found (may still work)")
            
            # Extra delay to ensure all content loads
            await asyncio.sleep(random.uniform(2.0, 4.0))
            
            # Get HTML
            html = await page.content()
            if _is_amazon_error_page(html):
                # Show snippet of error page for debugging
                snippet = html[:500].replace('\n', ' ').replace('\r', '')
                logger.error(f"❌ Amazon blocked request (error page detected). Snippet: {snippet[:100]}...")
                logger.error("💡 SOLUTION: Use --use-local-html with pre-saved valid HTML snapshots")
                raise RuntimeError("Amazon served error page (bot protection active)")
            
            # Close browser
            await browser.close()
            
            logger.info(f"✅ Browser scraping successful ({len(html)} chars)")
            return html
            
    except Exception as e:
        logger.error(f"❌ Playwright error: {type(e).__name__}: {e}")
        raise

async def fetch_with_httpx(keyword: str) -> str:
    """Fallback: HTTP scraping (will likely get blocked)"""
    url = f"https://www.amazon.com/s?k={keyword.replace(' ', '+')}"
    
    # Polite delay
    delay = random.uniform(3.5, 5.5)
    logger.info(f"⏳ Waiting {delay:.1f}s before HTTP request")
    await asyncio.sleep(delay)
    
    try:
        async with httpx.AsyncClient(headers=HEADERS, timeout=30.0, follow_redirects=True) as client:
            logger.info(f"🌐 Fetching via HTTP: {url}")
            response = await client.get(url)
            response.raise_for_status()
            
            html = response.text
            
            if _is_bot_protection(html):
                logger.error("❌ Bot protection detected via HTTP")
                raise RuntimeError("Amazon blocked HTTP request")
            
            logger.info(f"✅ HTTP fetch successful ({len(html)} chars)")
            return html
            
    except Exception as e:
        logger.error(f"❌ HTTP fetch failed: {e}")
        raise

@retry(
    stop=stop_after_attempt(2),
    wait=wait_exponential(multiplier=2, min=4, max=8),
    reraise=True
)
async def fetch_amazon(
    keyword: str,
    use_local_html: bool = False,
    use_browser: bool = True,
    use_proxy: bool = False
) -> str:
    """
    Fetch Amazon search results with multiple strategies
    
    Args:
        keyword: Search term
        use_local_html: Use saved HTML snapshot if available
        use_browser: Use Playwright browser (recommended)
        use_proxy: Use proxy with browser (production only)
    
    Returns:
        HTML content
    """
    keyword_clean = keyword.replace(" ", "_")
    fallback_path = Path(f"html_snapshots/{keyword_clean}_amazon.html")
    
    # Strategy 1: Local HTML (fastest, no detection risk)
    if use_local_html and fallback_path.exists():
        logger.info(f"📂 Using fallback HTML: {fallback_path.name}")
        return fallback_path.read_text(encoding="utf-8")
    
    # Strategy 2: Browser scraping (best success rate)
    if use_browser and PLAYWRIGHT_AVAILABLE:
        try:
            html = await fetch_with_playwright(keyword, use_proxy=use_proxy)
            
            # Save for future use
            fallback_path.parent.mkdir(exist_ok=True)
            fallback_path.write_text(html, encoding="utf-8")
            logger.info(f"💾 Saved HTML snapshot to {fallback_path}")
            
            return html
        except Exception as e:
            logger.warning(f"⚠️  Browser scraping failed: {e}")
            logger.info("🔄 Falling back to HTTP scraping...")
    
    # Strategy 3: HTTP scraping (will likely fail)
    try:
        html = await fetch_with_httpx(keyword)
        
        # Save for future use
        fallback_path.parent.mkdir(exist_ok=True)
        fallback_path.write_text(html, encoding="utf-8")
        logger.info(f"💾 Saved HTML snapshot to {fallback_path}")
        
        return html
    except Exception as e:
        logger.error(f"❌ All scraping methods failed: {e}")
        
        # Last resort: Use local HTML if exists
        if fallback_path.exists():
            logger.warning(f"🔄 Using existing snapshot despite errors: {fallback_path}")
            return fallback_path.read_text(encoding="utf-8")
        
        raise RuntimeError(f"All scraping methods failed: {e}")