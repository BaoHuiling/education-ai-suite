#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

import os
import httpx
import logging
import traceback
from utils.config import settings

logger = logging.getLogger(__name__)

class SearchService:
    def __init__(self):
        host = os.getenv("INGEST_HOST", "127.0.0.1")
        port = os.getenv("INGEST_PORT", "9990")

        self.base_url = f"http://{host}:{port}"

        self.ingest_url = f"{self.base_url}/v1/dataprep/ingest"
        self.ingest_text_url = f"{self.base_url}/v1/dataprep/ingest_text"
        self.retrieval_url = f"{self.base_url}/v1/retrieval"
        self.get_url = f"{self.base_url}/v1/dataprep/get"
        self.delete_url = f"{self.base_url}/v1/dataprep/delete"
        self.delete_by_meta_url = f"{self.base_url}/v1/dataprep/delete_by_meta"
        self.update_meta_url = f"{self.base_url}/v1/dataprep/update_meta"
        self.id_maps_url = f"{self.base_url}/v1/dataprep/list"

        self.default_bucket = getattr(settings, "STORAGE_DEFAULT_BUCKET", None) or os.getenv("STORAGE_BUCKET", "content-search")

    async def trigger_ingest(self, file_path: str, bucket_name: str = None, meta: dict = None, is_directory: bool = False):
        target_bucket = bucket_name or self.default_bucket
        path_key = "folder_path" if is_directory else "file_path"
        payload = {
            "bucket_name": target_bucket,
            path_key: file_path,
            "meta": meta or {}
        }
        # Use explicit timeout config for all phases
        timeout_config = httpx.Timeout(timeout=1800.0, connect=60.0, read=1800.0, write=60.0)
        async with httpx.AsyncClient(timeout=timeout_config) as client:
            try:
                response = await client.post(self.ingest_url, json=payload)
                response.raise_for_status()
                logger.info(f"Successfully triggered ingest for {file_path}")
                return response.json()
            except Exception as e:
                error_msg = str(e) or f"{type(e).__name__}: {repr(e)}"
                logger.error(f"Search service ingest error: {error_msg}")
                return {"error": error_msg}

    async def ingest_text(self, text: str, file_path: str = None, bucket_name: str = None, meta: dict = None):
        payload = {
            "text": text,
            "file_path": file_path,
            "bucket_name": bucket_name or self.default_bucket,
            "meta": meta or {}
        }
        async with httpx.AsyncClient() as client:
            try:
                response = await client.post(self.ingest_text_url, json=payload, timeout=60.0)
                response.raise_for_status()
                logger.info(f"Successfully ingested raw text for {file_path}")
                return response.json()
            except Exception as e:
                logger.error(f"Search service ingest_text error: {str(e)}")
                return {"error": str(e)}

    async def semantic_search(self, search_payload: dict):
        async with httpx.AsyncClient() as client:
            try:
                logger.info(f"Calling retrieval at: {self.retrieval_url}")
                response = await client.post(self.retrieval_url, json=search_payload, timeout=30.0)
                response.raise_for_status()
                return response.json()
            except Exception as e:
                logger.error(f"Search service retrieval error at {self.retrieval_url}: {str(e)}")
                traceback.print_exc()
                return {"results": [], "error": str(e)}

    async def check_file_exists(self, file_path: str, bucket_name: str = None) -> bool:
        target_bucket = bucket_name or self.default_bucket
        target_uri = f"local://{target_bucket}/{file_path.lstrip('/')}"

        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(
                    self.get_url,
                    params={"file_path": target_uri},
                    timeout=10.0
                )
                if response.status_code == 200:
                    data = response.json()
                    return bool(data.get("ids_in_db"))
                return False
            except Exception as e:
                logger.error(f"Error checking index existence for {target_uri}: {str(e)}")
                return False

    async def is_indexed(self, file_path: str, bucket_name: str = None) -> bool:
        """Whether the file has vectors; unlike check_file_exists, raises when the ingest service cannot tell."""
        target_uri = f"local://{bucket_name or self.default_bucket}/{file_path.lstrip('/')}"
        async with httpx.AsyncClient() as client:
            response = await client.get(self.get_url, params={"file_path": target_uri}, timeout=10.0)
            response.raise_for_status()
            return bool(response.json().get("ids_in_db"))

    async def delete_file_index(self, file_path: str, bucket_name: str = None):
        target_bucket = bucket_name or self.default_bucket
        target_uri = f"local://{target_bucket}/{file_path.lstrip('/')}"
        async with httpx.AsyncClient() as client:
            try:
                response = await client.delete(
                    self.delete_url,
                    params={"file_path": target_uri},
                    timeout=20.0
                )
                response.raise_for_status()
                logger.info(f"Successfully deleted index for {target_uri}")
                return response.json()
            except Exception as e:
                logger.error(f"Error deleting index for {target_uri}: {str(e)}")
                return {"error": str(e)}

    async def get_id_maps(self) -> dict:
        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(self.id_maps_url, timeout=10.0)
                response.raise_for_status()
                return response.json()
            except Exception as e:
                logger.error(f"Error fetching id_maps from indexer service: {str(e)}")
                return {"visual": {}, "document": {}, "video_summary": {}}

    async def delete_by_meta(self, filters: dict) -> dict:
        """Delete every vector whose metadata matches `filters` (retrieval filter syntax)."""
        async with httpx.AsyncClient() as client:
            try:
                response = await client.post(self.delete_by_meta_url, json={"filter": filters}, timeout=60.0)
                response.raise_for_status()
                return response.json()
            except Exception as e:
                logger.error(f"Error deleting by metadata {filters}: {str(e)}")
                return {"error": str(e)}

    async def update_meta(self, file_path: str, bucket_name: str = None, meta: dict = None, remove: list = None,
                          new_file_path: str = None, new_bucket_name: str = None) -> dict:
        """Change the metadata of a stored file's vectors, optionally moving them to another key; `{updated}`."""
        payload = {
            "file_path": f"local://{bucket_name or self.default_bucket}/{file_path.lstrip('/')}",
            "meta": meta or {},
            "remove": remove or [],
        }
        if new_file_path:
            payload["new_file_path"] = f"local://{new_bucket_name or self.default_bucket}/{new_file_path.lstrip('/')}"
        async with httpx.AsyncClient() as client:
            try:
                response = await client.post(self.update_meta_url, json=payload, timeout=60.0)
                response.raise_for_status()
                return response.json()
            except Exception as e:
                logger.error(f"Error updating metadata of {payload['file_path']}: {str(e)}")
                return {"error": str(e)}

search_service = SearchService()