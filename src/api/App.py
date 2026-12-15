from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
import re
from typing import Annotated

from beanie import Document as BeanieDocument, Indexed, init_beanie
from bson import ObjectId
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pymongo import AsyncMongoClient

from src.api.Settings import Settings

settings = Settings()
STATIC_DIR = Path(__file__).resolve().parents[2] / "static"


class Document(BeanieDocument):
    doc_key: Annotated[str, Indexed(unique=True)]
    title: str
    abstract: str
    authors: list[str]
    nist_page_url: str
    pdf_download_link: str
    publication_date: datetime
    content_hash: str

    class Settings:
        name = settings.collection_name


class DocumentOut(BaseModel):
    id: str
    doc_key: str
    title: str
    abstract: str
    authors: list[str]
    nist_page_url: str
    pdf_download_link: str
    publication_date: datetime
    content_hash: str | None

    @classmethod
    def from_doc(cls, doc: Document) -> "DocumentOut":
        return cls(
            id=str(doc.id),
            **doc.model_dump(exclude={"id", "revision_id"}),
        )


class DocumentSearchHit(DocumentOut):
    search_score: int


def parse_object_id(item_id: str) -> ObjectId:
    if not ObjectId.is_valid(item_id):
        raise HTTPException(status_code=400, detail="Invalid ID format")
    return ObjectId(item_id)


@asynccontextmanager
async def lifespan(_: FastAPI):
    client = AsyncMongoClient(settings.mongodb_uri)
    try:
        await init_beanie(
            database=client[settings.db_name],
            document_models=[Document],
        )
        yield
    finally:
        await client.close()


app = FastAPI(lifespan=lifespan)


@app.get("/api/items", response_model=list[DocumentOut])
async def list_items(
    limit: int = Query(50, ge=1, le=200),
    skip: int = Query(0, ge=0),
) -> list[DocumentOut]:
    docs = (
        await Document.find_all()
        .sort("-publication_date")
        .skip(skip)
        .limit(limit)
        .to_list()
    )
    return [DocumentOut.from_doc(doc) for doc in docs]


@app.get("/api/search", response_model=list[DocumentSearchHit])
async def search_items(
    q: str = Query(..., min_length=1),
    limit: int = Query(50, ge=1, le=200),
) -> list[DocumentSearchHit]:
    search_terms = [re.escape(part.strip()) for part in q.split(",") if part.strip()][:10]
    if not search_terms:
        raise HTTPException(status_code=400, detail="Provide at least one search term")

    match_conditions = []
    score_additions = []

    for word in search_terms:
        match_conditions.extend([
            {"doc_key": {"$regex": word, "$options": "ims"}},
            {"title": {"$regex": word, "$options": "ims"}},
            {"abstract": {"$regex": word, "$options": "ims"}},
            {"authors": {"$regex": word, "$options": "ims"}},
        ])
        score_additions.extend([
            {
                "$cond": [
                    {"$regexMatch": {"input": {"$ifNull": ["$doc_key", ""]}, "regex": word, "options": "ims"}},
                    5,
                    0,
                ]
            },
            {
                "$cond": [
                    {"$regexMatch": {"input": {"$ifNull": ["$title", ""]}, "regex": word, "options": "ims"}},
                    3,
                    0,
                ]
            },
            {
                "$cond": [
                    {"$regexMatch": {"input": {"$ifNull": ["$abstract", ""]}, "regex": word, "options": "ims"}},
                    2,
                    0,
                ]
            },
            {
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
                                        "options": "ims",
                                    }
                                },
                            }
                        }
                    },
                    2,
                    0,
                ]
            },
        ])

    pipeline = [
        {"$match": {"$or": match_conditions}},
        {"$addFields": {"search_score": {"$add": score_additions}}},
        {"$sort": {"search_score": -1, "publication_date": -1}},
        {"$limit": limit},
        {"$addFields": {"id": {"$toString": "$_id"}}},
        {"$project": {"_id": 0, "revision_id": 0}},
    ]
    cursor = await Document.get_pymongo_collection().aggregate(pipeline)
    rows = await cursor.to_list(length=limit)
    return [DocumentSearchHit.model_validate(row) for row in rows]


@app.get("/api/items/{item_id}", response_model=DocumentOut)
async def get_item(item_id: str) -> DocumentOut:
    item = await Document.get(parse_object_id(item_id))
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return DocumentOut.from_doc(item)



# Resolve the absolute path to src/frontend/dist
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"

# Mount the built frontend at "/" (MUST go last so it doesn't override /api routes)
app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")

