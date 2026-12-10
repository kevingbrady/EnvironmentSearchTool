import hashlib

def get_content_hash(content: str) -> str:
    """Generates a SHA-256 hash directly from a string in memory."""
    if not content:
        return ""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


