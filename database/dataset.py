import os
from pymongo import MongoClient, UpdateOne
from concurrent.futures import ProcessPoolExecutor, as_completed
from document_parser import process_publication, init_worker, fetch_csrc_publications_links

if __name__ == '__main__':

    mongo_client = MongoClient("mongodb://localhost:27017/")
    publications = mongo_client["publications_database"]["publications"]
    publication_chunks = mongo_client["publications_database"]["publication_chunks"]
    publication_tables = mongo_client["publications_database"]["publication_tables"]

    publications.create_index("doc_key", unique=True)
    publication_chunks.create_index([("doc_key", 1), ("section_index", 1)], unique=True)
    publication_tables.create_index("table_id", unique=True)
    publication_tables.create_index("doc_key")

    if not os.path.exists("csrc_links.txt"):

        csrc_links = fetch_csrc_publications_links()
        with open("csrc_links.txt", "w") as f:
            for item in csrc_links:
                f.write(f"{item}\n")
    else:
        with open("csrc_links.txt", "r") as f:
            csrc_links = [line.rstrip("\n") for line in f]

    nist_publications = {}
    futures = []
    ordered_keys = []
    pdf_texts = []

    max_workers = 4

    with ProcessPoolExecutor(
            max_workers=max_workers,
            initializer=init_worker,
            initargs=(max_workers, os.cpu_count())
    ) as pool:

        for entry in csrc_links:
            if publications.find_one({"nist_page_url": entry}) is None:
                futures.append(pool.submit(process_publication, entry))

        for idx, future in enumerate(as_completed(futures)):
            pub_doc, chunks_docs, table_docs = future.result()
            if pub_doc is None:
                print(f"[{idx + 1}/{len(csrc_links)}] Skipped/Failed")

            doc_key = pub_doc["doc_key"]
            publications.update_one({"doc_key": doc_key}, {"$set": pub_doc}, upsert=True)

            if chunks_docs:
                publication_chunks.bulk_write(
                    [
                        UpdateOne(
                            {"doc_key": doc_key, "section_index": chunk["section_index"]},
                            {"$set": chunk},
                            upsert=True
                        )
                        for chunk in chunks_docs
                    ]
                )

            if table_docs:
                publication_tables.bulk_write(
                    [
                        UpdateOne(
                            {"table_id": table["table_id"]},
                            {"$set": table},
                            upsert=True
                        )
                        for table in table_docs
                    ],
                    ordered=False
                )


            print(f"[{idx + 1}/{len(csrc_links)}] Completed: {doc_key} ({len(chunks_docs)} chunks, {len(table_docs)} tables)")

