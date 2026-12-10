from contextlib import asynccontextmanager
from fastapi import FastAPI, Query, HTTPException, status, Response
from fastapi.middleware.cors import CORSMiddleware
from pymongo import AsyncMongoClient
from beanie import init_beanie
from src.api.Settings import Settings
from typing import List
from bson import ObjectId
from pydantic import BaseModel, Field
from beanie import Document
from datetime import datetime

import re

settings = Settings()

class Standard(Document):
    doc_key: str
    title: str
    abstract: str
    authors: List[str]
    nist_page_url: str
    pdf_download_link: str
    publication_date: datetime
    content_hash: str

    class Settings:
        name = settings.collection_name

class StandardValidator(BaseModel):
    doc_key: str = Field(..., min_length=1, max_length=100)
    title: str = Field(..., min_length=1, max_length=100)
    abstract: str = Field(..., min_length=1, max_length=1000)
    authors: List[str] = Field(..., min_length=1, max_length=100)
    nist_page_url: str = Field(..., min_length=1, max_length=100)
    pdf_download_link: str = Field(..., min_length=1, max_length=100)
    publication_date: datetime = Field(..., min_length=1, max_length=100)
    content_hash: str = Field(..., min_length=1, max_length=100)

@asynccontextmanager
async def lifespan(instance: FastAPI):
    client = AsyncMongoClient(settings.mongodb_uri)

    await init_beanie(
        database=client[settings.db_name],
        document_models=[Standard]
    )

    #await settings.load_database_from_json()
    yield
    await client.close()


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add this right below your app = FastAPI(lifespan=lifespan) definition
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """
    Interceptors the browser's automatic tab icon requests
    and quietly responds with a 204 No Content to clean up terminal logs.
    """
    return Response(status_code=204)


# =====================================================================
# CRUD Operations
# =====================================================================

# --- CREATE ---
@app.post("/api/items", response_model=Standard, status_code=status.HTTP_201_CREATED)
async def create_item(payload: StandardValidator):
    new_entry = Standard(
        title=payload.title,
        abstract=payload.abstract,
        authors=payload.authors,
        publication_date=payload.publication_date,
        doc_key=payload.doc_key,
        nist_page_url=payload.nist_page_url,
        pdf_download_link=payload.pdf_download_link,
        content_hash=payload.content_hash
    )
    await new_entry.insert()
    return new_entry


# --- READ (ALL/SEARCH) ---
@app.get("/api/search", response_model=List[Standard])
async def search_items(q: str = Query(..., min_length=1), limit: int = Query(50, ge=1, le=200)):
    search_terms = [re.escape(word.strip()) for word in q.split(",")]

    match_conditions = []
    score_additions = []

    for word in search_terms:
        match_conditions.extend([
            {"doc_key": {"$regex": word, "$options": "ims"}},
            {"title": {"$regex": word, "$options": "ims"}},
            {"abstract": {"$regex": word, "$options": "ims"}},
            {"authors": {"$regex": word, "$options": "ims"}}
        ])

        # Document key name (5 points) - Bulletproofed with $ifNull
        score_additions.append({
            "$cond": [
                {
                    "$regexMatch": {
                        "input": {"$ifNull": ["$doc_key", ""]},
                        "regex": word,
                        "options": "ims"
                    }
                },
                5,
                0
            ]
        })

        # Title priority check (3 points) - Bulletproofed with $ifNull
        score_additions.append({
            "$cond": [
                {
                    "$regexMatch": {
                        "input": {"$ifNull": ["$title", ""]},
                        "regex": word,
                        "options": "ims"
                    }
                },
                3,
                0
            ]
        })

        # Abstract priority check (2 points) - Bulletproofed with $ifNull
        score_additions.append({
            "$cond": [
                {
                    "$regexMatch": {
                        "input": {"$ifNull": ["$abstract", ""]},
                        "regex": word,
                        "options": "ims"
                    }
                },
                2,
                0
            ]
        })

        # Authors array match (2 points) - Bulletproofed with $ifNull
        score_additions.append({
            "$cond": [
                {
                    "$anyElementTrue": {
                        "$map": {
                            "input": {"$ifNull": ["$authors", []]},
                            "as": "author",
                            "in": {
                                "$regexMatch": {
                                    "input": {"$ifNull": ["$$author", ""]},
                                    "regex": word,
                                    "options": "ims"
                                }
                            }
                        }
                    }
                },
                2,
                0
            ]
        })

    pipeline = [
        {"$match": {"$or": match_conditions}},
        {
            "$addFields": {
                "search_score": {"$add": score_additions}
            }
        },
        {"$sort": {"search_score": -1}},
        {"$limit": limit}
    ]


    return await Standard.aggregate(pipeline).to_list()


# --- READ (SINGLE) ---
@app.get("/api/items/{item_id}", response_model=Standard)
async def get_item(item_id: str):
    if not ObjectId.is_valid(item_id):
        raise HTTPException(status_code=404, detail="Invalid ID format")

    # Active record style fetch by primary ID key
    item = await Standard.get(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item


# --- UPDATE ---
@app.put("/api/items/{item_id}", response_model=Standard)
async def update_item(item_id: str, payload: StandardValidator):
    if not ObjectId.is_valid(item_id):
        raise HTTPException(status_code=404, detail="Invalid ID format")


@app.delete("/api/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_item(item_id: str):
    if not ObjectId.is_valid(item_id):
        raise HTTPException(status_code=404, detail="Invalid ID format")
    item = await Standard.get(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")

    await item.delete()
    return None
