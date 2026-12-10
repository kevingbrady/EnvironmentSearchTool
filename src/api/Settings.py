from pydantic_settings import BaseSettings
from pymongo import AsyncMongoClient
from pathlib import Path
from typing import List, Any
import os
import json

class Settings(BaseSettings):
    mongodb_uri: str = os.getenv('MONGODB_URI', "mongodb://localhost:27017")
    db_name: str = "publications_database"
    collection_name: str = "publications"

    def __init__(self, **values: Any):
        super().__init__(**values)


