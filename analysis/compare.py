import re
import json
import pandas as pd
from pathlib import Path
from loguru import logger

def extract_structured_features(bullets: list[str]) -> dict:
    """Normalize unstructured bullet points into structured features"""
    text = " ".join(bullets).lower()
    features = {}
    
    # Weight patterns
    if m := re.search(r'(\d+\.?\d*)\s*(lb|lbs|pound|kg|gram|g)\b', text):
        features['weight'] = f"{m.group(1)} {m.group(2)}"
    
    # Battery life
    if m := re.search(r'(\d+)\s*-?\s*hour[s]?\s*battery', text):
        features['battery_life_hrs'] = int(m.group(1))
    
    # Attachments/count
    if m := re.search(r'(\d+)\s*(attachment|head|tip|accessor)', text):
        features['attachments_count'] = int(m.group(1))
    
    # Noise level
    if m := re.search(r'(\d+)\s*db', text):
        features['noise_db'] = int(m.group(1))
    
    # Warranty
    if "warranty" in text:
        if m := re.search(r'(\d+)-?year', text):
            features['warranty_years'] = int(m.group(1))
    
    return features

def build_feature_matrix():
    """Generate feature_matrix.csv from products.jsonl"""
    products_path = Path("data/products.jsonl")
    if not products_path.exists():
        logger.error("❌ products.jsonl not found. Run scrape first.")
        return
    
    # Load products
    products = []
    with open(products_path) as f:
        for line in f:
            if line.strip():
                products.append(json.loads(line))
    
    # Build feature rows
    rows = []
    for p in products:
        base = {
            "asin": p["asin"],
            "title": p["title"],
            "brand": p.get("brand", "N/A"),
            "price": p.get("price"),
            "rating": p.get("rating"),
            "review_count": p.get("review_count")
        }
        # Merge extracted features
        bullets = p.get("bullet_features", [])
        base.update(extract_structured_features(bullets))
        rows.append(base)
    
    # Save to CSV
    df = pd.DataFrame(rows)
    output_path = Path("data/feature_matrix.csv")
    output_path.parent.mkdir(exist_ok=True)
    df.to_csv(output_path, index=False)
    logger.info(f"✅ Saved feature matrix to {output_path} ({len(df)} products)")
    return df