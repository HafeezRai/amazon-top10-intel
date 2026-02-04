"""
Amazon Search Results Parser
Handles dynamic DOM structures with multiple fallback selectors
Extracts: ASIN, title, price, rating, review_count, brand, image_url, URL
"""

import re
import json
from typing import List, Dict, Optional, Any
from bs4 import BeautifulSoup, Tag
from loguru import logger

class AmazonParser:
    """Robust Amazon search results parser with fallback selectors"""
    
    # Multiple selector strategies for each field (Amazon changes structure frequently)
    SELECTORS = {
        "product_cards": [
            # Primary: data-component-type="s-search-result"
            lambda soup: soup.select('div[data-component-type="s-search-result"]'),
            # Fallback 1: s-result-item with data-asin
            lambda soup: soup.select('div.s-result-item[data-asin]'),
            # Fallback 2: Regular result cards
            lambda soup: soup.select('div[data-asin]:not([data-asin=""])'),
        ],
        "asin": [
            lambda card: card.get("data-asin"),
        ],
        "title": [
            # Primary: h2 with product title
            lambda card: card.select_one("h2 a span"),
            # Fallback: direct h2 span
            lambda card: card.select_one("h2 span"),
            # Fallback: anchor text
            lambda card: card.select_one("h2 a"),
        ],
        "url": [
            # Primary: href from title link
            lambda card: card.select_one("h2 a[href]")["href"] if card.select_one("h2 a[href]") else None,
            # Fallback: any product link
            lambda card: card.select_one("a.a-link-normal[href]")["href"] if card.select_one("a.a-link-normal[href]") else None,
        ],
        "price_whole": [
            # Primary: a-price-whole
            lambda card: card.select_one("span.a-price-whole"),
            # Fallback: regular price span
            lambda card: card.select_one("span.a-offscreen"),
            # Fallback: deal price
            lambda card: card.select_one("span[data-a-color='price'] span.a-offscreen"),
        ],
        "price_fraction": [
            # Primary: a-price-fraction
            lambda card: card.select_one("span.a-price-fraction"),
        ],
        "rating": [
            # Primary: a-icon-star-small
            lambda card: card.select_one("span.a-icon-alt"),
            # Fallback: review rating span
            lambda card: card.select_one("span[aria-label*='out of 5']"),
            # Fallback: data-hook
            lambda card: card.select_one("span[data-hook='rating-out-of-text']"),
        ],
        "review_count": [
            # Primary: review count link
            lambda card: card.select_one("span.a-size-base.s-underline-text"),
            # Fallback: review count span
            lambda card: card.select_one("a[href*='#customerReviews'] span"),
            # Fallback: aria-label with reviews
            lambda card: card.select_one("span[aria-label*='rating']"),
        ],
        "brand": [
            # Primary: brand span
            lambda card: card.select_one("h5 span"),
            # Fallback: brand in title (will parse later)
            lambda card: None,
        ],
        "image": [
            # Primary: product image
            lambda card: card.select_one("img.s-image") or card.select_one("img[data-image-latency='s-product-image']"),
            # Fallback: any product image
            lambda card: card.select_one("img[src*='images-na.ssl-images-amazon']"),
        ],
        "sponsored": [
            # Detect sponsored badges
            lambda card: card.select_one("span.s-label-popover-hover") or card.select_one("span[aria-label*='Sponsored']"),
        ],
        "bestseller": [
            # Bestseller badge
            lambda card: card.select_one("span.s-badge-label") or card.select_one("span[aria-label*='Best Seller']"),
        ],
        "prime": [
            # Prime badge
            lambda card: card.select_one("span.aok-relative") or card.select_one("i.a-icon-prime"),
        ],
    }

    @staticmethod
    def _try_selectors(element: Any, selector_fns: List[Any]) -> Any:
        """Try multiple selector strategies until one succeeds"""
        for fn in selector_fns:
            try:
                result = fn(element)
                if result:
                    return result
            except (AttributeError, KeyError, TypeError, IndexError):
                continue
        return None

    @staticmethod
    def _extract_text(element: Any) -> Optional[str]:
        """Safely extract text from element"""
        if isinstance(element, str):
            return element.strip()
        if hasattr(element, "get_text"):
            return element.get_text().strip()
        if hasattr(element, "text"):
            return element.text.strip()
        return str(element).strip() if element else None

    @staticmethod
    def _parse_price(whole_elem: Any, fraction_elem: Any) -> Optional[float]:
        """Parse price from whole and fraction elements"""
        try:
            # Try combined price first (e.g., "$129.99")
            price_text = AmazonParser._extract_text(whole_elem)
            if price_text:
                # Remove currency symbols and commas
                cleaned = re.sub(r'[^\d.]', '', price_text)
                if cleaned:
                    return float(cleaned)
            
            # Try separate whole + fraction
            whole = AmazonParser._extract_text(whole_elem)
            fraction = AmazonParser._extract_text(fraction_elem)
            
            if whole and fraction:
                return float(f"{whole}.{fraction}")
            elif whole:
                return float(re.sub(r'[^\d.]', '', whole))
        except (ValueError, TypeError):
            pass
        return None

    @staticmethod
    def _parse_rating(element: Any) -> Optional[float]:
        """Parse rating from '4.5 out of 5' format"""
        text = AmazonParser._extract_text(element)
        if text:
            # Extract first number (rating)
            match = re.search(r'([\d.]+)', text)
            if match:
                try:
                    return float(match.group(1))
                except ValueError:
                    pass
        return None

    @staticmethod
    def _parse_review_count(element: Any) -> Optional[int]:
        """Parse review count (handles '1,234', '1.2K', etc.)"""
        text = AmazonParser._extract_text(element)
        if text:
            # Remove non-numeric except K/M for thousands/millions
            text = text.lower()
            
            # Handle 'K' and 'M' suffixes
            multiplier = 1
            if 'k' in text:
                multiplier = 1000
                text = text.replace('k', '')
            elif 'm' in text:
                multiplier = 1000000
                text = text.replace('m', '')
            
            # Extract number
            match = re.search(r'([\d,.]+)', text)
            if match:
                num_str = match.group(1).replace(',', '').replace('.', '')
                try:
                    return int(float(num_str) * multiplier)
                except (ValueError, TypeError):
                    pass
        return None

    @staticmethod
    def _extract_brand_from_title(title: str) -> Optional[str]:
        """Heuristic: extract brand from title (first word or known brands)"""
        if not title:
            return None
        
        # Common brand patterns
        brand_indicators = [
            r'^([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)',  # Capitalized words at start
        ]
        
        for pattern in brand_indicators:
            match = re.match(pattern, title)
            if match:
                return match.group(1)
        return None

    @staticmethod
    def _normalize_url(url: str) -> str:
        """Normalize Amazon URL to absolute product URL"""
        if not url:
            return ""
        
        # Remove tracking parameters
        url = url.split("?")[0]
        
        # Ensure absolute URL
        if url.startswith("/"):
            url = f"https://www.amazon.com{url}"
        
        # Extract product URL from search result redirect
        if "/dp/" in url or "/gp/product/" in url:
            # Keep only up to product ID
            parts = url.split("/")
            for i, part in enumerate(parts):
                if part in ["dp", "gp"]:
                    url = "/".join(parts[:i+2])
                    break
        
        return url

    @staticmethod
    def _extract_asin_from_url(url: str) -> Optional[str]:
        """Extract ASIN from product URL"""
        if not url:
            return None
        
        # Pattern: /dp/B0XXXXXX or /gp/product/B0XXXXXX
        match = re.search(r'/[dg]p/([A-Z0-9]{10})', url)
        if match:
            return match.group(1)
        
        # Fallback: extract from data-asin or URL parameters
        match = re.search(r'([A-Z0-9]{10})', url)
        if match:
            return match.group(1)
        
        return None

    def parse_search_results(self, html: str, max_results: int = 10) -> List[Dict[str, Any]]:
        """
        Parse Amazon search results page
        
        Args:
            html: Raw HTML content
            max_results: Maximum number of products to extract
            
        Returns:
            List of product dictionaries
        """
        soup = BeautifulSoup(html, "lxml")
        products = []
        
        # Extract product cards
        product_cards = self._try_selectors(soup, self.SELECTORS["product_cards"])
        
        if not product_cards:
            logger.error("❌ No product cards found. HTML structure may have changed.")
            return []
        
        logger.info(f"📦 Found {len(product_cards)} product cards")
        
        for i, card in enumerate(product_cards):
            if i >= max_results:
                break
            
            try:
                product = self._parse_product_card(card)
                if product and product.get("asin"):
                    products.append(product)
                    logger.debug(f"  ✓ Parsed: {product['title'][:50]}... (ASIN: {product['asin']})")
                else:
                    logger.warning(f"  ✗ Skipped card {i+1}: missing ASIN or critical data")
            except Exception as e:
                logger.error(f"  ✗ Error parsing card {i+1}: {e}")
                continue
        
        logger.info(f"✅ Successfully parsed {len(products)}/{max_results} products")
        return products

    def _parse_product_card(self, card: Tag) -> Optional[Dict[str, Any]]:
        """Parse individual product card"""
        
        # Extract ASIN (critical field)
        asin = self._try_selectors(card, self.SELECTORS["asin"])
        if not asin:
            return None
        
        # Extract title
        title_elem = self._try_selectors(card, self.SELECTORS["title"])
        title = self._extract_text(title_elem)
        
        if not title:
            logger.warning(f"Missing title for ASIN: {asin}")
            return None
        
        # Extract URL
        url_elem = self._try_selectors(card, self.SELECTORS["url"])
        url = self._normalize_url(self._extract_text(url_elem))
        
        # Fallback: extract ASIN from URL if not in data-asin
        if not asin and url:
            asin = self._extract_asin_from_url(url)
        
        # Extract price
        price_whole = self._try_selectors(card, self.SELECTORS["price_whole"])
        price_fraction = self._try_selectors(card, self.SELECTORS["price_fraction"])
        price = self._parse_price(price_whole, price_fraction)
        
        # Extract rating
        rating_elem = self._try_selectors(card, self.SELECTORS["rating"])
        rating = self._parse_rating(rating_elem)
        
        # Extract review count
        review_elem = self._try_selectors(card, self.SELECTORS["review_count"])
        review_count = self._parse_review_count(review_elem)
        
        # Extract brand
        brand_elem = self._try_selectors(card, self.SELECTORS["brand"])
        brand = self._extract_text(brand_elem)
        if not brand:
            brand = self._extract_brand_from_title(title)
        
        # Extract image
        image_elem = self._try_selectors(card, self.SELECTORS["image"])
        image_url = image_elem.get("src") if image_elem else None
        
        # Extract badges
        sponsored_elem = self._try_selectors(card, self.SELECTORS["sponsored"])
        bestseller_elem = self._try_selectors(card, self.SELECTORS["bestseller"])
        prime_elem = self._try_selectors(card, self.SELECTORS["prime"])
        
        product = {
            "asin": asin,
            "title": title,
            "url": url,
            "price": price,
            "currency": "USD",
            "rating": rating,
            "review_count": review_count,
            "brand": brand or "Unknown",
            "image_url": image_url,
            "is_sponsored": bool(sponsored_elem),
            "is_bestseller": bool(bestseller_elem),
            "is_prime": bool(prime_elem),
            "bullet_features": [],  # Will require product page scrape (optional)
            "dimensions": None,
            "weight": None,
            "category": None,
        }
        
        # Log missing optional fields
        missing = []
        if price is None:
            missing.append("price")
        if rating is None:
            missing.append("rating")
        if review_count is None:
            missing.append("review_count")
        
        if missing:
            logger.debug(f"  ⚠️  ASIN {asin}: missing {', '.join(missing)}")
        
        return product

    def parse_product_detail(self, html: str, asin: str) -> Dict[str, Any]:
        """
        Parse individual product detail page for richer data
        (Optional: called after search results for deeper extraction)
        
        Extracts: bullet features, dimensions, weight, category breadcrumb
        """
        soup = BeautifulSoup(html, "lxml")
        details = {}
        
        # Extract bullet features
        bullets = []
        bullet_selectors = [
            lambda s: s.select("#feature-bullets ul li span.a-list-item"),
            lambda s: s.select("ul.a-unordered-list.a-vertical li span"),
            lambda s: s.select("div#productDescription p"),
        ]
        
        for selector in bullet_selectors:
            elems = selector(soup)
            if elems:
                bullets = [self._extract_text(e) for e in elems if self._extract_text(e)]
                break
        
        details["bullet_features"] = bullets
        
        # Extract dimensions/weight from product details table
        tech_specs = {}
        spec_tables = soup.select("#productDetails_techSpec_section_1 table, #prodDetails table")
        
        for table in spec_tables:
            rows = table.select("tr")
            for row in rows:
                th = row.select_one("th")
                td = row.select_one("td")
                if th and td:
                    key = self._extract_text(th).lower()
                    value = self._extract_text(td)
                    
                    if "dimensions" in key or "size" in key:
                        tech_specs["dimensions"] = value
                    elif "weight" in key:
                        tech_specs["weight"] = value
                    elif "brand" in key:
                        tech_specs["brand"] = value
        
        details.update(tech_specs)
        
        # Extract category breadcrumb
        breadcrumb = []
        breadcrumb_selectors = [
            lambda s: s.select("#wayfinding-breadcrumbs_feature_div ul li a"),
            lambda s: s.select("nav#breadcrumb ul li a"),
        ]
        
        for selector in breadcrumb_selectors:
            elems = selector(soup)
            if elems:
                breadcrumb = [self._extract_text(e) for e in elems if self._extract_text(e)]
                break
        
        if breadcrumb:
            details["category"] = " > ".join(breadcrumb)
            details["category_list"] = breadcrumb
        
        logger.info(f"✅ Parsed detail page for ASIN {asin}: {len(bullets)} features, category: {details.get('category', 'N/A')}")
        
        return details


def parse_amazon_search(html: str, max_results: int = 10) -> List[Dict[str, Any]]:
    """
    Convenience function to parse Amazon search results
    
    Args:
        html: Raw HTML content
        max_results: Maximum number of products to extract
        
    Returns:
        List of product dictionaries
    """
    parser = AmazonParser()
    return parser.parse_search_results(html, max_results=max_results)


def parse_amazon_product_detail(html: str, asin: str) -> Dict[str, Any]:
    """
    Convenience function to parse product detail page
    
    Args:
        html: Raw HTML content
        asin: Product ASIN
        
    Returns:
        Dictionary of extracted details
    """
    parser = AmazonParser()
    return parser.parse_product_detail(html, asin)