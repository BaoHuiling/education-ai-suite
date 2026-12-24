# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
import os

from PIL import Image
import base64
import io

from providers.lancedb_wrapper.lance_client import LanceClientWrapper
from providers.file_ingest_and_retrieve.models import (
    get_visual_embedding_model,
    get_document_embedding_model,
)

logger = logging.getLogger(__name__)

class Retriever:
    def __init__(self, collection_name="default", visual_embedding_model=None, document_embedding_model=None, video_summary_id_map=None):
        self.client = LanceClientWrapper()

        self.visual_collection_name = collection_name
        self.client.load_collection(self.visual_collection_name)

        self.visual_embedding_model = visual_embedding_model or get_visual_embedding_model()

        self.document_collection_name = f"{collection_name}_documents"
        self.client.load_collection(self.document_collection_name)

        self.document_embedding_model = document_embedding_model or get_document_embedding_model()

        # Post-processor (reranker + dedup + slot allocation)
        reranker_model = os.environ.get("RERANKER_MODEL", "BAAI/bge-reranker-base")
        reranker_device = os.environ.get("RERANKER_DEVICE", "CPU")
        dedup_time_threshold = float(os.environ.get("RERANKER_DEDUP_TIME_THRESHOLD", "5.0"))
        overfetch_multiplier = int(os.environ.get("RERANKER_OVERFETCH_MULTIPLIER", "3"))
        from providers.file_ingest_and_retrieve.reranker import PostProcessor
        self.post_processor = PostProcessor(
            reranker_model=reranker_model,
            device=reranker_device,
            dedup_time_threshold=dedup_time_threshold,
            overfetch_multiplier=overfetch_multiplier,
            video_summary_id_map=video_summary_id_map if video_summary_id_map is not None else {},
            db_client=self.client,
            document_collection_name=self.document_collection_name,
        )
        self._overfetch_multiplier = overfetch_multiplier

        self.video_summary_id_map = video_summary_id_map if video_summary_id_map is not None else {}

    def get_visual_query_embedding(self, query):
        embedding = self.visual_embedding_model.handler.encode_text(query)
        return embedding.tolist()

    def get_document_query_embedding(self, query):
        if not self.document_embedding_model:
            raise RuntimeError("Document embedding model not available.")
        return self.document_embedding_model.get_query_embedding(query)

    def get_image_embedding(self, image_base64):
        img_data = base64.b64decode(image_base64)
        img = Image.open(io.BytesIO(img_data)).convert("RGB")
        embedding = self.visual_embedding_model.handler.encode_image(img)
        return embedding.tolist()

    def search(self, query=None, image_base64=None, filters=None, top_k=5, list_filter_mode="or"):
        """Search the index.

        Args:
            filters: the search API's `filter` object, turned into SQL by the
                vector store (LanceClientWrapper.query). Different keys are ANDed.
            list_filter_mode: How list-valued filter fields are matched.
                "or"  (Option B) — field must match at least one of the filter values.
                "and" (Option A) — field must match all of the filter values.
        """
        if not query and not image_base64:
            raise ValueError("Either 'query' or 'image_base64' must be provided.")
        if query and image_base64:
            raise ValueError("Provide only one of 'query' or 'image_base64', not both.")

        if query:
            visual_embedding = self.get_visual_query_embedding(query)
            document_embedding = self.get_document_query_embedding(query)
        else:
            visual_embedding = self.get_image_embedding(image_base64)

        if visual_embedding is None:
            raise Exception("Failed to get visual embedding for the input.")

        # Over-fetch when post-processor is active to compensate for dedup reduction
        fetch_k = top_k * self._overfetch_multiplier
        # What an app ingested under its own `app` key (e.g. edu-agents) is found only by a filter naming that app
        absent = () if "app" in (filters or {}) else ("app",)

        # Search visual collection
        results = self.client.query(
            collection_name=self.visual_collection_name,
            query_embeddings=visual_embedding,
            filters=filters,
            n_results=fetch_k,
            list_filter_mode=list_filter_mode,
            absent=absent,
        )

        # If text query, also search document collection and combine results
        if query:
            doc_results = self.client.query(
                collection_name=self.document_collection_name,
                query_embeddings=[document_embedding],
                filters=filters,
                n_results=fetch_k,
                list_filter_mode=list_filter_mode,
                absent=absent,
            )
            results = self.post_processor.process_text_query_results(
                query, results, doc_results, top_k,
            )
        else:
            results = self.post_processor.process_image_query_results(results, top_k)

        return results

    def get_video_summaries(self, file_path):

        ids = self.video_summary_id_map.get(file_path, [])
        if not ids:
            return []
        return self.client.get(
            ids=ids,
            output_fields=["id", "meta"],
            collection_name=self.document_collection_name,
        )
