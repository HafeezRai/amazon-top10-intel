import os
import sys
from pathlib import Path
from contextlib import asynccontextmanager
from loguru import logger
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv

# ✅ CORRECTED: Add project root to path BEFORE imports
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from bot.indexer import IndexManager
from scrape import scrape_amazon_products
from analysis.compare import build_feature_matrix

load_dotenv()
logger.remove()
logger.add(sys.stderr, level="INFO", format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan> - <level>{message}</level>")

# Global index manager
index_mgr: IndexManager | None = None

class ScrapeRequest(BaseModel):
    keyword: str = Field(..., min_length=2, max_length=100, description="Search keyword")
    n: int = Field(10, ge=1, le=20, description="Number of results (1-20)")
    use_local_html: bool = False

class AskRequest(BaseModel):
    question: str = Field(..., min_length=5, max_length=500, description="Question about products")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize index manager on startup"""
    global index_mgr
    try:
        index_mgr = IndexManager()
        if Path("data/products.index").exists():
            index_mgr.load_index()
            logger.info("✅ Loaded existing FAISS index")
        else:
            logger.warning("⚠️  No existing index found. Scrape products first.")
    except Exception as e:
        logger.error(f"❌ Index initialization failed: {e}")
    yield

app = FastAPI(
    title="Amazon Top-10 Intelligence API",
    description="Scrape Amazon products and answer grounded questions using Qwen",
    version="1.0.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.post("/scrape", summary="Scrape Amazon products")
async def scrape_endpoint(req: ScrapeRequest):
    try:
        products = await scrape_amazon_products(
            keyword=req.keyword,
            n=req.n,
            use_local_html=req.use_local_html
        )
        
        # Rebuild feature matrix
        build_feature_matrix()
        
        # Rebuild index if manager exists
        if index_mgr:
            index_mgr.build_index()
            index_mgr.save_index()
            logger.info(f"✅ Rebuilt index with {len(products)} products")
        
        return {
            "ok": True,
            "count": len(products),
            "keyword": req.keyword,
            "saved_to": "data/products.jsonl"
        }
    except ValueError as ve:
        logger.error(f"Scrape validation error: {ve}")
        raise HTTPException(400, detail=str(ve))
    except Exception as e:
        logger.exception("Scrape failed")
        raise HTTPException(500, detail=f"Scrape failed: {str(e)}")

@app.post("/index", summary="Rebuild vector index")
async def rebuild_index():
    global index_mgr
    try:
        if not Path("data/products.jsonl").exists():
            raise HTTPException(400, "No products found. Run /scrape first.")
        
        index_mgr = IndexManager()
        index_mgr.build_index()
        index_mgr.save_index()
        return {
            "ok": True,
            "indexed_count": len(index_mgr.metadata),
            "index_path": "data/products.index"
        }
    except Exception as e:
        logger.exception("Index rebuild failed")
        raise HTTPException(500, detail=f"Index rebuild failed: {str(e)}")

@app.post("/ask", summary="Ask question about products")
async def ask_endpoint(req: AskRequest):
    if not index_mgr or not index_mgr.index:
        raise HTTPException(400, "Index not loaded. Run /scrape or /index first.")
    
    try:
        answer, sources = index_mgr.query(req.question, top_k=3)
        return {
            "answer": answer,
            "sources": [
                {
                    "asin": src["asin"],
                    "title": src["title"],
                    "snippet": src["snippet"],
                    "relevance_score": round(src["score"], 3)
                }
                for src in sources
            ]
        }
    except ValueError as ve:
        logger.warning(f"Query validation: {ve}")
        raise HTTPException(400, detail=str(ve))
    except Exception as e:
        logger.exception("Query failed")
        raise HTTPException(500, detail=f"Query failed: {str(e)}")

@app.get("/health")
async def health_check():
    qwen_status = "enabled" if index_mgr and index_mgr.qwen_enabled else "disabled (no API key)"
    return {
        "status": "healthy",
        "index_loaded": bool(index_mgr and index_mgr.index),
        "product_count": len(index_mgr.metadata) if index_mgr else 0,
        "qwen_status": qwen_status,
        "qwen_model": index_mgr.qwen_model if index_mgr else None
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("bot.app:app", host="0.0.0.0", port=8000, reload=True)