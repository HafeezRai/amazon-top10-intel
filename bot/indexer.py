import os
import json
import numpy as np
import faiss
from pathlib import Path
from loguru import logger
from sentence_transformers import SentenceTransformer
import dashscope
from dashscope import Generation

class IndexManager:
    def __init__(self):
        self.index = None
        self.metadata = []
        
        # Initialize embedding model (local, no API needed)
        self.embedding_model = SentenceTransformer('all-MiniLM-L6-v2')
        logger.info("✅ Loaded embedding model: all-MiniLM-L6-v2")
        
        # Initialize Qwen API
        self.qwen_api_key = os.getenv("QWEN_API_KEY")
        self.qwen_model = os.getenv("QWEN_MODEL", "qwen-max")
        
        if not self.qwen_api_key:
            logger.warning("⚠️  QWEN_API_KEY not set. Q&A will use fallback mode (no LLM).")
            logger.warning("💡 Set it in .env: QWEN_API_KEY=sk-xxxxxx")
            self.qwen_enabled = False
        else:
            dashscope.api_key = self.qwen_api_key
            self.qwen_enabled = True
            # Test API connectivity
            try:
                test_resp = Generation.call(
                    model="qwen-turbo",  # Fast/cheap test model
                    prompt="test",
                    max_tokens=5
                )
                if test_resp.status_code == 200:
                    logger.info(f"✅ Qwen API connected (model: {self.qwen_model})")
                else:
                    logger.warning(f"⚠️  Qwen API warning: {test_resp.code} - {test_resp.message}")
            except Exception as e:
                logger.warning(f"⚠️  Qwen API test failed: {e}")
                self.qwen_enabled = False

    def _load_products(self) -> list[dict]:
        """Load products from JSONL with validation"""
        products = []
        path = Path("data/products.jsonl")
        if not path.exists():
            raise FileNotFoundError("products.jsonl not found. Run scrape first.")
        
        with open(path, encoding="utf-8") as f:
            for line_num, line in enumerate(f, 1):
                if line.strip():
                    try:
                        prod = json.loads(line)
                        if all(k in prod for k in ["asin", "title"]):
                            products.append(prod)
                        else:
                            logger.warning(f"Skipping invalid product at line {line_num}")
                    except json.JSONDecodeError as e:
                        logger.warning(f"JSON decode error at line {line_num}: {e}")
        return products

    def build_index(self):
        """Build FAISS index from products"""
        products = self._load_products()
        if not products:
            raise ValueError("No valid products to index")
        
        docs = []
        self.metadata = []
        for p in products:
            content = f"{p['title']}. Features: {' '.join(p.get('bullet_features', []))}"
            docs.append(content)
            self.metadata.append({
                "asin": p["asin"],
                "title": p["title"],
                "content": content,
                "price": p.get("price"),
                "rating": p.get("rating"),
                "review_count": p.get("review_count"),
                "brand": p.get("brand", "Unknown")
            })
        
        logger.info(f"Generating embeddings for {len(docs)} products...")
        embeddings = self.embedding_model.encode(docs, show_progress_bar=False)
        
        dim = embeddings.shape[1]
        self.index = faiss.IndexFlatL2(dim)
        self.index.add(np.array(embeddings).astype('float32'))
        logger.info(f"✅ Built FAISS index with {self.index.ntotal} vectors")

    def save_index(self):
        """Save index and metadata"""
        Path("data").mkdir(exist_ok=True)
        if self.index:
            faiss.write_index(self.index, "data/products.index")
        
        with open("data/index_metadata.json", "w", encoding="utf-8") as f:
            json.dump(self.metadata, f, indent=2, ensure_ascii=False)
        logger.info("✅ Saved index and metadata")

    def load_index(self):
        """Load existing index"""
        index_path = Path("data/products.index")
        meta_path = Path("data/index_metadata.json")
        
        if not index_path.exists() or not meta_path.exists():
            raise FileNotFoundError("Index files not found. Run /scrape or /index first.")
        
        self.index = faiss.read_index(str(index_path))
        with open(meta_path, encoding="utf-8") as f:
            self.metadata = json.load(f)
        logger.info(f"✅ Loaded index with {self.index.ntotal} vectors")

    def _generate_answer_fallback(self, question: str, sources: list) -> str:
        """Fallback answer generation without LLM (rule-based)"""
        logger.info("🔄 Using fallback answer generation (Qwen disabled)")
        
        # Extract price info for price questions
        if any(word in question.lower() for word in ["cheap", "cheapest", "price", "cost", "afford"]):
            valid_prices = [
                (src["price"], src["title"], src["asin"])
                for src in sources
                if src.get("price") is not None
            ]
            if valid_prices:
                cheapest = min(valid_prices, key=lambda x: x[0])
                return f"The cheapest option is {cheapest[1]} at ${cheapest[0]:.2f} [ASIN: {cheapest[2]}]."
        
        # Extract rating info for rating questions
        if any(word in question.lower() for word in ["best", "rating", "highest", "top"]):
            valid_ratings = [
                (src["rating"], src["title"], src["asin"])
                for src in sources
                if src.get("rating") is not None
            ]
            if valid_ratings:
                best = max(valid_ratings, key=lambda x: x[0])
                return f"The highest rated is {best[1]} with {best[0]} stars [ASIN: {best[2]}]."
        
        # Generic answer
        products_list = "\n".join([
            f"- {src['brand']} {src['title'][:50]}... [ASIN: {src['asin']}]"
            for src in sources[:3]
        ])
        return f"Based on scraped products:\n{products_list}\n\nNote: LLM generation disabled (Qwen API key not configured)."

    def query(self, question: str, top_k: int = 3) -> tuple[str, list]:
        """RAG query with Qwen (or fallback)"""
        if not self.index or not self.metadata:
            raise ValueError("Index not initialized. Run /scrape or /index first.")
        
        # 1. Retrieve relevant products
        query_vec = self.embedding_model.encode([question])
        distances, indices = self.index.search(query_vec.astype('float32'), top_k)
        
        # 2. Build context with relevance scores
        context_blocks = []
        sources = []
        for i, idx in enumerate(indices[0]):
            if idx >= len(self.metadata) or idx < 0:
                continue
            meta = self.metadata[idx]
            score = 1.0 / (1.0 + distances[0][i])
            
            context_blocks.append(
                f"[Product {i+1}: ASIN={meta['asin']}]\n"
                f"Title: {meta['title']}\n"
                f"Brand: {meta.get('brand', 'N/A')}\n"
                f"Price: ${meta.get('price', 'N/A')}\n"
                f"Rating: {meta.get('rating', 'N/A')} stars\n"
                f"Features: {meta['content']}\n"
            )
            sources.append({
                "asin": meta["asin"],
                "title": meta["title"],
                "brand": meta.get("brand", "N/A"),
                "price": meta.get("price"),
                "rating": meta.get("rating"),
                "snippet": meta["content"][:300] + "...",
                "score": float(score)
            })
        
        # 3. Generate answer
        if not self.qwen_enabled or not context_blocks:
            answer = self._generate_answer_fallback(question, sources)
        else:
            context = "\n".join(context_blocks)
            prompt = f"""CONTEXT (retrieved products):
{context}

QUESTION: {question}

INSTRUCTIONS:
- Answer ONLY using the CONTEXT above
- If answer cannot be determined, say "I don't have enough information from the scraped products"
- Cite ASINs using format: [ASIN: B0XXXXXX]
- Keep answer concise and factual
- NEVER hallucinate prices, ratings, or features not in context

ANSWER:"""
            
            try:
                response = Generation.call(
                    model=self.qwen_model,
                    prompt=prompt,
                    temperature=0.1,
                    max_tokens=500,
                    top_p=0.8
                )
                
                # Check response status
                if response.status_code != 200:
                    logger.error(f"Qwen API error: {response.code} - {response.message}")
                    raise ValueError(f"Qwen API error: {response.code} - {response.message}")
                
                if not hasattr(response, 'output') or not hasattr(response.output, 'text'):
                    logger.error(f"Unexpected Qwen response structure: {response}")
                    raise ValueError("Unexpected Qwen response format")
                
                answer = response.output.text.strip()
                if not answer:
                    raise ValueError("Qwen returned empty response")
                
                logger.info(f"✅ Generated answer for: {question[:50]}...")
                
            except Exception as e:
                logger.warning(f"⚠️  Qwen generation failed: {e}. Using fallback answer.")
                answer = self._generate_answer_fallback(question, sources)
        
        return answer, sources